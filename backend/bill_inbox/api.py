import json
import logging
import re
import secrets
from calendar import monthrange
from concurrent.futures import Future, ThreadPoolExecutor
from contextlib import asynccontextmanager, nullcontext
from datetime import date
from decimal import Decimal
from pathlib import Path
from threading import Lock
from typing import Annotated, Literal

import httpx
from fastapi import APIRouter, Depends, FastAPI, Header, HTTPException, Query, Response
from fastapi import Path as ApiPath
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel, field_validator
from sqlalchemy import case, func, literal, select, union_all
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.engine import Engine

from bill_inbox.config import Settings
from bill_inbox.db import (
    Attachment,
    Bill,
    BillTransaction,
    Mailbox,
    Message,
    Payment,
    SyncInProgress,
    SyncRun,
    database,
    sessions,
    utcnow,
)
from bill_inbox.exports import csv_download
from bill_inbox.gmail import Google, GoogleError, consume_state, oauth_url
from bill_inbox.settlements import supersede_confirmation
from bill_inbox.sync import Sync

BillID = Annotated[int, ApiPath(ge=1)]
Limit = Annotated[int, Query(ge=1, le=100)]
Offset = Annotated[int, Query(ge=0)]
PaymentStatus = Literal["unconfirmed", "partially_paid", "paid", "no_payment_due"]
RUN_FIELDS = (
    "id",
    "status",
    "started_at",
    "finished_at",
    "listed_messages",
    "skipped_messages",
    "created_bills",
    "linked_copies",
    "review_items",
    "retryable_errors",
    "missing_labels",
    "error_codes",
)
BILL_FIELDS = (
    "id",
    "provider",
    "source_id",
    "account_ref",
    "statement_date",
    "period_start",
    "period_end",
    "currency",
    "due_date",
)
MONEY_PATTERN = re.compile(r"\d{1,12}(\.\d{1,2})?")
logger = logging.getLogger(__name__)


def export_period(month: str | None):
    if month is None:
        return literal(True)
    try:
        first = date.fromisoformat(f"{month}-01")
    except ValueError:
        raise HTTPException(422, "invalid_billing_month") from None
    last = first.replace(day=monthrange(first.year, first.month)[1])
    return Bill.period_end.between(first, last)


class PaymentInput(BaseModel):
    amount: str
    payment_date: date

    @field_validator("amount")
    @classmethod
    def positive_decimal(cls, value: str) -> str:
        if not MONEY_PATTERN.fullmatch(value) or Decimal(value) <= 0:
            raise ValueError("Use a positive amount with at most two decimal places")
        return value


def columns(model, fields: tuple[str, ...]) -> dict:
    return {key: getattr(model, key) for key in fields}


def payment_json(payment: Payment) -> dict:
    return {
        "id": payment.id,
        "payment_date": payment.payment_date,
        "amount": f"{payment.amount:.2f}",
    }


def bill_json(bill: Bill, paid: Decimal, payment_status: PaymentStatus) -> dict:
    return {
        **columns(bill, BILL_FIELDS),
        "amount_due": f"{bill.amount_due:.2f}",
        "minimum_payment": f"{bill.minimum_payment:.2f}"
        if bill.minimum_payment is not None
        else None,
        "recorded_paid": f"{paid:.2f}",
        "recorded_remaining": f"{max(bill.amount_due - paid, Decimal(0)):.2f}",
        "payment_status": payment_status,
        "electricity_details": bill.electricity_details,
        "electricity_issue": bill.electricity_issue,
    }


def payment_totals():
    manual_total = func.coalesce(
        func.sum(Payment.amount).filter(Payment.payment_date.is_not(None)), 0
    )
    confirmed_total = func.coalesce(
        func.max(Payment.amount).filter(Payment.payment_date.is_(None)), 0
    )
    return (
        select(Payment.bill_id, func.greatest(manual_total, confirmed_total).label("paid"))
        .where(Payment.superseded_at.is_(None))
        .group_by(Payment.bill_id)
        .subquery()
    )


def payment_values(totals):
    paid = func.coalesce(totals.c.paid, Decimal(0))
    state = case(
        (Bill.amount_due <= 0, "no_payment_due"),
        (paid >= Bill.amount_due, "paid"),
        (paid > 0, "partially_paid"),
        else_="unconfirmed",
    )
    return paid, state


def issues():
    return union_all(
        select(
            Attachment.message_id.label("message_id"),
            Attachment.id.label("attachment_id"),
            Attachment.source_id,
            Attachment.reason,
            Attachment.status,
        ).where(Attachment.status.in_(["pending", "review"]), Attachment.reason.is_not(None)),
        select(
            Message.id.label("message_id"),
            literal(None).label("attachment_id"),
            Message.source_id,
            Message.reason,
            Message.status,
        ).where(Message.status.in_(["pending", "review"]), Message.reason.is_not(None)),
    ).subquery()


def create_app(
    settings: Settings | None = None,
    *,
    engine: Engine | None = None,
    google_client: httpx.Client | None = None,
) -> FastAPI:
    settings = settings or Settings()
    owns_engine = engine is None
    engine = engine or database(settings)
    db = sessions(engine)
    bearer = HTTPBearer(auto_error=False)
    sync_job_lock = Lock()
    sync_job: Future | None = None

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        try:
            with ThreadPoolExecutor(max_workers=1, thread_name_prefix="gmail-sync") as executor:
                app.state.sync_executor = executor
                yield
        finally:
            if owns_engine:
                engine.dispose()

    app = FastAPI(title="Bill Inbox API", version="0.1.0", lifespan=lifespan, redoc_url=None)
    app.state.db_engine = engine
    contract = Path(__file__).resolve().parent.parent / "postman/specs/bill-inbox.openapi.json"
    if contract.is_file():
        app.openapi_schema = json.loads(contract.read_text())

    def require_token(
        credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer)],
    ) -> None:
        expected = settings.api_token.get_secret_value().encode()
        if not credentials or not secrets.compare_digest(
            credentials.credentials.encode(), expected
        ):
            raise HTTPException(
                401, "Authentication required", headers={"WWW-Authenticate": "Bearer"}
            )

    router = APIRouter(prefix="/v1", dependencies=[Depends(require_token)])

    def run_gmail_sync(started: Future[int]) -> None:
        client_context = (
            nullcontext(google_client)
            if google_client is not None
            else httpx.Client(timeout=30, trust_env=False)
        )
        with client_context as client:
            Sync(settings, engine, Google(settings, client)).run(on_start=started.set_result)

    def finish_sync_job(job: Future, started: Future[int]) -> None:
        error = job.exception()
        if error and not isinstance(error, SyncInProgress):
            logger.error("Manual Gmail sync failed (%s).", type(error).__name__)
        if not started.done():
            rejection = (
                HTTPException(409, "sync_in_progress")
                if isinstance(error, SyncInProgress)
                else HTTPException(503, "sync_start_failed")
            )
            started.set_exception(rejection)

    @router.post("/sync/run", status_code=202)
    def start_sync() -> dict:
        nonlocal sync_job
        started: Future[int] = Future()
        with sync_job_lock:
            if sync_job is not None and not sync_job.done():
                raise HTTPException(409, "sync_in_progress")
            sync_job = app.state.sync_executor.submit(run_gmail_sync, started)
            sync_job.add_done_callback(lambda job: finish_sync_job(job, started))
        return {"id": started.result()}

    @router.get("/sync/runs/{run_id}")
    def get_sync_run(run_id: Annotated[int, ApiPath(ge=1)]) -> dict:
        with db() as session:
            run = session.get(SyncRun, run_id)
            if run is None:
                raise HTTPException(404, "sync_run_not_found")
            return columns(run, RUN_FIELDS)

    @router.get("/exports/{dataset}.csv", response_class=Response)
    def export_csv(
        dataset: Literal["bills", "transactions"],
        month: Annotated[str | None, Query(pattern=r"^[0-9]{4}-(0[1-9]|1[0-2])$")] = None,
    ) -> Response:
        period = export_period(month)
        filename = f"bill-tracker-{dataset}-{month or 'all'}.csv"
        with db() as session:
            if dataset == "bills":
                paid_totals = payment_totals()
                paid, state = payment_values(paid_totals)
                query = (
                    select(Bill, paid, state)
                    .outerjoin(paid_totals, paid_totals.c.bill_id == Bill.id)
                    .where(period)
                    .order_by(Bill.period_end, Bill.id)
                )
                return csv_download(
                    filename,
                    (
                        *BILL_FIELDS,
                        "amount_due",
                        "minimum_payment",
                        "recorded_paid",
                        "recorded_remaining",
                        "payment_status",
                    ),
                    (
                        (
                            *columns(bill, BILL_FIELDS).values(),
                            bill.amount_due,
                            bill.minimum_payment,
                            recorded,
                            max(bill.amount_due - recorded, Decimal(0)),
                            status,
                        )
                        for bill, recorded, status in session.execute(query)
                    ),
                )

            query = (
                select(Bill, BillTransaction)
                .join(BillTransaction, BillTransaction.bill_id == Bill.id)
                .where(period)
                .order_by(BillTransaction.transaction_date, BillTransaction.id)
            )
            return csv_download(
                filename,
                (
                    "transaction_id",
                    "bill_id",
                    "provider",
                    "source_id",
                    "account_ref",
                    "period_end",
                    "transaction_date",
                    "posted_date",
                    "description",
                    "amount",
                    "currency",
                    "original_amount",
                    "original_currency",
                    "installment_kind",
                    "installment_current",
                    "installment_total",
                ),
                (
                    (
                        item.id,
                        bill.id,
                        bill.provider,
                        bill.source_id,
                        bill.account_ref,
                        bill.period_end,
                        item.transaction_date,
                        item.posted_date,
                        item.description,
                        item.amount,
                        bill.currency,
                        item.original_amount,
                        item.original_currency,
                        (item.installment or {}).get("kind"),
                        ((item.installment or {}).get("progress") or {}).get("current"),
                        ((item.installment or {}).get("progress") or {}).get("total"),
                    )
                    for bill, item in session.execute(query)
                ),
            )

    @router.post("/gmail/connect")
    def connect() -> dict:
        try:
            return {"authorization_url": oauth_url(settings, db)}
        except GoogleError as error:
            raise HTTPException(503, error.code) from None

    @app.get("/auth/google/callback")
    def oauth_callback(
        state: Annotated[str, Query(min_length=1, max_length=256)],
        code: Annotated[str | None, Query(max_length=4096)] = None,
        error: Annotated[str | None, Query(max_length=128)] = None,
    ) -> dict:
        verifier = consume_state(settings, db, state)
        if verifier is None:
            raise HTTPException(400, "invalid_oauth_state")
        if error or not code:
            raise HTTPException(400, "authorization_denied")
        with db() as session:
            mailbox = session.get(Mailbox, 1)
            if mailbox and mailbox.email.casefold() != settings.mailbox.casefold():
                raise HTTPException(400, "mailbox_configuration_mismatch")
        try:
            if google_client is not None:
                google = Google(settings, google_client)
                result = google.exchange(code, verifier)
                email = google.profile(result["access_token"])
            else:
                with httpx.Client(timeout=20.0, trust_env=False) as client:
                    google = Google(settings, client)
                    result = google.exchange(code, verifier)
                    email = google.profile(result["access_token"])
        except GoogleError as upstream_error:
            raise HTTPException(503, upstream_error.code) from None
        if email.casefold() != settings.mailbox.casefold():
            raise HTTPException(400, "mailbox_mismatch")
        record = {
            "email": email.casefold(),
            "state": "connected",
            "updated_at": utcnow(),
            "refresh_token": settings.cipher().encrypt(result["refresh_token"].encode()),
        }
        with db.begin() as session:
            written = session.scalar(
                insert(Mailbox)
                .values(id=1, **record)
                .on_conflict_do_update(
                    index_elements=[Mailbox.id],
                    set_=record,
                    where=Mailbox.email == record["email"],
                )
                .returning(Mailbox.id)
            )
            if written is None:
                raise HTTPException(400, "mailbox_configuration_mismatch")
        return {"connection": "connected"}

    @router.get("/bills")
    def list_bills(
        view: Literal["current", "history"] = "current",
        provider: str | None = None,
        payment_status: PaymentStatus | None = None,
        limit: Limit = 50,
        offset: Offset = 0,
    ) -> dict:
        totals = payment_totals()
        paid, state = payment_values(totals)
        query = select(Bill, paid, state).outerjoin(totals, totals.c.bill_id == Bill.id)
        if view == "current":
            ranked = select(
                Bill.id,
                func.row_number()
                .over(
                    partition_by=(Bill.source_id, Bill.account_ref),
                    order_by=(
                        Bill.period_end.desc(),
                        Bill.statement_date.desc().nulls_last(),
                        Bill.id.desc(),
                    ),
                )
                .label("rank"),
            ).subquery()
            query = query.join(ranked, ranked.c.id == Bill.id).where(ranked.c.rank == 1)
        if provider is not None:
            query = query.where(Bill.provider == provider)
        if payment_status is not None:
            query = query.where(state == payment_status)
        query = (
            query.order_by(Bill.period_end.desc(), Bill.id.desc()).limit(limit + 1).offset(offset)
        )
        with db() as session:
            rows = session.execute(query).all()
            return {
                "items": [bill_json(*row) for row in rows[:limit]],
                "next_offset": offset + limit if len(rows) > limit else None,
            }

    @router.get("/bills/{bill_id}")
    def get_bill(bill_id: BillID) -> dict:
        # Use one read snapshot for the balance and its underlying payment records.
        with (
            engine.connect().execution_options(isolation_level="REPEATABLE READ") as connection,
            db(bind=connection) as session,
        ):
            totals = payment_totals()
            paid, state = payment_values(totals)
            row = session.execute(
                select(Bill, paid, state)
                .outerjoin(totals, totals.c.bill_id == Bill.id)
                .where(Bill.id == bill_id)
            ).one_or_none()
            if row is None:
                raise HTTPException(404, "bill_not_found")
            origin = session.execute(
                select(Attachment.message_id, Attachment.id)
                .where(Attachment.bill_id == bill_id)
                .order_by(Attachment.id)
                .limit(1)
            ).one_or_none()
            if origin is None:
                message_id = session.scalar(
                    select(Message.id)
                    .where(Message.bill_id == bill_id)
                    .order_by(Message.internal_date_ms, Message.id)
                    .limit(1)
                )
                origin = (message_id, None)
            payments = session.scalars(
                select(Payment)
                .where(Payment.bill_id == bill_id, Payment.superseded_at.is_(None))
                .order_by(Payment.payment_date, Payment.id)
            ).all()
            manual_payments = [payment for payment in payments if payment.payment_date is not None]
            payment_records = [payment_json(payment) for payment in manual_payments]
            manual_total = sum((payment.amount for payment in manual_payments), Decimal(0))
            confirmation = max(
                (payment for payment in payments if payment.payment_date is None),
                key=lambda payment: payment.amount,
                default=None,
            )
            if confirmation is not None and confirmation.amount > manual_total:
                payment_records.append(
                    {
                        **payment_json(confirmation),
                        "amount": f"{confirmation.amount - manual_total:.2f}",
                    }
                )
            transactions = session.scalars(
                select(BillTransaction)
                .where(BillTransaction.bill_id == bill_id)
                .order_by(BillTransaction.position)
            )
            bill = row[0]
            return {
                **bill_json(*row),
                "payments": payment_records,
                "transactions_status": bill.transactions_status,
                "transactions_issue": bill.transactions_issue,
                "transactions": [
                    {
                        **columns(
                            item,
                            (
                                "id",
                                "position",
                                "posted_date",
                                "transaction_date",
                                "description",
                                "original_currency",
                                "installment",
                            ),
                        ),
                        "amount": f"{item.amount:.2f}",
                        "currency": bill.currency,
                        "original_amount": (
                            f"{item.original_amount:.2f}"
                            if item.original_amount is not None
                            else None
                        ),
                    }
                    for item in transactions
                ],
                "source": {"message_id": origin[0], "attachment_id": origin[1]},
            }

    @router.post("/bills/{bill_id}/payments", status_code=201)
    def record_payment(
        bill_id: BillID,
        payment: PaymentInput,
        key: Annotated[str, Header(alias="Idempotency-Key", min_length=1, max_length=128)],
    ) -> dict:
        if not key.strip():
            raise HTTPException(422, "invalid_idempotency_key")
        amount = Decimal(payment.amount)
        with db.begin() as session:
            if session.get(Bill, bill_id, with_for_update=True) is None:
                raise HTTPException(404, "bill_not_found")
            created = session.scalar(
                insert(Payment)
                .values(
                    bill_id=bill_id,
                    amount=amount,
                    payment_date=payment.payment_date,
                    idempotency_key=key,
                )
                .on_conflict_do_nothing(constraint="uq_payment_bill_key")
                .returning(Payment)
            )
            if created is not None:
                supersede_confirmation(session, bill_id)
                return payment_json(created)
            existing = session.scalar(
                select(Payment).where(
                    Payment.bill_id == bill_id,
                    Payment.idempotency_key == key,
                )
            )
            if existing.amount != amount or existing.payment_date != payment.payment_date:
                raise HTTPException(409, "idempotency_key_conflict")
            return payment_json(existing)

    @router.patch("/bills/{bill_id}/payments/{payment_id}")
    def update_payment(bill_id: BillID, payment_id: BillID, payment: PaymentInput) -> dict:
        with db.begin() as session:
            if session.get(Bill, bill_id, with_for_update=True) is None:
                raise HTTPException(404, "bill_not_found")
            existing = session.scalar(
                select(Payment).where(Payment.bill_id == bill_id, Payment.id == payment_id)
            )
            if existing is None:
                raise HTTPException(404, "payment_not_found")
            if existing.payment_date is None:
                raise HTTPException(409, "settlement_confirmation")
            amount = Decimal(payment.amount)
            if existing.amount != amount or existing.payment_date != payment.payment_date:
                existing.amount = amount
                existing.payment_date = payment.payment_date
                supersede_confirmation(session, bill_id)
            return payment_json(existing)

    @router.get("/sync/issues")
    def list_issues(limit: Limit = 50, offset: Offset = 0) -> dict:
        issue = issues()
        with db() as session:
            result = (
                session.execute(
                    select(issue)
                    .order_by(issue.c.message_id, issue.c.attachment_id.nulls_first())
                    .limit(limit + 1)
                    .offset(offset)
                )
                .mappings()
                .all()
            )
            return {
                "items": [dict(row) for row in result[:limit]],
                "next_offset": offset + limit if len(result) > limit else None,
            }

    @router.get("/sync/status")
    def sync_status() -> dict:
        issue = issues()
        with db() as session:
            mailbox = session.get(Mailbox, 1)
            latest = session.scalar(select(SyncRun).order_by(SyncRun.id.desc()).limit(1))
            successful = session.scalar(
                select(SyncRun)
                .where(SyncRun.status == "succeeded")
                .order_by(SyncRun.id.desc())
                .limit(1)
            )
            counts = dict(
                session.execute(select(issue.c.status, func.count()).group_by(issue.c.status))
                .tuples()
                .all()
            )
            connection = "disconnected"
            if mailbox:
                connection = (
                    mailbox.state
                    if mailbox.email.casefold() == settings.mailbox.casefold()
                    else "reconnect_required"
                )
            return {
                "connection": connection,
                "last_attempt": columns(latest, RUN_FIELDS) if latest else None,
                "last_successful_scan": columns(successful, RUN_FIELDS) if successful else None,
                "needs_review": counts.get("review", 0),
                "retryable": counts.get("pending", 0),
            }

    app.include_router(router)
    return app
