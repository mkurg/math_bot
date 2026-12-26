"""School administration data. Learning history stays in the original topic tables."""

from __future__ import annotations

from datetime import date, datetime, time
from datetime import date as CalendarDate
from decimal import Decimal

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    Date,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    Numeric,
    String,
    Text,
    Time,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.database.base import Base, TimestampMixin


class StudentProfile(Base):
    __tablename__ = "student_profiles"

    student_id: Mapped[int] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE", deferrable=True, initially="DEFERRED"),
        primary_key=True,
    )
    name: Mapped[str] = mapped_column(String(128))
    timezone: Mapped[str] = mapped_column(String(64), default="Europe/Zurich")


class GuardianStudent(TimestampMixin, Base):
    __tablename__ = "guardian_students"

    guardian_id: Mapped[int] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE", deferrable=True, initially="DEFERRED"),
        primary_key=True,
    )
    student_id: Mapped[int] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE", deferrable=True, initially="DEFERRED"),
        primary_key=True,
    )


class TeacherScheduleAccess(Base):
    __tablename__ = "teacher_schedule_access"

    teacher_id: Mapped[int] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), primary_key=True
    )
    student_id: Mapped[int] = mapped_column(
        ForeignKey("student_profiles.student_id", ondelete="CASCADE"), primary_key=True
    )
    can_read_homework: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")


class Subject(Base):
    __tablename__ = "subjects"

    code: Mapped[str] = mapped_column(String(64), primary_key=True)
    name: Mapped[str] = mapped_column(String(128))


class StudentSubject(Base):
    __tablename__ = "student_subjects"

    id: Mapped[int] = mapped_column(primary_key=True)
    student_id: Mapped[int] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE", deferrable=True, initially="DEFERRED"),
        index=True,
    )
    subject_code: Mapped[str] = mapped_column(ForeignKey("subjects.code"))

    __table_args__ = (UniqueConstraint("student_id", "subject_code"),)


class SubjectModule(Base):
    __tablename__ = "subject_modules"

    subject_id: Mapped[int] = mapped_column(
        ForeignKey(
            "student_subjects.id", ondelete="CASCADE", deferrable=True, initially="DEFERRED"
        ),
        primary_key=True,
    )
    topic_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)


class Course(TimestampMixin, Base):
    __tablename__ = "courses"

    id: Mapped[int] = mapped_column(primary_key=True)
    subject_id: Mapped[int] = mapped_column(
        ForeignKey(
            "student_subjects.id", ondelete="CASCADE", deferrable=True, initially="DEFERRED"
        ),
        index=True,
    )
    teacher_name: Mapped[str] = mapped_column(String(128))
    teacher_user_id: Mapped[int | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), index=True
    )
    format: Mapped[str] = mapped_column(String(32), default="online")
    timezone: Mapped[str] = mapped_column(String(64), default="Europe/Zurich")
    notes: Mapped[str] = mapped_column(Text, default="")
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    planning_status: Mapped[str] = mapped_column(String(16), default="active")
    source_key: Mapped[str | None] = mapped_column(String(200), unique=True)

    __table_args__ = (
        CheckConstraint("planning_status IN ('active', 'proposed')", name="course_planning"),
    )


class ScheduleRule(TimestampMixin, Base):
    __tablename__ = "schedule_rules"

    id: Mapped[int] = mapped_column(primary_key=True)
    course_id: Mapped[int] = mapped_column(
        ForeignKey("courses.id", ondelete="CASCADE", deferrable=True, initially="DEFERRED"),
        index=True,
    )
    weekday: Mapped[int | None] = mapped_column(Integer)
    local_start: Mapped[time | None] = mapped_column(Time)
    duration_minutes: Mapped[int | None] = mapped_column(Integer)
    lesson_number: Mapped[int | None] = mapped_column(Integer)
    valid_from: Mapped[date] = mapped_column(Date)
    valid_until: Mapped[date | None] = mapped_column(Date)
    interval_weeks: Mapped[int] = mapped_column(Integer, default=1)
    certainty: Mapped[str] = mapped_column(String(16), default="confirmed")
    notes: Mapped[str] = mapped_column(Text, default="")
    source_key: Mapped[str | None] = mapped_column(String(200), unique=True)

    __table_args__ = (
        CheckConstraint("weekday IS NULL OR (weekday >= 0 AND weekday <= 6)", name="rule_weekday"),
        CheckConstraint("interval_weeks >= 1 AND interval_weeks <= 52", name="rule_interval"),
        CheckConstraint(
            "lesson_number IS NULL OR lesson_number BETWEEN 1 AND 20", name="rule_lesson_number"
        ),
        CheckConstraint(
            "duration_minutes IS NULL OR duration_minutes BETWEEN 1 AND 720", name="rule_duration"
        ),
        CheckConstraint("valid_until IS NULL OR valid_until >= valid_from", name="rule_dates"),
        CheckConstraint(
            "certainty IN ('confirmed', 'tentative', 'unscheduled')", name="rule_certainty"
        ),
    )


class Lesson(TimestampMixin, Base):
    __tablename__ = "lessons"

    id: Mapped[int] = mapped_column(primary_key=True)
    course_id: Mapped[int] = mapped_column(
        ForeignKey("courses.id", ondelete="CASCADE", deferrable=True, initially="DEFERRED"),
        index=True,
    )
    rule_id: Mapped[int | None] = mapped_column(
        ForeignKey("schedule_rules.id", ondelete="SET NULL")
    )
    original_date: Mapped[date | None] = mapped_column(Date)
    scheduled_date: Mapped[date] = mapped_column(Date, index=True)
    local_start: Mapped[time | None] = mapped_column(Time)
    duration_minutes: Mapped[int | None] = mapped_column(Integer)
    lesson_number: Mapped[int | None] = mapped_column(Integer)
    timezone: Mapped[str] = mapped_column(String(64))
    certainty: Mapped[str] = mapped_column(String(16), default="confirmed")
    status: Mapped[str] = mapped_column(String(16), default="planned")
    topic: Mapped[str] = mapped_column(Text, default="")
    notes: Mapped[str] = mapped_column(Text, default="")
    source_key: Mapped[str | None] = mapped_column(String(200), unique=True)
    start_prompt_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    followup_prompt_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    missed_reason: Mapped[str | None] = mapped_column(String(24))
    cancellation_reason: Mapped[str | None] = mapped_column(String(24))
    replaces_lesson_id: Mapped[int | None] = mapped_column(
        ForeignKey("lessons.id", ondelete="SET NULL"), unique=True
    )
    is_superseded: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")

    __table_args__ = (
        UniqueConstraint("rule_id", "original_date"),
        CheckConstraint(
            "status IN ('planned', 'completed', 'cancelled', 'missed', 'unknown')",
            name="lesson_status",
        ),
        CheckConstraint("certainty IN ('confirmed', 'tentative')", name="lesson_certainty"),
        CheckConstraint(
            "lesson_number IS NULL OR lesson_number BETWEEN 1 AND 20", name="lesson_number"
        ),
        CheckConstraint(
            "duration_minutes IS NULL OR duration_minutes BETWEEN 1 AND 720", name="lesson_duration"
        ),
    )


class LessonReport(TimestampMixin, Base):
    __tablename__ = "lesson_reports"

    id: Mapped[int] = mapped_column(primary_key=True)
    lesson_id: Mapped[int] = mapped_column(
        ForeignKey("lessons.id", ondelete="CASCADE", deferrable=True, initially="DEFERRED"),
        index=True,
    )
    actor_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    status: Mapped[str] = mapped_column(String(16))
    note: Mapped[str] = mapped_column(Text, default="")

    __table_args__ = (
        CheckConstraint(
            "status IN ('completed', 'cancelled', 'missed', 'unknown')", name="report_status"
        ),
    )


class Homework(TimestampMixin, Base):
    __tablename__ = "homework"

    id: Mapped[int] = mapped_column(primary_key=True)
    subject_id: Mapped[int] = mapped_column(
        ForeignKey(
            "student_subjects.id", ondelete="CASCADE", deferrable=True, initially="DEFERRED"
        ),
        index=True,
    )
    lesson_id: Mapped[int | None] = mapped_column(ForeignKey("lessons.id", ondelete="SET NULL"))
    course_id: Mapped[int | None] = mapped_column(
        ForeignKey("courses.id", ondelete="SET NULL", deferrable=True, initially="DEFERRED"),
        index=True,
    )
    author_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    title: Mapped[str] = mapped_column(String(200))
    description: Mapped[str] = mapped_column(Text, default="")
    teacher_notes: Mapped[str] = mapped_column(Text, default="")
    assigned_on: Mapped[date] = mapped_column(Date)
    due_date: Mapped[date | None] = mapped_column(Date)
    due_kind: Mapped[str] = mapped_column(String(16), default="date", server_default="date")
    due_lesson_id: Mapped[int | None] = mapped_column(
        ForeignKey("lessons.id", ondelete="SET NULL", deferrable=True, initially="DEFERRED"),
        index=True,
    )
    status: Mapped[str] = mapped_column(String(24), default="assigned")
    topic_id: Mapped[str | None] = mapped_column(String(64))
    source: Mapped[str] = mapped_column(String(200), default="")
    source_key: Mapped[str | None] = mapped_column(String(200), unique=True)
    kind: Mapped[str] = mapped_column(String(16), default="homework", server_default="homework")
    assessment_mode: Mapped[str] = mapped_column(String(16), default="home", server_default="home")
    assessment_topics: Mapped[str] = mapped_column(Text, default="", server_default="")
    grade: Mapped[int | None] = mapped_column(Integer)
    points: Mapped[str] = mapped_column(String(64), default="", server_default="")
    feedback: Mapped[str] = mapped_column(Text, default="", server_default="")
    accepted_by_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    accepted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    review_version: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    previous_homework_id: Mapped[int | None] = mapped_column(
        ForeignKey("homework.id", ondelete="SET NULL")
    )

    __table_args__ = (
        CheckConstraint("kind IN ('homework', 'assessment')", name="homework_kind"),
        CheckConstraint("assessment_mode IN ('home', 'lesson')", name="assessment_mode"),
        CheckConstraint("grade IS NULL OR grade BETWEEN 2 AND 5", name="homework_grade"),
        CheckConstraint(
            "status IN ('assigned', 'submitted', 'revision', 'checked', 'partial', 'cancelled')",
            name="homework_status",
        ),
        CheckConstraint(
            "due_kind IN ('date', 'none', 'lesson', 'next_lesson')", name="homework_due_kind"
        ),
    )


class HomeworkSubmission(TimestampMixin, Base):
    __tablename__ = "homework_submissions"

    id: Mapped[int] = mapped_column(primary_key=True)
    homework_id: Mapped[int] = mapped_column(
        ForeignKey("homework.id", ondelete="CASCADE", deferrable=True, initially="DEFERRED"),
        index=True,
    )
    author_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    text: Mapped[str] = mapped_column(Text, default="")
    status: Mapped[str] = mapped_column(String(24), default="pending")
    feedback: Mapped[str] = mapped_column(Text, default="")
    reviewed_by_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    reviewed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    __table_args__ = (
        CheckConstraint(
            "status IN ('pending', 'accepted', 'partial', 'revision')",
            name="submission_status",
        ),
    )


class HomeworkAttachment(TimestampMixin, Base):
    __tablename__ = "homework_attachments"

    id: Mapped[int] = mapped_column(primary_key=True)
    homework_id: Mapped[int] = mapped_column(
        ForeignKey("homework.id", ondelete="CASCADE", deferrable=True, initially="DEFERRED"),
        index=True,
    )
    submission_id: Mapped[int | None] = mapped_column(
        ForeignKey(
            "homework_submissions.id", ondelete="CASCADE", deferrable=True, initially="DEFERRED"
        )
    )
    file_id: Mapped[str] = mapped_column(String(512))
    kind: Mapped[str] = mapped_column(String(16))
    filename: Mapped[str] = mapped_column(String(256), default="")

    __table_args__ = (
        CheckConstraint(
            "kind IN ('photo','document','audio','video','voice','video_note','animation')",
            name="attachment_kind",
        ),
    )


class SubjectMaterial(TimestampMixin, Base):
    __tablename__ = "subject_materials"
    id: Mapped[int] = mapped_column(primary_key=True)
    subject_id: Mapped[int] = mapped_column(
        ForeignKey("student_subjects.id", ondelete="CASCADE"), index=True
    )
    course_id: Mapped[int | None] = mapped_column(
        ForeignKey("courses.id", ondelete="SET NULL"), index=True
    )
    author_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    title: Mapped[str] = mapped_column(String(200))
    description: Mapped[str] = mapped_column(Text, default="")
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, server_default="true")
    lesson_id: Mapped[int | None] = mapped_column(ForeignKey("lessons.id", ondelete="SET NULL"))
    kind: Mapped[str] = mapped_column(String(16), default="other", server_default="other")
    visibility: Mapped[str] = mapped_column(String(16), default="family", server_default="family")
    material_date: Mapped[date | None] = mapped_column(Date)
    source_key: Mapped[str | None] = mapped_column(String(200), unique=True)
    previous_material_id: Mapped[int | None] = mapped_column(
        ForeignKey("subject_materials.id", ondelete="SET NULL")
    )

    __table_args__ = (
        CheckConstraint(
            "visibility IN ('family', 'teacher', 'lesson_start')",
            name="material_visibility",
        ),
        CheckConstraint(
            "kind IN ('presentation', 'textbook', 'reference', 'audio', 'plan', 'other')",
            name="material_kind",
        ),
    )


class MaterialAttachment(TimestampMixin, Base):
    __tablename__ = "material_attachments"
    id: Mapped[int] = mapped_column(primary_key=True)
    material_id: Mapped[int] = mapped_column(
        ForeignKey("subject_materials.id", ondelete="CASCADE"), index=True
    )
    file_id: Mapped[str] = mapped_column(String(512))
    kind: Mapped[str] = mapped_column(String(16))
    filename: Mapped[str] = mapped_column(String(256), default="")
    __table_args__ = (
        CheckConstraint(
            "kind IN ('photo','document','audio','video','voice','video_note','animation')",
            name="material_attachment_kind",
        ),
    )


class HomeworkReview(TimestampMixin, Base):
    """Append-only teacher decisions, independent of student uploads."""

    __tablename__ = "homework_reviews"
    id: Mapped[int] = mapped_column(primary_key=True)
    homework_id: Mapped[int] = mapped_column(
        ForeignKey("homework.id", ondelete="CASCADE"), index=True
    )
    actor_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    decision: Mapped[str] = mapped_column(String(16))
    feedback: Mapped[str] = mapped_column(Text, default="")
    grade: Mapped[int | None] = mapped_column(Integer)
    points: Mapped[str] = mapped_column(String(64), default="")
    version: Mapped[int] = mapped_column(Integer)
    __table_args__ = (
        UniqueConstraint("homework_id", "version"),
        CheckConstraint(
            "decision IN ('accepted', 'partial', 'revision', 'reopened', 'cancelled', 'graded')",
            name="review_decision",
        ),
        CheckConstraint("grade IS NULL OR grade BETWEEN 2 AND 5", name="review_grade"),
    )


class CourseTopic(TimestampMixin, Base):
    __tablename__ = "course_topics"
    id: Mapped[int] = mapped_column(primary_key=True)
    course_id: Mapped[int] = mapped_column(ForeignKey("courses.id", ondelete="CASCADE"), index=True)
    title: Mapped[str] = mapped_column(String(200))
    description: Mapped[str] = mapped_column(Text, default="")
    position: Mapped[int] = mapped_column(Integer, default=0)
    planned_date: Mapped[date | None] = mapped_column(Date)
    source_key: Mapped[str | None] = mapped_column(String(200), unique=True)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, server_default="true")


class LessonOutcome(TimestampMixin, Base):
    __tablename__ = "lesson_outcomes"
    lesson_id: Mapped[int] = mapped_column(
        ForeignKey("lessons.id", ondelete="CASCADE"), primary_key=True
    )
    author_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    taught_on: Mapped[date] = mapped_column(Date)
    actual_topics: Mapped[str] = mapped_column(Text)
    observation: Mapped[str] = mapped_column(Text, default="")
    next_step: Mapped[str] = mapped_column(Text, default="")
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class LessonTopic(Base):
    __tablename__ = "lesson_topics"
    lesson_id: Mapped[int] = mapped_column(
        ForeignKey("lesson_outcomes.lesson_id", ondelete="CASCADE"), primary_key=True
    )
    topic_id: Mapped[int] = mapped_column(
        ForeignKey("course_topics.id", ondelete="CASCADE"), primary_key=True
    )
    coverage: Mapped[str] = mapped_column(String(16), default="started")
    __table_args__ = (CheckConstraint("coverage IN ('started', 'covered')", name="topic_coverage"),)


class SupervisionNote(TimestampMixin, Base):
    __tablename__ = "supervision_notes"

    id: Mapped[int] = mapped_column(primary_key=True)
    student_id: Mapped[int] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE", deferrable=True, initially="DEFERRED"),
        index=True,
    )
    author_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    date: Mapped[date] = mapped_column(Date)
    task: Mapped[str] = mapped_column(Text, default="")
    evidence: Mapped[str] = mapped_column(Text, default="")
    next_step: Mapped[str] = mapped_column(Text, default="")
    due_date: Mapped[CalendarDate | None] = mapped_column(Date)
    status: Mapped[str] = mapped_column(String(16), default="planned")
    kind: Mapped[str] = mapped_column(String(16), default="revision")
    visibility: Mapped[str] = mapped_column(String(16), default="family")
    source_key: Mapped[str | None] = mapped_column(String(200), unique=True)

    __table_args__ = (
        CheckConstraint("kind IN ('revision', 'task')", name="supervision_kind"),
        CheckConstraint(
            "visibility IN ('family', 'adults', 'teacher')", name="supervision_visibility"
        ),
        CheckConstraint(
            "status IN ('planned', 'unverified', 'checked')", name="supervision_status"
        ),
    )


class BillingAccount(TimestampMixin, Base):
    __tablename__ = "billing_accounts"

    id: Mapped[int] = mapped_column(primary_key=True)
    title: Mapped[str] = mapped_column(String(128))
    payer_id: Mapped[int | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), index=True
    )
    currency: Mapped[str] = mapped_column(String(3), default="EUR")
    notes: Mapped[str] = mapped_column(Text, default="")
    source_key: Mapped[str | None] = mapped_column(String(200), unique=True)


class AccountStudent(Base):
    __tablename__ = "account_students"

    account_id: Mapped[int] = mapped_column(
        ForeignKey(
            "billing_accounts.id", ondelete="CASCADE", deferrable=True, initially="DEFERRED"
        ),
        primary_key=True,
    )
    student_id: Mapped[int] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE", deferrable=True, initially="DEFERRED"),
        primary_key=True,
    )


class MonthlyPlan(TimestampMixin, Base):
    __tablename__ = "monthly_plans"

    id: Mapped[int] = mapped_column(primary_key=True)
    account_id: Mapped[int] = mapped_column(
        ForeignKey(
            "billing_accounts.id", ondelete="CASCADE", deferrable=True, initially="DEFERRED"
        ),
        index=True,
    )
    amount: Mapped[Decimal] = mapped_column(Numeric(12, 2))
    valid_from: Mapped[date] = mapped_column(Date)
    valid_until: Mapped[date | None] = mapped_column(Date)
    status: Mapped[str] = mapped_column(String(16), default="proposed")
    description: Mapped[str] = mapped_column(Text, default="")
    source_key: Mapped[str | None] = mapped_column(String(200), unique=True)

    __table_args__ = (
        CheckConstraint("amount >= 0", name="plan_amount"),
        CheckConstraint("status IN ('proposed', 'agreed', 'inactive')", name="plan_status"),
        CheckConstraint("valid_until IS NULL OR valid_until >= valid_from", name="plan_dates"),
    )


class BillingEntry(TimestampMixin, Base):
    __tablename__ = "billing_entries"

    id: Mapped[int] = mapped_column(primary_key=True)
    account_id: Mapped[int] = mapped_column(
        ForeignKey(
            "billing_accounts.id", ondelete="CASCADE", deferrable=True, initially="DEFERRED"
        ),
        index=True,
    )
    plan_id: Mapped[int | None] = mapped_column(ForeignKey("monthly_plans.id", ondelete="SET NULL"))
    period: Mapped[date | None] = mapped_column(Date)
    occurred_on: Mapped[date | None] = mapped_column(Date)
    kind: Mapped[str] = mapped_column(String(16))
    amount: Mapped[Decimal] = mapped_column(Numeric(12, 2))
    status: Mapped[str] = mapped_column(String(16), default="confirmed")
    description: Mapped[str] = mapped_column(Text)
    author_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    source_key: Mapped[str | None] = mapped_column(String(200), unique=True)

    __table_args__ = (
        Index(
            "uq_billing_account_period",
            "account_id",
            "period",
            unique=True,
            postgresql_where=(status != "void"),
        ),
        CheckConstraint("kind IN ('charge', 'payment')", name="entry_kind"),
        CheckConstraint("status IN ('confirmed', 'pending', 'void')", name="entry_status"),
        CheckConstraint("amount > 0", name="entry_amount"),
    )


class CrmEvent(TimestampMixin, Base):
    __tablename__ = "crm_events"

    id: Mapped[int] = mapped_column(primary_key=True)
    actor_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    student_id: Mapped[int | None] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE", deferrable=True, initially="DEFERRED"),
        index=True,
    )
    entity: Mapped[str] = mapped_column(String(32))
    entity_id: Mapped[int] = mapped_column(Integer)
    description: Mapped[str] = mapped_column(Text)

    __table_args__ = (Index("ix_crm_events_entity", "entity", "entity_id"),)


class CrmImport(TimestampMixin, Base):
    __tablename__ = "crm_imports"

    source_id: Mapped[str] = mapped_column(String(200), primary_key=True)
    sha256: Mapped[str] = mapped_column(String(64))
