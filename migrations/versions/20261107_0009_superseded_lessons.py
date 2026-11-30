"""Separate obsolete schedule records from actual lesson cancellations."""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "20261107_0009"
down_revision: str | None = "20261106_0008"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "lessons",
        sa.Column("is_superseded", sa.Boolean(), nullable=False, server_default=sa.false()),
    )
    op.execute(
        sa.text(
            """
            UPDATE lessons AS lesson SET is_superseded = true
            FROM schedule_rules AS rule
            WHERE lesson.rule_id = rule.id
              AND lesson.status = 'cancelled'
              AND lesson.notes = 'Постоянное расписание изменено учителем.'
              AND (rule.certainty = 'unscheduled' OR rule.valid_until < lesson.original_date)
              AND NOT EXISTS (
                  SELECT 1 FROM lesson_reports WHERE lesson_id = lesson.id
              )
            """
        )
    )


def downgrade() -> None:
    op.drop_column("lessons", "is_superseded")
