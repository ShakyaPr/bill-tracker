"""Store consumption and billing details from CEB statements."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "0008"
down_revision = "0007"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("bills", sa.Column("electricity_details", JSONB(), nullable=True))
    op.add_column("bills", sa.Column("electricity_issue", sa.String(64), nullable=True))


def downgrade() -> None:
    op.drop_column("bills", "electricity_issue")
    op.drop_column("bills", "electricity_details")
