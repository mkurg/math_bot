"""Link homework deadlines to lessons without changing existing deadlines or progress."""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "20261104_0006"
down_revision: str | None = "20261104_0005"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "homework", sa.Column("due_kind", sa.String(16), nullable=False, server_default="date")
    )
    op.add_column("homework", sa.Column("due_lesson_id", sa.Integer(), nullable=True))
    op.create_foreign_key(
        op.f("fk_homework_due_lesson_id_lessons"),
        "homework",
        "lessons",
        ["due_lesson_id"],
        ["id"],
        ondelete="SET NULL",
        deferrable=True,
        initially="DEFERRED",
    )
    op.create_index(op.f("ix_homework_due_lesson_id"), "homework", ["due_lesson_id"])
    op.create_check_constraint(
        op.f("ck_homework_homework_due_kind"),
        "homework",
        "due_kind IN ('date', 'none', 'lesson', 'next_lesson')",
    )


def downgrade() -> None:
    connection = op.get_bind()
    if connection.scalar(
        sa.text("SELECT EXISTS (SELECT 1 FROM homework WHERE due_kind IN ('lesson','next_lesson'))")
    ):
        raise RuntimeError("Keep the schema while homework deadlines reference lessons.")
    op.drop_constraint(op.f("ck_homework_homework_due_kind"), "homework", type_="check")
    op.drop_index(op.f("ix_homework_due_lesson_id"), table_name="homework")
    op.drop_constraint(op.f("fk_homework_due_lesson_id_lessons"), "homework", type_="foreignkey")
    op.drop_column("homework", "due_lesson_id")
    op.drop_column("homework", "due_kind")
