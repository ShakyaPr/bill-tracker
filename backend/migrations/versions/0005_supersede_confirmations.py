"""Prefer later manual payments over historical settlement confirmations."""

import sqlalchemy as sa
from alembic import op

revision = "0005"
down_revision = "0004"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("payments", sa.Column("superseded_at", sa.DateTime(timezone=True), nullable=True))
    op.execute("""
        UPDATE payments AS confirmation
        SET superseded_at = CURRENT_TIMESTAMP
        WHERE confirmation.payment_date IS NULL
          AND EXISTS (
              SELECT 1 FROM payments AS manual
              WHERE manual.bill_id = confirmation.bill_id
                AND manual.payment_date IS NOT NULL
                AND manual.id > confirmation.id
          )
    """)


def downgrade() -> None:
    op.drop_column("payments", "superseded_at")
