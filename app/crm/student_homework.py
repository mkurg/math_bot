"""Student homework: upcoming deadlines first, overdue work in its own section."""

from datetime import date, datetime, time, timedelta
from html import escape

from aiogram.types import Message
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.bot import Application
from app.crm import ui
from app.crm.compact import Table, render_tables, send_panel, short
from app.crm.homework_context import HomeworkContext
from app.database.crm_models import Homework, HomeworkAttachment, StudentSubject, Subject
from app.database.models import User
from app.services import crm


async def page(
    message: Message,
    app: Application,
    session: AsyncSession,
    actor: User,
    student: int = 0,
    section: str = "active",
    own: bool = False,
    page_number: int = 0,
    *,
    replace: bool = False,
    sort: str = "nearest",
) -> None:
    if own:
        crm.require_staff(actor)
    context = HomeworkContext.parse([section, str(page_number), sort])
    profile = await crm.require_student(session, actor, student or actor.id, schedule=True)
    records = list(
        (
            await session.execute(
                select(Homework, Subject)
                .join(StudentSubject, StudentSubject.id == Homework.subject_id)
                .join(Subject, Subject.code == StudentSubject.subject_code)
                .where(StudentSubject.student_id == profile.student_id)
            )
        ).all()
    )
    today = crm.local_today(profile.timezone)
    deadlines = {h.id: await crm.homework_deadline(session, h) for h, _ in records}
    grouped: dict[str, list[tuple[Homework, Subject]]] = {
        name: [] for name in ("active", "debts", "submitted", "archive")
    }
    for h, subject in records:
        due, _ = deadlines[h.id]
        target = (
            "archive"
            if h.status in {"checked", "cancelled"}
            else "submitted"
            if h.status == "submitted"
            else "debts"
            if due and due < today
            else "active"
        )
        grouped[target].append((h, subject))
    items = grouped[section]
    if sort == "new":
        items.sort(key=lambda row: (row[0].assigned_on, row[0].id), reverse=True)
    else:

        def nearest(row: tuple[Homework, Subject]) -> tuple[date, time, int]:
            due, lesson = deadlines[row[0].id]
            clock = lesson.local_start if lesson and lesson.local_start else datetime.max.time()
            return due or date.max, clock, -row[0].id

        items.sort(key=nearest)
    attached = set(
        (
            await session.scalars(
                select(HomeworkAttachment.homework_id).where(
                    HomeworkAttachment.homework_id.in_([h.id for h, _ in items]),
                    HomeworkAttachment.submission_id.is_(None),
                )
            )
        ).all()
    )
    due_labels = {h.id: await ui.homework_due_label(session, h) for h, _ in items}

    def tables_for(selected: list[tuple[Homework, Subject]]) -> list[Table]:
        groups: dict[str, list[tuple[str, ...]]] = {}
        for h, subject in selected:
            due, _ = deadlines[h.id]
            caption = (
                "Сегодня"
                if due == today
                else "Завтра"
                if due == today + timedelta(days=1)
                else "Без срока"
                if due is None
                else "Дальше"
            )
            if section != "active" or sort == "new":
                caption = profile.name
            label = short(subject.name + " · " + h.title, 100)
            if not h.description.strip() and h.id in attached:
                label += " · условие в файле"
            status = {
                "assigned": "Не сдана",
                "revision": "На доработке",
                "submitted": "Ожидает проверки",
                "checked": "Принята",
                "cancelled": "Отменена",
            }[h.status]
            if h.assigned_on == today and h.status in {"assigned", "revision"}:
                status = "Новое · " + status
            groups.setdefault(caption, []).append((label, due_labels[h.id], status))
        return [
            Table(("Предмет и задание", "К уроку", "Статус"), cells, caption, cell_limit=None)
            for caption, cells in groups.items()
        ]

    title = {
        "active": "Мои ближайшие домашки",
        "debts": "Долги",
        "submitted": "На проверке",
        "archive": "Архив домашних заданий",
    }[section]
    pages: list[list[tuple[Homework, Subject]]] = [[]]
    for item in items:
        candidate = [*pages[-1], item]
        packets = render_tables(title, tables_for(candidate), limit=6300)
        fits = len(packets) == 1 and len(escape(packets[0][1])) <= 3500
        if pages[-1] and not fits:
            pages.append([item])
        else:
            pages[-1] = candidate
    index = min(context.page, len(pages) - 1)
    context = HomeworkContext(section, index, sort)

    def link(target: str = section, number: int = 0, order: str = sort) -> str:
        return HomeworkContext(target, number, order).back

    rows = [
        [
            ui.button(
                ("✓ " if section == name else "") + f"{label} · {len(grouped[name])}", link(name)
            )
            for name, label in (("active", "Ближайшие"), ("debts", "Долги"))
        ],
        [
            ui.button(
                ("✓ " if section == name else "") + f"{label} · {len(grouped[name])}", link(name)
            )
            for name, label in (("submitted", "На проверке"), ("archive", "Архив"))
        ],
        [
            ui.button(("✓ " if sort == order else "") + label, link(order=order))
            for order, label in (("nearest", "По сроку"), ("new", "Сначала новые"))
        ],
    ]
    for h, subject in pages[index]:
        rows.append(
            [
                ui.button(
                    short(subject.name + " · " + h.title, 65),
                    f"c:homework:{h.id}:{context.tail}",
                )
            ]
        )
    if len(pages) > 1:
        nav = []
        if index:
            nav.append(ui.button("← Задания", link(number=index - 1)))
        if index + 1 < len(pages):
            nav.append(ui.button("Задания →", link(number=index + 1)))
        rows.append(nav)
    summary = {
        "active": "Сначала задания на сегодня, затем ближайшие сроки. "
        "Просроченные задания — в «Долги», без срока — в конце.",
        "debts": "Задания с прошедшим сроком. Они сохраняются здесь до сдачи или отмены.",
        "submitted": "Работы отправлены учителю и ожидают проверки.",
        "archive": "Принятые и отменённые задания.",
    }[section]
    if not items:
        summary = {
            "active": "Ближайших домашних заданий пока нет. Просроченные можно открыть в «Долги».",
            "debts": "Долгов нет.",
            "submitted": "Работ на проверке нет.",
            "archive": "Архив пока пуст.",
        }[section]
    if len(pages) > 1:
        first = sum(len(p) for p in pages[:index]) + 1
        summary += (
            f" Задания {first}–{first + len(pages[index]) - 1} из {len(items)}"
            f" · страница {index + 1}/{len(pages)}."
        )
    await send_panel(
        message,
        title,
        tables_for(pages[index]),
        ui.keyboard(rows, "d:home"),
        summary=summary,
        replace=replace,
    )
