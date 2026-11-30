"""Allow scoped family homework reading and ordered school lessons without times."""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "20261111_0010"
down_revision: str | None = "20261107_0009"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "teacher_schedule_access",
        sa.Column("can_read_homework", sa.Boolean(), nullable=False, server_default=sa.false()),
    )
    op.add_column("schedule_rules", sa.Column("lesson_number", sa.Integer(), nullable=True))
    op.add_column("lessons", sa.Column("lesson_number", sa.Integer(), nullable=True))
    op.create_check_constraint(
        op.f("ck_schedule_rules_rule_lesson_number"),
        "schedule_rules",
        "lesson_number IS NULL OR lesson_number BETWEEN 1 AND 20",
    )
    op.create_check_constraint(
        op.f("ck_lessons_lesson_number"),
        "lessons",
        "lesson_number IS NULL OR lesson_number BETWEEN 1 AND 20",
    )


def downgrade() -> None:
    op.drop_constraint(op.f("ck_lessons_lesson_number"), "lessons", type_="check")
    op.drop_constraint(
        op.f("ck_schedule_rules_rule_lesson_number"), "schedule_rules", type_="check"
    )
    op.drop_column("lessons", "lesson_number")
    op.drop_column("schedule_rules", "lesson_number")
    op.drop_column("teacher_schedule_access", "can_read_homework")
