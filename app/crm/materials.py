from __future__ import annotations

from html import escape

from aiogram.types import Message
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.crm import ui
from app.database.crm_models import (
    Course,
    MaterialAttachment,
    StudentSubject,
    Subject,
    SubjectMaterial,
)
from app.database.models import User
from app.services import crm, materials


async def list_page(
    message: Message, session: AsyncSession, actor: User, subject_id: int, page: int = 0
) -> None:
    query = await materials.visible_query(session, actor, subject_id)
    records = (
        await session.scalars(
            query.order_by(SubjectMaterial.id.desc())
            .offset(ui.page_offset(page))
            .limit(ui.PAGE_SIZE + 1)
        )
    ).all()
    ss = await session.get(StudentSubject, subject_id)
    assert ss
    subject = await session.get(Subject, ss.subject_code)
    assert subject
    rows = ui.database_page(
        [ui.button(item.title, f"c:material:{item.id}") for item in records],
        page,
        f"c:materials:{subject_id}",
    )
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
        rows.append([ui.button("Добавить материал", f"c:newmaterial:{subject_id}")])
    text = f"<b>Материалы · {escape(subject.name)}</b>\n"
    text += "Учебники, ссылки и файлы для этого предмета." if records else "Материалов пока нет."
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
    if files:
        text += "\n\nФайлы:\n" + "\n".join(escape(f.filename or f.kind) for f in files)
    rows = [[ui.button("Открыть файлы", f"c:materialfiles:{ident}")]] if files else []
    try:
        await materials.require_material(session, actor, ident, manage=True)
    except crm.AccessDenied:
        pass
    else:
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
