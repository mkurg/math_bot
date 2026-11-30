"""Track delivery of the start and follow-up messages for each lesson."""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "20261105_0007"
down_revision: str | None = "20261104_0006"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("lessons", sa.Column("start_prompt_at", sa.DateTime(timezone=True)))
    op.add_column("lessons", sa.Column("followup_prompt_at", sa.DateTime(timezone=True)))


def downgrade() -> None:
    op.drop_column("lessons", "followup_prompt_at")
    op.drop_column("lessons", "start_prompt_at")
