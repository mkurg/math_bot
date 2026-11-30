from __future__ import annotations

from html import escape

from aiogram.types import Message
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

from app.crm import ui
from app.crm.compact import short
from app.database.crm_models import (
    Course,
    Lesson,
    MaterialAttachment,
    StudentSubject,
    Subject,
    SubjectMaterial,
)
from app.database.models import User
from app.services import crm, materials


async def list_page(
    message: Message,
    session: AsyncSession,
    actor: User,
    subject_id: int,
    page: int = 0,
    *,
    kind: str = "all",
    lesson_id: int = 0,
    search: str = "",
) -> None:
    query = await materials.visible_query(session, actor, subject_id)
    kinds = {
        "all": "Все материалы",
        "presentation": "Презентации",
        "textbook": "Учебники",
        "reference": "Памятки и теория",
        "audio": "Аудио",
        "plan": "Программа PDF",
        "other": "Другие материалы",
    }
    if kind not in kinds:
        raise ValueError("Вид материала недоступен.")
    if kind != "all":
        query = query.where(SubjectMaterial.kind == kind)
    if lesson_id:
        lesson = await session.get(Lesson, lesson_id)
        course = await session.get(Course, lesson.course_id) if lesson else None
        if not course or course.subject_id != subject_id:
            raise crm.AccessDenied("Урок недоступен для этого предмета.")
        query = query.where(SubjectMaterial.lesson_id == lesson_id)
    if search:
        query = query.where(
            SubjectMaterial.title.icontains(search, autoescape=True)
            | SubjectMaterial.description.icontains(search, autoescape=True)
        )
    newer = aliased(SubjectMaterial)
    visible_newer = newer.visibility == "family"
    if actor.role == "admin":
        visible_newer = newer.is_active.is_(True)
    elif actor.role == "teacher":
        visible_newer = (
            visible_newer
            | (newer.author_id == actor.id)
            | newer.course_id.in_(select(Course.id).where(Course.teacher_user_id == actor.id))
        )
    # Old versions remain accessible from their cards, but do not clutter the current list.
    query = query.where(
        ~select(newer.id)
        .where(
            newer.previous_material_id == SubjectMaterial.id,
            newer.is_active.is_(True),
            visible_newer,
        )
        .exists()
    )
    records = (
        await session.scalars(
            query.order_by(
                SubjectMaterial.material_date.desc().nulls_last(), SubjectMaterial.id.desc()
            )
            .offset(ui.page_offset(page))
            .limit(ui.PAGE_SIZE + 1)
        )
    ).all()
    ss = await session.get(StudentSubject, subject_id)
    assert ss
    subject = await session.get(Subject, ss.subject_code)
    assert subject
    rows = [
        [
            ui.button(
                (f"{item.material_date:%d.%m.%Y} · " if item.material_date else "")
                + short(item.title, 48)
                + (" 🔒" if item.visibility == "teacher" else ""),
                f"c:material:{item.id}",
            )
        ]
        for item in records[: ui.PAGE_SIZE]
    ]
    nav = []
    if page:
        nav.append(ui.button("←", f"c:materials:{subject_id}:{page - 1}:{kind}:{lesson_id}"))
    if len(records) > ui.PAGE_SIZE:
        nav.append(ui.button("→", f"c:materials:{subject_id}:{page + 1}:{kind}:{lesson_id}"))
    if nav and not search:
        rows.append(nav)
    rows += [
        [
            ui.button("Презентации", f"c:materials:{subject_id}:0:presentation:0"),
            ui.button("Учебники", f"c:materials:{subject_id}:0:textbook:0"),
        ],
        [
            ui.button("Памятки и теория", f"c:materials:{subject_id}:0:reference:0"),
            ui.button("Аудио", f"c:materials:{subject_id}:0:audio:0"),
        ],
        [
            ui.button("Все материалы", f"c:materials:{subject_id}:0:all:0"),
            ui.button("Программа PDF", f"c:materials:{subject_id}:0:plan:0"),
        ],
        [ui.button("Найти материал", f"j:searchmaterial:{subject_id}")],
    ]
    can_add = (
        actor.role == "admin"
        or actor.role == "teacher"
        and await session.scalar(
            select(Course.id)
            .where(
                Course.subject_id == subject_id,
                Course.teacher_user_id == actor.id,
                Course.is_active.is_(True),
            )
            .limit(1)
        )
        is not None
    )
    if can_add:
        courses = await crm.homework_courses(session, actor, subject_id)
        rows += [
            [ui.button("Добавить материал · " + short(c.teacher_name, 30), f"j:newmaterial:{c.id}")]
            for c in courses
        ]
        if actor.role == "admin":
            rows.append([ui.button("Добавить общий материал", f"c:newmaterial:{subject_id}")])
    text = f"<b>Материалы · {escape(subject.name)}</b>\n"
    text += kinds[kind] + (" · материалы выбранного урока" if lesson_id else "")
    text += "\n" + (
        "Файлы хранятся в Telegram. Нажмите материал, чтобы получить файл."
        if records
        else "В этом разделе материалов пока нет."
    )
    if search:
        text += "\nПоиск: " + escape(search)
        if len(records) > ui.PAGE_SIZE:
            text += "\nПоказаны первые 8 результатов. Уточните запрос, чтобы найти остальные."
    await ui.send_page(message, text, ui.keyboard(rows, f"c:subject:{subject_id}"))


async def material_page(message: Message, session: AsyncSession, actor: User, ident: int) -> None:
    item = await materials.require_material(session, actor, ident)
    files = (
        await session.scalars(
            select(MaterialAttachment)
            .where(MaterialAttachment.material_id == ident)
            .order_by(MaterialAttachment.id)
        )
    ).all()
    text = f"<b>{escape(item.title)}</b>\n\n" + ui.escaped_text(item.description)
    if item.material_date:
        text += f"\nДата материала: {item.material_date:%d.%m.%Y}"
    text += "\nДоступ: " + (
        "только преподавателю" if item.visibility == "teacher" else "ученику и родителям"
    )
    if files:
        text += "\n\nФайлы:\n" + "\n".join(escape(f.filename or f.kind) for f in files)
    rows = (
        [
            [
                ui.button(
                    "Получить презентацию" if item.kind == "presentation" else "Открыть файлы",
                    f"c:materialfiles:{ident}",
                )
            ]
        ]
        if files
        else []
    )
    if item.lesson_id:
        rows.append([ui.button("Урок и пройденные темы", f"j:outcome:{item.lesson_id}")])
    if item.previous_material_id:
        try:
            await materials.require_material(session, actor, item.previous_material_id)
        except crm.AccessDenied:
            pass
        else:
            rows.append([ui.button("Предыдущая версия", f"c:material:{item.previous_material_id}")])
    visible = await materials.visible_query(session, actor, item.subject_id)
    versions = (
        await session.scalars(
            visible.where(SubjectMaterial.previous_material_id == item.id)
            .order_by(SubjectMaterial.id.desc())
            .limit(5)
        )
    ).all()
    rows += [[ui.button("Новая версия", f"c:material:{v.id}")] for v in versions]
    try:
        await materials.require_material(session, actor, ident, manage=True)
    except crm.AccessDenied:
        pass
    else:
        if item.course_id:
            rows.append([ui.button("Загрузить новую версию", f"j:newversion:{item.id}")])
        if item.visibility == "teacher":
            rows.append([ui.button("Открыть ученику и родителям", f"j:publish:{item.id}")])
        rows.append([ui.button("Убрать материал", f"c:materialarchive:{ident}")])
    await ui.send_page(message, text, ui.keyboard(rows, f"c:materials:{item.subject_id}:0"))


async def files_page(message: Message, session: AsyncSession, actor: User, ident: int) -> None:
    await materials.require_material(session, actor, ident)
    files = (
        await session.scalars(
            select(MaterialAttachment)
            .where(MaterialAttachment.material_id == ident)
            .order_by(MaterialAttachment.id)
        )
    ).all()
    for file in files:
        if file.kind == "photo":
            await message.answer_photo(file.file_id)
        else:
            await message.answer_document(file.file_id)
    await message.answer(
        "Материалы отправлены." if files else "Прикреплённых файлов нет.",
        reply_markup=ui.keyboard([], f"c:material:{ident}"),
    )
