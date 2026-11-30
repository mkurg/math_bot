"""Validated, transactional import of supplied school records; never executes document text."""

from __future__ import annotations

import hashlib
from datetime import date, time
from datetime import date as CalendarDate
from decimal import Decimal
from typing import Literal
from zoneinfo import ZoneInfo

from pydantic import BaseModel, ConfigDict, Field, field_validator
from sqlalchemy import delete, select, text
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import Settings
from app.database.crm_models import (
    AccountStudent,
    BillingAccount,
    BillingEntry,
    Course,
    CrmImport,
    GuardianStudent,
    Homework,
    Lesson,
    MonthlyPlan,
    ScheduleRule,
    StudentProfile,
    StudentSubject,
    SubjectModule,
    SupervisionNote,
)
from app.database.models import StudentSettings, User
from app.services import crm
from app.services.users import create_student


class Record(BaseModel):
    model_config = ConfigDict(extra="forbid")


class ModuleSpec(Record):
    subject: str
    modules: list[str] = Field(default_factory=list)


class PersonSpec(Record):
    telegram_id: int = Field(gt=0, lt=2**53)
    role: Literal["student", "parent"]
    name: str = Field(min_length=1, max_length=128)
    timezone: str = "Europe/Podgorica"
    subjects: list[ModuleSpec] = Field(default_factory=list)

    @field_validator("timezone")
    @classmethod
    def check_timezone(cls, value: str) -> str:
        ZoneInfo(value)
        return value


class GuardianSpec(Record):
    parent: int
    student: int


class RuleSpec(Record):
    key: str
    weekday: int | None = Field(default=None, ge=0, le=6)
    local_start: time | None = None
    duration_minutes: int | None = Field(default=None, ge=1, le=720)
    valid_from: date
    valid_until: date | None = None
    interval_weeks: int = Field(default=1, ge=1, le=52)
    certainty: Literal["confirmed", "tentative", "unscheduled"] = "confirmed"
    notes: str = ""


class LessonSpec(Record):
    key: str
    rule_key: str | None = None
    date: date
    local_start: time | None = None
    status: Literal["planned", "completed", "cancelled", "missed", "unknown"] = "planned"
    certainty: Literal["confirmed", "tentative"] = "confirmed"
    topic: str = ""
    notes: str = ""


class CourseSpec(Record):
    key: str
    student: int
    subject: str
    teacher: str = Field(min_length=1, max_length=128)
    own: bool = False
    planning_status: Literal["active", "proposed"] = "active"
    format: Literal["online", "offline", "unknown"] = "online"
    timezone: str = "Europe/Podgorica"
    notes: str = ""
    rules: list[RuleSpec] = Field(default_factory=list)
    lessons: list[LessonSpec] = Field(default_factory=list)

    @field_validator("timezone")
    @classmethod
    def check_timezone(cls, value: str) -> str:
        ZoneInfo(value)
        return value


class HomeworkSpec(Record):
    key: str
    student: int
    subject: str
    title: str = Field(min_length=1, max_length=200)
    description: str
    teacher_notes: str = ""
    assigned_on: date
    due_date: date | None = None
    source: str = ""


class NoteSpec(Record):
    key: str
    student: int
    date: date
    task: str
    next_step: str = ""
    due_date: CalendarDate | None = None
    kind: Literal["revision", "task"] = "revision"
    visibility: Literal["family", "adults", "teacher"] = "family"


class PlanSpec(Record):
    key: str
    amount: Decimal = Field(gt=0, max_digits=12, decimal_places=2)
    valid_from: date
    status: Literal["agreed", "proposed"]
    description: str


class EntrySpec(Record):
    key: str
    amount: Decimal = Field(gt=0, max_digits=12, decimal_places=2)
    occurred_on: date | None = None
    kind: Literal["charge", "payment"]
    status: Literal["confirmed", "pending"] = "confirmed"
    description: str


class AccountSpec(Record):
    key: str
    title: str = Field(min_length=1, max_length=128)
    parent: int
    students: list[int]
    notes: str = ""
    plans: list[PlanSpec] = Field(default_factory=list)
    entries: list[EntrySpec] = Field(default_factory=list)


class CrmBundle(Record):
    source_id: str = Field(min_length=1, max_length=100)
    people: list[PersonSpec]
    guardians: list[GuardianSpec] = Field(default_factory=list)
    courses: list[CourseSpec] = Field(default_factory=list)
    homework: list[HomeworkSpec] = Field(default_factory=list)
    notes: list[NoteSpec] = Field(default_factory=list)
    accounts: list[AccountSpec] = Field(default_factory=list)


async def import_bundle(session: AsyncSession, settings: Settings, bundle: CrmBundle) -> bool:
    """Caller owns the transaction. A duplicate import is a no-op, including manual edits."""
    fingerprint = hashlib.sha256(bundle.model_dump_json().encode()).hexdigest()
    await session.execute(
        text("SELECT pg_advisory_xact_lock(hashtext(:source))"), {"source": bundle.source_id}
    )
    previous = await session.get(CrmImport, bundle.source_id)
    if previous:
        if previous.sha256 != fingerprint:
            raise ValueError(
                "Этот источник уже импортирован с другими данными. Нужен новый source_id."
            )
        return False
    admin = await session.scalar(
        select(User).where(User.telegram_user_id == settings.admin_telegram_id)
    )
    if admin is None or admin.role != "admin":
        raise ValueError("Сначала создайте учителя.")
    await crm.bootstrap_workspaces(session, settings.default_timezone)
    users: dict[int, User] = {}
    if len({person.telegram_id for person in bundle.people}) != len(bundle.people):
        raise ValueError("Повторяющийся Telegram ID в источнике.")
    for spec in bundle.people:
        user = await session.scalar(select(User).where(User.telegram_user_id == spec.telegram_id))
        if user and user.role == "admin":
            raise ValueError("Импорт не может менять роль учителя.")
        if user is None:
            if spec.role == "student":
                user = await create_student(
                    session,
                    telegram_user_id=spec.telegram_id,
                    telegram_chat_id=spec.telegram_id,
                    first_name=spec.name,
                    username=None,
                )
                student_settings = await session.get(StudentSettings, user.id)
                assert student_settings
                student_settings.reminders_enabled = False
            else:
                user = User(
                    telegram_user_id=spec.telegram_id,
                    telegram_chat_id=spec.telegram_id,
                    role="parent",
                    display_name=spec.name,
                    selected_topic_id=settings.default_topic_id,
                )
                session.add(user)
                await session.flush()
        elif user.role != spec.role:
            raise ValueError(
                "Существующий аккаунт имеет другую роль; автоматическое изменение запрещено."
            )
        users[spec.telegram_id] = user
        if spec.role == "student":
            await crm.ensure_student_workspace(session, user, spec.timezone)
            profile = await session.get(StudentProfile, user.id)
            assert profile
            profile.name, profile.timezone = spec.name, spec.timezone
            for access in spec.subjects:
                ss = await crm.ensure_subject(session, user.id, access.subject)
                for topic_id in access.modules:
                    if topic_id not in settings.enabled_topics:
                        raise ValueError(f"Учебный модуль не включён: {topic_id}")
                    other_subjects = select(StudentSubject.id).where(
                        StudentSubject.student_id == user.id, StudentSubject.id != ss.id
                    )
                    # Move navigation links; original mastery and attempts are never touched.
                    await session.execute(
                        delete(SubjectModule).where(
                            SubjectModule.subject_id.in_(other_subjects),
                            SubjectModule.topic_id == topic_id,
                        )
                    )
                    await session.execute(
                        insert(SubjectModule)
                        .values(subject_id=ss.id, topic_id=topic_id)
                        .on_conflict_do_nothing()
                    )
            # Hide empty automatic folders left after moving Python into Informatics.
            await session.execute(
                delete(StudentSubject).where(
                    StudentSubject.student_id == user.id,
                    ~select(SubjectModule.topic_id)
                    .where(SubjectModule.subject_id == StudentSubject.id)
                    .exists(),
                    ~select(Course.id).where(Course.subject_id == StudentSubject.id).exists(),
                    ~select(Homework.id).where(Homework.subject_id == StudentSubject.id).exists(),
                    StudentSubject.subject_code.in_(("math", "programming")),
                )
            )
    for link in bundle.guardians:
        parent, student = users[link.parent], users[link.student]
        if parent.role != "parent" or student.role != "student":
            raise ValueError("Некорректная связь родителя с ребёнком.")
        await session.execute(
            insert(GuardianStudent)
            .values(guardian_id=parent.id, student_id=student.id)
            .on_conflict_do_nothing()
        )

    def key(value: str) -> str:
        result = bundle.source_id + ":" + value
        if len(result) > 200:
            raise ValueError("Слишком длинный ключ записи.")
        return result

    for spec_course in bundle.courses:
        user = users[spec_course.student]
        ss = await crm.ensure_subject(session, user.id, spec_course.subject)
        course = Course(
            subject_id=ss.id,
            teacher_name=spec_course.teacher,
            teacher_user_id=admin.id if spec_course.own else None,
            format=spec_course.format,
            timezone=spec_course.timezone,
            notes=spec_course.notes,
            planning_status=spec_course.planning_status,
            source_key=key(spec_course.key),
        )
        session.add(course)
        await session.flush()
        rules: dict[str, ScheduleRule] = {}
        for spec_rule in spec_course.rules:
            if spec_rule.valid_until and spec_rule.valid_until < spec_rule.valid_from:
                raise ValueError("Некорректный срок действия расписания.")
            rule = ScheduleRule(
                course_id=course.id,
                source_key=key(spec_rule.key),
                **spec_rule.model_dump(exclude={"key"}),
            )
            session.add(rule)
            await session.flush()
            rules[spec_rule.key] = rule
        for spec_lesson in spec_course.lessons:
            crm.validate_local_time(spec_lesson.date, spec_lesson.local_start, course.timezone)
            linked_rule = rules[spec_lesson.rule_key] if spec_lesson.rule_key else None
            if linked_rule and spec_lesson.date not in crm.rule_dates(
                linked_rule, spec_lesson.date, spec_lesson.date
            ):
                raise ValueError(
                    "Разовое исключение нельзя привязать к другому дню постоянного расписания."
                )
            session.add(
                Lesson(
                    course_id=course.id,
                    rule_id=linked_rule.id if linked_rule else None,
                    original_date=spec_lesson.date if linked_rule else None,
                    scheduled_date=spec_lesson.date,
                    local_start=spec_lesson.local_start,
                    timezone=course.timezone,
                    status=spec_lesson.status,
                    certainty=spec_lesson.certainty,
                    topic=spec_lesson.topic,
                    notes=spec_lesson.notes,
                    source_key=key(spec_lesson.key),
                )
            )
    for spec_homework in bundle.homework:
        ss = await crm.ensure_subject(
            session, users[spec_homework.student].id, spec_homework.subject
        )
        session.add(
            Homework(
                subject_id=ss.id,
                author_id=admin.id,
                source_key=key(spec_homework.key),
                **spec_homework.model_dump(exclude={"key", "student", "subject"}),
            )
        )
    for spec_note in bundle.notes:
        session.add(
            SupervisionNote(
                student_id=users[spec_note.student].id,
                author_id=admin.id,
                source_key=key(spec_note.key),
                status="planned",
                evidence="",
                **spec_note.model_dump(exclude={"key", "student"}),
            )
        )
    for spec_account in bundle.accounts:
        payer = users[spec_account.parent]
        if payer.role != "parent":
            raise ValueError("Плательщик должен быть родителем.")
        account = BillingAccount(
            title=spec_account.title,
            payer_id=payer.id,
            notes=spec_account.notes,
            source_key=key(spec_account.key),
        )
        session.add(account)
        await session.flush()
        for student_telegram_id in spec_account.students:
            student = users[student_telegram_id]
            if await session.get(GuardianStudent, (payer.id, student.id)) is None:
                raise ValueError("Ребёнок в счёте не связан с плательщиком.")
            session.add(AccountStudent(account_id=account.id, student_id=student.id))
        for plan in spec_account.plans:
            session.add(
                MonthlyPlan(
                    account_id=account.id,
                    source_key=key(plan.key),
                    **plan.model_dump(exclude={"key"}),
                )
            )
        for entry in spec_account.entries:
            session.add(
                BillingEntry(
                    account_id=account.id,
                    author_id=admin.id,
                    source_key=key(entry.key),
                    **entry.model_dump(exclude={"key"}),
                )
            )
    session.add(CrmImport(source_id=bundle.source_id, sha256=fingerprint))
    await session.flush()
    return True
