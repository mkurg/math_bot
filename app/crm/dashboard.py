"""Daily workspace and compact family navigation. All access stays in CRM services."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from html import escape

from aiogram.types import InlineKeyboardButton, Message
from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.bot import Application
from app.crm import ui
from app.crm.compact import BoldRow, Table, render_tables, send_panel, short
from app.database.crm_models import (
    BillingAccount,
    BillingEntry,
    Course,
    Homework,
    StudentProfile,
    StudentSubject,
    Subject,
)
from app.database.models import User
from app.services import crm, journal

SIZE = 8
STAFF = {"admin", "teacher"}
OWN_WEEK_SIZE = 16


def day_link(
    day: date,
    student: int = 0,
    own: bool = False,
    history: bool = False,
    school: int = 0,
    page: int = 0,
    *,
    family: bool = False,
) -> str:
    return f"d:day:{day:%Y%m%d}:{student}:{int(own)}:{int(history)}:{school}:{page}" + (
        ":f" if family else ""
    )


def week_label(app: Application, day: date) -> str:
    return "Неделя " + crm.calendar_week(day, app.settings.calendar_week_a_start)


def week_link(student: int, offset: int | None = 0, own: bool = False) -> str:
    if offset is None:
        return f"d:weekauto:{student}:{int(own)}"
    return f"d:week:{student}:{offset}:{int(own)}"


def picker_link(target: str, key: str, own: bool = False, page: int = 0) -> str:
    return f"d:pick:{target}:{key}:{int(own)}:{page}"


def mark(label: str, active: bool) -> str:
    return ("✓ " if active else "") + label


def school_lesson(v: crm.LessonView) -> bool:
    return v.lesson.lesson_number is not None or v.subject.code.startswith("school_")


async def students_for(
    session: AsyncSession,
    actor: User,
    student: int = 0,
    own: bool = False,
) -> list[StudentProfile]:
    if own:
        crm.require_staff(actor)
    students = await crm.visible_students(session, actor, schedule=not own)
    if own:
        own_students = set(
            (
                await session.scalars(
                    select(StudentSubject.student_id)
                    .join(Course, Course.subject_id == StudentSubject.id)
                    .where(Course.teacher_user_id == actor.id, Course.is_active.is_(True))
                )
            ).all()
        )
        students = [s for s in students if s.student_id in own_students]
    if student:
        await crm.require_student(session, actor, student, schedule=not own)
        students = [s for s in students if s.student_id == student]
    return students


async def homework_labels(
    session: AsyncSession,
    actor: User,
    views: list[crm.LessonView],
) -> dict[int, tuple[str, str]]:
    items = await crm.homework_for_lessons(session, actor, views, include_issued=False)
    result = {}
    for ident, tasks in items.items():
        if not tasks:
            result[ident] = ("Нет", "—")
            continue
        accepted = sum(h.status == "checked" for h in tasks)
        partial = sum(h.status == "partial" for h in tasks)
        label = (
            "Да"
            if accepted == len(tasks)
            else "Нет"
            if not accepted
            else f"{accepted} из {len(tasks)}"
        )
        if partial == 1 and len(tasks) == 1:
            label = "Частично принято"
        elif partial:
            label = f"{accepted} из {len(tasks)} принято полностью · частично: {partial}"
        if any(h.status == "revision" for h in tasks):
            label += " · доработка"
        result[ident] = ("Есть" if len(tasks) == 1 else f"Есть · {len(tasks)}", label)
    return result


def weekly_homework(label: tuple[str, str]) -> str:
    count, accepted = label
    if count == "Нет":
        return "—"
    if accepted == "Да":
        return "Принято"
    if accepted == "Частично принято" or "частично:" in accepted:
        return accepted
    if " из " in accepted:
        return (
            accepted.replace(" · доработка", " принято · доработка")
            if " · " in accepted
            else accepted + " принято"
        )
    return "Нужна доработка" if "доработка" in accepted else "Ещё не принято"


async def own_week_page(
    message: Message,
    app: Application,
    session: AsyncSession,
    actor: User,
    offset: int = 0,
    page: int = 0,
    *,
    replace: bool = False,
) -> None:
    crm.require_staff(actor)
    if not -52 <= offset <= 52:
        raise ValueError("Выберите неделю в пределах года.")
    profiles = await students_for(session, actor, own=True)
    today = crm.local_today(app.settings.default_timezone)
    start = crm.week_start(today) + timedelta(weeks=offset)
    views = await crm.list_lessons(session, actor, start, start + timedelta(days=6), own_only=True)
    ids = {s.student_id for s in profiles}
    views = [v for v in views if v.student.student_id in ids and not v.lesson.cancellation_reason]
    first = ui.page_offset(page, OWN_WEEK_SIZE)
    selected = views[first : first + OWN_WEEK_SIZE]
    homework = await homework_labels(session, actor, selected)
    cells: list[tuple[str, ...] | BoldRow] = []
    rows = []
    for v in selected:
        lesson = v.lesson
        when = f"{ui.DAYS[lesson.scheduled_date.weekday()]} {lesson.scheduled_date:%d.%m} "
        when += ui.lesson_time_label(lesson)
        cell = (
            when,
            ui.lesson_calendar_label(lesson, short(v.student.name + " · " + v.subject.name, 64)),
            weekly_homework(homework[lesson.id]),
        )
        cells.append(BoldRow(cell) if lesson.scheduled_date == today else cell)
        rows.append(
            [
                ui.button(
                    short(when + " · " + v.student.name + " · " + v.subject.name, 70),
                    f"d:ownlesson:{lesson.id}:{offset}:{page}",
                )
            ]
        )
    nav = []
    if page:
        nav.append(ui.button("← Занятия", f"d:ownweek:{offset}:{page - 1}"))
    if first + OWN_WEEK_SIZE < len(views):
        nav.append(ui.button("Занятия →", f"d:ownweek:{offset}:{page + 1}"))
    if nav:
        rows.append(nav)
    rows.extend(
        [
            [
                ui.button("← Неделя", f"d:ownweek:{offset - 1}:0"),
                ui.button("Неделя →", f"d:ownweek:{offset + 1}:0"),
            ],
            [ui.button("Текущая неделя", "d:ownweek:0:0")],
            [
                ui.button("Мои курсы", "c:mycourses:0"),
                ui.button("Расписание всех занятий", picker_link("week", "0")),
            ],
        ]
    )
    rows.append([ui.button("Выходные", "h:dates")])
    await send_panel(
        message,
        f"Мои занятия · {start:%d.%m}–{start + timedelta(days=6):%d.%m.%Y}"
        f" · {week_label(app, start)}",
        [Table(("Когда", "Ученик · предмет", "ДЗ к уроку"), cells)] if cells else [],
        ui.keyboard(rows, "d:home"),
        summary="" if views else "На эту неделю ваших занятий нет.",
        replace=replace,
    )


async def student_picker(
    message: Message,
    app: Application,
    session: AsyncSession,
    actor: User,
    target: str = "week",
    key: str = "0",
    own: bool = False,
    page: int = 0,
    *,
    replace: bool = False,
) -> None:
    if target not in {"week", "day", "hw"}:
        raise ValueError("Раздел недоступен.")
    students = await students_for(session, actor, own=own)
    offset = ui.page_offset(page)

    def destination(student: int) -> str:
        if target == "week":
            return week_link(student, None if key == "auto" else int(key), own)
        if target == "day":
            return day_link(datetime.strptime(key, "%Y%m%d").date(), student, own)
        return f"d:hw:{student}:{key}:{int(own)}:0"

    if len(students) == 1 and page == 0:
        await navigate(
            message,
            app,
            session,
            actor,
            destination(students[0].student_id).split(":")[1:],
            replace=replace,
        )
        return
    rows = [
        [ui.button(s.name, destination(s.student_id))] for s in students[offset : offset + SIZE]
    ]
    if target != "week":
        rows.insert(0, [ui.button("Все дети", destination(0))])
    nav = []
    if page:
        nav.append(ui.button("←", picker_link(target, key, own, page - 1)))
    if offset + SIZE < len(students):
        nav.append(ui.button("→", picker_link(target, key, own, page + 1)))
    if nav:
        rows.append(nav)
    await send_panel(
        message,
        "Выберите ребёнка",
        [],
        ui.keyboard(rows, "d:home"),
        summary="" if students else "Доступных учеников пока нет.",
        replace=replace,
    )


async def day_page(
    message: Message,
    app: Application,
    session: AsyncSession,
    actor: User,
    day: date | None = None,
    student: int = 0,
    own: bool | None = None,
    history: bool = False,
    school: int = 0,
    page: int = 0,
    *,
    replace: bool = False,
    family: bool = False,
) -> None:
    own = actor.role in STAFF if own is None else own
    now = datetime.now(UTC)
    today = crm.local_today(app.settings.default_timezone, now)
    day = day or today
    if abs((day - today).days) > 370:
        raise ValueError("Выберите день в пределах года.")
    students = await students_for(session, actor, student, own)
    if family:
        crm.require_admin(actor)
        if own or student:
            raise ValueError("Откройте общий день детей заново.")
        students = await students_for(session, actor, own=True)
    if school:
        await crm.require_student(session, actor, school, schedule=not own)
    views = await crm.list_lessons(session, actor, day, day, student or None, own_only=own)
    if family:
        ids = {s.student_id for s in students}
        views = [v for v in views if v.student.student_id in ids]

    def nav_day(
        day: date,
        student: int = 0,
        own: bool = False,
        history: bool = False,
        school: int = 0,
        page: int = 0,
    ) -> str:
        return day_link(day, student, own, history, school, page, family=family)

    is_today = day == today

    def past(v: crm.LessonView) -> bool:
        start = crm.lesson_start_at(v.lesson)
        return v.lesson.status in {"completed", "cancelled", "missed"} or bool(
            start and start + timedelta(minutes=v.lesson.duration_minutes or 45) <= now
        )

    day_off = {v.student.student_id for v in views if v.lesson.cancellation_reason == "holiday"}
    views = [v for v in views if not v.lesson.cancellation_reason]
    schools = [v for v in views if school_lesson(v) and v.lesson.status != "cancelled"]
    ordinary = [v for v in views if not school_lesson(v)]
    remaining = [v for v in ordinary if not past(v) or v.lesson.status == "missed"]
    hidden = len(ordinary) - len(remaining) if is_today and not history else 0
    visible = remaining if is_today and not history else ordinary
    visible += [v for v in schools if v.student.student_id == school]
    visible.sort(
        key=lambda v: (
            v.student.name,
            school_lesson(v),
            v.lesson.local_start or datetime.max.time(),
            v.lesson.lesson_number or 0,
            v.lesson.id,
        )
    )
    homework = await homework_labels(session, actor, visible) if own else {}
    title = (
        ("Все уроки детей" if family else "Сегодня" if is_today else ui.DAYS[day.weekday()])
        + f" · {day:%d.%m.%Y}"
        + f" · {week_label(app, day)}"
    )
    cells_by_id: dict[int, tuple[str, ...] | BoldRow] = {}
    for view in visible:
        lesson = view.lesson
        label = ui.lesson_calendar_label(lesson, view.subject.name)
        if not own and not school_lesson(view):
            label += " · " + view.course.teacher_name
        if lesson.certainty == "tentative":
            label += " · время уточняется"
        cell: tuple[str, ...] = (ui.lesson_time_label(lesson), short(label, 100))
        if own:
            cell = (*cell, *homework[lesson.id])
        bold = (
            is_today
            and lesson.status == "planned"
            and crm.lesson_start_at(lesson) is not None
            and not past(view)
        )
        cells_by_id[lesson.id] = BoldRow(cell) if bold else cell

    school_counts = {
        s.student_id: sum(v.student.student_id == s.student_id for v in schools) for s in students
    }
    visible_students = {v.student.student_id for v in visible}

    def tables_for(items: list[crm.LessonView]) -> list[Table]:
        result = []
        columns = ("Время", "Занятие", "Задания", "Принято") if own else ("Время", "Занятие")
        for profile in students:
            cells = [
                cells_by_id[v.lesson.id]
                for v in items
                if v.student.student_id == profile.student_id
            ]
            school_count = school_counts[profile.student_id]
            caption = short(profile.name, 40)
            if school_count and school != profile.student_id:
                caption += f" · школа: {school_count} уроков"
            if cells:
                result.append(Table(columns, cells, caption))
            elif school_count:
                result.append(
                    Table(("Школа", "Уроков"), [("Предметы свёрнуты", str(school_count))], caption)
                )
            elif profile.student_id not in visible_students and len(students) <= 4:
                text = (
                    "На сегодня больше занятий нет" if is_today and not history else "Занятий нет"
                )
                if profile.student_id in day_off and not any(
                    v.student.student_id == profile.student_id for v in views
                ):
                    text = "Выходной"
                empty = ("—", text, "—", "—") if own else ("—", text)
                result.append(Table(columns, [empty], caption))
        return result

    # Fit the actual daily overview instead of hiding evening lessons after eight rows.
    # Leave room for the page counter and support the regular-text Telegram fallback too.
    pages: list[list[crm.LessonView]] = [[]]
    for view in visible:
        candidate = [*pages[-1], view]
        packets = render_tables(title, tables_for(candidate), limit=6500)
        fits = len(packets) == 1 and len(escape(packets[0][1])) <= 3800
        if pages[-1] and not fits:
            pages.append([view])
        else:
            pages[-1] = candidate
    page = min(ui.page_offset(page, 1), len(pages) - 1)
    selected = pages[page]
    tables = tables_for(selected)
    rows: list[list[InlineKeyboardButton]] = []
    if actor.role in STAFF and not family:
        rows.append(
            [
                ui.button(mark("Мои", own), nav_day(day, student, True, history, school)),
                ui.button(
                    mark("Все занятия", not own), nav_day(day, student, False, history, school)
                ),
            ]
        )
    if actor.role != "student" and not family:
        rows.append(
            [
                ui.button(
                    "Все дети" if not student else next((s.name for s in students), "Ребёнок"),
                    picker_link("day", day.strftime("%Y%m%d"), own),
                )
            ]
        )
    for profile in students:
        subset = [v for v in selected if v.student.student_id == profile.student_id]
        school_count = school_counts[profile.student_id]
        for view in subset:
            lesson = view.lesson
            label = f"{ui.lesson_time_label(lesson)} · "
            if not student and len(students) > 1:
                label += short(profile.name, 18) + " · "
            label += view.subject.name
            back = nav_day(day, student, own, history, school, page)
            rows.append([ui.button(short(label, 65), f"d:lesson:{lesson.id}:{back[6:]}")])
        if school_count:
            rows.append(
                [
                    ui.button(
                        ("Скрыть" if school == profile.student_id else "Показать")
                        + f" школу · {short(profile.name, 25)}",
                        nav_day(
                            day,
                            student,
                            own,
                            history,
                            0 if school == profile.student_id else profile.student_id,
                        ),
                    )
                ]
            )
    nav = []
    if page:
        nav.append(ui.button("← Занятия", nav_day(day, student, own, history, school, page - 1)))
    if page + 1 < len(pages):
        nav.append(ui.button("Занятия →", nav_day(day, student, own, history, school, page + 1)))
    if nav:
        rows.append(nav)
    if is_today:
        rows.append(
            [
                ui.button(
                    "Только текущие и следующие" if history else f"Прошедшие сегодня · {hidden}",
                    nav_day(day, student, own, not history, school),
                ),
                ui.button("Вчера", nav_day(today - timedelta(days=1), student, own, True)),
            ]
        )
    rows.append(
        [
            ui.button("← День", nav_day(day - timedelta(days=1), student, own, family)),
            ui.button(
                "Сегодня", nav_day(today, student, own, family or own and actor.role == "admin")
            ),
            ui.button("День →", nav_day(day + timedelta(days=1), student, own, family)),
        ]
    )
    week_offset = (crm.week_start(day) - crm.week_start(today)).days // 7
    week_destination = (
        f"d:ownweek:{week_offset}:0"
        if own
        else week_link(student, week_offset)
        if student
        else picker_link("week", str(week_offset))
    )
    rows.append(
        [
            ui.button(
                "Мои занятия на неделю" if own else "Обзор недели",
                week_destination,
            )
        ]
    )
    if family:
        for profile in students:
            person = await session.get(User, profile.student_id)
            if person:
                rows.append(
                    [
                        InlineKeyboardButton(
                            text="Написать · " + profile.name,
                            url=f"tg://user?id={person.telegram_user_id}",
                        )
                    ]
                )
    summary = (
        ""
        if tables
        else "Текущих и предстоящих занятий сегодня нет."
        if is_today and not history
        else "Занятий на этот день нет."
    )
    if len(pages) > 1:
        first = sum(len(items) for items in pages[:page]) + 1
        summary = (
            f"Занятия {first}–{first + len(selected) - 1} из {len(visible)}"
            f" · страница {page + 1}/{len(pages)}."
        )
    await send_panel(
        message,
        title,
        tables,
        ui.keyboard(rows, "d:more"),
        summary=summary,
        replace=replace,
    )


async def week_page(
    message: Message,
    app: Application,
    session: AsyncSession,
    actor: User,
    student: int = 0,
    offset: int | None = None,
    own: bool = False,
    *,
    replace: bool = False,
) -> None:
    if offset is not None and not -52 <= offset <= 52:
        raise ValueError("Выберите неделю в пределах года.")
    if not student:
        await student_picker(
            message,
            app,
            session,
            actor,
            "week",
            "auto" if offset is None else str(offset),
            own,
            replace=replace,
        )
        return
    profiles = await students_for(session, actor, student, own)
    profile = profiles[0]
    today = crm.local_today(profile.timezone)
    automatic = offset is None
    offset = offset or 0
    start = crm.week_start(today) + timedelta(weeks=offset)
    views = await crm.list_lessons(
        session, actor, start, start + timedelta(days=6), student, own_only=own
    )
    advanced = (
        automatic
        and today.weekday() == 6
        and not any(
            v.lesson.scheduled_date == today
            and v.lesson.status not in {"cancelled", "missed"}
            and not crm.lesson_is_history(v.lesson)
            for v in views
        )
    )
    if advanced:
        offset = 1
        start += timedelta(weeks=1)
        views = await crm.list_lessons(
            session, actor, start, start + timedelta(days=6), student, own_only=own
        )
    cells: list[tuple[str, ...] | BoldRow] = []
    rows = []
    if actor.role in STAFF:
        rows.append(
            [
                ui.button(mark("Мои", own), week_link(student, offset, True)),
                ui.button(mark("Все занятия", not own), week_link(student, offset)),
            ]
        )
    if actor.role != "student":
        rows.append([ui.button("Сменить ребёнка", picker_link("week", str(offset), own))])
    for n in range(7):
        day = start + timedelta(days=n)
        items = [
            v for v in views if v.lesson.scheduled_date == day and v.lesson.status != "cancelled"
        ]
        school_count = sum(school_lesson(v) for v in items)
        extra = [v for v in items if not school_lesson(v)]
        parts = [f"Школа · {school_count}"] if school_count else []
        parts += [
            f"{ui.lesson_time_label(v.lesson)} "
            + ui.lesson_calendar_label(v.lesson, v.subject.name, mark_completed=False)
            for v in extra
        ]
        holiday = any(
            v.lesson.scheduled_date == day and v.lesson.cancellation_reason == "holiday"
            for v in views
        )
        cell = (
            f"{ui.DAYS[n]} {day:%d.%m}",
            "; ".join(parts) or ("Выходной" if holiday else "Свободно"),
        )
        cells.append(BoldRow(cell) if day == today else cell)
        rows.append(
            [ui.button(f"{ui.DAYS[n]} · {day:%d.%m}", day_link(day, student, own, day < today))]
        )
    rows.extend(
        [
            [
                ui.button("← Неделя", week_link(student, offset - 1, own)),
                ui.button("Неделя →", week_link(student, offset + 1, own)),
            ],
            [ui.button("Текущая неделя", week_link(student, 0, own))],
        ]
    )
    # Courses with no dated slots remain reachable without inflating the overview.
    rows.append([ui.button("Предметы и курсы", f"c:subjects:{student}")])
    await send_panel(
        message,
        f"{short(profile.name, 40)} · {start:%d.%m}–{start + timedelta(days=6):%d.%m.%Y}"
        f" · {week_label(app, start)}",
        [Table(("День", "Занятия"), cells, cell_limit=None)],
        ui.keyboard(rows, "d:home"),
        summary=(
            "На этой неделе предстоящих занятий больше нет. Открыта следующая неделя. "
            if advanced
            else ""
        ),
        replace=replace,
    )


async def homework_page(
    message: Message,
    app: Application,
    session: AsyncSession,
    actor: User,
    student: int = 0,
    status: str = "active",
    own: bool = False,
    page: int = 0,
    *,
    replace: bool = False,
    sort: str = "nearest",
) -> None:
    if actor.role == "student":
        from app.crm.student_homework import page as student_page

        await student_page(
            message, app, session, actor, student, status, own, page, replace=replace, sort=sort
        )
        return
    statuses = {
        "active": ("assigned", "revision")
        if actor.role == "student"
        else ("assigned", "revision", "submitted"),
        "submitted": ("submitted",),
        "archive": crm.CLOSED_HOMEWORK_STATUSES,
    }
    if status not in statuses or sort not in {"nearest", "new"}:
        raise ValueError("Раздел домашки недоступен.")
    profiles = await students_for(session, actor, student, own)
    query = (
        select(Homework, Subject, StudentProfile)
        .join(StudentSubject, StudentSubject.id == Homework.subject_id)
        .join(Subject, Subject.code == StudentSubject.subject_code)
        .join(StudentProfile, StudentProfile.student_id == StudentSubject.student_id)
        .where(
            StudentSubject.student_id.in_([s.student_id for s in profiles]),
            Homework.status.in_(statuses[status]),
        )
    )
    if actor.role == "teacher":
        query = query.where(crm.teacher_homework_scope(actor.id))
    if own:
        query = query.where(
            Homework.course_id.in_(select(Course.id).where(Course.teacher_user_id == actor.id))
        )
    records = list((await session.execute(query.order_by(Homework.id.desc()))).all())
    deadlines = {h.id: await crm.homework_deadline(session, h) for h, _, _ in records}
    if sort == "nearest":
        nearest = {}
        for h, _, _ in records:
            day, lesson = deadlines[h.id]
            nearest[h.id] = (
                day or date.max,
                lesson.local_start if lesson and lesson.local_start else datetime.max.time(),
                -h.id,
            )
        records.sort(key=lambda row: nearest[row[0].id])
    else:
        records.sort(key=lambda row: (row[0].assigned_on, row[0].id), reverse=True)
    size = 5 if actor.role == "student" else SIZE
    offset = ui.page_offset(page, size)
    selected = records[offset : offset + size]

    def link(
        s: int = student, t: str = status, o: bool = own, p: int = 0, order: str = sort
    ) -> str:
        return f"d:hw:{s}:{t}:{int(o)}:{p}:{order}"

    rows = [
        [
            ui.button(mark(label, status == value), link(t=value))
            for value, label in (
                ("active", "Сделать" if actor.role == "student" else "Актуальные"),
                ("submitted", "Работы в боте"),
                ("archive", "Архив"),
            )
        ]
    ]
    rows.append(
        [
            ui.button(mark("По сроку", sort == "nearest"), link(order="nearest")),
            ui.button(mark("Сначала новые", sort == "new"), link(order="new")),
        ]
    )
    if actor.role in STAFF:
        rows.append(
            [
                ui.button(mark("Мои задания", own), link(o=True)),
                ui.button(mark("Все задания", not own), link(o=False)),
            ]
        )
    if actor.role != "student":
        rows.append([ui.button("Выбрать ребёнка", picker_link("hw", status, own))])
    if actor.role in STAFF:
        rows += [
            [ui.button("Ревизия · " + profile.name, f"j:revision:{profile.student_id}:0:0")]
            for profile in profiles
        ]
    tables = []
    today = crm.local_today(app.settings.default_timezone)
    for profile in profiles:
        cells = []
        for h, subject, child in selected:
            if child.student_id != profile.student_id:
                continue
            label = journal.acceptance_label(h)
            due = await ui.homework_due_label(session, h)
            day, _ = deadlines[h.id]
            if h.status in {"assigned", "revision"} and day:
                if day < today:
                    due = "Срок прошёл · " + due
                elif day == today:
                    due = "Сегодня · " + due
                elif day == today + timedelta(days=1):
                    due = "Завтра · " + due
            cells.append((short(subject.name + " · " + journal.task_label(h), 80), due, label))
            prefix = subject.name if actor.role == "student" else profile.name
            rows.append([ui.button(short(prefix + " · " + h.title, 65), f"c:homework:{h.id}")])
            if actor.role == "student":
                actions = [ui.button("Материалы", f"c:files:{h.id}:0")]
                if h.status not in crm.CLOSED_HOMEWORK_STATUSES:
                    actions.append(ui.button("Сдать работу", f"c:submit:{h.id}"))
                rows.append(actions)
        if cells:
            tables.append(Table(("Задание", "Срок", "Статус"), cells, short(profile.name, 40)))
    nav = []
    if page:
        nav.append(ui.button("←", link(p=page - 1)))
    if offset + size < len(records):
        nav.append(ui.button("→", link(p=page + 1)))
    if nav:
        rows.append(nav)
    if actor.role in STAFF:
        rows.append(
            [
                ui.button(
                    "Добавить домашку",
                    "c:mycourses:0" if actor.role == "teacher" else "c:students:0",
                )
            ]
        )
    title = (
        "Мои ближайшие задания"
        if actor.role == "student" and status == "active"
        else "Домашние задания"
    )
    summary = (
        "Сначала просроченные задания, затем ближайшие сроки. Без срока — в конце."
        if sort == "nearest"
        else "Сначала недавно заданные работы."
    )
    if not records:
        summary = "Заданий в этом разделе нет."
    await send_panel(
        message, title, tables, ui.keyboard(rows, "d:home"), summary=summary, replace=replace
    )


async def payments_page(
    message: Message, session: AsyncSession, actor: User, page: int = 0, *, replace: bool = False
) -> None:
    if actor.role not in {"admin", "parent"}:
        raise crm.AccessDenied("Оплаты доступны владельцу бота и родителю.")
    query = select(BillingAccount).order_by(BillingAccount.id)
    if actor.role == "parent":
        query = query.where(BillingAccount.payer_id == actor.id)
    offset = ui.page_offset(page, 3)
    accounts = (await session.scalars(query.offset(offset).limit(4))).all()
    today = crm.local_today("Europe/Zurich")
    month = today.replace(day=1)
    end = (month + timedelta(days=32)).replace(day=1)
    tables = []
    rows = []
    for account in accounts[:3]:
        totals = await crm.account_totals(session, actor, account.id)
        entries = (
            await session.scalars(
                select(BillingEntry).where(
                    BillingEntry.account_id == account.id,
                    BillingEntry.status == "confirmed",
                    or_(
                        BillingEntry.period == month,
                        (BillingEntry.occurred_on >= month) & (BillingEntry.occurred_on < end),
                    ),
                )
            )
        ).all()
        charges = sum(
            (
                e.amount
                for e in entries
                if e.kind == "charge"
                and (
                    e.period == month
                    or e.period is None
                    and e.occurred_on is not None
                    and month <= e.occurred_on < end
                )
            ),
            Decimal(0),
        )
        payments = sum(
            (
                e.amount
                for e in entries
                if e.kind == "payment"
                and e.occurred_on is not None
                and month <= e.occurred_on < end
            ),
            Decimal(0),
        )
        balance = totals["balance"]
        cells = [
            (f"Начислено за {month:%m.%Y}", f"{charges:.2f} {account.currency}"),
            (f"Поступило в {month:%m.%Y}", f"{payments:.2f} {account.currency}"),
            (
                "К оплате всего" if balance >= 0 else "Аванс",
                f"{abs(balance):.2f} {account.currency}",
            ),
        ]
        if totals["pending_charge"] or totals["pending_payment"]:
            cells.append(
                (
                    "На сверке",
                    f"начисления {totals['pending_charge']:.2f}; "
                    f"платежи {totals['pending_payment']:.2f}",
                )
            )
        tables.append(Table(("Показатель", "Сумма"), cells, short(account.title, 50)))
        rows.append(
            [
                ui.button(
                    "История и условия · " + short(account.title, 40), f"c:account:{account.id}:0"
                )
            ]
        )
        rows.append([ui.button("Записать платёж", f"c:payment:{account.id}")])
    nav = []
    if page:
        nav.append(ui.button("← Счета", f"d:payments:{page - 1}"))
    if len(accounts) > 3:
        nav.append(ui.button("Счета →", f"d:payments:{page + 1}"))
    if nav:
        rows.append(nav)
    await send_panel(
        message,
        "Оплаты",
        tables,
        ui.keyboard(rows, "d:home"),
        summary="Подтверждённые начисления за месяц и поступившие в нём платежи. "
        "Общий остаток включает другие месяцы. История и условия — внутри счёта."
        if accounts
        else "Счетов пока нет.",
        replace=replace,
    )


async def more_page(message: Message, actor: User, *, replace: bool = False) -> None:
    rows = [[ui.button("Предметы и курсы", "c:students:0")]]
    if actor.role in STAFF:
        rows.extend(
            [
                [ui.button("Мои курсы", "c:mycourses:0")],
                [ui.button("Добавить занятие", "c:addlesson:0")],
            ]
        )
    if actor.role == "admin":
        rows.append([ui.button("Инструменты учителя", "ad:menu")])
    elif actor.role == "teacher":
        rows.append([ui.button("Личные тренажёры", "c:trainers")])
    elif actor.role == "student":
        rows[0] = [ui.button("Предметы и тренажёры", f"c:subjects:{actor.id}")]
        rows.append([ui.button("Настройки", "m:settings")])
    await send_panel(message, "Ещё", [], ui.keyboard(rows, "d:home"), replace=replace)


async def navigate(
    message: Message,
    app: Application,
    session: AsyncSession,
    actor: User,
    args: list[str],
    *,
    replace: bool = True,
) -> None:
    action, *values = args
    if action == "home":
        if actor.role == "student":
            await homework_page(message, app, session, actor, replace=replace)
        else:
            await day_page(
                message, app, session, actor, history=actor.role == "admin", replace=replace
            )
    elif action == "ownweek":
        own_offset, own_page = map(int, values)
        await own_week_page(message, app, session, actor, own_offset, own_page, replace=replace)
    elif action in {"ownlesson", "ownlessonmore"}:
        crm.require_staff(actor)
        own_ident, own_offset, own_page = map(int, values)
        view = await crm.lesson_view(session, actor, own_ident)
        if view.course.teacher_user_id != actor.id:
            raise crm.AccessDenied("Это занятие другого преподавателя.")
        await ui.lesson_page(
            message,
            session,
            actor,
            own_ident,
            back=f"d:ownlesson:{own_ident}:{own_offset}:{own_page}"
            if action == "ownlessonmore"
            else f"d:ownweek:{own_offset}:{own_page}",
            more=action == "ownlessonmore",
            replace=replace,
        )
    elif action == "day":
        day, sid, own, history, school, page = values[:6]
        await day_page(
            message,
            app,
            session,
            actor,
            datetime.strptime(day, "%Y%m%d").date(),
            int(sid),
            bool(int(own)),
            bool(int(history)),
            int(school),
            int(page),
            replace=replace,
            family=len(values) == 7 and values[-1] == "f",
        )
    elif action == "week":
        week_student, week_offset, week_own = map(int, values)
        await week_page(
            message, app, session, actor, week_student, week_offset, bool(week_own), replace=replace
        )
    elif action == "weekauto":
        week_student, week_own = map(int, values)
        await week_page(
            message, app, session, actor, week_student, None, bool(week_own), replace=replace
        )
    elif action == "pick":
        target, key, own, page = values
        await student_picker(
            message, app, session, actor, target, key, bool(int(own)), int(page), replace=replace
        )
    elif action == "hw":
        sid, status, own, page = values[:4]
        await homework_page(
            message,
            app,
            session,
            actor,
            int(sid),
            status,
            bool(int(own)),
            int(page),
            replace=replace,
            sort=values[4] if len(values) > 4 else "nearest",
        )
    elif action == "more":
        await more_page(message, actor, replace=replace)
    elif action == "payments":
        await payments_page(
            message, session, actor, int(values[0]) if values else 0, replace=replace
        )
    elif action in {"lesson", "lessonmore"}:
        ident, *origin = values
        await ui.lesson_page(
            message,
            session,
            actor,
            int(ident),
            back=(f"d:lesson:{ident}:" if action == "lessonmore" else "d:day:") + ":".join(origin),
            more=action == "lessonmore",
            replace=replace,
        )
    elif action != "noop":
        raise ValueError("Кнопка устарела. Откройте меню.")
