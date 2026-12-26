from __future__ import annotations

from datetime import date
from typing import Any

from sqlalchemy import DateTime, Select, false, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.database.base import utcnow
from app.database.crm_models import Course, Lesson, MaterialAttachment, SubjectMaterial
from app.database.models import User
from app.services import crm
from app.services.attachments import ATTACHMENT_KINDS

VISIBILITY_LABELS = {
    "family": "ученику и родителям",
    "teacher": "только преподавателю",
    "lesson_start": "ученику и родителям с начала урока",
}


async def visible_query(
    session: AsyncSession, actor: User, subject_id: int
) -> Select[tuple[SubjectMaterial]]:
    ss = await crm.require_subject(session, actor, subject_id, read_only=True)
    query = select(SubjectMaterial).where(
        SubjectMaterial.subject_id == subject_id, SubjectMaterial.is_active.is_(True)
    )
    if actor.role != "admin":
        starts_at = func.timezone(
            Lesson.timezone,
            Lesson.scheduled_date.op("+")(Lesson.local_start),
            type_=DateTime(timezone=True),
        )
        started = (
            select(Lesson.id)
            .where(
                Lesson.id == SubjectMaterial.lesson_id,
                Lesson.is_superseded.is_(False),
                Lesson.status.not_in(("cancelled", "missed")),
                or_(Lesson.certainty == "confirmed", Lesson.status == "completed"),
                starts_at <= utcnow(),
            )
            .exists()
        )
        query = query.where(
            or_(
                SubjectMaterial.visibility == "family",
                (SubjectMaterial.visibility == "lesson_start") & started,
                SubjectMaterial.author_id == actor.id if actor.role == "teacher" else false(),
                SubjectMaterial.course_id.in_(
                    select(Course.id).where(Course.teacher_user_id == actor.id)
                )
                if actor.role == "teacher"
                else false(),
            )
        )
    if actor.role == "teacher" and not await crm.can_read_family_homework(
        session, actor, ss.student_id
    ):
        query = query.where(
            or_(
                SubjectMaterial.course_id.is_(None),
                SubjectMaterial.course_id.in_(
                    select(Course.id).where(Course.teacher_user_id == actor.id)
                ),
            )
        )
    return query


async def current_query(
    session: AsyncSession, actor: User, subject_id: int, *, lesson_id: int = 0
) -> Select[tuple[SubjectMaterial]]:
    visible = await visible_query(session, actor, subject_id)
    newer = visible.with_only_columns(
        SubjectMaterial.id, SubjectMaterial.previous_material_id
    ).subquery()
    query = visible.where(
        ~select(newer.c.id).where(newer.c.previous_material_id == SubjectMaterial.id).exists()
    )
    if lesson_id:
        query = query.where(SubjectMaterial.lesson_id == lesson_id)
    return query


async def category_counts(
    session: AsyncSession, query: Select[tuple[SubjectMaterial]]
) -> dict[str, int]:
    records = await session.execute(
        query.with_only_columns(SubjectMaterial.kind, func.count()).group_by(SubjectMaterial.kind)
    )
    return dict(records.tuples().all())


async def require_material(
    session: AsyncSession, actor: User, ident: int, *, manage: bool = False
) -> SubjectMaterial:
    item = await session.get(SubjectMaterial, ident)
    if not item:
        raise crm.AccessDenied("Материал недоступен.")
    query = await visible_query(session, actor, item.subject_id)
    if not await session.scalar(query.where(SubjectMaterial.id == ident)):
        raise crm.AccessDenied("Материал недоступен.")
    if manage:
        crm.require_staff(actor)
        if actor.role == "teacher":
            if item.course_id is None:
                raise crm.AccessDenied("Общие материалы предмета меняет владелец бота.")
            await crm.require_course(session, actor, item.course_id)
    return item


async def create_material(
    session: AsyncSession,
    actor: User,
    subject_id: int,
    title: str,
    description: str,
    attachments: list[dict[str, Any]],
    course_id: int | None = None,
    *,
    kind: str = "other",
    visibility: str = "family",
    material_date: date | None = None,
    lesson_id: int | None = None,
    previous_material_id: int | None = None,
    source_key: str | None = None,
) -> SubjectMaterial:
    crm.require_staff(actor)
    await crm.require_subject(session, actor, subject_id)
    if actor.role == "teacher" and course_id is None:
        raise crm.AccessDenied("Выберите свой курс для материала.")
    if course_id is not None:
        course = await crm.require_course(session, actor, course_id)
        if course.subject_id != subject_id or not course.is_active:
            raise crm.AccessDenied("Курс недоступен для этого предмета.")
    if (
        kind
        not in {
            "presentation",
            "textbook",
            "reference",
            "audio",
            "plan",
            "other",
        }
        or visibility not in VISIBILITY_LABELS
    ):
        raise ValueError("Выберите вид материала и доступ.")
    if visibility == "lesson_start" and lesson_id is None:
        raise ValueError("Чтобы открыть материал в начале урока, привяжите его к уроку.")
    if lesson_id is not None:
        lesson = await session.get(Lesson, lesson_id)
        if not lesson or lesson.course_id != course_id or lesson.is_superseded:
            raise crm.AccessDenied("Урок не относится к этому курсу.")
        material_date = material_date or lesson.scheduled_date
    if previous_material_id is not None:
        previous = await require_material(session, actor, previous_material_id, manage=True)
        if previous.subject_id != subject_id or previous.course_id != course_id:
            raise crm.AccessDenied("Новая версия должна относиться к тому же курсу.")
    if source_key and await session.scalar(
        select(SubjectMaterial.id).where(SubjectMaterial.source_key == source_key)
    ):
        raise ValueError("Материал с таким источником уже добавлен.")
    if not title.strip() or len(title) > 200 or len(description) > 12000:
        raise ValueError("Укажите название до 200 символов и описание до 12000.")
    if not description.strip() and not attachments:
        raise ValueError("Добавьте текст, ссылку или файл.")
    if len(attachments) > 20:
        raise ValueError("За один раз можно добавить до 20 файлов.")
    for a in attachments:
        if (
            a.get("kind") not in ATTACHMENT_KINDS
            or not isinstance(a.get("file_id"), str)
            or not 1 <= len(a["file_id"]) <= 512
        ):
            raise ValueError("Некорректный файл.")
    item = SubjectMaterial(
        subject_id=subject_id,
        course_id=course_id,
        author_id=actor.id,
        title=title.strip(),
        description=description,
        kind=kind,
        visibility=visibility,
        material_date=material_date,
        lesson_id=lesson_id,
        previous_material_id=previous_material_id,
        source_key=source_key,
    )
    session.add(item)
    await session.flush()
    for a in attachments:
        session.add(
            MaterialAttachment(
                material_id=item.id,
                file_id=a["file_id"],
                kind=a["kind"],
                filename=str(a.get("filename", ""))[:256],
            )
        )
    await crm.event(session, actor, "material", item.id, "Добавлен материал предмета.")
    return item


async def publish_material(
    session: AsyncSession, actor: User, ident: int, *, at_lesson_start: bool = False
) -> SubjectMaterial:
    item = await require_material(session, actor, ident, manage=True)
    if at_lesson_start:
        if item.lesson_id is None:
            raise ValueError("Чтобы открыть материал в начале урока, привяжите его к уроку.")
        item.visibility = "lesson_start"
        event = "Материал откроется ученику и родителям с начала урока."
    else:
        item.visibility = "family"
        event = "Материал открыт ученику и родителям."
    await crm.event(session, actor, "material", ident, event)
    return item


async def archive_material(session: AsyncSession, actor: User, ident: int) -> None:
    item = await require_material(session, actor, ident, manage=True)
    item.is_active = False
    await crm.event(
        session, actor, "material", item.id, "Материал убран из списка. Файлы сохранены."
    )
