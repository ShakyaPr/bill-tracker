"""Record the transactions printed on credit card statements."""

import sqlalchemy as sa
from alembic import op

revision = "0003"
down_revision = "0002"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("bills", sa.Column("transactions_status", sa.String(20), nullable=True))
    op.add_column("bills", sa.Column("transactions_issue", sa.String(64), nullable=True))
    op.create_table(
        "bill_transactions",
        sa.Column("id", sa.BigInteger(), primary_key=True),
        sa.Column(
            "bill_id",
            sa.BigInteger(),
            sa.ForeignKey("bills.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("position", sa.Integer(), nullable=False),
        sa.Column("posted_date", sa.Date(), nullable=False),
        sa.Column("transaction_date", sa.Date(), nullable=False),
        sa.Column("description", sa.Text(), nullable=False),
        sa.Column("amount", sa.Numeric(14, 2), nullable=False),
        sa.Column("original_amount", sa.Numeric(14, 2), nullable=True),
        sa.Column("original_currency", sa.String(3), nullable=True),
        sa.UniqueConstraint("bill_id", "position", name="uq_bill_transaction_position"),
        sa.CheckConstraint("position >= 1", name="ck_bill_transaction_position"),
        sa.CheckConstraint(
            "(original_amount IS NULL) = (original_currency IS NULL)",
            name="ck_bill_transaction_original_currency",
        ),
    )


def downgrade() -> None:
    op.drop_table("bill_transactions")
    op.drop_column("bills", "transactions_issue")
    op.drop_column("bills", "transactions_status")
