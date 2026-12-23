"""Store planned cancellation reasons separately from attendance."""

import sqlalchemy as sa
from alembic import op

revision = "20261223_0015"
down_revision = "20261211_0014"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("lessons", sa.Column("cancellation_reason", sa.String(24), nullable=True))


def downgrade() -> None:
    op.drop_column("lessons", "cancellation_reason")
