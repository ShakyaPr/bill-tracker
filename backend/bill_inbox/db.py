from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, date, datetime
from decimal import Decimal

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    Computed,
    DateTime,
    ForeignKey,
    Index,
    LargeBinary,
    Numeric,
    String,
    Text,
    UniqueConstraint,
    create_engine,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.engine import Engine
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, sessionmaker

from bill_inbox.config import Settings


def utcnow() -> datetime:
    return datetime.now(UTC)


def database(settings: Settings) -> Engine:
    return create_engine(
        settings.database_url.get_secret_value(), pool_pre_ping=True, hide_parameters=True
    )


def sessions(engine: Engine) -> sessionmaker:
    return sessionmaker(engine, expire_on_commit=False)


class Base(DeclarativeBase):
    pass


class Mailbox(Base):
    __tablename__ = "mailbox"
    __table_args__ = (CheckConstraint("id = 1", name="ck_mailbox_singleton"),)

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=False)
    email: Mapped[str] = mapped_column(String(320))
    refresh_token: Mapped[bytes] = mapped_column(LargeBinary)
    state: Mapped[str] = mapped_column(String(32))
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    history_id: Mapped[str | None] = mapped_column(String(20))
    history_scope: Mapped[str | None] = mapped_column(String(64))


class OAuthState(Base):
    __tablename__ = "oauth_states"

    digest: Mapped[str] = mapped_column(String(64), primary_key=True)
    encrypted_verifier: Mapped[bytes] = mapped_column(LargeBinary)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)


class Message(Base):
    __tablename__ = "gmail_messages"

    id: Mapped[str] = mapped_column(String(128), primary_key=True)
    internal_date_ms: Mapped[int] = mapped_column(BigInteger)
    source_id: Mapped[str | None] = mapped_column(String(64))
    status: Mapped[str] = mapped_column(String(32))
    reason: Mapped[str | None] = mapped_column(String(64))
    bill_id: Mapped[int | None] = mapped_column(
        ForeignKey("bills.id", name="fk_gmail_messages_bill_id"), index=True
    )


class Bill(Base):
    __tablename__ = "bills"
    __table_args__ = (
        UniqueConstraint(
            "source_id",
            "account_ref",
            "period_end",
            "currency",
            name="uq_bill_period",
        ),
        CheckConstraint("period_start <= period_end", name="ck_bill_period"),
        Index("ix_bill_source_account_period", "source_id", "account_ref", "period_end"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    source_id: Mapped[str] = mapped_column(String(64))
    provider: Mapped[str] = mapped_column(String(120))
    account_ref: Mapped[str] = mapped_column(String(16))
    statement_date: Mapped[date | None]
    period_start: Mapped[date | None]
    period_end: Mapped[date]
    currency: Mapped[str] = mapped_column(String(3))
    amount_due: Mapped[Decimal] = mapped_column(Numeric(14, 2))
    minimum_payment: Mapped[Decimal | None] = mapped_column(Numeric(14, 2))
    due_date: Mapped[date | None]
    transactions_status: Mapped[str | None] = mapped_column(String(20))
    transactions_issue: Mapped[str | None] = mapped_column(String(64))
    electricity_details: Mapped[dict[str, str | None] | None] = mapped_column(
        JSONB(none_as_null=True)
    )
    electricity_issue: Mapped[str | None] = mapped_column(String(64))


class BillTransaction(Base):
    __tablename__ = "bill_transactions"
    __table_args__ = (
        UniqueConstraint("bill_id", "position", name="uq_bill_transaction_position"),
        CheckConstraint("position >= 1", name="ck_bill_transaction_position"),
        CheckConstraint(
            "(original_amount IS NULL) = (original_currency IS NULL)",
            name="ck_bill_transaction_original_currency",
        ),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    bill_id: Mapped[int] = mapped_column(ForeignKey("bills.id", ondelete="CASCADE"))
    position: Mapped[int]
    posted_date: Mapped[date]
    transaction_date: Mapped[date]
    description: Mapped[str] = mapped_column(Text)
    amount: Mapped[Decimal] = mapped_column(Numeric(14, 2))
    original_amount: Mapped[Decimal | None] = mapped_column(Numeric(14, 2))
    original_currency: Mapped[str | None] = mapped_column(String(3))
    installment: Mapped[dict | None] = mapped_column(
        JSONB, Computed("bill_transaction_installment(description, amount)", persisted=True)
    )


class Attachment(Base):
    __tablename__ = "gmail_attachments"
    __table_args__ = (
        UniqueConstraint("message_id", "part_id", name="uq_attachment_mime_part"),
        Index("ix_attachment_source_hash", "source_id", "sha256"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    message_id: Mapped[str] = mapped_column(ForeignKey("gmail_messages.id"))
    part_id: Mapped[str] = mapped_column(String(128))
    source_id: Mapped[str] = mapped_column(String(64))
    sha256: Mapped[str | None] = mapped_column(String(64))
    bill_id: Mapped[int | None] = mapped_column(ForeignKey("bills.id"), index=True)
    status: Mapped[str] = mapped_column(String(32))
    reason: Mapped[str | None] = mapped_column(String(64))


class Payment(Base):
    __tablename__ = "payments"
    __table_args__ = (
        UniqueConstraint("bill_id", "idempotency_key", name="uq_payment_bill_key"),
        CheckConstraint("amount > 0", name="ck_payment_positive"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    bill_id: Mapped[int] = mapped_column(ForeignKey("bills.id"))
    idempotency_key: Mapped[str] = mapped_column(String(128))
    amount: Mapped[Decimal] = mapped_column(Numeric(14, 2))
    payment_date: Mapped[date | None]
    superseded_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class SyncRun(Base):
    __tablename__ = "sync_runs"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    status: Mapped[str] = mapped_column(String(32))
    listed_messages: Mapped[int] = mapped_column(default=0)
    skipped_messages: Mapped[int] = mapped_column(default=0)
    created_bills: Mapped[int] = mapped_column(default=0)
    linked_copies: Mapped[int] = mapped_column(default=0)
    review_items: Mapped[int] = mapped_column(default=0)
    retryable_errors: Mapped[int] = mapped_column(default=0)
    missing_labels: Mapped[list[str]] = mapped_column(JSONB, default=list)
    error_codes: Mapped[list[str]] = mapped_column(JSONB, default=list)


class SyncInProgress(Exception):
    pass


@contextmanager
def sync_lock(engine: Engine) -> Iterator[None]:
    # A dedicated session holds the lock while attachment transactions commit separately.
    with engine.connect() as connection:
        connection = connection.execution_options(isolation_level="AUTOCOMMIT")
        lock_id = 741382706
        if not connection.scalar(text("SELECT pg_try_advisory_lock(:key)"), {"key": lock_id}):
            raise SyncInProgress
        try:
            yield
        finally:
            connection.execute(text("SELECT pg_advisory_unlock(:key)"), {"key": lock_id})
