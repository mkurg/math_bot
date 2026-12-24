"""Teacher decisions and factual course history; Telegram retains every media file."""

from __future__ import annotations

from datetime import date

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.database.base import utcnow
from app.database.crm_models import (
    Course,
    CourseTopic,
    Homework,
    HomeworkReview,
    HomeworkSubmission,
    LessonOutcome,
    LessonTopic,
)
from app.database.models import User
from app.services import crm

DECISIONS = {
    "accepted": "Работа принята.",
    "partial": "Работа принята частично.",
    "revision": "Работа возвращена на доработку.",
    "reopened": "Задание снова открыто.",
    "cancelled": "Задание снято учителем.",
    "graded": "Обновлён результат проверочной.",
}


def acceptance_label(h: Homework) -> str:
    return {
        "assigned": "Ещё не принято",
        "submitted": "Ещё не принято · работа в боте",
        "revision": "Нужна доработка",
        "checked": "Принято",
        "partial": "Частично принято",
        "cancelled": "Снято учителем",
    }[h.status]


def task_label(h: Homework) -> str:
    return ("Проверочная · " if h.kind == "assessment" else "") + h.title


async def review_assignment(
    session: AsyncSession,
    actor: User,
    homework_id: int,
    decision: str,
    *,
    expected_version: int | None,
    feedback: str | None = None,
    grade: int | None = None,
    points: str | None = None,
) -> Homework:
    crm.require_staff(actor)
    h = await crm.require_homework(session, actor, homework_id, lock=True)
    if expected_version is not None and h.review_version != expected_version:
        raise ValueError("Карточка устарела. Откройте задание заново.")
    if decision not in DECISIONS:
        raise ValueError("Решение недоступно.")
    if h.status == "cancelled" and decision != "reopened":
        raise ValueError("Задание снято учителем.")
    if decision == "revision" and not (feedback or "").strip():
        raise ValueError("Напишите, что нужно исправить.")
    if decision == "cancelled" and not (feedback or "").strip():
        raise ValueError("Укажите причину снятия задания.")
    if decision == "reopened" and h.status not in crm.CLOSED_HOMEWORK_STATUSES:
        raise ValueError("Это задание ещё не принято.")
    if grade is not None and (h.kind != "assessment" or grade not in {2, 3, 4, 5}):
        raise ValueError("Для проверочной выберите оценку от 2 до 5.")
    if len(feedback or "") > 12000 or len(points or "") > 64:
        raise ValueError("Сократите комментарий или запись баллов.")
    acceptance_status = {"accepted": "checked", "partial": "partial"}.get(decision)
    if acceptance_status == h.status:
        return h
    # An earlier instruction to revise is kept in review history.
    if decision == "partial" and h.status == "revision" and feedback is None:
        feedback = ""
    if feedback is not None:
        h.feedback = feedback.strip()
    if decision == "graded":
        if h.kind != "assessment":
            raise ValueError("Оценки доступны только для проверочных.")
        h.grade = grade
        h.points = (points or "").strip()
    elif grade is not None:
        h.grade = grade
    if points is not None:
        h.points = points.strip()
    if acceptance_status is not None:
        h.status, h.accepted_by_id, h.accepted_at = acceptance_status, actor.id, utcnow()
    elif decision in {"revision", "reopened", "cancelled"}:
        h.status = {"revision": "revision", "reopened": "assigned", "cancelled": "cancelled"}[
            decision
        ]
        h.accepted_by_id, h.accepted_at = None, None
    h.review_version += 1
    session.add(
        HomeworkReview(
            homework_id=h.id,
            actor_id=actor.id,
            decision=decision,
            feedback=h.feedback,
            grade=h.grade,
            points=h.points,
            version=h.review_version,
        )
    )
    latest = await session.scalar(
        select(HomeworkSubmission)
        .where(HomeworkSubmission.homework_id == h.id)
        .order_by(HomeworkSubmission.id.desc())
        .limit(1)
    )
    if latest and decision in {"accepted", "partial", "revision"}:
        latest.status = decision
        latest.reviewed_by_id, latest.reviewed_at = actor.id, utcnow()
        if feedback is not None:
            latest.feedback = h.feedback
    await crm.event(session, actor, "homework", h.id, DECISIONS[decision])
    return h


async def create_assessment(
    session: AsyncSession,
    actor: User,
    course_id: int,
    title: str,
    topics: str,
    description: str,
    mode: str,
    due_choice: str,
    *,
    lesson_id: int | None = None,
    attachments: list[dict[str, str]] | None = None,
    previous_homework_id: int | None = None,
) -> Homework:
    crm.require_staff(actor)
    course = await crm.require_course(session, actor, course_id)
    if (
        not course.is_active
        or mode not in {"home", "lesson"}
        or not topics.strip()
        or len(topics) > 12000
    ):
        raise ValueError("Укажите темы и формат проверочной действующего курса.")
    if mode == "lesson" and not lesson_id:
        raise ValueError("Выберите урок для проверочной.")
    if previous_homework_id:
        previous = await crm.require_homework(session, actor, previous_homework_id)
        if previous.kind != "assessment" or previous.course_id != course_id:
            raise crm.AccessDenied("Повторная работа должна относиться к тому же курсу.")
    h = await crm.create_homework(
        session,
        actor,
        course.subject_id,
        title,
        description,
        None,
        course_id=course.id,
        lesson_id=lesson_id,
        due_choice="none" if mode == "lesson" else due_choice,
        attachments=attachments,
    )
    h.kind, h.assessment_mode, h.assessment_topics = "assessment", mode, topics.strip()
    h.previous_homework_id = previous_homework_id
    return h


async def course_for_read(session: AsyncSession, actor: User, course_id: int) -> Course:
    course = await session.get(Course, course_id)
    if not course:
        raise crm.AccessDenied("Курс недоступен.")
    await crm.require_subject(session, actor, course.subject_id, read_only=True)
    if actor.role == "teacher" and course.teacher_user_id != actor.id:
        ss = await crm.require_subject(session, actor, course.subject_id, read_only=True)
        if not await crm.can_read_family_homework(session, actor, ss.student_id):
            raise crm.AccessDenied("Журнал другого преподавателя недоступен.")
    return course


async def save_outcome(
    session: AsyncSession,
    actor: User,
    lesson_id: int,
    topics: str,
    observation: str,
    next_step: str,
    taught_on: date | None = None,
) -> LessonOutcome:
    crm.require_staff(actor)
    lesson = await crm.require_lesson(session, actor, lesson_id, lock=True)
    crm.ensure_current_lesson(lesson)
    if lesson.status in {"cancelled", "missed"}:
        raise ValueError("Для итогов сначала подтвердите, что занятие состоялось.")
    day = taught_on or lesson.scheduled_date
    if day > crm.local_today(lesson.timezone):
        raise ValueError("Нельзя записать фактически пройденное будущей датой.")
    if not topics.strip() or any(len(t) > 12000 for t in (topics, observation, next_step)):
        raise ValueError("Укажите пройденные темы, до 12000 символов в каждом поле.")
    record = await session.get(LessonOutcome, lesson_id)
    if record is None:
        record = LessonOutcome(lesson_id=lesson_id)
        session.add(record)
    record.author_id, record.taught_on, record.updated_at = actor.id, day, utcnow()
    record.actual_topics, record.observation, record.next_step = (
        topics.strip(),
        observation.strip(),
        next_step.strip(),
    )
    lesson.status = "completed"
    await crm.event(
        session,
        actor,
        "lesson",
        lesson_id,
        "Итоги урока: " + topics + "\nНаблюдение: " + observation + "\nДальше: " + next_step,
    )
    await session.flush()
    return record


async def save_topic(
    session: AsyncSession,
    actor: User,
    course_id: int,
    title: str,
    description: str,
    planned_date: date | None,
    *,
    topic_id: int | None = None,
) -> CourseTopic:
    crm.require_staff(actor)
    await crm.require_course(session, actor, course_id)
    if not title.strip() or len(title) > 200 or len(description) > 12000:
        raise ValueError("Укажите название темы до 200 символов.")
    topic = await session.get(CourseTopic, topic_id, with_for_update=True) if topic_id else None
    if topic_id and (not topic or topic.course_id != course_id):
        raise crm.AccessDenied("Тема недоступна.")
    if topic is None:
        position = await session.scalar(
            select(func.max(CourseTopic.position)).where(CourseTopic.course_id == course_id)
        )
        topic = CourseTopic(course_id=course_id, position=(position or 0) + 1)
        session.add(topic)
    topic.title, topic.description, topic.planned_date = title.strip(), description, planned_date
    await session.flush()
    await crm.event(session, actor, "course", course_id, "Обновлена программа: " + title)
    return topic


async def link_topic(
    session: AsyncSession,
    actor: User,
    lesson_id: int,
    topic_id: int,
    coverage: str,
) -> None:
    crm.require_staff(actor)
    lesson = await crm.require_lesson(session, actor, lesson_id, lock=True)
    crm.ensure_current_lesson(lesson)
    topic = await session.get(CourseTopic, topic_id)
    outcome = await session.get(LessonOutcome, lesson_id)
    if (
        not topic
        or topic.course_id != lesson.course_id
        or not outcome
        or lesson.status != "completed"
    ):
        raise ValueError("Сначала сохраните итоги состоявшегося урока этого курса.")
    if coverage not in {"started", "covered"}:
        raise ValueError("Выберите: начали или прошли.")
    link = await session.get(LessonTopic, (lesson_id, topic_id))
    if link is None:
        session.add(LessonTopic(lesson_id=lesson_id, topic_id=topic_id, coverage=coverage))
    else:
        link.coverage = coverage
    await crm.event(
        session, actor, "lesson", lesson_id, "Тема программы: " + topic.title + " · " + coverage
    )
