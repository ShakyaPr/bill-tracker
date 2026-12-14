import base64
import csv
import json
import os
from collections import Counter
from datetime import UTC, date, datetime
from decimal import Decimal
from io import BytesIO, StringIO
from pathlib import Path
from threading import Event
from time import monotonic, sleep
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest
from cryptography.fernet import Fernet
from fastapi.testclient import TestClient
from pydantic import SecretStr
from pypdf import PdfReader, PdfWriter
from reportlab.pdfgen.canvas import Canvas
from sqlalchemy import delete, func, select, text

from bill_inbox.api import create_app
from bill_inbox.config import Settings, Source
from bill_inbox.dashboard import create_dashboard_app
from bill_inbox.db import (
    Attachment,
    Bill,
    BillTransaction,
    Mailbox,
    SyncInProgress,
    database,
    sessions,
    sync_lock,
)
from bill_inbox.gmail import SCOPE, Google
from bill_inbox.parsers import InformationalDocument, NeedsReview, extract_text, parse_statement
from bill_inbox.settlements import settle_through
from bill_inbox.sync import Sync

ROOT = Path(__file__).resolve().parents[1]
RECEIVED = str(int(datetime(2026, 6, 20, tzinfo=UTC).timestamp() * 1000))
EXPECTED_FROM = {
    "bank": "Statements <statements@example.invalid>",
    "power": "Power <electricity@example.invalid>",
}
CARD = [
    "Card Number: XXXX-1234",
    "Statement Date: 2026-06-20",
    "Period Start: 2026-05-21",
    "Period End: 2026-06-20",
    "Payment Due Date: 2026-07-15",
    "Total Amount Due: LKR 12,345.67",
    "Minimum Payment: LKR 1,000.00",
]
CEB = [
    "Monthly Statement of Electricity Account",
    "Electricity A/C No.: 0000005678",
    "Previous Due    Payments    Credits    Debits    This Month Charge    Total Due",
    " 850.00 - 700.00 - 0.00 + 25.00 + 2325.00 = 2500.00",
    "    2026-06-20                      1234",
    "    2026-05-20                      1000",
    "No. of Units Consumed (kWh)         234",
    "Charge for Units Consumed (Rs.)     1,725.00",
]


def make_pdf(lines: list[str], *, password: str | None = None) -> bytes:
    document = BytesIO()
    canvas = Canvas(document, invariant=True)
    canvas.setFont("Courier", 9)
    for index, line in enumerate(lines):
        canvas.drawString(36, 760 - index * 18, line)
    canvas.showPage()
    canvas.save()
    if not password:
        return document.getvalue()
    writer = PdfWriter(clone_from=PdfReader(document))
    writer.encrypt(password, algorithm="AES-256")
    encrypted = BytesIO()
    writer.write(encrypted)
    return encrypted.getvalue()


def pdf_data(document: bytes) -> dict:
    return {"data": base64.urlsafe_b64encode(document).decode().rstrip("="), "size": len(document)}


def message(labels, sender, parts, received=RECEIVED):
    return {
        "internalDate": received,
        "labelIds": labels,
        "payload": {
            "mimeType": "multipart/mixed",
            "headers": [{"name": "From", "value": EXPECTED_FROM[sender]}],
            "parts": [{"mimeType": "multipart/related", "parts": parts}],
        },
    }


def part(part_id, attachment_id):
    return {
        "partId": part_id,
        "filename": "synthetic.pdf",
        "mimeType": "application/pdf",
        "body": {"attachmentId": attachment_id},
    }


class GmailFixture:
    """Synthetic upstream that preserves the Google request paths and paging rules."""

    def __init__(self):
        self.messages = {}
        self.extra_labels = []
        self.pages = {}
        self.history_pages = {}
        self.history_requests = []
        self.expired_history_ids = set()
        self.profile_history_id = "100"
        self.documents = {}
        self.calls = Counter()
        self.failures = Counter()
        self.waits = []
        self.refresh_error = False
        self.profile_email = "owner@example.invalid"
        self.received = RECEIVED
        self.client = httpx.Client(transport=httpx.MockTransport(self.respond))

    def respond(self, request):
        self.calls[request.url.path] += 1
        if self.failures[request.url.path] > 0:
            self.failures[request.url.path] -= 1
            return httpx.Response(503, json={"error": "injected"})
        if request.url.host == "oauth2.googleapis.com":
            form = parse_qs(request.content.decode())
            if form["grant_type"] == ["authorization_code"]:
                assert form["redirect_uri"] == ["http://localhost:8000/auth/google/callback"]
                assert len(form["code_verifier"][0]) >= 43
                return httpx.Response(
                    200,
                    json={
                        "scope": SCOPE,
                        "access_token": "test-access",
                        "refresh_token": "test-refresh",
                    },
                )
            assert form["refresh_token"] == ["test-refresh"]
            if self.refresh_error:
                return httpx.Response(400, json={"error": "invalid_grant"})
            return httpx.Response(200, json={"access_token": "test-access"})
        assert request.headers["Authorization"] == "Bearer test-access"
        path = request.url.path.removeprefix("/gmail/v1/users/me/")
        if path == "profile":
            return httpx.Response(
                200, json={"emailAddress": self.profile_email, "historyId": self.profile_history_id}
            )
        if path == "labels":
            return httpx.Response(
                200,
                json={
                    "labels": [
                        {"name": "Bills/My Bank", "id": "bank-label"},
                        {"name": "Bills/Electricity", "id": "power-label"},
                        *self.extra_labels,
                    ]
                },
            )
        if path == "history":
            start = request.url.params["startHistoryId"]
            label = request.url.params["labelId"]
            page = request.url.params.get("pageToken")
            self.history_requests.append((start, label, page))
            assert set(request.url.params.get_list("historyTypes")) == {
                "messageAdded",
                "labelAdded",
                "labelRemoved",
            }
            if start in self.expired_history_ids:
                return httpx.Response(404, json={"error": "expired history cursor"})
            return httpx.Response(
                200, json=self.history_pages.get((start, label, page), {"historyId": start})
            )
        if path == "messages":
            assert request.url.params["q"] == "after:1767205799"
            ids, following = self.pages.get(
                (request.url.params["labelIds"], request.url.params.get("pageToken")), ([], None)
            )
            return httpx.Response(
                200, json={"messages": [{"id": item} for item in ids], "nextPageToken": following}
            )
        if "/attachments/" in path:
            _, message_id, _, attachment_id = path.split("/")
            return httpx.Response(200, json=self.documents[message_id, attachment_id])
        if path.startswith("messages/"):
            assert request.url.params["format"] == "full"
            return httpx.Response(200, json=self.messages[path.split("/")[1]])
        return httpx.Response(501)


@pytest.fixture
def system(tmp_path, monkeypatch):
    url = os.getenv("BILL_INBOX_TEST_DATABASE_URL")
    if not url:
        pytest.skip(
            "Set BILL_INBOX_TEST_DATABASE_URL to a dedicated migrated PostgreSQL test database."
        )
    if not urlsplit(url).path.removeprefix("/").startswith("test_"):
        pytest.fail("Use a dedicated database with a name beginning with test_.")
    credentials = tmp_path / "client.json"
    credentials.write_text(
        json.dumps(
            {
                "web": {
                    "client_id": "test-id",
                    "client_secret": "test-secret",
                    "redirect_uris": ["http://localhost:8000/auth/google/callback"],
                }
            }
        )
    )
    settings = Settings(
        _env_file=None,
        database_url=url,
        api_token="synthetic-token-with-sufficient-length",
        encryption_key=Fernet.generate_key().decode(),
        mailbox="owner@example.invalid",
        oauth_client_file=credentials,
        sources_file=tmp_path / "sources.toml",
    )
    source_values = (
        (ROOT / "sources.example.toml")
        .read_text()
        .replace('parser = "sampath"', 'parser = "credit_card"')
        .replace("SAMPATH_BILL_PASSWORD", "BANK_PDF_PASSWORD")
    )
    (tmp_path / "sources.toml").write_text(source_values)
    monkeypatch.delenv("BANK_PDF_PASSWORD", raising=False)
    monkeypatch.chdir(tmp_path)
    engine = database(settings)
    with engine.begin() as connection:
        connection.execute(
            text(
                "TRUNCATE mailbox, oauth_states, gmail_messages, gmail_attachments, bills, payments, "
                "sync_runs, bill_transactions RESTART IDENTITY"
            )
        )
    fake = GmailFixture()
    worker = Sync(settings, engine, Google(settings, fake.client, wait=fake.waits.append))
    with TestClient(create_app(settings, engine=engine, google_client=fake.client)) as api:
        yield settings, engine, fake, worker, api
    fake.client.close()
    engine.dispose()


def auth(settings):
    return {"Authorization": f"Bearer {settings.api_token.get_secret_value()}"}


def connect(settings, api):
    started = api.post("/v1/gmail/connect", headers=auth(settings))
    assert started.status_code == 200
    query = parse_qs(urlsplit(started.json()["authorization_url"]).query)
    assert query["scope"] == [SCOPE]
    assert query["access_type"] == ["offline"]
    assert query["code_challenge_method"] == ["S256"]
    return query["state"][0]


def wait_for_sync(api, path, headers):
    deadline = monotonic() + 5
    while monotonic() < deadline:
        run = api.get(path, headers=headers).json()
        if run["finished_at"]:
            return run
        sleep(0.02)
    pytest.fail("Gmail sync did not finish.")


def test_gmail_connection_rejects_wrong_account_state_replay_and_revoked_token(system):
    settings, engine, fake, worker, api = system
    assert api.get("/v1/bills").status_code == 401
    state = connect(settings, api)
    assert (
        api.get("/auth/google/callback", params={"state": "invalid", "code": "abc"}).status_code
        == 400
    )
    fake.profile_email = "wrong@example.invalid"
    assert api.get("/auth/google/callback", params={"state": state, "code": "abc"}).json() == {
        "detail": "mailbox_mismatch",
    }
    fake.profile_email = settings.mailbox
    assert api.get("/auth/google/callback", params={"state": state, "code": "abc"}).json() == {
        "detail": "invalid_oauth_state",
    }
    state = connect(settings, api)
    assert (
        api.get("/auth/google/callback", params={"state": state, "code": "abc"}).status_code == 200
    )
    with sessions(engine)() as session:
        stored = session.get(Mailbox, 1).refresh_token
        assert stored != b"test-refresh"
        assert settings.cipher().decrypt(stored) == b"test-refresh"
    fake.refresh_error = True
    assert worker.run().error_codes == ["reconnect_required"]
    assert (
        api.get("/v1/sync/status", headers=auth(settings)).json()["connection"]
        == "reconnect_required"
    )


def test_sync_pagination_crash_retry_dedup_review_and_payments(system, monkeypatch):
    settings, engine, fake, worker, api = system
    state = connect(settings, api)
    assert (
        api.get("/auth/google/callback", params={"state": state, "code": "abc"}).status_code == 200
    )
    card_pdf = make_pdf(CARD)
    second = [
        line.replace("2026-06-20", "2026-07-20")
        .replace("2026-05-21", "2026-06-21")
        .replace("2026-07-15", "2026-08-15")
        for line in CARD
    ]
    different_amount = [line.replace("12,345.67", "12,999.00") for line in CARD]
    fake.pages = {
        ("bank-label", None): (["first", "old"], "next"),
        ("bank-label", "next"): (["resent", "conflict"], None),
        ("power-label", None): (["first", "power"], None),
    }
    fake.messages = {
        "first": message(
            ["bank-label", "power-label"], "bank", [part("a", "first"), part("b", "second")]
        ),
        "old": message(["bank-label"], "bank", [], received=str(settings.cutoff_ms() - 1)),
        "resent": message(["bank-label"], "bank", [part("a", "card")]),
        "conflict": message(["bank-label"], "bank", [part("a", "card")]),
        "power": message(["power-label"], "power", [part("a", "bill")]),
    }
    fake.documents = {
        ("first", "first"): pdf_data(card_pdf),
        ("first", "second"): pdf_data(make_pdf(second, password="synthetic-password")),
        ("resent", "card"): pdf_data(card_pdf),
        ("conflict", "card"): pdf_data(make_pdf(different_amount)),
        ("power", "bill"): pdf_data(make_pdf(CEB)),
    }
    prefix = "/gmail/v1/users/me/messages/"
    fake.failures[prefix + "first/attachments/first"] = 1
    original = worker.process_attachment

    def crash_on_second(token, item, body, source, counts):
        if item.part_id == "b":
            raise RuntimeError("simulated process interruption")
        original(token, item, body, source, counts)

    monkeypatch.setattr(worker, "process_attachment", crash_on_second)
    with pytest.raises(RuntimeError):
        worker.run()
    with sessions(engine)() as session:
        assert session.scalar(select(func.count()).select_from(Bill)) == 1
    assert fake.waits == [1]
    monkeypatch.setattr(worker, "process_attachment", original)
    result = worker.run()
    assert result.status == "succeeded"
    assert result.listed_messages == 5
    assert (result.created_bills, result.linked_copies, result.review_items) == (1, 1, 2)
    assert fake.calls[prefix + "first/attachments/first"] == 2
    assert fake.calls[prefix + "first/attachments/second"] == 1
    assert not fake.calls[prefix + "old/attachments/"]
    issues = api.get("/v1/sync/issues", headers=auth(settings)).json()["items"]
    assert {issue["reason"] for issue in issues} == {"password_required", "conflicting_statement"}

    candidates = [
        issue["attachment_id"] for issue in issues if issue["reason"] == "password_required"
    ]
    monkeypatch.setenv("BANK_PDF_PASSWORD", "synthetic-password")
    assert worker.run(candidates[0]).created_bills == 1
    assert fake.calls[prefix + "first/attachments/first"] == 2

    # The newly applied label on an older message appears on a later scan.
    fake.history_pages[("100", "power-label", None)] = {
        "historyId": "120",
        "history": [{"labelsAdded": [{"message": {"id": "late"}, "labelIds": ["power-label"]}]}],
    }
    fake.messages["late"] = message(
        ["power-label"],
        "power",
        [{"partId": "a", "mimeType": "application/pdf", "body": pdf_data(make_pdf(CEB))}],
    )
    result = worker.run()
    assert (result.status, result.linked_copies, result.skipped_messages) == ("succeeded", 1, 0)
    assert fake.calls[prefix + "first/attachments/second"] == 2
    assert fake.calls[prefix + "first"] == 3

    headers = auth(settings)
    current = api.get("/v1/bills", headers=headers).json()["items"]
    assert len(current) == 2
    history = api.get("/v1/bills?view=history&limit=1", headers=headers).json()
    assert history["next_offset"] == 1
    assert len(api.get("/v1/bills?view=history", headers=headers).json()["items"]) == 3
    card_id = next(item["id"] for item in current if item["source_id"] == "credit-card")
    path = f"/v1/bills/{card_id}/payments"
    payment = {"amount": "1000.10", "payment_date": "2026-07-20"}
    first = api.post(path, headers={**headers, "Idempotency-Key": "a"}, json=payment)
    repeated = api.post(path, headers={**headers, "Idempotency-Key": "a"}, json=payment)
    assert first.status_code == repeated.status_code == 201
    assert first.json() == repeated.json()
    assert (
        api.post(
            path, headers={**headers, "Idempotency-Key": "a"}, json={**payment, "amount": "1000.11"}
        ).status_code
        == 409
    )
    assert (
        api.post(
            path, headers={**headers, "Idempotency-Key": "b"}, json={**payment, "amount": "0.00"}
        ).status_code
        == 422
    )
    detail = api.get(f"/v1/bills/{card_id}", headers=headers).json()
    assert (detail["payment_status"], detail["recorded_remaining"]) == (
        "partially_paid",
        "11345.57",
    )
    assert len(detail["payments"]) == 1
    api.post(
        path, headers={**headers, "Idempotency-Key": "b"}, json={**payment, "amount": "11345.57"}
    )
    assert api.get(f"/v1/bills/{card_id}", headers=headers).json()["payment_status"] == "paid"
    assert (
        api.get(
            "/v1/bills?provider=Sampath+Bank&payment_status=unconfirmed", headers=headers
        ).json()["items"]
        == []
    )
    with sessions(engine)() as session:
        assert session.scalar(select(func.count()).select_from(Bill)) == 3
        assert session.scalar(select(func.count()).select_from(Attachment)) == 6
    with sync_lock(engine), pytest.raises(SyncInProgress):
        worker.run()


def test_permanent_and_transient_pdf_failures(system):
    settings, _, fake, worker, api = system
    state = connect(settings, api)
    api.get("/auth/google/callback", params={"state": state, "code": "abc"})
    fake.pages = {("bank-label", None): (["first"], None)}
    fake.messages["first"] = message(["bank-label"], "bank", [part("a", "pdf")])
    fake.documents["first", "pdf"] = pdf_data(make_pdf([]))
    path = "/gmail/v1/users/me/messages/first/attachments/pdf"
    fake.failures[path] = 4
    assert worker.run().status == "partial"
    assert api.get("/v1/sync/status", headers=auth(settings)).json()["retryable"] == 1
    assert worker.run().review_items == 1
    assert worker.run().listed_messages == 0
    assert fake.calls[path] == 5


def test_encrypted_card_and_invalid_fields():
    source = Source(
        id="card",
        provider="Synthetic",
        label="bank",
        sender="bank@example.invalid",
        parser="credit_card",
        account_last4="1234",
    )
    protected = make_pdf(CARD, password="synthetic")
    with pytest.raises(NeedsReview, match="password_incorrect"):
        extract_text(protected, "wrong")
    parsed = parse_statement(extract_text(protected, "synthetic"), source)
    assert str(parsed.amount_due) == "12345.67"
    assert str(parsed.minimum_payment) == "1000.00"
    with pytest.raises(NeedsReview, match="ambiguous_amount_due"):
        parse_statement("\n".join([*CARD, "Total Amount Due: 7000.00"]), source)


def test_postman_gmail_simulation(system):
    origin = os.getenv("BILL_INBOX_POSTMAN_ORIGIN")
    if not origin:
        pytest.skip("Set BILL_INBOX_POSTMAN_ORIGIN to the local Gmail simulation URL.")
    settings, engine, _, _, _ = system
    local = httpx.URL(origin)
    assert local.host in {"127.0.0.1", "localhost"}

    class SimulatedGoogle(httpx.HTTPTransport):
        def handle_request(self, request):
            assert request.url.host in {"gmail.googleapis.com", "oauth2.googleapis.com"}
            request.url = local.copy_with(
                raw_path=local.raw_path.rstrip(b"/") + request.url.raw_path
            )
            return super().handle_request(request)

    with (
        httpx.Client(transport=SimulatedGoogle(), timeout=5) as mock_client,
        TestClient(create_app(settings, engine=engine, google_client=mock_client)) as api,
    ):
        state = connect(settings, api)
        assert (
            api.get("/auth/google/callback", params={"state": state, "code": "abc"}).status_code
            == 200
        )
        worker = Sync(settings, engine, Google(settings, mock_client))
        first = worker.run()
        started = api.post("/v1/sync/run", headers=auth(settings))
        assert started.status_code == 202
        second = wait_for_sync(api, f"/v1/sync/runs/{started.json()['id']}", auth(settings))
        assert (
            first.status,
            first.listed_messages,
            first.created_bills,
            first.linked_copies,
        ) == (
            "succeeded",
            2,
            1,
            1,
        )
        assert (second["status"], second["skipped_messages"], second["created_bills"]) == (
            "succeeded",
            0,
            0,
        )
        assert (second["listed_messages"], second["linked_copies"]) == (1, 1)
        current = api.get("/v1/bills", headers=auth(settings)).json()["items"]
        assert [(bill["amount_due"], bill["payment_status"]) for bill in current] == [
            ("12345.67", "unconfirmed"),
        ]


def test_sampath_encrypted_summary_layout():
    source = Source(
        id="card",
        provider="Sampath Bank",
        label="bank",
        sender="bank@example.invalid",
        parser="sampath",
        account_last4="1234",
    )
    lines = [
        "SAMPATH CREDIT CARD ACCOUNT eSTATEMENT",
        "Account Number  Statement Date  Total Outstanding  Payment Due Date  Minimum Payment",
        "0000 00XX XXXX 1234    20/06/2026    12,345.67    15/07/2026    1,000.00",
    ]
    protected = make_pdf(lines, password="synthetic")
    result = parse_statement(extract_text(protected, "synthetic", layout=True), source)
    assert (str(result.amount_due), str(result.minimum_payment)) == ("12345.67", "1000.00")
    assert result.period_start is None
    assert result.period_end.isoformat() == "2026-06-20"
    assert result.due_date.isoformat() == "2026-07-15"

    repeated = extract_text(make_pdf(lines + lines, password="synthetic"), "synthetic", layout=True)
    assert parse_statement(repeated, source) == result

    changed = [*lines[:-1], lines[-1].replace("12,345.67", "12,999.00")]
    conflicting = extract_text(make_pdf(lines + changed), None, layout=True)
    with pytest.raises(NeedsReview, match="missing_or_ambiguous_summary_values"):
        parse_statement(conflicting, source)

    guide = extract_text(
        make_pdf(["SAMPATH CARD eStatement        INSTRUCTIONS"]), None, layout=True
    )
    with pytest.raises(InformationalDocument):
        parse_statement(guide, source)


def test_incremental_checkpoint_survives_failed_runs_and_recovers_when_expired(system):
    settings, engine, fake, worker, api = system
    state = connect(settings, api)
    assert (
        api.get("/auth/google/callback", params={"state": state, "code": "abc"}).status_code == 200
    )

    def checkpoint():
        with sessions(engine)() as session:
            return session.get(Mailbox, 1).history_id

    assert worker.run().status == "succeeded"
    assert checkpoint() == "100"
    history_path = "/gmail/v1/users/me/history"
    messages_path = "/gmail/v1/users/me/messages"
    full_list_calls = fake.calls[messages_path]

    fake.messages["new"] = message(["bank-label"], "bank", [part("a", "bill")])
    fake.documents["new", "bill"] = pdf_data(make_pdf(CARD))
    fake.history_pages = {
        ("100", "bank-label", None): {
            "nextPageToken": "next-history",
            "history": [{"messagesAdded": [{"message": {"id": "new"}}]}],
            "historyId": "115",
        },
        ("100", "bank-label", "next-history"): {
            "history": [{"labelsAdded": [{"message": {"id": "new"}, "labelIds": ["bank-label"]}]}],
            "historyId": "120",
        },
        ("100", "power-label", None): {"historyId": "130"},
    }
    fake.failures[history_path] = 4
    assert worker.run().status == "failed"
    assert checkpoint() == "100"
    assert fake.calls[messages_path] == full_list_calls

    pdf_path = messages_path + "/new/attachments/bill"
    fake.failures[pdf_path] = 4
    assert worker.run().status == "partial"
    assert checkpoint() == "100"
    result = worker.run()
    assert (result.status, result.listed_messages, result.created_bills) == ("succeeded", 1, 1)
    assert checkpoint() == "120"
    assert ("100", "bank-label", "next-history") in fake.history_requests
    assert fake.calls[messages_path] == full_list_calls

    assert worker.run().listed_messages == 0
    assert ("120", "power-label", None) in fake.history_requests
    assert fake.calls[messages_path] == full_list_calls

    fake.expired_history_ids.add("120")
    fake.profile_history_id = "200"
    fake.pages[("bank-label", None)] = (["new"], None)
    recovered = worker.run()
    assert (recovered.status, recovered.skipped_messages) == ("succeeded", 1)
    assert checkpoint() == "200"
    assert fake.calls[messages_path] == full_list_calls + 2
    assert fake.calls[pdf_path] == 5


def test_sampath_transaction_import_and_backfill(system):
    settings, engine, fake, worker, api = system
    source_file = settings.sources_file
    source_file.write_text(
        source_file.read_text().replace('parser = "credit_card"', 'parser = "sampath"')
    )
    state = connect(settings, api)
    assert (
        api.get("/auth/google/callback", params={"state": state, "code": "abc"}).status_code == 200
    )
    fake.pages = {("bank-label", None): (["statement"], None)}
    fake.messages["statement"] = message(["bank-label"], "bank", [part("a", "bill")])
    summary = [
        "SAMPATH CREDIT CARD ACCOUNT eSTATEMENT",
        "Account Number  Statement Date  Total Outstanding  Payment Due Date  Minimum Payment",
        "0000 00XX XXXX 1234    20/06/2026    12,345.67    15/07/2026    1,000.00",
    ]
    printed = [
        "Post Date      AmountTransaction DateDescription",
        "18/06/26       Example online shop17/06/26       150.50(USD - 0.50)",
        "18/06/26       Example online shop17/06/26       150.50(USD - 0.50)",
        "19/06/26       PAYMENT RECEIVED19/06/26          50.00CR",
        "19/06/26       EXAMPLE REFUND19/06/26            5.00(USD - 0.02)       CR",
        "19/06/26       INSTALLMENT REPAYMENT 3/1219/06/26      90.00",
        "19/06/26       INSTALLMENT PROCESSING FEE19/06/26       7.00",
        "19/06/26       INSTALLMENT REVERSAL19/06/26              2.00CR",
        "TOTAL DEBITS    398.00",
        "TOTAL CREDITS   57.00CR",
    ]
    fake.documents["statement", "bill"] = pdf_data(make_pdf(summary + printed))
    assert worker.run().created_bills == 1

    path = "/v1/bills/1"
    detail = api.get(path, headers=auth(settings)).json()
    assert detail["transactions_status"] == "complete"
    entries = detail["transactions"]
    amounts = ["150.50", "150.50", "-50.00", "-5.00", "90.00", "7.00", "-2.00"]
    installments = [
        None,
        None,
        None,
        None,
        {"kind": "charges", "progress": {"current": 3, "total": 12}},
        {"kind": "fees", "progress": None},
        {"kind": "credits", "progress": None},
    ]
    assert [item["amount"] for item in entries] == amounts
    assert [item["position"] for item in entries] == list(range(1, 8))
    assert [item["installment"] for item in entries] == installments
    with sessions(engine)() as session:
        assert (
            list(
                session.scalars(
                    select(BillTransaction.installment).order_by(BillTransaction.position)
                )
            )
            == installments
        )
    assert entries[3]["original_amount"] == "-0.02"
    assert entries[0]["original_currency"] == "USD"
    assert entries[0]["original_amount"] == "0.50"
    assert (entries[0]["posted_date"], entries[0]["transaction_date"]) == (
        "2026-06-18",
        "2026-06-17",
    )

    # A legacy bill exists without its itemized transactions.
    with sessions(engine).begin() as session:
        session.execute(delete(BillTransaction))
        session.get(Bill, 1).transactions_status = None
    assert worker.backfill_transactions()["statements_completed"] == 1
    assert worker.backfill_transactions()["statements_checked"] == 0
    restored = api.get(path, headers=auth(settings)).json()["transactions"]
    assert [item["amount"] for item in restored] == amounts
    assert [item["installment"] for item in restored] == installments
    assert (
        api.get("/v1/bills", headers=auth(settings)).json()["items"][0]["payment_status"]
        == "unconfirmed"
    )


def test_manual_payment_edits_and_historical_settlements(system):
    settings, engine, fake, worker, api = system
    state = connect(settings, api)
    assert (
        api.get("/auth/google/callback", params={"state": state, "code": "abc"}).status_code == 200
    )
    fake.pages = {("bank-label", None): (["statement"], None)}
    fake.messages["statement"] = message(["bank-label"], "bank", [part("a", "bill")])
    fake.documents["statement", "bill"] = pdf_data(make_pdf(CARD))
    assert worker.run().created_bills == 1
    headers = auth(settings)
    path = "/v1/bills/1"
    payment = {"amount": "1000.00", "payment_date": "2026-07-01"}
    created = api.post(
        path + "/payments", json=payment, headers={**headers, "Idempotency-Key": "manual"}
    )
    assert created.status_code == 201
    manual_id = created.json()["id"]
    edit_path = f"{path}/payments/{manual_id}"
    assert (
        api.patch(edit_path, json={**payment, "amount": "500.00"}, headers=headers).status_code
        == 200
    )
    detail = api.get(path, headers=headers).json()
    assert (detail["payment_status"], detail["recorded_paid"]) == ("partially_paid", "500.00")
    assert settle_through(engine, date(2026, 5, 31)) == 0
    assert settle_through(engine, date(2026, 11, 30)) == 1
    assert settle_through(engine, date(2026, 11, 30)) == 0
    detail = api.get(path, headers=headers).json()
    assert (detail["payment_status"], detail["recorded_paid"]) == ("paid", "12345.67")
    historical = next(item for item in detail["payments"] if item["payment_date"] is None)
    assert historical["amount"] == "11845.67"
    assert (
        api.patch(f"{path}/payments/{historical['id']}", json=payment, headers=headers).status_code
        == 409
    )
    assert (
        api.patch(edit_path, json={**payment, "amount": "600.00"}, headers=headers).status_code
        == 200
    )
    detail = api.get(path, headers=headers).json()
    assert (detail["payment_status"], detail["recorded_paid"], detail["recorded_remaining"]) == (
        "partially_paid",
        "600.00",
        "11745.67",
    )
    assert sum(Decimal(item["amount"]) for item in detail["payments"]) == Decimal("600.00")
    assert settle_through(engine, date(2026, 11, 30)) == 1
    second = api.post(
        path + "/payments", json=payment, headers={**headers, "Idempotency-Key": "second"}
    )
    assert second.status_code == 201
    detail = api.get(path, headers=headers).json()
    assert (detail["payment_status"], detail["recorded_paid"], detail["recorded_remaining"]) == (
        "partially_paid",
        "1600.00",
        "10745.67",
    )


def test_deployed_dashboard_serves_private_bills_and_accepts_same_origin_payments(system, tmp_path):
    settings, engine, fake, worker, api = system
    state = connect(settings, api)
    assert (
        api.get("/auth/google/callback", params={"state": state, "code": "abc"}).status_code == 200
    )
    fake.pages = {("bank-label", None): (["statement"], None)}
    fake.messages["statement"] = message(["bank-label"], "bank", [part("a", "bill")])
    fake.documents["statement", "bill"] = pdf_data(make_pdf(CARD))
    assert worker.run().created_bills == 1

    base = "https://bills.example.invalid"
    callback = base + "/auth/google/callback"
    credentials = json.loads(settings.oauth_client_file.read_text())
    credentials["web"]["redirect_uris"].append(callback)
    settings.oauth_client_file.write_text(json.dumps(credentials))
    password = "synthetic-dashboard-password"
    deployment = settings.model_copy(
        update={
            "dashboard_username": "owner",
            "dashboard_password": SecretStr(password),
            "redirect_uri": callback,
        }
    )
    dist = tmp_path / "dist"
    dist.mkdir()
    (dist / "index.html").write_text("<title>Synthetic dashboard</title>")
    app = create_dashboard_app(deployment, engine=engine, frontend_dir=dist)
    with TestClient(app, base_url=base, follow_redirects=False) as dashboard:
        assert dashboard.get("/healthz").text == "ok"
        assert dashboard.get("/").headers["WWW-Authenticate"].startswith("Basic ")
        assert dashboard.get("/api/bills").status_code == 401
        assert dashboard.get("/connect-gmail").status_code == 401
        assert dashboard.get("/v1/bills", headers=auth(settings)).status_code == 401
        dashboard.auth = ("owner", password)
        assert "Synthetic dashboard" in dashboard.get("/").text
        assert dashboard.get("/", headers={"Host": "unrelated.example.invalid"}).status_code == 421
        assert dashboard.get("/v1/bills").status_code == 404
        assert dashboard.get("/docs").status_code == 404
        assert dashboard.post("/api/gmail/connect").status_code == 404
        assert dashboard.get("/api/bills?view=history").json()["items"][0]["id"] == 1
        assert dashboard.get("/api/sync/status").json()["connection"] == "connected"
        assert dashboard.get("/api/exports/bills.csv").status_code == 200
        assert dashboard.post("/api/sync/run", json={}).status_code == 403
        with sync_lock(engine):
            assert (
                dashboard.post("/api/sync/run", json={}, headers={"Origin": base}).status_code
                == 409
            )

        payment = {"amount": "1000.00", "payment_date": "2026-07-01"}
        path = "/api/bills/1/payments"
        headers = {"Idempotency-Key": "dashboard-test", "Origin": base}
        assert dashboard.post(path, json=payment).status_code == 403
        assert dashboard.post(path, data=payment, headers=headers).status_code == 403
        created = dashboard.post(path, json=payment, headers=headers)
        assert created.status_code == 201
        edit_path = f"{path}/{created.json()['id']}"
        edited = dashboard.patch(edit_path, json={**payment, "amount": "500.00"}, headers=headers)
        assert edited.status_code == 200
        assert dashboard.get("/api/bills/1").json()["recorded_remaining"] == "11845.67"

        assert "Continue to Google" in dashboard.get("/connect-gmail").text
        assert dashboard.post("/connect-gmail").status_code == 403
        consent = dashboard.post("/connect-gmail", headers={"Origin": base})
        assert consent.status_code == 303
        destination = urlsplit(consent.headers["location"])
        assert destination.hostname == "accounts.google.com"
        assert parse_qs(destination.query)["redirect_uri"] == [callback]
        invalid = dashboard.get("/auth/google/callback", params={"state": "invalid", "code": "abc"})
        assert invalid.json() == {"detail": "invalid_oauth_state"}


def test_manual_gmail_sync_reports_progress_and_reuses_scheduled_lock(system, monkeypatch):
    settings, _, fake, worker, api = system
    state = connect(settings, api)
    assert (
        api.get("/auth/google/callback", params={"state": state, "code": "abc"}).status_code == 200
    )
    fake.pages = {("bank-label", None): (["statement"], None)}
    fake.messages["statement"] = message(["bank-label"], "bank", [part("a", "bill")])
    fake.documents["statement", "bill"] = pdf_data(make_pdf(CARD))

    release = Event()
    scan = Sync.scan

    def paused_scan(self, *args):
        assert release.wait(timeout=5)
        return scan(self, *args)

    monkeypatch.setattr(Sync, "scan", paused_scan)
    headers = auth(settings)
    assert api.post("/v1/sync/run").status_code == 401
    assert api.get("/v1/sync/runs/999", headers=headers).status_code == 404
    try:
        started = api.post("/v1/sync/run", headers=headers)
        assert started.status_code == 202
        path = f"/v1/sync/runs/{started.json()['id']}"
        assert api.get(path, headers=headers).json()["status"] == "running"
        assert api.post("/v1/sync/run", headers=headers).status_code == 409
        with pytest.raises(SyncInProgress):
            worker.run()
    finally:
        release.set()

    run = wait_for_sync(api, path, headers)
    assert (run["status"], run["created_bills"]) == ("succeeded", 1)
    assert api.get("/v1/bills", headers=headers).json()["items"][0]["id"] == 1
    fake.refresh_error = True
    deadline = monotonic() + 5
    while monotonic() < deadline:
        started = api.post("/v1/sync/run", headers=headers)
        if started.status_code != 409:
            break
        sleep(0.02)
    assert started.status_code == 202
    run = wait_for_sync(api, f"/v1/sync/runs/{started.json()['id']}", headers)
    assert (run["status"], run["error_codes"]) == ("failed", ["reconnect_required"])


def test_ceb_details_backfill_updates_the_existing_bill(system):
    settings, engine, fake, worker, api = system
    state = connect(settings, api)
    assert (
        api.get("/auth/google/callback", params={"state": state, "code": "abc"}).status_code == 200
    )
    fake.pages = {("power-label", None): (["ceb-statement"], None)}
    fake.messages["ceb-statement"] = message(["power-label"], "power", [part("a", "bill")])
    fake.documents["ceb-statement", "bill"] = pdf_data(make_pdf(CEB))

    assert worker.run().created_bills == 1
    path = "/v1/bills/1"
    headers = auth(settings)
    details = {
        "units_consumed": "234.00",
        "units_charge": "1725.00",
        "payments_received": "700.00",
        "current_month_charge": "2325.00",
    }
    assert api.get(path, headers=headers).json()["electricity_details"] == details
    payment = api.post(
        path + "/payments",
        headers={**headers, "Idempotency-Key": "ceb-payment"},
        json={"amount": "250.00", "payment_date": "2026-06-22"},
    )
    assert payment.status_code == 201
    with sessions(engine).begin() as session:
        session.get(Bill, 1).electricity_details = None

    pdf_call = "/gmail/v1/users/me/messages/ceb-statement/attachments/bill"
    downloads_before_backfill = fake.calls[pdf_call]
    assert worker.run().created_bills == 0
    assert fake.calls[pdf_call] == downloads_before_backfill + 1
    historical = api.get(path, headers=headers).json()
    assert historical["electricity_details"] == details
    assert historical["amount_due"] == "2500.00"
    assert historical["recorded_remaining"] == "2250.00"
    assert historical["payments"] == [payment.json()]

    assert worker.run().created_bills == 0
    assert fake.calls[pdf_call] == downloads_before_backfill + 1
    assert len(api.get("/v1/bills", headers=headers).json()["items"]) == 1


def test_csv_exports_include_installments_and_filter_by_billing_month(system):
    settings, engine, _, _, api = system
    description = '=EXAMPLE, "INSTALLMENT REVERSAL"'
    with sessions(engine).begin() as session:
        for date_due in (date(2026, 6, 20), date(2026, 7, 20)):
            bill = Bill(
                source_id="bank",
                provider="Example Bank",
                account_ref="****1234",
                period_end=date_due,
                currency="LKR",
                amount_due=Decimal("100.00"),
            )
            session.add(bill)
            session.flush()
            session.add(
                BillTransaction(
                    bill_id=bill.id,
                    position=1,
                    posted_date=date_due,
                    transaction_date=date(2026, 6, 15),
                    description=description,
                    amount=Decimal("-25.75"),
                )
            )

    headers = auth(settings)
    path = "/v1/exports/transactions.csv"
    assert api.get(path).status_code == 401
    assert api.get(path, params={"month": "2026-13"}, headers=headers).status_code == 422
    assert api.get(path, params={"month": "0000-01"}, headers=headers).status_code == 422
    assert api.get("/v1/exports/example.csv", headers=headers).status_code == 422
    response = api.get(path, params={"month": "2026-07"}, headers=headers)
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/csv")
    assert (
        response.headers["content-disposition"]
        == 'attachment; filename="bill-tracker-transactions-2026-07.csv"'
    )
    rows = list(csv.DictReader(StringIO(response.content.decode("utf-8-sig"))))
    assert len(rows) == 1
    assert rows[0]["transaction_date"] == "2026-06-15"
    assert rows[0]["description"] == "'" + description
    assert rows[0]["amount"] == "-25.75"
    assert rows[0]["installment_kind"] == "credits"
    all_rows = api.get(path, headers=headers)
    assert len(list(csv.DictReader(StringIO(all_rows.content.decode("utf-8-sig"))))) == 2

    payment = api.post(
        "/v1/bills/2/payments",
        headers={**headers, "Idempotency-Key": "csv-payment"},
        json={"amount": "30", "payment_date": "2026-07-01"},
    )
    assert payment.status_code == 201
    response = api.get("/v1/exports/bills.csv", params={"month": "2026-07"}, headers=headers)
    rows = list(csv.DictReader(StringIO(response.content.decode("utf-8-sig"))))
    assert len(rows) == 1
    assert (rows[0]["recorded_paid"], rows[0]["recorded_remaining"], rows[0]["payment_status"]) == (
        "30.00",
        "70.00",
        "partially_paid",
    )


def test_commercial_bank_password_fallback_and_statement():
    from bill_inbox.parsers import parse_commercial_transactions

    source = Source(
        id="commercial-bank",
        provider="Commercial Bank",
        label="Combank/Combank credit card",
        sender="bank@example.invalid",
        parser="commercial",
        account_last4="1234",
    )

    def right_column(left, right):
        return f"{left:<82}{right}"

    def row(leading, amount, aside=""):
        return right_column(f"{leading:<62}{amount:>11}", aside)

    lines = [
        right_column("Card type", "10/01/26"),
        right_column("", "75.50"),
        right_column("", "10.00"),
        right_column("0000 0000 **** 1234", "02/02/26"),
        row("OPENING BALANCE", "100.00", "100.00"),
        row("16/12  15/12  PAYMENT RECEIVED", "50.00 CR"),
        row("20/12  19/12  Shop", "25.50", "25.50"),
    ]
    protected = make_pdf(lines, password="newer-password")
    with pytest.raises(NeedsReview, match="password_incorrect"):
        extract_text(protected, ("wrong-password", "also-wrong"), layout=True)
    document = extract_text(protected, ("older-password", "newer-password"), layout=True)
    statement = parse_statement(document, source)
    assert statement.amount_due == Decimal("75.50")
    assert statement.minimum_payment == Decimal("10.00")
    assert statement.due_date == date(2026, 2, 2)
    transactions = parse_commercial_transactions(
        document,
        statement.currency,
        statement.statement_date,
        statement.amount_due,
    )
    assert [item.amount for item in transactions] == [Decimal("-50.00"), Decimal("25.50")]
    assert transactions[0].transaction_date == date(2025, 12, 15)
    assert transactions[0].posted_date == date(2025, 12, 16)


def test_ndb_statement_and_itemized_ledger():
    from bill_inbox.parsers import parse_ndb_transactions

    source = Source(
        id="ndb-bank",
        provider="NDB Bank",
        label="NDB/Statements",
        sender="bank@example.invalid",
        parser="ndb",
        account_last4="1234",
        allow_self_forwarded=True,
    )
    printed = [
        "Card Number",
        "000000XXXXXX1234",
        "Closing Balance        Past Due        Minimum Due",
        "  115.00 DR              0.00              5.00",
        "Statement Period                         Payment Due Date",
        "20-Jan-2026 / 20-Feb-2026                 15-Mar-2026",
        "Opening Balance     Total Credits    Total Debits     Closing Balance",
        "100.00                   40.00           55.00              115.00 DR",
        "Posting Date         Transaction Date          Description         Billing Amount (LKR)",
        "01-Feb-2026           31-Jan-2026                Example store          35.00",
        "02-Feb-2026           02-Feb-2026                PAYMENT RECEIVED        20.00  CR",
        "Closing Balance                               115.00",
    ]
    pdf = make_pdf(printed, password="correct-password")
    text_layout = extract_text(pdf, ("wrong-password", "correct-password"), layout=True)
    statement = parse_statement(text_layout, source)
    assert (statement.period_start, statement.period_end, statement.due_date) == (
        date(2026, 1, 20),
        date(2026, 2, 20),
        date(2026, 3, 15),
    )
    assert statement.amount_due == Decimal("115.00")
    assert statement.minimum_payment == Decimal("5.00")
    entries = parse_ndb_transactions(text_layout, "LKR", statement.amount_due)
    assert [row.amount for row in entries] == [Decimal("35.00"), Decimal("-20.00")]
    assert entries[0].posted_date == date(2026, 2, 1)
    assert entries[0].transaction_date == date(2026, 1, 31)
    with pytest.raises(NeedsReview, match="transaction_totals_mismatch"):
        parse_ndb_transactions(text_layout.replace("35.00", "34.00"), "LKR", statement.amount_due)
    with pytest.raises(NeedsReview, match="unexpected_account"):
        parse_statement(text_layout, source.model_copy(update={"account_last4": "9999"}))
    assert source.accepts_sender("owner@example.invalid", "owner@example.invalid")
    assert not source.accepts_sender("other@example.invalid", "owner@example.invalid")
    assert not source.model_copy(update={"allow_self_forwarded": False}).accepts_sender(
        "owner@example.invalid",
        "owner@example.invalid",
    )


def test_water_bill_comes_from_email_body_and_keeps_message_provenance(system):
    settings, engine, fake, worker, api = system
    with settings.sources_file.open("a") as stream:
        stream.write("""
[[sources]]
id = "water"
provider = "Water Board"
label = "WaterBill"
sender = "water@example.invalid"
parser = "water"
account_last4 = "1234"
currency = "LKR"
""")
    fake.extra_labels = [{"name": "WaterBill", "id": "water-label"}]
    account = "00/00/000/012/34"

    def notice(amount: str) -> dict:
        html = f"""<html><head><style>Amount Due Rs. 9999.00</style></head><body>
        <p>ගෙවිය යුතු මුදල / Amount Due<br>Rs. {amount}</p>
        <table><tr><td>Account Number</td><td>{account}</td></tr>
        <tr><td>Due Date</td><td>15 March 2026</td></tr></table></body></html>"""
        return {
            "internalDate": RECEIVED,
            "labelIds": ["water-label"],
            "payload": {
                "mimeType": "multipart/alternative",
                "headers": [
                    {"name": "From", "value": "Water Board <water@example.invalid>"},
                    {
                        "name": "Subject",
                        "value": f"NWSDB e-Bill for the month of February 2026 - {account}",
                    },
                ],
                "parts": [
                    {
                        "mimeType": "text/plain",
                        "body": pdf_data(b"View the HTML bill for details."),
                    },
                    {"mimeType": "text/html", "body": pdf_data(html.encode())},
                ],
            },
        }

    state = connect(settings, api)
    assert (
        api.get("/auth/google/callback", params={"state": state, "code": "abc"}).status_code == 200
    )
    fake.pages[("water-label", None)] = (["water-1", "water-copy", "water-conflict"], None)
    fake.messages.update(
        {
            "water-1": notice("1,234.50"),
            "water-copy": notice("1,234.50"),
            "water-conflict": notice("5,678.00"),
        }
    )
    result = worker.run()
    assert (result.created_bills, result.linked_copies, result.review_items) == (1, 1, 1)
    with sessions(engine)() as session:
        assert session.scalar(select(func.count()).select_from(Attachment)) == 0
    assert not any("/attachments/" in path for path in fake.calls)
    details = api.get("/v1/bills/1", headers=auth(settings)).json()
    assert details["source"] == {"message_id": "water-1", "attachment_id": None}
    assert details["amount_due"] == "1234.50"
    assert details["period_end"] == "2026-02-28"
    assert details["due_date"] == "2026-03-15"
    issue = api.get("/v1/sync/issues", headers=auth(settings)).json()["items"][0]
    assert issue["message_id"] == "water-conflict"
    assert issue["reason"] == "conflicting_statement"
