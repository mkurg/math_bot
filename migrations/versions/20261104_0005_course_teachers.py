"""Add scoped teachers and course ownership for homework; retain all existing rows."""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "20261104_0005"
down_revision: str | None = "20261104_0004"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.drop_constraint(op.f("ck_users_valid_role"), "users", type_="check")
    op.create_check_constraint(
        op.f("ck_users_valid_role"), "users", "role IN ('student', 'admin', 'parent', 'teacher')"
    )
    op.add_column("homework", sa.Column("course_id", sa.Integer(), nullable=True))
    op.create_foreign_key(
        op.f("fk_homework_course_id_courses"),
        "homework",
        "courses",
        ["course_id"],
        ["id"],
        ondelete="SET NULL",
        deferrable=True,
        initially="DEFERRED",
    )
    op.create_index(op.f("ix_homework_course_id"), "homework", ["course_id"])
    op.create_index(op.f("ix_courses_teacher_user_id"), "courses", ["teacher_user_id"])
    op.execute(
        "UPDATE homework SET course_id = lessons.course_id FROM lessons "
        "WHERE homework.lesson_id = lessons.id"
    )


def downgrade() -> None:
    # Refuse a downgrade that would invalidate active teacher accounts or erase ownership.
    connection = op.get_bind()
    if connection.scalar(sa.text("SELECT EXISTS (SELECT 1 FROM users WHERE role='teacher')")):
        raise RuntimeError("Remove teacher accounts before downgrading the role constraint.")
    if connection.scalar(
        sa.text("SELECT EXISTS (SELECT 1 FROM homework WHERE course_id IS NOT NULL)")
    ):
        raise RuntimeError("Homework course assignments must be preserved; retain this schema.")
    op.drop_index(op.f("ix_courses_teacher_user_id"), table_name="courses")
    op.drop_index(op.f("ix_homework_course_id"), table_name="homework")
    op.drop_constraint(op.f("fk_homework_course_id_courses"), "homework", type_="foreignkey")
    op.drop_column("homework", "course_id")
    op.drop_constraint(op.f("ck_users_valid_role"), "users", type_="check")
    op.create_check_constraint(
        op.f("ck_users_valid_role"), "users", "role IN ('student', 'admin', 'parent')"
    )
