"""Store the reason a lesson did not take place and link its optional makeup."""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "20261211_0014"
down_revision: str | None = "20261201_0013"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("lessons", sa.Column("missed_reason", sa.String(24), nullable=True))
    op.add_column(
        "lessons",
        sa.Column(
            "replaces_lesson_id",
            sa.Integer(),
            sa.ForeignKey("lessons.id", ondelete="SET NULL"),
            nullable=True,
        ),
    )
    op.create_unique_constraint(None, "lessons", ["replaces_lesson_id"])
    # The previous version could store a reason in the teacher's attendance report.
    op.execute("""
        UPDATE lessons AS lesson SET missed_reason = 'student_ill'
        FROM (
            SELECT DISTINCT ON (r.lesson_id) r.lesson_id, r.note, r.status
            FROM lesson_reports AS r
            JOIN users AS u ON u.id = r.actor_id
            WHERE u.role IN ('admin', 'teacher')
            ORDER BY r.lesson_id, r.id DESC
        ) AS report
        WHERE lesson.id = report.lesson_id AND lesson.status = 'missed'
            AND report.status = 'missed' AND report.note = 'Болезнь ученика'
    """)


def downgrade() -> None:
    raise RuntimeError("Откат приложения выполняется с сохранением истории уроков и замен.")
