"""Link email body bills to the Gmail messages that supplied them."""

import sqlalchemy as sa
from alembic import op

revision = "0006"
down_revision = "0005"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("gmail_messages", sa.Column("bill_id", sa.BigInteger(), nullable=True))
    op.create_foreign_key(
        "fk_gmail_messages_bill_id", "gmail_messages", "bills", ["bill_id"], ["id"]
    )
    op.create_index("ix_gmail_messages_bill_id", "gmail_messages", ["bill_id"])


def downgrade() -> None:
    op.drop_index("ix_gmail_messages_bill_id", table_name="gmail_messages")
    op.drop_constraint("fk_gmail_messages_bill_id", "gmail_messages", type_="foreignkey")
    op.drop_column("gmail_messages", "bill_id")
