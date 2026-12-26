from __future__ import annotations

from html import escape

from aiogram.types import Message
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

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
from app.services import attachments as media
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
    query = await materials.current_query(session, actor, subject_id, lesson_id=lesson_id)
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
    course = None
    if lesson_id:
        lesson = await session.get(Lesson, lesson_id)
        course = await session.get(Course, lesson.course_id) if lesson else None
        if not course or course.subject_id != subject_id:
            raise crm.AccessDenied("Урок недоступен для этого предмета.")
    counts = await materials.category_counts(session, query)
    if kind != "all":
        query = query.where(SubjectMaterial.kind == kind)
    if search:
        query = query.where(
            SubjectMaterial.title.icontains(search, autoescape=True)
            | SubjectMaterial.description.icontains(search, autoescape=True)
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
    attached = set()
    if records:
        attached = set(
            await session.scalars(
                select(MaterialAttachment.material_id)
                .where(MaterialAttachment.material_id.in_([item.id for item in records]))
                .distinct()
            )
        )
    rows = [
        [
            ui.button(
                (f"{item.material_date:%d.%m.%Y} · " if item.material_date else "")
                + short(item.title, 48)
                + (" 📎" if item.id in attached else "")
                + (" 🔒" if item.visibility == "teacher" else "")
                + (
                    " ⏱"
                    if item.visibility == "lesson_start" and actor.role in {"admin", "teacher"}
                    else ""
                ),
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
    filters = [
        ui.button(f"{title} · {counts[key]}", f"c:materials:{subject_id}:0:{key}:{lesson_id}")
        for key, title in kinds.items()
        if key != "all" and key != kind and key in counts
    ]
    if lesson_id and kind == "all" and len(counts) < 2 and not search:
        filters = []
    if counts and (kind != "all" or search):
        filters.append(ui.button("Все материалы", f"c:materials:{subject_id}:0:all:{lesson_id}"))
    rows.extend([filters[i : i + 2] for i in range(0, len(filters), 2)])
    if not lesson_id and sum(counts.values()) > ui.PAGE_SIZE:
        rows.append([ui.button("Найти материал", f"j:searchmaterial:{subject_id}")])
    if actor.role in {"admin", "teacher"}:
        if (
            lesson_id
            and course
            and course.is_active
            and (actor.role == "admin" or course.teacher_user_id == actor.id)
        ):
            rows.append([ui.button("Добавить материал урока", f"j:lessonmaterial:{lesson_id}")])
        elif not lesson_id:
            courses = await crm.homework_courses(session, actor, subject_id)
            rows += [
                [
                    ui.button(
                        "Добавить материал"
                        if len(courses) == 1
                        else "Добавить · " + c.teacher_name,
                        f"j:newmaterial:{c.id}",
                    )
                ]
                for c in courses
            ]
            if actor.role == "admin" and not courses:
                rows.append([ui.button("Добавить материал", f"c:newmaterial:{subject_id}")])
    text = f"<b>Материалы · {escape(subject.name)}</b>"
    if lesson_id and lesson:
        text = f"<b>Материалы урока · {escape(subject.name)} · {lesson.scheduled_date:%d.%m}</b>"
    if kind != "all":
        text += "\n" + kinds[kind]
    if not records:
        text += "\nВ этом разделе материалов пока нет."
    if search:
        text += "\nПоиск: " + escape(search)
        if len(records) > ui.PAGE_SIZE:
            text += "\nПоказаны первые 8 результатов. Уточните запрос, чтобы найти остальные."
    back = f"c:lesson:{lesson_id}" if lesson_id else f"c:subject:{subject_id}"
    await ui.send_page(message, text, ui.keyboard(rows, back))


async def material_page(message: Message, session: AsyncSession, actor: User, ident: int) -> None:
    item = await materials.require_material(session, actor, ident)
    files = (
        await session.scalars(
            select(MaterialAttachment)
            .where(MaterialAttachment.material_id == ident)
            .order_by(MaterialAttachment.id)
        )
    ).all()
    text = f"<b>{escape(item.title)}</b>"
    if item.description.strip():
        text += "\n\n" + ui.escaped_text(item.description)
    if item.material_date:
        text += f"\n{item.material_date:%d.%m.%Y}"
    if actor.role in {"admin", "teacher"}:
        text += "\nДоступ: " + materials.VISIBILITY_LABELS[item.visibility]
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
        if item.visibility != "family":
            rows.append([ui.button("Открыть ученику и родителям", f"j:publish:{item.id}")])
        if item.visibility == "teacher" and item.lesson_id is not None:
            rows.append([ui.button("Открыть в начале урока", f"j:schedulepublish:{item.id}")])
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
    markup = ui.keyboard([[ui.button("К материалу", f"c:material:{ident}")]], None)
    if not files:
        await message.answer("Прикреплённых файлов нет.", reply_markup=markup)
    for index, file in enumerate(files):
        await media.send(
            message,
            file.kind,
            file.file_id,
            **({"reply_markup": markup} if index == len(files) - 1 else {}),
        )
