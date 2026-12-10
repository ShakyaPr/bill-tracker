"""Allow historical settlement confirmations without an invented payment date."""

import sqlalchemy as sa
from alembic import op

revision = "0004"
down_revision = "0003"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.alter_column("payments", "payment_date", existing_type=sa.Date(), nullable=True)


def downgrade() -> None:
    op.alter_column("payments", "payment_date", existing_type=sa.Date(), nullable=False)
