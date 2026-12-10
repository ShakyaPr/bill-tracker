from datetime import date

from sqlalchemy import func, select, update
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session

from bill_inbox.db import Bill, Payment, sessions, utcnow


def supersede_confirmation(session: Session, bill_id: int) -> None:
    session.execute(
        update(Payment)
        .where(
            Payment.bill_id == bill_id,
            Payment.payment_date.is_(None),
            Payment.superseded_at.is_(None),
        )
        .values(superseded_at=utcnow())
    )


def settle_through(engine: Engine, cutoff: date) -> int:
    """Confirm outstanding statement balances through a billing period end date."""
    key = f"settlement-confirmation:{cutoff.isoformat()}"
    with sessions(engine).begin() as session:
        bills = session.scalars(
            select(Bill)
            .where(Bill.period_end <= cutoff, Bill.amount_due > 0)
            .order_by(Bill.id)
            .with_for_update()
        ).all()
        confirmed = 0
        for bill in bills:
            if session.scalar(
                select(Payment.id)
                .where(
                    Payment.bill_id == bill.id,
                    Payment.payment_date.is_(None),
                    Payment.superseded_at.is_(None),
                    Payment.amount >= bill.amount_due,
                )
                .limit(1)
            ):
                continue
            manual_total = session.scalar(
                select(func.coalesce(func.sum(Payment.amount), 0)).where(
                    Payment.bill_id == bill.id,
                    Payment.payment_date.is_not(None),
                )
            )
            if manual_total >= bill.amount_due:
                continue
            existing = session.scalar(
                select(Payment).where(Payment.bill_id == bill.id, Payment.idempotency_key == key)
            )
            if existing is None:
                session.add(
                    Payment(
                        bill_id=bill.id,
                        idempotency_key=key,
                        amount=bill.amount_due,
                        payment_date=None,
                    )
                )
            else:
                existing.amount = bill.amount_due
                existing.superseded_at = None
            confirmed += 1
        return confirmed
