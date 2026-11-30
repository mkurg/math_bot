"""Subject journal, direct acceptance and assessment history. Additive upgrade."""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "20261130_0012"
down_revision: str | None = "20261113_0011"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    for column in (
        sa.Column("kind", sa.String(16), nullable=False, server_default="homework"),
        sa.Column("assessment_mode", sa.String(16), nullable=False, server_default="home"),
        sa.Column("assessment_topics", sa.Text(), nullable=False, server_default=""),
        sa.Column("grade", sa.Integer()),
        sa.Column("points", sa.String(64), nullable=False, server_default=""),
        sa.Column("feedback", sa.Text(), nullable=False, server_default=""),
        sa.Column("accepted_by_id", sa.Integer(), sa.ForeignKey("users.id", ondelete="SET NULL")),
        sa.Column("accepted_at", sa.DateTime(timezone=True)),
        sa.Column("review_version", sa.Integer(), nullable=False, server_default="0"),
        sa.Column(
            "previous_homework_id", sa.Integer(), sa.ForeignKey("homework.id", ondelete="SET NULL")
        ),
    ):
        op.add_column("homework", column)
    for name, condition in (
        ("homework_kind", "kind IN ('homework', 'assessment')"),
        ("assessment_mode", "assessment_mode IN ('home', 'lesson')"),
        ("homework_grade", "grade IS NULL OR grade BETWEEN 2 AND 5"),
    ):
        op.create_check_constraint(name, "homework", condition)
    for column in (
        sa.Column("lesson_id", sa.Integer(), sa.ForeignKey("lessons.id", ondelete="SET NULL")),
        sa.Column("kind", sa.String(16), nullable=False, server_default="other"),
        sa.Column("visibility", sa.String(16), nullable=False, server_default="family"),
        sa.Column("material_date", sa.Date()),
        sa.Column("source_key", sa.String(200)),
        sa.Column(
            "previous_material_id",
            sa.Integer(),
            sa.ForeignKey("subject_materials.id", ondelete="SET NULL"),
        ),
    ):
        op.add_column("subject_materials", column)
    op.create_unique_constraint(None, "subject_materials", ["source_key"])
    op.create_check_constraint(
        "material_visibility", "subject_materials", "visibility IN ('family', 'teacher')"
    )
    op.create_check_constraint(
        "material_kind",
        "subject_materials",
        "kind IN ('presentation', 'textbook', 'reference', 'audio', 'plan', 'other')",
    )

    op.create_table(
        "homework_reviews",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column(
            "homework_id",
            sa.Integer(),
            sa.ForeignKey("homework.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("actor_id", sa.Integer(), sa.ForeignKey("users.id", ondelete="SET NULL")),
        sa.Column("decision", sa.String(16), nullable=False),
        sa.Column("feedback", sa.Text(), nullable=False),
        sa.Column("grade", sa.Integer()),
        sa.Column("points", sa.String(64), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("homework_id", "version"),
        sa.CheckConstraint(
            "decision IN ('accepted', 'revision', 'reopened', 'cancelled', 'graded')",
            name="review_decision",
        ),
        sa.CheckConstraint("grade IS NULL OR grade BETWEEN 2 AND 5", name="review_grade"),
    )
    op.create_index("ix_homework_reviews_homework_id", "homework_reviews", ["homework_id"])
    op.create_table(
        "course_topics",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column(
            "course_id",
            sa.Integer(),
            sa.ForeignKey("courses.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("title", sa.String(200), nullable=False),
        sa.Column("description", sa.Text(), nullable=False),
        sa.Column("position", sa.Integer(), nullable=False),
        sa.Column("planned_date", sa.Date()),
        sa.Column("source_key", sa.String(200), unique=True),
        sa.Column("is_active", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_course_topics_course_id", "course_topics", ["course_id"])
    op.create_table(
        "lesson_outcomes",
        sa.Column(
            "lesson_id",
            sa.Integer(),
            sa.ForeignKey("lessons.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column("author_id", sa.Integer(), sa.ForeignKey("users.id", ondelete="SET NULL")),
        sa.Column("taught_on", sa.Date(), nullable=False),
        sa.Column("actual_topics", sa.Text(), nullable=False),
        sa.Column("observation", sa.Text(), nullable=False),
        sa.Column("next_step", sa.Text(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_table(
        "lesson_topics",
        sa.Column(
            "lesson_id",
            sa.Integer(),
            sa.ForeignKey("lesson_outcomes.lesson_id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column(
            "topic_id",
            sa.Integer(),
            sa.ForeignKey("course_topics.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column("coverage", sa.String(16), nullable=False),
        sa.CheckConstraint("coverage IN ('started', 'covered')", name="topic_coverage"),
    )
    # Backfill only recorded decisions; do not invent dates or reviewers.
    op.execute("""
        UPDATE homework h SET accepted_by_id = s.reviewed_by_id,
            accepted_at = s.reviewed_at, feedback = s.feedback
        FROM homework_submissions s
        WHERE s.id = (SELECT max(x.id) FROM homework_submissions x WHERE x.homework_id = h.id)
          AND h.status = 'checked' AND s.status = 'accepted'
    """)


def downgrade() -> None:
    # Operational rollback uses the previous application image with this additive schema.
    raise RuntimeError("Keep journal data: roll back the application image, not this schema.")
