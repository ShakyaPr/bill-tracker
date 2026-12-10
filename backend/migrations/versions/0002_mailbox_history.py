"""Keep the Gmail history checkpoint for incremental sync."""

import sqlalchemy as sa
from alembic import op

revision = "0002"
down_revision = "0001"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("mailbox", sa.Column("history_id", sa.String(20), nullable=True))
    op.add_column("mailbox", sa.Column("history_scope", sa.String(64), nullable=True))


def downgrade() -> None:
    op.drop_column("mailbox", "history_scope")
    op.drop_column("mailbox", "history_id")
