from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal
from typing import Any, Literal
from zoneinfo import ZoneInfo

from sqlalchemy import ColumnElement, func, or_, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.database.crm_models import (
    AccountStudent,
    BillingAccount,
    BillingEntry,
    Course,
    CrmEvent,
    GuardianStudent,
    Homework,
    HomeworkAttachment,
    HomeworkSubmission,
    Lesson,
    LessonReport,
    MonthlyPlan,
    ScheduleRule,
    StudentProfile,
    StudentSubject,
    Subject,
    SubjectModule,
    SupervisionNote,
    TeacherScheduleAccess,
)
from app.database.models import Attempt, PracticeSession, SkillMastery, User

SUBJECTS = {
    "math": "Математика",
    "programming": "Программирование",
    "informatics": "Информатика",
    "english": "Английский",
    "russian": "Русский",
    "biology": "Биология",
    "geography": "География",
    "physics": "Физика",
    "history_literature": "История и литература",
    "history": "История",
    "social_studies": "Обществознание",
    "music": "Музыкальная школа",
    "school": "Школа",
    "other": "Другие занятия",
}


MISSED_REASONS = {
    "student_ill": "Болезнь ученика",
    "student_absent": "Ученик не пришёл",
    "teacher_unavailable": "По инициативе преподавателя",
    "other": "Другая причина",
    "unspecified": "",
}


CANCELLATION_REASONS = {"holiday": "Выходной", "other": "Другая причина"}


ACCEPTED_HOMEWORK_STATUSES = frozenset({"checked", "partial"})
CLOSED_HOMEWORK_STATUSES = ACCEPTED_HOMEWORK_STATUSES | {"cancelled"}


class AccessDenied(ValueError):
    pass


def require_admin(actor: User) -> None:
    if not actor.is_active or actor.role != "admin":
        raise AccessDenied("Это действие доступно только владельцу бота.")


def require_staff(actor: User) -> None:
    if not actor.is_active or actor.role not in {"admin", "teacher"}:
        raise AccessDenied("Это действие доступно преподавателю курса и владельцу бота.")


def teacher_schedule_scope(teacher_id: int, *, own_only: bool = False) -> ColumnElement[bool]:
    owns_course = Course.teacher_user_id == teacher_id
    if own_only:
        return owns_course
    return or_(
        owns_course,
        StudentSubject.student_id.in_(
            select(TeacherScheduleAccess.student_id).where(
                TeacherScheduleAccess.teacher_id == teacher_id
            )
        ),
    )


def teacher_homework_scope(teacher_id: int) -> ColumnElement[bool]:
    return or_(
        Homework.course_id.in_(select(Course.id).where(Course.teacher_user_id == teacher_id)),
        StudentSubject.student_id.in_(
            select(TeacherScheduleAccess.student_id).where(
                TeacherScheduleAccess.teacher_id == teacher_id,
                TeacherScheduleAccess.can_read_homework.is_(True),
            )
        ),
    )


async def can_read_family_homework(session: AsyncSession, actor: User, student_id: int) -> bool:
    if not actor.is_active or actor.role != "teacher":
        return False
    grant = await session.get(TeacherScheduleAccess, (actor.id, student_id))
    return bool(grant and grant.can_read_homework)


async def visible_students(
    session: AsyncSession, actor: User, *, schedule: bool = False
) -> list[StudentProfile]:
    if not actor.is_active:
        return []
    query = (
        select(StudentProfile)
        .join(User, User.id == StudentProfile.student_id)
        .where(User.role == "student", User.is_active.is_(True))
    )
    if actor.role == "student":
        query = query.where(User.id == actor.id)
    elif actor.role == "parent":
        query = query.join(GuardianStudent, GuardianStudent.student_id == User.id).where(
            GuardianStudent.guardian_id == actor.id
        )
    elif actor.role == "teacher":
        teaches_student: ColumnElement[bool] = (
            select(Course.id)
            .join(StudentSubject, StudentSubject.id == Course.subject_id)
            .where(StudentSubject.student_id == User.id, Course.teacher_user_id == actor.id)
            .exists()
        )
        if schedule:
            teaches_student = or_(
                teaches_student,
                select(TeacherScheduleAccess.student_id)
                .where(
                    TeacherScheduleAccess.teacher_id == actor.id,
                    TeacherScheduleAccess.student_id == User.id,
                )
                .exists(),
            )
        query = query.where(teaches_student)
    elif actor.role != "admin":
        return []
    return list((await session.scalars(query.order_by(StudentProfile.name))).all())


async def require_student(
    session: AsyncSession, actor: User, student_id: int, *, schedule: bool = False
) -> StudentProfile:
    if not actor.is_active:
        raise AccessDenied("Нет доступа.")
    student = await session.get(User, student_id)
    if not student or student.role != "student" or not student.is_active:
        raise AccessDenied("Нет доступа к ученику.")
    allowed = actor.role == "admin" or (actor.role == "student" and actor.id == student_id)
    if actor.role == "parent":
        allowed = await session.get(GuardianStudent, (actor.id, student_id)) is not None
    elif actor.role == "teacher":
        allowed = bool(
            schedule and await session.get(TeacherScheduleAccess, (actor.id, student_id))
        ) or (
            await session.scalar(
                select(Course.id)
                .join(StudentSubject, StudentSubject.id == Course.subject_id)
                .where(StudentSubject.student_id == student_id, Course.teacher_user_id == actor.id)
                .limit(1)
            )
            is not None
        )
    profile = await session.get(StudentProfile, student_id)
    if not allowed or profile is None:
        raise AccessDenied("Нет доступа к ученику.")
    return profile


async def require_subject(
    session: AsyncSession, actor: User, subject_id: int, *, read_only: bool = False
) -> StudentSubject:
    subject = await session.get(StudentSubject, subject_id)
    if subject is None:
        raise AccessDenied("Предмет недоступен.")
    await require_student(session, actor, subject.student_id, schedule=read_only)
    if (
        actor.role == "teacher"
        and not (read_only and await can_read_family_homework(session, actor, subject.student_id))
        and await session.scalar(
            select(Course.id)
            .where(Course.subject_id == subject_id, Course.teacher_user_id == actor.id)
            .limit(1)
        )
        is None
    ):
        raise AccessDenied("Предмет недоступен.")
    return subject


async def require_course(
    session: AsyncSession, actor: User, course_id: int, *, schedule: bool = False
) -> Course:
    course = await session.get(Course, course_id)
    if course is None:
        raise AccessDenied("Занятие недоступно.")
    if actor.role == "teacher" and course.teacher_user_id != actor.id:
        subject = await session.get(StudentSubject, course.subject_id) if schedule else None
        if subject is None or not await session.get(
            TeacherScheduleAccess, (actor.id, subject.student_id)
        ):
            raise AccessDenied("Это занятие другого преподавателя.")
        await require_student(session, actor, subject.student_id, schedule=True)
    else:
        await require_subject(session, actor, course.subject_id)
    return course


async def require_lesson(
    session: AsyncSession, actor: User, lesson_id: int, *, lock: bool = False
) -> Lesson:
    lesson = await session.get(Lesson, lesson_id, with_for_update=lock)
    if lesson is None:
        raise AccessDenied("Занятие недоступно.")
    await require_course(session, actor, lesson.course_id)
    return lesson


async def require_homework(
    session: AsyncSession,
    actor: User,
    homework_id: int,
    *,
    lock: bool = False,
    read_only: bool = False,
) -> Homework:
    homework = await session.get(Homework, homework_id, with_for_update=lock)
    if homework is None:
        raise AccessDenied("Задание недоступно.")
    subject = await require_subject(session, actor, homework.subject_id, read_only=read_only)
    if actor.role == "teacher" and not (
        read_only and await can_read_family_homework(session, actor, subject.student_id)
    ):
        if homework.course_id is None:
            raise AccessDenied("Это задание не относится к вашему курсу.")
        await require_course(session, actor, homework.course_id)
    return homework


async def assign_course_teacher(
    session: AsyncSession, actor: User, course_id: int, telegram_id: int | None, name: str
) -> User | None:
    require_admin(actor)
    course = await require_course(session, actor, course_id)
    if telegram_id is None:
        course.teacher_user_id = None
        await event(session, actor, "course", course.id, "Доступ преподавателя к курсу отключён.")
        return None
    if telegram_id <= 0 or not name.strip() or len(name) > 128:
        raise ValueError("Укажите Telegram ID и имя преподавателя до 128 символов.")
    teacher = await session.scalar(
        select(User).where(User.telegram_user_id == telegram_id).with_for_update()
    )
    if teacher is None:
        teacher = User(
            telegram_user_id=telegram_id,
            telegram_chat_id=telegram_id,
            role="teacher",
            display_name=name.strip(),
            selected_topic_id=actor.selected_topic_id,
        )
        session.add(teacher)
        await session.flush()
    if not teacher.is_active:
        raise ValueError("Аккаунт преподавателя отключён.")
    if teacher.role == "student":
        subject_ids = select(StudentSubject.id).where(StudentSubject.student_id == teacher.id)
        has_student_workspace = await session.scalar(
            select(
                or_(
                    select(Course.id).where(Course.subject_id.in_(subject_ids)).exists(),
                    select(Homework.id).where(Homework.subject_id.in_(subject_ids)).exists(),
                    select(GuardianStudent.guardian_id)
                    .where(GuardianStudent.student_id == teacher.id)
                    .exists(),
                    select(SupervisionNote.id)
                    .where(SupervisionNote.student_id == teacher.id)
                    .exists(),
                    select(AccountStudent.account_id)
                    .where(AccountStudent.student_id == teacher.id)
                    .exists(),
                )
            )
        )
        if has_student_workspace:
            raise ValueError("Этот Telegram ID используется в кабинете ученика с учебными данными.")
        teacher.role = "teacher"
    elif teacher.role != "teacher":
        raise ValueError("Этот Telegram ID уже принадлежит родителю или владельцу.")
    course.teacher_user_id, course.teacher_name = teacher.id, name.strip()
    await event(session, actor, "course", course.id, f"Назначен преподаватель: {name.strip()}.")
    return teacher


async def event(
    session: AsyncSession,
    actor: User,
    entity: str,
    entity_id: int,
    description: str,
    student_id: int | None = None,
) -> None:
    session.add(
        CrmEvent(
            actor_id=actor.id,
            student_id=student_id,
            entity=entity,
            entity_id=entity_id,
            description=description,
        )
    )


async def ensure_subject(session: AsyncSession, student_id: int, code: str) -> StudentSubject:
    if await session.get(Subject, code) is None:
        raise ValueError("Неизвестный предмет.")
    await session.execute(
        insert(StudentSubject)
        .values(student_id=student_id, subject_code=code)
        .on_conflict_do_nothing(index_elements=["student_id", "subject_code"])
    )
    result = await session.scalar(
        select(StudentSubject).where(
            StudentSubject.student_id == student_id, StudentSubject.subject_code == code
        )
    )
    assert result is not None
    return result


async def ensure_student_workspace(
    session: AsyncSession,
    user: User,
    timezone: str = "Europe/Zurich",
) -> None:
    for code, name in SUBJECTS.items():
        await session.execute(insert(Subject).values(code=code, name=name).on_conflict_do_nothing())
    await session.execute(
        insert(StudentProfile)
        .values(student_id=user.id, name=user.display_name, timezone=timezone)
        .on_conflict_do_nothing()
    )
    # Recover every historical module, including modules no longer selected in the old menu.
    topics = {user.selected_topic_id}
    for model in (SkillMastery, Attempt, PracticeSession):
        topics.update(
            (
                await session.scalars(
                    select(model.topic_id).where(model.user_id == user.id).distinct()
                )
            ).all()
        )
    for topic_id in topics:
        assigned = await session.scalar(
            select(SubjectModule.topic_id)
            .join(StudentSubject, StudentSubject.id == SubjectModule.subject_id)
            .where(StudentSubject.student_id == user.id, SubjectModule.topic_id == topic_id)
            .limit(1)
        )
        if assigned is not None:
            continue
        code = "programming" if topic_id == "python_foundations" else "math"
        subject = await ensure_subject(session, user.id, code)
        await session.execute(
            insert(SubjectModule)
            .values(subject_id=subject.id, topic_id=topic_id)
            .on_conflict_do_nothing()
        )


async def bootstrap_workspaces(session: AsyncSession, timezone: str) -> None:
    for code, name in SUBJECTS.items():
        await session.execute(insert(Subject).values(code=code, name=name).on_conflict_do_nothing())
    users = (await session.scalars(select(User).where(User.role == "student"))).all()
    for user in users:
        await ensure_student_workspace(session, user, timezone)


async def set_module(
    session: AsyncSession,
    actor: User,
    subject_id: int,
    topic_id: str,
) -> None:
    subject = await require_subject(session, actor, subject_id)
    if actor.role != "student" or actor.id != subject.student_id:
        raise AccessDenied("Тренажёр можно открыть только в своём профиле ученика.")
    assignment = await session.get(SubjectModule, (subject_id, topic_id))
    if assignment is None or not assignment.enabled:
        raise AccessDenied("Модуль не назначен по этому предмету.")
    # Selecting a menu never deletes attempts, questions, daily deliveries or mastery.
    actor.selected_topic_id = topic_id


def week_start(day: date) -> date:
    return day - timedelta(days=day.weekday())


def calendar_week(day: date, anchor: date = date(2026, 11, 9)) -> str:
    weeks = (week_start(day) - week_start(anchor)).days // 7
    return "A" if weeks % 2 == 0 else "B"


def local_today(timezone: str, now: datetime | None = None) -> date:
    return (now or datetime.now(UTC)).astimezone(ZoneInfo(timezone)).date()


def lesson_start_at(lesson: Lesson) -> datetime | None:
    if lesson.local_start is None:
        return None
    return datetime.combine(
        lesson.scheduled_date, lesson.local_start, ZoneInfo(lesson.timezone)
    ).astimezone(UTC)


def lesson_has_started(lesson: Lesson, now: datetime | None = None) -> bool:
    now = now or datetime.now(UTC)
    today = local_today(lesson.timezone, now)
    if lesson.scheduled_date != today:
        return lesson.scheduled_date < today
    start = lesson_start_at(lesson)
    return start is None or start <= now


def lesson_is_history(lesson: Lesson, now: datetime | None = None) -> bool:
    now = now or datetime.now(UTC)
    today = local_today(lesson.timezone, now)
    if lesson.is_superseded or lesson.scheduled_date < today:
        return True
    if lesson.scheduled_date > today:
        return False
    start = lesson_start_at(lesson)
    return (
        start + timedelta(minutes=lesson.duration_minutes or 45) <= now
        if start
        else lesson.status in {"completed", "cancelled", "missed"}
    )


async def next_course_lesson(
    session: AsyncSession,
    actor: User,
    course_id: int,
    *,
    now: datetime | None = None,
) -> Lesson | None:
    course = await require_course(session, actor, course_id, schedule=True)
    if not course.is_active:
        return None
    subject = await session.get(StudentSubject, course.subject_id)
    assert subject
    now = now or datetime.now(UTC)
    today = local_today(course.timezone, now)
    await materialize_lessons(
        session, [subject.student_id], today, today + timedelta(days=56), course_ids=[course.id]
    )
    lessons = (
        await session.scalars(
            select(Lesson)
            .where(
                Lesson.course_id == course.id,
                Lesson.scheduled_date >= today,
                Lesson.is_superseded.is_(False),
                Lesson.status.not_in(("cancelled", "missed")),
            )
            .order_by(Lesson.scheduled_date, Lesson.local_start.asc().nulls_last(), Lesson.id)
        )
    ).all()
    return next((lesson for lesson in lessons if not lesson_is_history(lesson, now)), None)


def rule_dates(rule: ScheduleRule, start: date, end: date) -> list[date]:
    if rule.weekday is None or rule.certainty == "unscheduled":
        return []
    first = max(start, rule.valid_from)
    last = min(end, rule.valid_until) if rule.valid_until else end
    anchor = week_start(rule.valid_from)
    result = []
    while first <= last:
        week = (week_start(first) - anchor).days // 7
        if first.weekday() == rule.weekday and week % rule.interval_weeks == 0:
            result.append(first)
        first += timedelta(days=1)
    return result


def validate_local_time(day: date, clock: time | None, timezone: str) -> None:
    zone = ZoneInfo(timezone)
    if clock is not None:
        local = datetime.combine(day, clock, zone)
        if local.astimezone(UTC).astimezone(zone).replace(tzinfo=None) != local.replace(
            tzinfo=None
        ):
            raise ValueError("Это время отсутствует из-за перевода часов. Выберите другое.")


async def materialize_lessons(
    session: AsyncSession,
    student_ids: list[int],
    start: date,
    end: date,
    teacher_id: int | None = None,
    course_ids: list[int] | None = None,
    *,
    teacher_read_access: bool = False,
) -> None:
    if end < start or (end - start).days > 62:
        raise ValueError("Выберите период не более двух месяцев.")
    query = (
        select(ScheduleRule, Course)
        .join(Course)
        .join(StudentSubject, StudentSubject.id == Course.subject_id)
        .where(
            StudentSubject.student_id.in_(student_ids),
            Course.is_active.is_(True),
            ScheduleRule.certainty != "unscheduled",
            ScheduleRule.valid_from <= end,
            (ScheduleRule.valid_until.is_(None) | (ScheduleRule.valid_until >= start)),
        )
    )
    if teacher_id is not None:
        query = query.where(teacher_schedule_scope(teacher_id, own_only=not teacher_read_access))
    if course_ids is not None:
        query = query.where(Course.id.in_(course_ids))
    rows = (
        await session.execute(
            query.order_by(ScheduleRule.id).with_for_update(read=True, of=ScheduleRule)
        )
    ).all()
    values: list[dict[str, Any]] = []
    for rule, course in rows:
        for day in rule_dates(rule, start, end):
            values.append(
                dict(
                    course_id=course.id,
                    rule_id=rule.id,
                    original_date=day,
                    scheduled_date=day,
                    local_start=rule.local_start,
                    duration_minutes=rule.duration_minutes,
                    lesson_number=rule.lesson_number,
                    timezone=course.timezone,
                    certainty=rule.certainty,
                    status="planned",
                    topic="",
                    notes=rule.notes,
                )
            )
    if values:
        await session.execute(
            insert(Lesson)
            .values(values)
            .on_conflict_do_nothing(index_elements=["rule_id", "original_date"])
        )


@dataclass
class LessonView:
    lesson: Lesson
    course: Course
    subject: Subject
    student: StudentProfile


async def lesson_view(session: AsyncSession, actor: User, lesson_id: int) -> LessonView:
    lesson = await session.get(Lesson, lesson_id)
    if lesson is None:
        raise AccessDenied("Занятие недоступно.")
    course = await require_course(session, actor, lesson.course_id, schedule=True)
    ss = await session.get(StudentSubject, course.subject_id)
    assert ss is not None
    subject = await session.get(Subject, ss.subject_code)
    student = await require_student(session, actor, ss.student_id, schedule=True)
    assert subject is not None
    return LessonView(lesson, course, subject, student)


async def list_lessons(
    session: AsyncSession,
    actor: User,
    start: date,
    end: date,
    student_id: int | None = None,
    own_only: bool = False,
) -> list[LessonView]:
    if own_only:
        require_staff(actor)
    teacher_id = actor.id if own_only or actor.role == "teacher" else None
    teacher_read_access = actor.role == "teacher" and not own_only
    students = await visible_students(session, actor, schedule=teacher_read_access)
    ids = [s.student_id for s in students]
    if student_id is not None:
        await require_student(session, actor, student_id, schedule=teacher_read_access)
        ids = [student_id]
    await materialize_lessons(
        session, ids, start, end, teacher_id=teacher_id, teacher_read_access=teacher_read_access
    )
    query = (
        select(Lesson, Course, Subject, StudentProfile)
        .join(Course, Course.id == Lesson.course_id)
        .join(StudentSubject, StudentSubject.id == Course.subject_id)
        .join(Subject, Subject.code == StudentSubject.subject_code)
        .join(StudentProfile, StudentProfile.student_id == StudentSubject.student_id)
        .where(StudentSubject.student_id.in_(ids), Lesson.scheduled_date.between(start, end))
        .where(Course.is_active.is_(True))
        .where(Lesson.is_superseded.is_(False))
    )
    if teacher_id is not None:
        query = query.where(teacher_schedule_scope(teacher_id, own_only=not teacher_read_access))
    rows = (
        await session.execute(
            query.order_by(
                Lesson.scheduled_date,
                Lesson.local_start.asc().nulls_last(),
                Lesson.lesson_number.asc().nulls_last(),
                StudentProfile.name,
                Lesson.id,
            )
        )
    ).all()
    return [LessonView(*row) for row in rows]


async def homework_for_lessons(
    session: AsyncSession,
    actor: User,
    views: list[LessonView],
    *,
    include_issued: bool = True,
) -> dict[int, list[Homework]]:
    """Visible tasks issued during, or due for, each lesson; never infer submission."""
    result: dict[int, list[Homework]] = {v.lesson.id: [] for v in views}
    if not views:
        return result
    courses = {v.course.id for v in views}
    students = {v.student.student_id for v in views}
    dates = [v.lesson.scheduled_date for v in views]
    query = (
        select(Homework)
        .join(StudentSubject, StudentSubject.id == Homework.subject_id)
        .where(
            StudentSubject.student_id.in_(students),
            Homework.status != "cancelled",
            or_(
                Homework.lesson_id.in_(result),
                Homework.due_lesson_id.in_(result),
                (Homework.course_id.in_(courses))
                & (
                    (
                        (Homework.due_kind == "date")
                        & Homework.due_date.between(min(dates), max(dates))
                    )
                    | (
                        (Homework.due_kind == "next_lesson")
                        & (
                            Homework.due_lesson_id.is_(None)
                            | Homework.due_lesson_id.in_(
                                select(Lesson.id).where(Lesson.status == "cancelled")
                            )
                        )
                    )
                ),
            ),
        )
        .order_by(Homework.id)
    )
    if actor.role == "teacher":
        query = query.where(teacher_homework_scope(actor.id))
    for h in (await session.scalars(query)).all():
        due_day, due_lesson = await homework_deadline(session, h)
        for v in views:
            lesson = v.lesson
            issued = h.lesson_id == lesson.id
            bound = due_lesson is not None and due_lesson.id == lesson.id
            dated = (
                h.due_kind == "date"
                and h.course_id == v.course.id
                and due_day == lesson.scheduled_date
            )
            classroom = issued and h.kind == "assessment" and h.assessment_mode == "lesson"
            if (include_issued and issued) or bound or dated or classroom:
                result[lesson.id].append(h)
    return result


async def set_course_active(
    session: AsyncSession, actor: User, course_id: int, active: bool
) -> None:
    require_admin(actor)
    course = await require_course(session, actor, course_id)
    if course.is_active == active:
        return
    course.is_active = active
    await event(
        session,
        actor,
        "course",
        course_id,
        "Курс возвращён в расписание."
        if active
        else "Курс убран из расписания. История сохранена.",
    )


async def report_lesson(
    session: AsyncSession,
    actor: User,
    lesson_id: int,
    status: str,
    note: str = "",
    *,
    missed_reason: str | None = None,
) -> None:
    lesson = await require_lesson(session, actor, lesson_id, lock=True)
    ensure_current_lesson(lesson)
    if status not in {"completed", "cancelled", "missed", "unknown"}:
        raise ValueError("Неизвестный статус занятия.")
    if status == "missed" and not lesson_has_started(lesson):
        raise ValueError("Урок ещё не начался. Если урока не будет, отмените его заранее.")
    if lesson.cancellation_reason and status != "cancelled":
        raise ValueError("Сначала верните отменённый урок в расписание.")
    if missed_reason is not None:
        require_staff(actor)
        if status != "missed" or missed_reason not in MISSED_REASONS:
            raise ValueError("Выберите причину из списка.")
        note = MISSED_REASONS[missed_reason]
        if lesson.status == status and lesson.missed_reason == missed_reason:
            return
    session.add(LessonReport(lesson_id=lesson_id, actor_id=actor.id, status=status, note=note))
    if actor.role in {"admin", "teacher"}:
        if status != "missed" or lesson.status != "missed" or missed_reason is not None:
            lesson.missed_reason = missed_reason
        lesson.status = status
    view = await lesson_view(session, actor, lesson_id)
    await event(
        session, actor, "lesson", lesson_id, f"Отметка: {status}. {note}", view.student.student_id
    )


async def confirm_lesson_schedule(session: AsyncSession, actor: User, lesson_id: int) -> None:
    require_staff(actor)
    lesson = await require_lesson(session, actor, lesson_id, lock=True)
    ensure_current_lesson(lesson)
    if lesson.certainty == "tentative":
        lesson.certainty = "confirmed"
        await event(session, actor, "lesson", lesson.id, "Время занятия подтверждено.")


async def confirm_rule_schedule(
    session: AsyncSession, actor: User, course_id: int, rule_id: int
) -> None:
    require_staff(actor)
    course = await require_course(session, actor, course_id)
    rule = await session.get(ScheduleRule, rule_id, with_for_update=True)
    today = local_today(course.timezone)
    if (
        not course.is_active
        or rule is None
        or rule.course_id != course.id
        or rule.certainty == "unscheduled"
        or (rule.valid_until is not None and rule.valid_until < today)
    ):
        raise ValueError("Повторяющееся занятие недоступно.")
    if rule.certainty == "confirmed":
        return
    rule.certainty = "confirmed"
    await session.execute(
        update(Lesson)
        .where(
            Lesson.rule_id == rule.id,
            Lesson.scheduled_date >= today,
            Lesson.status == "planned",
            Lesson.certainty == "tentative",
        )
        .values(certainty="confirmed")
    )
    await event(session, actor, "course", course.id, "Подтверждён слот постоянного расписания.")


def ensure_current_lesson(lesson: Lesson) -> None:
    if lesson.is_superseded:
        raise ValueError("Это старая запись. Откройте актуальное расписание этого урока.")


async def cancel_lessons(
    session: AsyncSession,
    actor: User,
    lesson_ids: list[int],
    reason: str,
    *,
    expected_days: dict[int, date] | None = None,
) -> list[Lesson]:
    require_staff(actor)
    if reason not in CANCELLATION_REASONS or not lesson_ids:
        raise ValueError("Выберите занятия и причину отмены.")
    # Lock in a stable order so overlapping selections can be retried safely.
    lessons = [
        await require_lesson(session, actor, ident, lock=True) for ident in sorted(set(lesson_ids))
    ]
    for lesson in lessons:
        ensure_current_lesson(lesson)
        if expected_days is not None and lesson.scheduled_date != expected_days[lesson.id]:
            raise ValueError("Дата занятия изменилась. Обновите список.")
        if lesson.cancellation_reason == reason and lesson.status == "cancelled":
            continue
        if lesson.status == "completed" or lesson_has_started(lesson):
            raise ValueError("Одно из занятий уже началось. Обновите список.")
        lesson.status = "cancelled"
        lesson.missed_reason = None
        lesson.cancellation_reason = reason
        view = await lesson_view(session, actor, lesson.id)
        label = CANCELLATION_REASONS[reason]
        session.add(
            LessonReport(lesson_id=lesson.id, actor_id=actor.id, status="cancelled", note=label)
        )
        await event(
            session,
            actor,
            "lesson",
            lesson.id,
            f"Отменено заранее · {label}",
            view.student.student_id,
        )
        # A rolling homework deadline can now resolve to the next occurrence.
    for lesson in lessons:
        course = await session.get(Course, lesson.course_id)
        assert course is not None
        subject = await session.get(StudentSubject, course.subject_id)
        assert subject is not None
        await materialize_lessons(
            session,
            [subject.student_id],
            lesson.scheduled_date,
            lesson.scheduled_date + timedelta(days=56),
            course_ids=[lesson.course_id],
        )
    return lessons


async def restore_lesson(session: AsyncSession, actor: User, lesson_id: int) -> None:
    require_staff(actor)
    lesson = await require_lesson(session, actor, lesson_id, lock=True)
    ensure_current_lesson(lesson)
    course = await require_course(session, actor, lesson.course_id)
    if not course.is_active:
        raise ValueError("Сначала верните курс из архива.")
    if lesson.status == "planned":
        return
    if lesson.status != "cancelled":
        raise ValueError("Восстановить можно отменённое занятие.")
    lesson.status = "planned"
    lesson.cancellation_reason = None
    lesson.missed_reason = None
    await event(
        session, actor, "lesson", lesson.id, "Отмена исправлена: занятие возвращено в расписание."
    )


async def move_lesson(
    session: AsyncSession,
    actor: User,
    lesson_id: int,
    day: date,
    clock: time | None,
) -> None:
    require_staff(actor)
    lesson = await require_lesson(session, actor, lesson_id, lock=True)
    ensure_current_lesson(lesson)
    validate_local_time(day, clock, lesson.timezone)
    if lesson.status == "completed":
        raise ValueError("Проведённый урок нельзя переносить. Сначала исправьте его статус.")
    if lesson.status == "missed":
        raise ValueError("Урок не состоялся. Чтобы провести его в другой день, назначьте замену.")
    before = f"{lesson.scheduled_date} {lesson.local_start or 'время не назначено'}"
    if (lesson.scheduled_date, lesson.local_start) != (day, clock):
        lesson.start_prompt_at = lesson.followup_prompt_at = None
    lesson.scheduled_date, lesson.local_start, lesson.status = day, clock, "planned"
    lesson.cancellation_reason = None
    lesson.missed_reason = None
    await session.execute(
        update(Homework)
        .where(
            Homework.due_lesson_id == lesson.id,
            Homework.due_kind.in_({"lesson", "next_lesson"}),
        )
        .values(due_date=day)
    )
    await event(
        session,
        actor,
        "lesson",
        lesson.id,
        f"Перенос: {before} → {day} {clock or 'время не назначено'}",
    )


async def create_lesson(
    session: AsyncSession,
    actor: User,
    course_id: int,
    day: date,
    clock: time | None,
    *,
    certainty: str = "confirmed",
    topic: str = "",
    status: str = "planned",
) -> Lesson:
    require_staff(actor)
    course = await require_course(session, actor, course_id)
    if not course.is_active:
        raise ValueError("Сначала верните курс из архива.")
    if certainty not in {"confirmed", "tentative"} or status not in {
        "planned",
        "completed",
        "cancelled",
        "missed",
        "unknown",
    }:
        raise ValueError("Некорректный статус занятия.")
    validate_local_time(day, clock, course.timezone)
    lesson = Lesson(
        course_id=course.id,
        scheduled_date=day,
        local_start=clock,
        timezone=course.timezone,
        certainty=certainty,
        topic=topic,
        status=status,
    )
    session.add(lesson)
    await session.flush()
    await event(session, actor, "lesson", lesson.id, "Добавлено разовое занятие.")
    return lesson


async def schedule_makeup(
    session: AsyncSession, actor: User, lesson_id: int, day: date, clock: time
) -> Lesson:
    require_staff(actor)
    source = await require_lesson(session, actor, lesson_id, lock=True)
    ensure_current_lesson(source)
    if source.status != "missed":
        raise ValueError("Сначала отметьте, что исходный урок не состоялся.")
    if await session.scalar(select(Lesson.id).where(Lesson.replaces_lesson_id == source.id)):
        raise ValueError("Замена уже назначена. Откройте её из карточки исходного урока.")
    target = datetime.combine(day, clock, ZoneInfo(source.timezone)).astimezone(UTC)
    if target <= datetime.now(UTC):
        raise ValueError("Выберите будущую дату и время для замены.")
    makeup = await create_lesson(session, actor, source.course_id, day, clock, topic=source.topic)
    makeup.replaces_lesson_id = source.id
    makeup.duration_minutes = source.duration_minutes
    await event(
        session,
        actor,
        "lesson",
        source.id,
        f"Назначена замена на {day:%d.%m.%Y} в {clock:%H:%M}.",
    )
    return makeup


async def replace_rule(
    session: AsyncSession,
    actor: User,
    course_id: int,
    *,
    weekday: int | None,
    local_start: time | None,
    valid_from: date,
    interval_weeks: int = 1,
    duration_minutes: int | None = None,
    certainty: str = "confirmed",
    rule_id: int | None = None,
    replace_all: bool = True,
) -> ScheduleRule:
    require_staff(actor)
    course = await require_course(session, actor, course_id)
    if not course.is_active:
        raise ValueError("Сначала верните курс из архива.")
    if weekday is not None and not 0 <= weekday <= 6:
        raise ValueError("Выберите день недели.")
    if not 1 <= interval_weeks <= 52:
        raise ValueError("Некорректный интервал недель.")
    if duration_minutes is not None and not 1 <= duration_minutes <= 720:
        raise ValueError("Некорректная продолжительность.")
    if certainty not in {"confirmed", "tentative", "unscheduled"}:
        raise ValueError("Неизвестный статус расписания.")
    query = select(ScheduleRule).where(
        ScheduleRule.course_id == course_id,
        ScheduleRule.valid_until.is_(None) | (ScheduleRule.valid_until >= valid_from),
    )
    if rule_id is not None:
        query = query.where(ScheduleRule.id == rule_id)
    rules = (
        (await session.scalars(query.with_for_update())).all()
        if replace_all or rule_id is not None
        else []
    )
    if rule_id is not None and not rules:
        raise ValueError("Этот повторяющийся слот уже изменён. Откройте расписание заново.")
    for rule in rules:
        if rule.valid_from >= valid_from:
            # Retire without inventing an end date earlier than the start.
            rule.certainty = "unscheduled"
        else:
            rule.valid_until = valid_from - timedelta(days=1)
        await session.execute(
            update(Lesson)
            .where(
                Lesson.rule_id == rule.id,
                Lesson.original_date >= valid_from,
                Lesson.status == "planned",
                Lesson.scheduled_date == Lesson.original_date,
            )
            .values(status="cancelled", is_superseded=True)
        )
    record = ScheduleRule(
        course_id=course_id,
        weekday=weekday,
        local_start=local_start,
        valid_from=valid_from,
        interval_weeks=interval_weeks,
        duration_minutes=duration_minutes,
        lesson_number=rules[0].lesson_number if rule_id is not None and rules else None,
        certainty=certainty,
    )
    session.add(record)
    await session.flush()
    await event(session, actor, "course", course_id, "Изменено постоянное расписание.")
    return record


async def create_homework(
    session: AsyncSession,
    actor: User,
    subject_id: int,
    title: str,
    description: str,
    due_date: date | None,
    *,
    attachments: list[dict[str, str]] | None = None,
    topic_id: str | None = None,
    course_id: int | None = None,
    lesson_id: int | None = None,
    due_choice: str | None = None,
) -> Homework:
    subject = await require_subject(session, actor, subject_id)
    if actor.role == "teacher" and course_id is None:
        raise AccessDenied("Выберите свой курс для задания.")
    if course_id is not None:
        course = await require_course(session, actor, course_id)
        if course.subject_id != subject_id:
            raise AccessDenied("Курс не относится к этому предмету.")
    if lesson_id is not None:
        lesson = await require_lesson(session, actor, lesson_id)
        ensure_current_lesson(lesson)
        if lesson.course_id != course_id:
            raise AccessDenied("Урок не относится к этому курсу.")
    if not title.strip() or len(title) > 200 or len(description) > 12000:
        raise ValueError("Укажите название до 200 символов и текст до 12000 символов.")
    if topic_id:
        assignment = await session.get(SubjectModule, (subject_id, topic_id))
        if assignment is None or not assignment.enabled:
            raise ValueError("Учебный модуль недоступен в этом предмете.")
    profile = await require_student(session, actor, subject.student_id)
    homework = Homework(
        subject_id=subject_id,
        course_id=course_id,
        lesson_id=lesson_id,
        author_id=actor.id,
        title=title.strip(),
        description=description,
        due_date=due_date,
        topic_id=topic_id,
        assigned_on=local_today(profile.timezone),
        source="Учитель"
        if actor.role in {"admin", "teacher"}
        else "Записано со слов ученика / родителя",
    )
    session.add(homework)
    if due_choice is not None:
        await _apply_homework_deadline(session, actor, homework, due_choice)
    await session.flush()
    for attachment in attachments or []:
        session.add(HomeworkAttachment(homework_id=homework.id, **attachment))
    await event(session, actor, "homework", homework.id, "Добавлено задание.", subject.student_id)
    return homework


async def homework_courses(
    session: AsyncSession, actor: User, subject_id: int, *, author_id: int | None = None
) -> list[Course]:
    await require_subject(session, actor, subject_id)
    query = select(Course).where(Course.subject_id == subject_id, Course.is_active.is_(True))
    if actor.role == "teacher":
        query = query.where(Course.teacher_user_id == actor.id)
    courses = list((await session.scalars(query.order_by(Course.id))).all())
    preferred = author_id or (actor.id if actor.role in {"admin", "teacher"} else None)
    own = [c for c in courses if c.teacher_user_id == preferred] if preferred else []
    return own or courses


async def upcoming_homework_lessons(
    session: AsyncSession,
    actor: User,
    subject_id: int,
    *,
    course_id: int | None = None,
    after_lesson_id: int | None = None,
    now: datetime | None = None,
    limit: int = 5,
) -> list[Lesson]:
    subject = await require_subject(session, actor, subject_id)
    profile = await require_student(session, actor, subject.student_id)
    courses = await homework_courses(session, actor, subject_id)
    if course_id is not None:
        course = await require_course(session, actor, course_id)
        if course.subject_id != subject_id:
            raise AccessDenied("Курс не относится к предмету.")
        courses = [course] if course.is_active else []
    if not courses:
        return []
    threshold = now or datetime.now(UTC)
    first_day = local_today(profile.timezone, threshold)
    if after_lesson_id:
        source = await require_lesson(session, actor, after_lesson_id)
        source_course = await require_course(session, actor, source.course_id)
        if source_course.subject_id != subject_id:
            raise AccessDenied("Урок не относится к предмету.")
        if course_id is not None and source.course_id != course_id:
            raise AccessDenied("Урок не относится к курсу.")
        first_day = max(first_day, source.scheduled_date)
        if source.local_start:
            threshold = max(
                threshold,
                datetime.combine(
                    source.scheduled_date, source.local_start, ZoneInfo(source.timezone)
                ).astimezone(UTC),
            )
        elif source.scheduled_date >= first_day:
            first_day = source.scheduled_date + timedelta(days=1)
    ids = [c.id for c in courses]
    await materialize_lessons(
        session, [subject.student_id], first_day, first_day + timedelta(days=42), course_ids=ids
    )
    records = (
        await session.scalars(
            select(Lesson)
            .where(
                Lesson.course_id.in_(ids),
                Lesson.status == "planned",
                Lesson.scheduled_date >= first_day,
            )
            .order_by(Lesson.scheduled_date, Lesson.local_start.asc().nulls_last(), Lesson.id)
        )
    ).all()
    upcoming = []
    for lesson in records:
        if lesson.id == after_lesson_id:
            continue
        if (
            lesson.local_start
            and datetime.combine(
                lesson.scheduled_date, lesson.local_start, ZoneInfo(lesson.timezone)
            ).astimezone(UTC)
            <= threshold
        ):
            continue
        upcoming.append(lesson)
        if len(upcoming) >= limit:
            break
    return upcoming


async def set_homework_deadline(
    session: AsyncSession, actor: User, homework_id: int, choice: str
) -> None:
    require_staff(actor)
    homework = await require_homework(session, actor, homework_id, lock=True)
    # Older open edit forms send "next" for the nearest displayed lesson.
    # Their list was computed from now, without the original issuing lesson.
    if choice == "next":
        lessons = await upcoming_homework_lessons(
            session, actor, homework.subject_id, course_id=homework.course_id, limit=1
        )
        if lessons:
            choice = f"lesson:{lessons[0].id}"
    await _apply_homework_deadline(session, actor, homework, choice)


async def _apply_homework_deadline(
    session: AsyncSession, actor: User, homework: Homework, choice: str
) -> None:
    if choice == "none":
        homework.due_kind, homework.due_lesson_id, homework.due_date = "none", None, None
        return
    if choice == "next":
        lessons = await upcoming_homework_lessons(
            session,
            actor,
            homework.subject_id,
            course_id=homework.course_id,
            after_lesson_id=homework.lesson_id,
            limit=1,
        )
        lesson = lessons[0] if lessons else None
        homework.due_kind = "next_lesson"
    elif choice.startswith("lesson:"):
        lesson = await require_lesson(session, actor, int(choice.split(":", 1)[1]))
        course = await require_course(session, actor, lesson.course_id)
        if course.subject_id != homework.subject_id or (
            homework.course_id is not None and lesson.course_id != homework.course_id
        ):
            raise AccessDenied("Урок не относится к курсу задания.")
        if lesson.status == "cancelled":
            raise ValueError("Это занятие отменено. Выберите другое.")
        homework.due_kind = "lesson"
    else:
        homework.due_date = date.fromisoformat(choice)
        homework.due_kind, homework.due_lesson_id = "date", None
        return
    homework.due_lesson_id = lesson.id if lesson else None
    homework.due_date = lesson.scheduled_date if lesson else None


async def homework_deadline(
    session: AsyncSession, homework: Homework
) -> tuple[date | None, Lesson | None]:
    if homework.due_kind in {"date", "none"}:
        return homework.due_date, None
    if homework.due_lesson_id:
        lesson = await session.get(Lesson, homework.due_lesson_id)
        if lesson and (lesson.status != "cancelled" or homework.due_kind == "lesson"):
            return lesson.scheduled_date, lesson
    if homework.due_kind != "next_lesson":
        return homework.due_date, None
    # Pending ad-hoc courses resolve from the assignment date, so an overdue task
    # stays attached to its first lesson instead of rolling forward on every view.
    threshold = homework.created_at
    after_day = None
    if homework.lesson_id:
        source = await session.get(Lesson, homework.lesson_id)
        if source and source.local_start:
            threshold = max(
                threshold,
                datetime.combine(
                    source.scheduled_date, source.local_start, ZoneInfo(source.timezone)
                ).astimezone(UTC),
            )
        elif source:
            after_day = source.scheduled_date
    query = (
        select(Lesson)
        .join(Course, Course.id == Lesson.course_id)
        .where(
            Course.subject_id == homework.subject_id,
            Lesson.status != "cancelled",
            Lesson.is_superseded.is_(False),
            Lesson.scheduled_date >= threshold.date(),
        )
    )
    if homework.course_id is not None:
        query = query.where(Lesson.course_id == homework.course_id)
    else:
        owned = await session.scalar(
            select(Course.id)
            .where(
                Course.subject_id == homework.subject_id,
                Course.teacher_user_id == homework.author_id,
            )
            .limit(1)
        )
        if owned:
            query = query.where(Course.teacher_user_id == homework.author_id)
    lessons = (
        await session.scalars(
            query.order_by(Lesson.scheduled_date, Lesson.local_start.asc().nulls_last(), Lesson.id)
        )
    ).all()
    for lesson in lessons:
        if lesson.id == homework.lesson_id:
            continue
        assigned_day = threshold.astimezone(ZoneInfo(lesson.timezone)).date()
        if after_day and lesson.scheduled_date <= after_day:
            continue
        if lesson.scheduled_date < assigned_day:
            continue
        if lesson.local_start:
            if (
                datetime.combine(
                    lesson.scheduled_date, lesson.local_start, ZoneInfo(lesson.timezone)
                )
                <= threshold
            ):
                continue
        elif lesson.scheduled_date == assigned_day:
            continue
        return lesson.scheduled_date, lesson
    return None, None


async def submit_homework(
    session: AsyncSession,
    actor: User,
    homework_id: int,
    text: str,
    attachments: list[dict[str, str]] | None = None,
) -> HomeworkSubmission:
    homework = await require_homework(session, actor, homework_id, lock=True)
    subject = await require_subject(session, actor, homework.subject_id)
    if actor.role != "student" or actor.id != subject.student_id:
        raise AccessDenied("Сдать работу может сам ученик.")
    if homework.status in CLOSED_HOMEWORK_STATUSES:
        raise ValueError("Это задание уже закрыто.")
    if not text.strip() and not attachments:
        raise ValueError("Добавьте текст, фото или файл с выполненной работой.")
    if len(text) > 12000:
        raise ValueError("Текст слишком длинный. Прикрепите файл.")
    submission = HomeworkSubmission(homework_id=homework.id, author_id=actor.id, text=text)
    session.add(submission)
    await session.flush()
    for attachment in attachments or []:
        session.add(
            HomeworkAttachment(homework_id=homework.id, submission_id=submission.id, **attachment)
        )
    homework.status = "submitted"
    homework.review_version += 1
    await event(session, actor, "homework", homework.id, "Ученик сдал работу.", subject.student_id)
    return submission


async def _latest_homework_submission(
    session: AsyncSession, homework_id: int
) -> HomeworkSubmission | None:
    submissions = await session.scalars(
        select(HomeworkSubmission)
        .where(HomeworkSubmission.homework_id == homework_id)
        .order_by(HomeworkSubmission.id.desc())
        .limit(1)
    )
    return submissions.first()


async def mark_homework_submitted(
    session: AsyncSession, actor: User, homework_id: int, previous_submission_id: int | None
) -> None:
    require_staff(actor)
    homework = await require_homework(session, actor, homework_id, lock=True)
    if homework.status == "cancelled":
        raise ValueError("Задание отменено.")
    if homework.status == "submitted" or homework.status in ACCEPTED_HOMEWORK_STATUSES:
        return
    latest = await _latest_homework_submission(session, homework.id)
    if (latest.id if latest else None) != previous_submission_id:
        raise ValueError("Открыта старая карточка. Откройте задание заново.")
    session.add(
        HomeworkSubmission(
            homework_id=homework.id, author_id=actor.id, text="Преподаватель отметил сдачу."
        )
    )
    homework.status = "submitted"
    homework.review_version += 1
    await event(session, actor, "homework", homework.id, "Преподаватель отметил сдачу.")


async def review_homework(
    session: AsyncSession,
    actor: User,
    homework_id: int,
    submission_id: int | None,
    accepted: bool | Literal["partial"],
    feedback: str | None,
    *,
    expected_version: int | None = None,
) -> None:
    require_staff(actor)
    homework = await require_homework(session, actor, homework_id, lock=True)
    if homework.status == "cancelled":
        raise ValueError("Задание отменено.")
    submission = await _latest_homework_submission(session, homework.id)
    if (submission.id if submission else None) != submission_id:
        raise ValueError("Открыта старая попытка. Проверьте последнюю работу.")
    from app.services.journal import review_assignment

    await review_assignment(
        session,
        actor,
        homework_id,
        "partial" if accepted == "partial" else "accepted" if accepted else "revision",
        expected_version=expected_version,
        feedback=feedback,
    )


async def require_account(session: AsyncSession, actor: User, account_id: int) -> BillingAccount:
    account = await session.get(BillingAccount, account_id)
    if (
        not actor.is_active
        or not account
        or not (actor.role == "admin" or (actor.role == "parent" and account.payer_id == actor.id))
    ):
        raise AccessDenied("Расчёты доступны учителю и плательщику.")
    return account


async def account_totals(session: AsyncSession, actor: User, account_id: int) -> dict[str, Decimal]:
    await require_account(session, actor, account_id)
    rows = (
        await session.execute(
            select(BillingEntry.kind, BillingEntry.status, func.sum(BillingEntry.amount))
            .where(BillingEntry.account_id == account_id)
            .group_by(BillingEntry.kind, BillingEntry.status)
        )
    ).all()
    totals = {
        "balance": Decimal("0"),
        "pending_charge": Decimal("0"),
        "pending_payment": Decimal("0"),
    }
    for kind, status, amount in rows:
        if status == "confirmed":
            totals["balance"] += amount if kind == "charge" else -amount
        elif status == "pending":
            totals["pending_" + kind] += amount
    return totals


def money_amount(value: str) -> Decimal:
    try:
        amount = Decimal(value.strip().replace(",", "."))
    except ArithmeticError as exc:
        raise ValueError("Введите сумму числом, например 312 или 12,50.") from exc
    if not amount.is_finite() or not Decimal("0") < amount < Decimal("1000000000"):
        raise ValueError("Сумма должна быть положительной и меньше миллиарда.")
    if amount != amount.quantize(Decimal("0.01")):
        raise ValueError("Укажите не более двух знаков после запятой.")
    return amount


async def add_billing_entry(
    session: AsyncSession,
    actor: User,
    account_id: int,
    kind: str,
    amount: Decimal,
    occurred_on: date,
    description: str,
) -> BillingEntry:
    await require_account(session, actor, account_id)
    money_amount(str(amount))
    if kind not in {"charge", "payment"}:
        raise ValueError("Неизвестная операция.")
    if kind == "charge":
        require_admin(actor)
    if not description.strip():
        raise ValueError("Добавьте назначение платежа или начисления.")
    entry = BillingEntry(
        account_id=account_id,
        kind=kind,
        amount=amount,
        occurred_on=occurred_on,
        description=description,
        status="confirmed" if actor.role == "admin" else "pending",
        author_id=actor.id,
    )
    session.add(entry)
    await session.flush()
    await event(session, actor, "billing", entry.id, f"Добавлена операция {kind}: {amount}.")
    return entry


async def set_entry_status(session: AsyncSession, actor: User, entry_id: int, status: str) -> None:
    require_admin(actor)
    entry = await session.get(BillingEntry, entry_id, with_for_update=True)
    if entry is None:
        raise AccessDenied("Операция недоступна.")
    await require_account(session, actor, entry.account_id)
    if status not in {"confirmed", "void"} or entry.status == "void":
        raise ValueError("Операция уже отменена или статус недопустим.")
    entry.status = status
    await event(session, actor, "billing", entry_id, f"Статус операции: {status}.")


async def agree_plan(session: AsyncSession, actor: User, plan_id: int) -> MonthlyPlan:
    plan = await session.get(MonthlyPlan, plan_id, with_for_update=True)
    if plan is None:
        raise AccessDenied("Условия оплаты недоступны.")
    await require_account(session, actor, plan.account_id)
    if plan.status != "proposed":
        raise ValueError("Это предложение уже обработано.")
    await session.execute(
        update(MonthlyPlan)
        .where(
            MonthlyPlan.account_id == plan.account_id,
            MonthlyPlan.status == "agreed",
            MonthlyPlan.valid_from >= plan.valid_from,
        )
        .values(status="inactive")
    )
    earlier = (
        await session.scalars(
            select(MonthlyPlan).where(
                MonthlyPlan.account_id == plan.account_id,
                MonthlyPlan.status == "agreed",
                MonthlyPlan.valid_from < plan.valid_from,
            )
        )
    ).all()
    for old in earlier:
        if old.valid_until is None or old.valid_until >= plan.valid_from:
            old.valid_until = plan.valid_from - timedelta(days=1)
    plan.status = "agreed"
    await event(session, actor, "plan", plan_id, f"Согласована месячная сумма {plan.amount}.")
    return plan


async def charge_month(
    session: AsyncSession,
    actor: User,
    plan_id: int,
    period: date,
) -> BillingEntry:
    require_admin(actor)
    plan = await session.get(MonthlyPlan, plan_id)
    if plan is None:
        raise AccessDenied("Условия оплаты недоступны.")
    await require_account(session, actor, plan.account_id)
    if (
        period.day != 1
        or plan.status != "agreed"
        or period < plan.valid_from
        or (plan.valid_until is not None and period > plan.valid_until)
    ):
        raise ValueError("Для этого месяца нет согласованных условий оплаты.")
    await session.execute(
        insert(BillingEntry)
        .values(
            account_id=plan.account_id,
            plan_id=plan.id,
            period=period,
            occurred_on=period,
            kind="charge",
            amount=plan.amount,
            status="confirmed",
            author_id=actor.id,
            description=f"Фиксированная оплата за {period:%m.%Y}",
        )
        .on_conflict_do_nothing(
            index_elements=["account_id", "period"], index_where=BillingEntry.status != "void"
        )
    )
    entry = await session.scalar(
        select(BillingEntry).where(
            BillingEntry.account_id == plan.account_id,
            BillingEntry.period == period,
            BillingEntry.status != "void",
        )
    )
    assert entry is not None
    return entry


async def link_parent(
    session: AsyncSession,
    actor: User,
    student_id: int,
    telegram_id: int,
    name: str,
) -> User:
    require_admin(actor)
    await require_student(session, actor, student_id)
    if not 0 < telegram_id < 2**53 or not name.strip() or len(name) > 128:
        raise ValueError("Проверьте Telegram ID и имя родителя.")
    parent = await session.scalar(select(User).where(User.telegram_user_id == telegram_id))
    if parent is None:
        parent = User(
            telegram_user_id=telegram_id,
            telegram_chat_id=telegram_id,
            role="parent",
            display_name=name.strip(),
            selected_topic_id=actor.selected_topic_id,
        )
        session.add(parent)
        await session.flush()
    elif parent.role != "parent":
        raise ValueError("Этот аккаунт уже используется учеником или учителем.")
    await session.execute(
        insert(GuardianStudent)
        .values(guardian_id=parent.id, student_id=student_id)
        .on_conflict_do_nothing()
    )
    await event(session, actor, "student", student_id, "Подключён родитель.", student_id)
    return parent


async def add_supervision(
    session: AsyncSession,
    actor: User,
    student_id: int,
    task: str,
    evidence: str,
    next_step: str,
    due_date: date | None,
    *,
    note_id: int | None = None,
) -> SupervisionNote:
    require_admin(actor)
    profile = await require_student(session, actor, student_id)
    note = await session.get(SupervisionNote, note_id) if note_id else None
    if note_id and (note is None or note.student_id != student_id):
        raise AccessDenied("Ревизия недоступна.")
    if note is None:
        note = SupervisionNote(student_id=student_id, date=local_today(profile.timezone))
        session.add(note)
    note.author_id, note.task, note.evidence = actor.id, task, evidence
    note.next_step, note.due_date = next_step, due_date
    note.status = "checked" if evidence.strip() else "unverified"
    await session.flush()
    await event(session, actor, "supervision", note.id, "Записан результат ревизии.", student_id)
    return note
