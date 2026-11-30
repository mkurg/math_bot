"""add family school workspace without changing learning history

Revision ID: 20261104_0004
Revises: 20261018_0003
Create Date: 2026-11-04 10:45:05.727526
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "20261104_0004"
down_revision: str | None = "20261018_0003"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # Expand roles without rewriting any existing user or learning-history row.
    # The original migration applied the naming convention twice; metadata-created
    # installations use the shorter spelling. Support both without touching rows.
    op.execute("ALTER TABLE users DROP CONSTRAINT IF EXISTS ck_users_ck_users_valid_role")
    op.execute("ALTER TABLE users DROP CONSTRAINT IF EXISTS ck_users_valid_role")
    op.create_check_constraint(
        op.f("ck_users_valid_role"), "users", "role IN ('student', 'admin', 'parent')"
    )
    op.drop_constraint(op.f("uq_daily_deliveries_user_id"), "daily_deliveries", type_="unique")
    op.create_unique_constraint(
        op.f("uq_daily_deliveries_user_topic_date"),
        "daily_deliveries",
        ["user_id", "topic_id", "local_date"],
    )
    op.create_table(
        "crm_imports",
        sa.Column("source_id", sa.String(length=200), nullable=False),
        sa.Column("sha256", sa.String(length=64), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("source_id", name=op.f("pk_crm_imports")),
    )
    op.create_table(
        "subjects",
        sa.Column("code", sa.String(length=64), nullable=False),
        sa.Column("name", sa.String(length=128), nullable=False),
        sa.PrimaryKeyConstraint("code", name=op.f("pk_subjects")),
    )
    op.create_table(
        "billing_accounts",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("title", sa.String(length=128), nullable=False),
        sa.Column("payer_id", sa.Integer(), nullable=True),
        sa.Column("currency", sa.String(length=3), nullable=False),
        sa.Column("notes", sa.Text(), nullable=False),
        sa.Column("source_key", sa.String(length=200), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["payer_id"],
            ["users.id"],
            name=op.f("fk_billing_accounts_payer_id_users"),
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_billing_accounts")),
        sa.UniqueConstraint("source_key", name=op.f("uq_billing_accounts_source_key")),
    )
    op.create_index(
        op.f("ix_billing_accounts_payer_id"), "billing_accounts", ["payer_id"], unique=False
    )
    op.create_table(
        "crm_events",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("actor_id", sa.Integer(), nullable=True),
        sa.Column("student_id", sa.Integer(), nullable=True),
        sa.Column("entity", sa.String(length=32), nullable=False),
        sa.Column("entity_id", sa.Integer(), nullable=False),
        sa.Column("description", sa.Text(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["actor_id"],
            ["users.id"],
            name=op.f("fk_crm_events_actor_id_users"),
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["student_id"],
            ["users.id"],
            name=op.f("fk_crm_events_student_id_users"),
            ondelete="CASCADE",
            deferrable=True,
            initially="DEFERRED",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_crm_events")),
    )
    op.create_index("ix_crm_events_entity", "crm_events", ["entity", "entity_id"], unique=False)
    op.create_index(op.f("ix_crm_events_student_id"), "crm_events", ["student_id"], unique=False)
    op.create_table(
        "guardian_students",
        sa.Column("guardian_id", sa.Integer(), nullable=False),
        sa.Column("student_id", sa.Integer(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["guardian_id"],
            ["users.id"],
            name=op.f("fk_guardian_students_guardian_id_users"),
            ondelete="CASCADE",
            deferrable=True,
            initially="DEFERRED",
        ),
        sa.ForeignKeyConstraint(
            ["student_id"],
            ["users.id"],
            name=op.f("fk_guardian_students_student_id_users"),
            ondelete="CASCADE",
            deferrable=True,
            initially="DEFERRED",
        ),
        sa.PrimaryKeyConstraint("guardian_id", "student_id", name=op.f("pk_guardian_students")),
    )
    op.create_table(
        "student_profiles",
        sa.Column("student_id", sa.Integer(), nullable=False),
        sa.Column("name", sa.String(length=128), nullable=False),
        sa.Column("timezone", sa.String(length=64), nullable=False),
        sa.ForeignKeyConstraint(
            ["student_id"],
            ["users.id"],
            name=op.f("fk_student_profiles_student_id_users"),
            ondelete="CASCADE",
            deferrable=True,
            initially="DEFERRED",
        ),
        sa.PrimaryKeyConstraint("student_id", name=op.f("pk_student_profiles")),
    )
    op.create_table(
        "student_subjects",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("student_id", sa.Integer(), nullable=False),
        sa.Column("subject_code", sa.String(length=64), nullable=False),
        sa.ForeignKeyConstraint(
            ["student_id"],
            ["users.id"],
            name=op.f("fk_student_subjects_student_id_users"),
            ondelete="CASCADE",
            deferrable=True,
            initially="DEFERRED",
        ),
        sa.ForeignKeyConstraint(
            ["subject_code"],
            ["subjects.code"],
            name=op.f("fk_student_subjects_subject_code_subjects"),
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_student_subjects")),
        sa.UniqueConstraint(
            "student_id", "subject_code", name=op.f("uq_student_subjects_student_id")
        ),
    )
    op.create_index(
        op.f("ix_student_subjects_student_id"), "student_subjects", ["student_id"], unique=False
    )
    op.create_table(
        "supervision_notes",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("student_id", sa.Integer(), nullable=False),
        sa.Column("author_id", sa.Integer(), nullable=True),
        sa.Column("date", sa.Date(), nullable=False),
        sa.Column("task", sa.Text(), nullable=False),
        sa.Column("evidence", sa.Text(), nullable=False),
        sa.Column("next_step", sa.Text(), nullable=False),
        sa.Column("due_date", sa.Date(), nullable=True),
        sa.Column("status", sa.String(length=16), nullable=False),
        sa.Column("kind", sa.String(length=16), nullable=False),
        sa.Column("visibility", sa.String(length=16), nullable=False),
        sa.Column("source_key", sa.String(length=200), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "kind IN ('revision', 'task')", name=op.f("ck_supervision_notes_supervision_kind")
        ),
        sa.CheckConstraint(
            "status IN ('planned', 'unverified', 'checked')",
            name=op.f("ck_supervision_notes_supervision_status"),
        ),
        sa.CheckConstraint(
            "visibility IN ('family', 'adults', 'teacher')",
            name=op.f("ck_supervision_notes_supervision_visibility"),
        ),
        sa.ForeignKeyConstraint(
            ["author_id"],
            ["users.id"],
            name=op.f("fk_supervision_notes_author_id_users"),
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["student_id"],
            ["users.id"],
            name=op.f("fk_supervision_notes_student_id_users"),
            ondelete="CASCADE",
            deferrable=True,
            initially="DEFERRED",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_supervision_notes")),
        sa.UniqueConstraint("source_key", name=op.f("uq_supervision_notes_source_key")),
    )
    op.create_index(
        op.f("ix_supervision_notes_student_id"), "supervision_notes", ["student_id"], unique=False
    )
    op.create_table(
        "account_students",
        sa.Column("account_id", sa.Integer(), nullable=False),
        sa.Column("student_id", sa.Integer(), nullable=False),
        sa.ForeignKeyConstraint(
            ["account_id"],
            ["billing_accounts.id"],
            name=op.f("fk_account_students_account_id_billing_accounts"),
            ondelete="CASCADE",
            deferrable=True,
            initially="DEFERRED",
        ),
        sa.ForeignKeyConstraint(
            ["student_id"],
            ["users.id"],
            name=op.f("fk_account_students_student_id_users"),
            ondelete="CASCADE",
            deferrable=True,
            initially="DEFERRED",
        ),
        sa.PrimaryKeyConstraint("account_id", "student_id", name=op.f("pk_account_students")),
    )
    op.create_table(
        "courses",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("subject_id", sa.Integer(), nullable=False),
        sa.Column("teacher_name", sa.String(length=128), nullable=False),
        sa.Column("teacher_user_id", sa.Integer(), nullable=True),
        sa.Column("format", sa.String(length=32), nullable=False),
        sa.Column("timezone", sa.String(length=64), nullable=False),
        sa.Column("notes", sa.Text(), nullable=False),
        sa.Column("is_active", sa.Boolean(), nullable=False),
        sa.Column("planning_status", sa.String(length=16), nullable=False),
        sa.Column("source_key", sa.String(length=200), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "planning_status IN ('active', 'proposed')", name=op.f("ck_courses_course_planning")
        ),
        sa.ForeignKeyConstraint(
            ["subject_id"],
            ["student_subjects.id"],
            name=op.f("fk_courses_subject_id_student_subjects"),
            ondelete="CASCADE",
            deferrable=True,
            initially="DEFERRED",
        ),
        sa.ForeignKeyConstraint(
            ["teacher_user_id"],
            ["users.id"],
            name=op.f("fk_courses_teacher_user_id_users"),
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_courses")),
        sa.UniqueConstraint("source_key", name=op.f("uq_courses_source_key")),
    )
    op.create_index(op.f("ix_courses_subject_id"), "courses", ["subject_id"], unique=False)
    op.create_table(
        "monthly_plans",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("account_id", sa.Integer(), nullable=False),
        sa.Column("amount", sa.Numeric(precision=12, scale=2), nullable=False),
        sa.Column("valid_from", sa.Date(), nullable=False),
        sa.Column("valid_until", sa.Date(), nullable=True),
        sa.Column("status", sa.String(length=16), nullable=False),
        sa.Column("description", sa.Text(), nullable=False),
        sa.Column("source_key", sa.String(length=200), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "status IN ('proposed', 'agreed', 'inactive')",
            name=op.f("ck_monthly_plans_plan_status"),
        ),
        sa.CheckConstraint("amount >= 0", name=op.f("ck_monthly_plans_plan_amount")),
        sa.CheckConstraint(
            "valid_until IS NULL OR valid_until >= valid_from",
            name=op.f("ck_monthly_plans_plan_dates"),
        ),
        sa.ForeignKeyConstraint(
            ["account_id"],
            ["billing_accounts.id"],
            name=op.f("fk_monthly_plans_account_id_billing_accounts"),
            ondelete="CASCADE",
            deferrable=True,
            initially="DEFERRED",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_monthly_plans")),
        sa.UniqueConstraint("source_key", name=op.f("uq_monthly_plans_source_key")),
    )
    op.create_index(
        op.f("ix_monthly_plans_account_id"), "monthly_plans", ["account_id"], unique=False
    )
    op.create_table(
        "subject_modules",
        sa.Column("subject_id", sa.Integer(), nullable=False),
        sa.Column("topic_id", sa.String(length=64), nullable=False),
        sa.Column("enabled", sa.Boolean(), nullable=False),
        sa.ForeignKeyConstraint(
            ["subject_id"],
            ["student_subjects.id"],
            name=op.f("fk_subject_modules_subject_id_student_subjects"),
            ondelete="CASCADE",
            deferrable=True,
            initially="DEFERRED",
        ),
        sa.PrimaryKeyConstraint("subject_id", "topic_id", name=op.f("pk_subject_modules")),
    )
    op.create_table(
        "billing_entries",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("account_id", sa.Integer(), nullable=False),
        sa.Column("plan_id", sa.Integer(), nullable=True),
        sa.Column("period", sa.Date(), nullable=True),
        sa.Column("occurred_on", sa.Date(), nullable=True),
        sa.Column("kind", sa.String(length=16), nullable=False),
        sa.Column("amount", sa.Numeric(precision=12, scale=2), nullable=False),
        sa.Column("status", sa.String(length=16), nullable=False),
        sa.Column("description", sa.Text(), nullable=False),
        sa.Column("author_id", sa.Integer(), nullable=True),
        sa.Column("source_key", sa.String(length=200), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "kind IN ('charge', 'payment')", name=op.f("ck_billing_entries_entry_kind")
        ),
        sa.CheckConstraint(
            "status IN ('confirmed', 'pending', 'void')",
            name=op.f("ck_billing_entries_entry_status"),
        ),
        sa.CheckConstraint("amount > 0", name=op.f("ck_billing_entries_entry_amount")),
        sa.ForeignKeyConstraint(
            ["account_id"],
            ["billing_accounts.id"],
            name=op.f("fk_billing_entries_account_id_billing_accounts"),
            ondelete="CASCADE",
            deferrable=True,
            initially="DEFERRED",
        ),
        sa.ForeignKeyConstraint(
            ["author_id"],
            ["users.id"],
            name=op.f("fk_billing_entries_author_id_users"),
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["plan_id"],
            ["monthly_plans.id"],
            name=op.f("fk_billing_entries_plan_id_monthly_plans"),
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_billing_entries")),
        sa.UniqueConstraint("source_key", name=op.f("uq_billing_entries_source_key")),
    )
    op.create_index(
        op.f("ix_billing_entries_account_id"), "billing_entries", ["account_id"], unique=False
    )
    op.create_index(
        "uq_billing_account_period",
        "billing_entries",
        ["account_id", "period"],
        unique=True,
        postgresql_where=sa.text("status != 'void'"),
    )
    op.create_table(
        "schedule_rules",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("course_id", sa.Integer(), nullable=False),
        sa.Column("weekday", sa.Integer(), nullable=True),
        sa.Column("local_start", sa.Time(), nullable=True),
        sa.Column("duration_minutes", sa.Integer(), nullable=True),
        sa.Column("valid_from", sa.Date(), nullable=False),
        sa.Column("valid_until", sa.Date(), nullable=True),
        sa.Column("interval_weeks", sa.Integer(), nullable=False),
        sa.Column("certainty", sa.String(length=16), nullable=False),
        sa.Column("notes", sa.Text(), nullable=False),
        sa.Column("source_key", sa.String(length=200), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "certainty IN ('confirmed', 'tentative', 'unscheduled')",
            name=op.f("ck_schedule_rules_rule_certainty"),
        ),
        sa.CheckConstraint(
            "duration_minutes IS NULL OR duration_minutes BETWEEN 1 AND 720",
            name=op.f("ck_schedule_rules_rule_duration"),
        ),
        sa.CheckConstraint(
            "interval_weeks >= 1 AND interval_weeks <= 52",
            name=op.f("ck_schedule_rules_rule_interval"),
        ),
        sa.CheckConstraint(
            "valid_until IS NULL OR valid_until >= valid_from",
            name=op.f("ck_schedule_rules_rule_dates"),
        ),
        sa.CheckConstraint(
            "weekday IS NULL OR (weekday >= 0 AND weekday <= 6)",
            name=op.f("ck_schedule_rules_rule_weekday"),
        ),
        sa.ForeignKeyConstraint(
            ["course_id"],
            ["courses.id"],
            name=op.f("fk_schedule_rules_course_id_courses"),
            ondelete="CASCADE",
            deferrable=True,
            initially="DEFERRED",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_schedule_rules")),
        sa.UniqueConstraint("source_key", name=op.f("uq_schedule_rules_source_key")),
    )
    op.create_index(
        op.f("ix_schedule_rules_course_id"), "schedule_rules", ["course_id"], unique=False
    )
    op.create_table(
        "lessons",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("course_id", sa.Integer(), nullable=False),
        sa.Column("rule_id", sa.Integer(), nullable=True),
        sa.Column("original_date", sa.Date(), nullable=True),
        sa.Column("scheduled_date", sa.Date(), nullable=False),
        sa.Column("local_start", sa.Time(), nullable=True),
        sa.Column("duration_minutes", sa.Integer(), nullable=True),
        sa.Column("timezone", sa.String(length=64), nullable=False),
        sa.Column("certainty", sa.String(length=16), nullable=False),
        sa.Column("status", sa.String(length=16), nullable=False),
        sa.Column("topic", sa.Text(), nullable=False),
        sa.Column("notes", sa.Text(), nullable=False),
        sa.Column("source_key", sa.String(length=200), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "certainty IN ('confirmed', 'tentative')", name=op.f("ck_lessons_lesson_certainty")
        ),
        sa.CheckConstraint(
            "status IN ('planned', 'completed', 'cancelled', 'missed', 'unknown')",
            name=op.f("ck_lessons_lesson_status"),
        ),
        sa.CheckConstraint(
            "duration_minutes IS NULL OR duration_minutes BETWEEN 1 AND 720",
            name=op.f("ck_lessons_lesson_duration"),
        ),
        sa.ForeignKeyConstraint(
            ["course_id"],
            ["courses.id"],
            name=op.f("fk_lessons_course_id_courses"),
            ondelete="CASCADE",
            deferrable=True,
            initially="DEFERRED",
        ),
        sa.ForeignKeyConstraint(
            ["rule_id"],
            ["schedule_rules.id"],
            name=op.f("fk_lessons_rule_id_schedule_rules"),
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_lessons")),
        sa.UniqueConstraint("rule_id", "original_date", name=op.f("uq_lessons_rule_id")),
        sa.UniqueConstraint("source_key", name=op.f("uq_lessons_source_key")),
    )
    op.create_index(op.f("ix_lessons_course_id"), "lessons", ["course_id"], unique=False)
    op.create_index(op.f("ix_lessons_scheduled_date"), "lessons", ["scheduled_date"], unique=False)
    op.create_table(
        "homework",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("subject_id", sa.Integer(), nullable=False),
        sa.Column("lesson_id", sa.Integer(), nullable=True),
        sa.Column("author_id", sa.Integer(), nullable=True),
        sa.Column("title", sa.String(length=200), nullable=False),
        sa.Column("description", sa.Text(), nullable=False),
        sa.Column("teacher_notes", sa.Text(), nullable=False),
        sa.Column("assigned_on", sa.Date(), nullable=False),
        sa.Column("due_date", sa.Date(), nullable=True),
        sa.Column("status", sa.String(length=24), nullable=False),
        sa.Column("topic_id", sa.String(length=64), nullable=True),
        sa.Column("source", sa.String(length=200), nullable=False),
        sa.Column("source_key", sa.String(length=200), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "status IN ('assigned', 'submitted', 'revision', 'checked', 'cancelled')",
            name=op.f("ck_homework_homework_status"),
        ),
        sa.ForeignKeyConstraint(
            ["author_id"],
            ["users.id"],
            name=op.f("fk_homework_author_id_users"),
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["lesson_id"],
            ["lessons.id"],
            name=op.f("fk_homework_lesson_id_lessons"),
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["subject_id"],
            ["student_subjects.id"],
            name=op.f("fk_homework_subject_id_student_subjects"),
            ondelete="CASCADE",
            deferrable=True,
            initially="DEFERRED",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_homework")),
        sa.UniqueConstraint("source_key", name=op.f("uq_homework_source_key")),
    )
    op.create_index(op.f("ix_homework_subject_id"), "homework", ["subject_id"], unique=False)
    op.create_table(
        "lesson_reports",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("lesson_id", sa.Integer(), nullable=False),
        sa.Column("actor_id", sa.Integer(), nullable=True),
        sa.Column("status", sa.String(length=16), nullable=False),
        sa.Column("note", sa.Text(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "status IN ('completed', 'cancelled', 'missed', 'unknown')",
            name=op.f("ck_lesson_reports_report_status"),
        ),
        sa.ForeignKeyConstraint(
            ["actor_id"],
            ["users.id"],
            name=op.f("fk_lesson_reports_actor_id_users"),
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["lesson_id"],
            ["lessons.id"],
            name=op.f("fk_lesson_reports_lesson_id_lessons"),
            ondelete="CASCADE",
            deferrable=True,
            initially="DEFERRED",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_lesson_reports")),
    )
    op.create_index(
        op.f("ix_lesson_reports_lesson_id"), "lesson_reports", ["lesson_id"], unique=False
    )
    op.create_table(
        "homework_submissions",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("homework_id", sa.Integer(), nullable=False),
        sa.Column("author_id", sa.Integer(), nullable=True),
        sa.Column("text", sa.Text(), nullable=False),
        sa.Column("status", sa.String(length=24), nullable=False),
        sa.Column("feedback", sa.Text(), nullable=False),
        sa.Column("reviewed_by_id", sa.Integer(), nullable=True),
        sa.Column("reviewed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "status IN ('pending', 'accepted', 'revision')",
            name=op.f("ck_homework_submissions_submission_status"),
        ),
        sa.ForeignKeyConstraint(
            ["author_id"],
            ["users.id"],
            name=op.f("fk_homework_submissions_author_id_users"),
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["homework_id"],
            ["homework.id"],
            name=op.f("fk_homework_submissions_homework_id_homework"),
            ondelete="CASCADE",
            deferrable=True,
            initially="DEFERRED",
        ),
        sa.ForeignKeyConstraint(
            ["reviewed_by_id"],
            ["users.id"],
            name=op.f("fk_homework_submissions_reviewed_by_id_users"),
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_homework_submissions")),
    )
    op.create_index(
        op.f("ix_homework_submissions_homework_id"),
        "homework_submissions",
        ["homework_id"],
        unique=False,
    )
    op.create_table(
        "homework_attachments",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("homework_id", sa.Integer(), nullable=False),
        sa.Column("submission_id", sa.Integer(), nullable=True),
        sa.Column("file_id", sa.String(length=512), nullable=False),
        sa.Column("kind", sa.String(length=16), nullable=False),
        sa.Column("filename", sa.String(length=256), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "kind IN ('photo', 'document')", name=op.f("ck_homework_attachments_attachment_kind")
        ),
        sa.ForeignKeyConstraint(
            ["homework_id"],
            ["homework.id"],
            name=op.f("fk_homework_attachments_homework_id_homework"),
            ondelete="CASCADE",
            deferrable=True,
            initially="DEFERRED",
        ),
        sa.ForeignKeyConstraint(
            ["submission_id"],
            ["homework_submissions.id"],
            name=op.f("fk_homework_attachments_submission_id_homework_submissions"),
            ondelete="CASCADE",
            deferrable=True,
            initially="DEFERRED",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_homework_attachments")),
    )
    op.create_index(
        op.f("ix_homework_attachments_homework_id"),
        "homework_attachments",
        ["homework_id"],
        unique=False,
    )
    op.create_index(
        "ix_attempts_user_topic_created",
        "attempts",
        ["user_id", "topic_id", "created_at"],
        unique=False,
    )
    op.create_index(
        "ix_sessions_user_topic_completed",
        "practice_sessions",
        ["user_id", "topic_id", "completed_at"],
        unique=False,
    )
    op.create_index("ix_questions_user_topic", "questions", ["user_id", "topic_id"], unique=False)
    # ### end Alembic commands ###


def downgrade() -> None:
    if (
        op.get_bind()
        .execute(sa.text("SELECT EXISTS(SELECT 1 FROM users WHERE role = 'parent')"))
        .scalar()
    ):
        raise RuntimeError(
            "Parent accounts exist; keep the additive schema when rolling back the application."
        )
    op.drop_index("ix_questions_user_topic", table_name="questions")
    op.drop_index("ix_sessions_user_topic_completed", table_name="practice_sessions")
    op.drop_index("ix_attempts_user_topic_created", table_name="attempts")
    op.drop_index(op.f("ix_homework_attachments_homework_id"), table_name="homework_attachments")
    op.drop_table("homework_attachments")
    op.drop_index(op.f("ix_homework_submissions_homework_id"), table_name="homework_submissions")
    op.drop_table("homework_submissions")
    op.drop_index(op.f("ix_lesson_reports_lesson_id"), table_name="lesson_reports")
    op.drop_table("lesson_reports")
    op.drop_index(op.f("ix_homework_subject_id"), table_name="homework")
    op.drop_table("homework")
    op.drop_index(op.f("ix_lessons_scheduled_date"), table_name="lessons")
    op.drop_index(op.f("ix_lessons_course_id"), table_name="lessons")
    op.drop_table("lessons")
    op.drop_index(op.f("ix_schedule_rules_course_id"), table_name="schedule_rules")
    op.drop_table("schedule_rules")
    op.drop_index(
        "uq_billing_account_period",
        table_name="billing_entries",
        postgresql_where=sa.text("status != 'void'"),
    )
    op.drop_index(op.f("ix_billing_entries_account_id"), table_name="billing_entries")
    op.drop_table("billing_entries")
    op.drop_table("subject_modules")
    op.drop_index(op.f("ix_monthly_plans_account_id"), table_name="monthly_plans")
    op.drop_table("monthly_plans")
    op.drop_index(op.f("ix_courses_subject_id"), table_name="courses")
    op.drop_table("courses")
    op.drop_table("account_students")
    op.drop_index(op.f("ix_supervision_notes_student_id"), table_name="supervision_notes")
    op.drop_table("supervision_notes")
    op.drop_index(op.f("ix_student_subjects_student_id"), table_name="student_subjects")
    op.drop_table("student_subjects")
    op.drop_table("student_profiles")
    op.drop_table("guardian_students")
    op.drop_index(op.f("ix_crm_events_student_id"), table_name="crm_events")
    op.drop_index("ix_crm_events_entity", table_name="crm_events")
    op.drop_table("crm_events")
    op.drop_index(op.f("ix_billing_accounts_payer_id"), table_name="billing_accounts")
    op.drop_table("billing_accounts")
    op.drop_table("subjects")
    op.drop_table("crm_imports")
    op.drop_constraint(op.f("ck_users_valid_role"), "users", type_="check")
    op.create_check_constraint(op.f("ck_users_valid_role"), "users", "role IN ('student', 'admin')")
    op.drop_constraint(
        op.f("uq_daily_deliveries_user_topic_date"), "daily_deliveries", type_="unique"
    )
    op.create_unique_constraint(
        op.f("uq_daily_deliveries_user_id"), "daily_deliveries", ["user_id", "local_date"]
    )
