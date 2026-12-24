from __future__ import annotations

from datetime import date, timedelta
from html import escape
from typing import Any

from aiogram.types import Message
from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.crm import ui
from app.crm.compact import short
from app.database.crm_models import Homework, Lesson
from app.database.models import User
from app.services import crm

PAGE = 8


async def candidates(
    session: AsyncSession, actor: User, days: list[date], *, own: bool
) -> list[crm.LessonView]:
    crm.require_staff(actor)
    if not own:
        crm.require_admin(actor)
    views = []
    for day in days:
        views.extend(await crm.list_lessons(session, actor, day, day, own_only=own))
    return [
        v
        for v in views
        if v.lesson.status not in {"completed", "cancelled"}
        and not crm.lesson_has_started(v.lesson)
    ]


async def fixed_deadlines(session: AsyncSession, lessons: list[Lesson]) -> list[Homework]:
    if not lessons:
        return []
    dated = [
        (Homework.due_kind == "date")
        & (Homework.course_id == lesson.course_id)
        & (Homework.due_date == lesson.scheduled_date)
        for lesson in lessons
    ]
    return list(
        (
            await session.scalars(
                select(Homework)
                .where(
                    Homework.status.not_in(crm.CLOSED_HOMEWORK_STATUSES),
                    or_(
                        (Homework.due_kind == "lesson")
                        & Homework.due_lesson_id.in_([lesson.id for lesson in lessons]),
                        *dated,
                    ),
                )
                .order_by(Homework.due_date, Homework.id)
            )
        ).all()
    )


def name(view: crm.LessonView) -> str:
    lesson = view.lesson
    return (
        f"{lesson.scheduled_date:%d.%m} · {ui.lesson_time_label(lesson)} · "
        f"{view.student.name} · {view.subject.name}"
    )


async def bulk_page(
    message: Message, session: AsyncSession, actor: User, data: dict[str, Any]
) -> None:
    days = [date.fromisoformat(value) for value in data["days"]]
    own, selected = data["own"], set(data["selected"])
    views = await candidates(session, actor, days, own=own)
    page = min(data["page"], max(0, (len(views) - 1) // PAGE))
    prefix = f"h:{data['token']}:"
    lines = ["<b>Выходные</b>", ", ".join(f"{day:%d.%m.%Y}" for day in days)]
    rows = []
    for v in views[page * PAGE : (page + 1) * PAGE]:
        label = ("✓ " if v.lesson.id in selected else "") + name(v)
        if not own:
            label += f" · {v.course.teacher_name}"
        rows.append([ui.button(short(label, 90), f"{prefix}toggle:{v.lesson.id}")])
    nav = []
    if page:
        nav.append(ui.button("←", f"{prefix}page:{page - 1}"))
    if (page + 1) * PAGE < len(views):
        nav.append(ui.button("→", f"{prefix}page:{page + 1}"))
    if nav:
        rows.append(nav)
    if not views:
        lines.append("\nПредстоящих занятий на эти даты нет.")
    active = [v.lesson for v in views if v.lesson.id in selected]
    if active:
        lines.append(f"\nВыбрано занятий: {len(active)}")
        fixed = await fixed_deadlines(session, active)
        if fixed:
            lines.append(
                f"Заданий с установленным сроком: {len(fixed)}. Срок можно изменить после отмены."
            )
        rows.append([ui.button("Подтвердить выходной", f"{prefix}save")])
    if actor.role == "admin":
        rows.append(
            [
                ui.button(
                    "Показать занятия других преподавателей"
                    if own
                    else "Показать только мои занятия",
                    f"{prefix}scope",
                )
            ]
        )
    await ui.send_page(message, "\n".join(lines), ui.keyboard(rows, "h:dates"), replace=True)


async def single_page(message: Message, session: AsyncSession, actor: User, lesson_id: int) -> None:
    crm.require_staff(actor)
    lesson = await crm.require_lesson(session, actor, lesson_id)
    crm.ensure_current_lesson(lesson)
    if lesson.status == "completed" or crm.lesson_has_started(lesson):
        raise ValueError("Урок уже начался. Откройте его итоги.")
    view = await crm.lesson_view(session, actor, lesson_id)
    text = f"<b>Отменить занятие на эту дату?</b>\n{escape(name(view))}"
    fixed = await fixed_deadlines(session, [lesson])
    if fixed:
        text += f"\n\nЗаданий с установленным сроком: {len(fixed)}."
    stamp = lesson.scheduled_date.isoformat()
    rows = [
        [ui.button(label, f"h:cancel:{lesson_id}:{stamp}:{reason}")]
        for reason, label in crm.CANCELLATION_REASONS.items()
    ]
    await ui.send_page(message, text, ui.keyboard(rows, f"c:lesson:{lesson_id}"))


async def receipt(
    message: Message, session: AsyncSession, lessons: list[Lesson], reason: str
) -> None:
    rows = []
    if len(lessons) == 1:
        rows.append([ui.button("Открыть отменённый урок", f"c:lesson:{lessons[0].id}")])
    for task in await fixed_deadlines(session, lessons):
        rows.append([ui.button("Срок · " + short(task.title, 70), f"c:hwdate:{task.id}")])
    text = f"<b>{escape(crm.CANCELLATION_REASONS[reason])}</b>\nОтменено занятий: {len(lessons)}."
    if len(rows) > 100:
        rows = rows[:99]
    await ui.send_page(message, text, ui.keyboard(rows, "d:ownweek:0:0"))


def check_dates(days: list[date], today: date) -> None:
    if not days or len(days) > 12:
        raise ValueError("Введите от 1 до 12 дат через запятую.")
    if any(day < today or day > today + timedelta(days=365) for day in days):
        raise ValueError("Выберите даты от сегодня до года вперёд.")
