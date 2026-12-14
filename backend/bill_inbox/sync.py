import base64
import binascii
import hashlib
import json
from collections.abc import Callable
from dataclasses import asdict, dataclass, field

from cryptography.fernet import InvalidToken
from sqlalchemy import and_, func, select, update
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session

from bill_inbox.config import Settings, Source, parse_sender
from bill_inbox.db import (
    Attachment,
    Bill,
    BillTransaction,
    Mailbox,
    Message,
    SyncRun,
    sessions,
    sync_lock,
    utcnow,
)
from bill_inbox.gmail import Google, GoogleError
from bill_inbox.parsers import (
    ITEMIZED_PARSERS,
    LAYOUT_PARSERS,
    InformationalDocument,
    NeedsReview,
    Statement,
    extract_text,
    parse_commercial_transactions,
    parse_ndb_transactions,
    parse_sampath_transactions,
    parse_statement,
)
from bill_inbox.water import bill_from_email


@dataclass
class HistoryCheckpoint:
    history_id: str
    scope: str


@dataclass
class Counts:
    listed_messages: int = 0
    skipped_messages: int = 0
    created_bills: int = 0
    linked_copies: int = 0
    review_items: int = 0
    retryable_errors: int = 0
    missing_labels: list[str] = field(default_factory=list)
    error_codes: set[str] = field(default_factory=set)

    def google_error(self, error: GoogleError) -> None:
        self.error_codes.add(error.code)
        if error.temporary:
            self.retryable_errors += 1


def pdf_parts(part: dict, path: str = "root"):
    filename = part.get("filename", "")
    if part.get("mimeType", "").lower() == "application/pdf" or filename.lower().endswith(".pdf"):
        yield part.get("partId") or path, part.get("body", {})
        return
    for index, child in enumerate(part.get("parts", [])):
        yield from pdf_parts(child, f"{path}.{index}")


def pdf_bytes(google: Google, token: str, message_id: str, body: dict, maximum: int) -> bytes:
    if body.get("size", 0) > maximum:
        raise NeedsReview("pdf_size_limit")
    if attachment_id := body.get("attachmentId"):
        body = google.attachment(token, message_id, attachment_id)
    encoded = body.get("data")
    if not encoded or not isinstance(encoded, str):
        raise NeedsReview("pdf_data_missing")
    if body.get("size", 0) > maximum or len(encoded) > 4 * ((maximum + 2) // 3):
        raise NeedsReview("pdf_size_limit")
    try:
        content = base64.b64decode(
            encoded + "=" * (-len(encoded) % 4), altchars=b"-_", validate=True
        )
    except (ValueError, binascii.Error):
        raise NeedsReview("invalid_pdf_encoding") from None
    if len(content) > maximum:
        raise NeedsReview("pdf_size_limit")
    return content


class Sync:
    def __init__(self, settings: Settings, engine: Engine, google: Google):
        self.settings = settings
        self.engine = engine
        self.google = google
        self.db = sessions(engine)
        self.cutoff_ms = settings.cutoff_ms()

    def run(
        self, attachment_id: int | None = None, *, on_start: Callable[[int], None] | None = None
    ) -> SyncRun:
        counts = Counts()
        checkpoint: HistoryCheckpoint | None = None
        with sync_lock(self.engine):
            with self.db.begin() as session:
                session.execute(
                    update(SyncRun)
                    .where(SyncRun.status.in_(["running", "retry_running"]))
                    .values(status="interrupted", finished_at=utcnow(), error_codes=["interrupted"])
                )
                run = SyncRun(status="retry_running" if attachment_id else "running")
                session.add(run)
            if on_start:
                on_start(run.id)
            try:
                sources = self.settings.sources()
            except ValueError:
                counts.error_codes.add("invalid_source_configuration")
                return self.finish(run.id, counts, "failed")
            try:
                token = self.access_token()
                if attachment_id:
                    self.retry(token, sources, attachment_id, counts)
                else:
                    self.backfill_electricity(token, sources, counts)
                    checkpoint = self.scan(token, sources, counts)
            except GoogleError as error:
                counts.google_error(error)
                status = "failed"
            except Exception:
                counts.error_codes.add("internal_error")
                self.finish(run.id, counts, "failed")
                raise
            else:
                incomplete = (
                    counts.error_codes
                    or counts.missing_labels
                    or (attachment_id and counts.review_items)
                )
                status = "partial" if incomplete else "succeeded"
            if attachment_id and status != "failed":
                status = "retry_" + status
            return self.finish(run.id, counts, status, checkpoint=checkpoint)

    def finish(
        self,
        run_id: int,
        counts: Counts,
        status: str,
        *,
        checkpoint: HistoryCheckpoint | None = None,
    ) -> SyncRun:
        with self.db.begin() as session:
            run = session.get(SyncRun, run_id)
            for key, value in asdict(counts).items():
                setattr(run, key, sorted(value) if key == "error_codes" else value)
            run.status = status
            run.finished_at = utcnow()
            if status == "succeeded" and checkpoint is not None:
                mailbox = session.get(Mailbox, 1)
                mailbox.history_id = checkpoint.history_id
                mailbox.history_scope = checkpoint.scope
        return run

    def access_token(self) -> str:
        with self.db() as session:
            mailbox = session.get(Mailbox, 1)
        if not mailbox:
            raise GoogleError("gmail_not_connected")
        if mailbox.email.casefold() != self.settings.mailbox.casefold():
            raise GoogleError("mailbox_configuration_mismatch")
        if mailbox.state == "reconnect_required":
            raise GoogleError("reconnect_required")
        try:
            refresh_token = self.settings.cipher().decrypt(mailbox.refresh_token).decode()
        except (ValueError, InvalidToken):
            raise GoogleError("invalid_encryption_key") from None
        try:
            result = self.google.refresh(refresh_token)
        except GoogleError as error:
            if error.code == "reconnect_required":
                self.update_token(mailbox.refresh_token, state="reconnect_required")
            raise
        if rotated_token := result.get("refresh_token"):
            self.update_token(
                mailbox.refresh_token,
                refresh_token=self.settings.cipher().encrypt(rotated_token.encode()),
            )
        return result["access_token"]

    def update_token(self, previous: bytes, **values) -> None:
        # A concurrent browser reconnection may already have stored a new token.
        with self.db.begin() as session:
            session.execute(
                update(Mailbox)
                .where(Mailbox.id == 1, Mailbox.refresh_token == previous)
                .values(updated_at=utcnow(), **values)
            )

    def scan(
        self, token: str, sources: dict[str, Source], counts: Counts
    ) -> HistoryCheckpoint | None:
        labels = self.google.labels(token)
        by_label_id = {
            labels[source.label]: source for source in sources.values() if source.label in labels
        }
        counts.missing_labels = sorted(
            source.label for source in sources.values() if source.label not in labels
        )
        if not by_label_id:
            return None

        criteria = sorted(
            (
                label_id,
                source.id,
                source.sender.casefold(),
                source.allow_self_forwarded,
                source.parser,
            )
            for label_id, source in by_label_id.items()
        )
        scope = hashlib.sha256(json.dumps([self.cutoff_ms, criteria]).encode()).hexdigest()
        with self.db() as session:
            mailbox = session.get(Mailbox, 1)
            previous = mailbox.history_id if mailbox.history_scope == scope else None
            pending_ids = list(
                session.scalars(select(Message.id).where(Message.status == "pending"))
            )

        changed_ids: set[str] | None = None
        if previous is not None and not counts.missing_labels:
            try:
                changed_ids, next_history_id = self.incremental_ids(token, by_label_id, previous)
            except GoogleError as error:
                if error.code != "gmail_item_missing":
                    raise
                # Gmail reports an expired startHistoryId as HTTP 404 on the history endpoint.

        seen: set[str] = set()

        def process(message_id: str) -> None:
            if message_id not in seen:
                seen.add(message_id)
                counts.listed_messages += 1
                self.process_message(token, message_id, by_label_id, counts)

        if changed_ids is None:
            # Snapshot before listing so arrivals during the backfill are visible on the next run.
            next_history_id = self.google.mailbox_history_id(token)
            for label_id in by_label_id:
                try:
                    for message_id in self.google.message_ids(token, label_id, self.cutoff_ms):
                        process(message_id)
                except GoogleError as error:
                    if error.code == "reconnect_required":
                        raise
                    counts.google_error(error)
        else:
            for message_id in sorted(changed_ids):
                process(message_id)

        for message_id in pending_ids:
            process(message_id)
        return HistoryCheckpoint(next_history_id, scope)

    def incremental_ids(
        self, token: str, by_label_id: dict[str, Source], previous: str
    ) -> tuple[set[str], str]:
        changed_ids: set[str] = set()
        checkpoints = []
        for label_id in by_label_id:
            ids, checkpoint = self.google.history_changes(token, label_id, previous)
            changed_ids.update(ids)
            checkpoints.append(checkpoint)
        # Labels are queried sequentially. Advance only through the history covered by all labels.
        return changed_ids, min(checkpoints, key=int)

    def retry(
        self, token: str, sources: dict[str, Source], attachment_id: int, counts: Counts
    ) -> None:
        with self.db.begin() as session:
            attachment = session.get(Attachment, attachment_id)
            if not attachment or attachment.status not in {"pending", "review"}:
                raise GoogleError("attachment_not_retryable")
            source = sources.get(attachment.source_id)
            if not source:
                raise GoogleError("source_not_configured")
            message = session.get(Message, attachment.message_id)
            message.status = "pending"
            attachment.status = "pending"
            attachment.reason = None
        counts.listed_messages = 1
        self.process_message(
            token,
            attachment.message_id,
            {},
            counts,
            forced_source=source,
            only_part=attachment.part_id,
        )

    def process_message(
        self,
        token: str,
        message_id: str,
        by_label_id: dict[str, Source],
        counts: Counts,
        *,
        forced_source: Source | None = None,
        only_part: str | None = None,
    ) -> None:
        with self.db() as session:
            saved = session.get(Message, message_id)
        already_handled = saved and (
            saved.status == "complete"
            or (saved.status == "ignored" and saved.internal_date_ms < self.cutoff_ms)
        )
        if already_handled and not only_part:
            counts.skipped_messages += 1
            return
        try:
            incoming = self.google.message(token, message_id)
        except GoogleError as error:
            if error.code == "reconnect_required":
                raise
            if error.code == "gmail_item_missing":
                self.save_message(
                    message_id, 0, saved.source_id if saved else None, "review", error.code
                )
                counts.review_items += 1
            else:
                self.save_message(
                    message_id,
                    saved.internal_date_ms if saved else 0,
                    saved.source_id if saved else None,
                    "pending",
                    error.code,
                )
                counts.google_error(error)
            return
        received_ms = int(incoming["internalDate"])
        if received_ms < self.cutoff_ms:
            self.save_message(message_id, received_ms, None, "ignored")
            return
        message_labels = incoming.get("labelIds", [])
        if not forced_source and (
            {"SPAM", "TRASH"}.intersection(message_labels)
            or not any(label in by_label_id for label in message_labels)
        ):
            if saved and saved.status == "pending" and not counts.missing_labels:
                self.save_message(message_id, received_ms, saved.source_id, "out_of_scope")
            return
        payload = incoming["payload"]
        from_headers = [
            header["value"]
            for header in payload.get("headers", [])
            if header["name"].casefold() == "from"
        ]
        sender = parse_sender(from_headers[0]) if len(from_headers) == 1 else ""
        candidates = (
            [forced_source]
            if forced_source
            else [by_label_id[label] for label in message_labels if label in by_label_id]
        )
        matches = [
            source for source in candidates if source.accepts_sender(sender, self.settings.mailbox)
        ]
        if len(matches) != 1:
            reason = "ambiguous_source" if matches else "unexpected_sender"
            source_id = candidates[0].id if len(candidates) == 1 else None
            self.save_message(message_id, received_ms, source_id, "review", reason)
            counts.review_items += 1
            return
        source = matches[0]
        if saved and saved.source_id and saved.source_id != source.id:
            self.save_message(message_id, received_ms, saved.source_id, "review", "source_changed")
            counts.review_items += 1
            return
        if source.parser == "water":
            self.process_water_email(token, message_id, received_ms, payload, source, counts)
            return
        parts = dict(pdf_parts(payload))
        if not parts:
            self.save_message(message_id, received_ms, source.id, "review", "no_pdf_attachment")
            counts.review_items += 1
            return
        self.save_message(message_id, received_ms, source.id, "pending")
        with self.db.begin() as session:
            existing = {
                item.part_id: item
                for item in session.scalars(
                    select(Attachment).where(Attachment.message_id == message_id)
                )
            }
            for part_id in parts:
                if part_id not in existing:
                    item = Attachment(
                        message_id=message_id,
                        part_id=part_id,
                        source_id=source.id,
                        status="pending",
                    )
                    session.add(item)
                    existing[part_id] = item
        for part_id, item in existing.items():
            if item.status != "pending" or (only_part is not None and part_id != only_part):
                continue
            if part_id not in parts:
                self.attachment_problem(item.id, "review", "mime_part_missing")
                counts.review_items += 1
                continue
            self.process_attachment(token, item, parts[part_id], source, counts)
        with self.db.begin() as session:
            pending = session.scalar(
                select(Attachment.id)
                .where(Attachment.message_id == message_id, Attachment.status == "pending")
                .limit(1)
            )
            if pending is None:
                session.get(Message, message_id).status = "complete"

    def process_water_email(
        self,
        token: str,
        message_id: str,
        received_ms: int,
        payload: dict,
        source: Source,
        counts: Counts,
    ) -> None:
        try:
            statement = bill_from_email(self.google, token, message_id, payload, source)
            with self.db.begin() as session:
                bill = self.store_bill(session, source, statement, counts)
                session.merge(
                    Message(
                        id=message_id,
                        internal_date_ms=received_ms,
                        source_id=source.id,
                        status="complete",
                        reason=None,
                        bill_id=bill.id,
                    )
                )
        except NeedsReview as error:
            self.save_message(message_id, received_ms, source.id, "review", error.code)
            counts.review_items += 1
        except GoogleError as error:
            if error.code == "reconnect_required":
                raise
            if error.code == "gmail_item_missing":
                self.save_message(message_id, received_ms, source.id, "review", error.code)
                counts.review_items += 1
            else:
                self.save_message(message_id, received_ms, source.id, "pending", error.code)
                counts.google_error(error)

    @staticmethod
    def store_bill(session: Session, source: Source, statement: Statement, counts: Counts) -> Bill:
        bill = session.scalar(
            select(Bill).where(
                Bill.source_id == source.id,
                Bill.account_ref == statement.account_ref,
                Bill.period_end == statement.period_end,
                Bill.currency == statement.currency,
            )
        )
        if bill is not None:
            if (
                bill.period_start != statement.period_start
                or bill.amount_due != statement.amount_due
                or bill.minimum_payment != statement.minimum_payment
                or bill.due_date != statement.due_date
            ):
                raise NeedsReview("conflicting_statement")
            if statement.electricity_details is not None and bill.electricity_details is None:
                bill.electricity_details = statement.electricity_details
                bill.electricity_issue = None
            counts.linked_copies += 1
            return bill

        bill = Bill(source_id=source.id, provider=source.provider, **asdict(statement))
        session.add(bill)
        session.flush()
        counts.created_bills += 1
        return bill

    def backfill_electricity(self, token: str, sources: dict[str, Source], counts: Counts) -> None:
        ceb_sources = {source.id: source for source in sources.values() if source.parser == "ceb"}
        if not ceb_sources:
            return

        with self.db() as session:
            candidates = session.execute(
                select(Bill.id, Bill.source_id, func.min(Attachment.id))
                .outerjoin(
                    Attachment, and_(Attachment.bill_id == Bill.id, Attachment.status == "done")
                )
                .where(
                    Bill.source_id.in_(ceb_sources),
                    Bill.electricity_details.is_(None),
                    Bill.electricity_issue.is_(None),
                )
                .group_by(Bill.id)
                .order_by(Bill.id)
            ).all()

        for bill_id, source_id, attachment_id in candidates:
            source = ceb_sources[source_id]
            try:
                with self.db() as session:
                    attachment = session.get(Attachment, attachment_id) if attachment_id else None
                if attachment is None:
                    raise NeedsReview("electricity_pdf_missing")
                incoming = self.google.message(token, attachment.message_id)
                body = dict(pdf_parts(incoming["payload"])).get(attachment.part_id)
                if body is None:
                    raise NeedsReview("electricity_pdf_missing")
                data = pdf_bytes(
                    self.google, token, attachment.message_id, body, self.settings.max_pdf_bytes
                )
                if hashlib.sha256(data).hexdigest() != attachment.sha256:
                    raise NeedsReview("electricity_pdf_changed")
                pdf_text = extract_text(data, self.settings.pdf_passwords(source), layout=True)
                statement = parse_statement(pdf_text, source)
                with self.db.begin() as session:
                    bill = session.get(Bill, bill_id)
                    if (
                        bill.account_ref != statement.account_ref
                        or bill.period_start != statement.period_start
                        or bill.period_end != statement.period_end
                        or bill.currency != statement.currency
                        or bill.amount_due != statement.amount_due
                    ):
                        raise NeedsReview("conflicting_statement")
                    bill.electricity_details = statement.electricity_details
            except (NeedsReview, GoogleError) as error:
                if isinstance(error, GoogleError):
                    if error.code == "reconnect_required":
                        raise
                    if error.code != "gmail_item_missing":
                        counts.google_error(error)
                        continue
                with self.db.begin() as session:
                    session.get(Bill, bill_id).electricity_issue = error.code
                counts.review_items += 1

    def save_message(
        self,
        message_id: str,
        received_ms: int,
        source_id: str | None,
        status: str,
        reason: str | None = None,
    ) -> None:
        with self.db.begin() as session:
            session.merge(
                Message(
                    id=message_id,
                    internal_date_ms=received_ms,
                    source_id=source_id,
                    status=status,
                    reason=reason,
                )
            )

    def backfill_transactions(self) -> dict[str, int]:
        sources = {
            source.id: source
            for source in self.settings.sources().values()
            if source.parser in ITEMIZED_PARSERS
        }
        results = {"statements_checked": 0, "statements_completed": 0, "needs_review": 0}
        with sync_lock(self.engine):
            with self.db() as session:
                # Use the primary completed attachment for each previously imported statement.
                attachment_ids = list(
                    session.scalars(
                        select(func.min(Attachment.id))
                        .join(Bill)
                        .where(
                            Bill.source_id.in_(sources),
                            Bill.transactions_status.is_distinct_from("complete"),
                            Attachment.status == "done",
                        )
                        .group_by(Bill.id)
                        .order_by(Bill.id)
                    )
                )
            if not attachment_ids:
                return results
            token = self.access_token()
            for attachment_id in attachment_ids:
                with self.db() as session:
                    attachment = session.get(Attachment, attachment_id)
                source = sources[attachment.source_id]
                results["statements_checked"] += 1
                try:
                    incoming = self.google.message(token, attachment.message_id)
                    body = dict(pdf_parts(incoming["payload"])).get(attachment.part_id)
                    if body is None:
                        raise NeedsReview("transaction_pdf_missing")
                    data = pdf_bytes(
                        self.google, token, attachment.message_id, body, self.settings.max_pdf_bytes
                    )
                    if hashlib.sha256(data).hexdigest() != attachment.sha256:
                        raise NeedsReview("transaction_pdf_changed")
                    pdf_text = extract_text(data, self.settings.pdf_passwords(source), layout=True)
                    with self.db.begin() as session:
                        bill = session.get(Bill, attachment.bill_id)
                        self.save_transactions(session, bill, pdf_text, source)
                except (NeedsReview, GoogleError) as error:
                    if isinstance(error, GoogleError) and error.code == "reconnect_required":
                        raise
                    with self.db.begin() as session:
                        bill = session.get(Bill, attachment.bill_id)
                        bill.transactions_status = "needs_review"
                        bill.transactions_issue = error.code
                key = (
                    "statements_completed"
                    if bill.transactions_status == "complete"
                    else "needs_review"
                )
                results[key] += 1
        return results

    @staticmethod
    def save_transactions(session, bill: Bill, pdf_text: str, source: Source) -> None:
        if bill.transactions_status == "complete":
            return
        try:
            if source.parser == "commercial":
                if bill.statement_date is None:
                    raise NeedsReview("missing_statement_date")
                transactions = parse_commercial_transactions(
                    pdf_text, bill.currency, bill.statement_date, bill.amount_due
                )
            elif source.parser == "ndb":
                transactions = parse_ndb_transactions(pdf_text, bill.currency, bill.amount_due)
            else:
                transactions = parse_sampath_transactions(pdf_text, bill.currency)
        except NeedsReview as error:
            bill.transactions_status, bill.transactions_issue = "needs_review", error.code
            return
        session.add_all(
            BillTransaction(bill_id=bill.id, position=position, **asdict(transaction))
            for position, transaction in enumerate(transactions, start=1)
        )
        bill.transactions_status, bill.transactions_issue = "complete", None

    def process_attachment(
        self,
        token: str,
        item: Attachment,
        body: dict,
        source: Source,
        counts: Counts,
    ) -> None:
        try:
            data = pdf_bytes(self.google, token, item.message_id, body, self.settings.max_pdf_bytes)
            digest = hashlib.sha256(data).hexdigest()
            with self.db.begin() as session:
                current = session.get(Attachment, item.id)
                duplicate = session.scalar(
                    select(Attachment.bill_id)
                    .where(
                        Attachment.source_id == source.id,
                        Attachment.sha256 == digest,
                        Attachment.status == "done",
                        Attachment.bill_id.is_not(None),
                    )
                    .limit(1)
                )
                if duplicate is not None:
                    if source.parser in ITEMIZED_PARSERS:
                        bill = session.get(Bill, duplicate)
                        if bill.transactions_status != "complete":
                            pdf_text = extract_text(
                                data, self.settings.pdf_passwords(source), layout=True
                            )
                            self.save_transactions(session, bill, pdf_text, source)
                    current.sha256, current.bill_id, current.status, current.reason = (
                        digest,
                        duplicate,
                        "done",
                        None,
                    )
                    counts.linked_copies += 1
                    return
                pdf_text = extract_text(
                    data,
                    self.settings.pdf_passwords(source),
                    layout=source.parser in LAYOUT_PARSERS,
                )
                statement = parse_statement(pdf_text, source)
                bill = self.store_bill(session, source, statement, counts)
                if source.parser in ITEMIZED_PARSERS:
                    self.save_transactions(session, bill, pdf_text, source)
                current.sha256, current.bill_id, current.status, current.reason = (
                    digest,
                    bill.id,
                    "done",
                    None,
                )
        except InformationalDocument:
            self.attachment_problem(item.id, "ignored", "informational_pdf")
        except NeedsReview as error:
            self.attachment_problem(item.id, "review", error.code)
            counts.review_items += 1
        except GoogleError as error:
            if error.code == "reconnect_required":
                raise
            if error.code == "gmail_item_missing":
                self.attachment_problem(item.id, "review", error.code)
                counts.review_items += 1
            else:
                self.attachment_problem(item.id, "pending", error.code)
                counts.google_error(error)

    def attachment_problem(self, item_id: int, status: str, reason: str) -> None:
        with self.db.begin() as session:
            item = session.get(Attachment, item_id)
            item.status, item.reason = status, reason
