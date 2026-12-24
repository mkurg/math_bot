from __future__ import annotations

from datetime import UTC, datetime, timedelta
from html import escape
from zoneinfo import ZoneInfo

from aiogram.exceptions import TelegramBadRequest
from aiogram.types import (
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    KeyboardButton,
    Message,
    ReplyKeyboardMarkup,
)
from sqlalchemy import func, select, true
from sqlalchemy.ext.asyncio import AsyncSession

from app.bot import Application
from app.crm.compact import BoldRow, Table, render_tables, send_tables, short
from app.crm.homework_context import HomeworkContext
from app.database.crm_models import (
    BillingAccount,
    BillingEntry,
    Course,
    CrmEvent,
    GuardianStudent,
    Homework,
    HomeworkAttachment,
    HomeworkReview,
    HomeworkSubmission,
    Lesson,
    LessonOutcome,
    LessonReport,
    MonthlyPlan,
    ScheduleRule,
    StudentProfile,
    StudentSubject,
    Subject,
    SubjectMaterial,
    SubjectModule,
    SupervisionNote,
)
from app.database.models import User
from app.services import attachments as media
from app.services import crm, journal, materials

PAGE_SIZE = 8
NEXT_PAGE_SIZE = 24
WEEK_MESSAGE_LIMIT = 16000
WEEK_BUTTON_LIMIT = 60
ROOT_LABELS = {
    "Мои ближайшие задания",
    "Задания",
    "Мои ближайшие домашки",
    "Все уроки сегодня",
    "Мои занятия на неделю",
    "Прогресс",
    "Мои занятия",
    "Сегодня",
    "Расписание",
    "Домашки",
    "Ещё",
    "Ближайшие занятия",
    "Расписание на неделю",
    "Домашние задания",
    "Предметы",
    "Ученики",
    "Дети",
    "Оплаты",
    "Моё расписание",
    "Мои курсы",
    "Добавить занятие",
    "Тренажёры",
    "🏠 Главное меню",
}
DAYS = ("Пн", "Вт", "Ср", "Чт", "Пт", "Сб", "Вс")
LESSON_STATUSES = {
    "planned": "Запланировано",
    "completed": "Состоялось",
    "cancelled": "Отменено",
    "missed": "Не состоялся",
    "unknown": "Не подтверждено",
}
HW_MARKS = {
    "assigned": ("Нет", "Нет"),
    "submitted": ("Да", "Нет"),
    "revision": ("Да", "На доработке"),
    "checked": ("Да", "Да"),
    "partial": ("Да", "Частично принято"),
    "cancelled": ("—", "—"),
}
NOTE_STATUSES = {
    "planned": "Предложенная ревизия",
    "unverified": "Результат не показан",
    "checked": "Результат показан",
}
FORMATS = {"online": "Онлайн", "offline": "Очно", "unknown": "Формат уточняется"}
TIMEZONE_IMPORT_NOTE = (
    "Время принято местным для Черногории; часовой пояс в исходной переписке прямо не подтверждён."
)


def visible_notes(value: str) -> str:
    return value.replace(TIMEZONE_IMPORT_NOTE, "").strip()


def numbered_rows(items: list[InlineKeyboardButton]) -> list[list[InlineKeyboardButton]]:
    return [items[i : i + 4] for i in range(0, len(items), 4)]


def numbered_page(
    items: list[InlineKeyboardButton], page: int, prefix: str
) -> list[list[InlineKeyboardButton]]:
    rows = numbered_rows(items[:PAGE_SIZE])
    nav = []
    if page:
        nav.append(button("←", f"{prefix}:{page - 1}"))
    if len(items) > PAGE_SIZE:
        nav.append(button("→", f"{prefix}:{page + 1}"))
    if nav:
        rows.append(nav)
    return rows


def lesson_status_label(lesson: Lesson) -> str:
    label = LESSON_STATUSES[lesson.status]
    if lesson.status == "cancelled" and lesson.cancellation_reason:
        reason = crm.CANCELLATION_REASONS.get(lesson.cancellation_reason)
        return f"Отменено заранее · {reason.lower()}" if reason else label
    if lesson.status == "missed" and lesson.missed_reason:
        reason = crm.MISSED_REASONS.get(lesson.missed_reason)
        if reason:
            label += f" · {reason.lower()}"
    return label


def lesson_calendar_label(lesson: Lesson, name: str, *, mark_completed: bool = True) -> str:
    if lesson.status in {"missed", "cancelled"}:
        name += f" ({lesson_status_label(lesson).lower()})"
    elif lesson.status == "completed" and mark_completed:
        name = "✓ " + name
    if lesson.replaces_lesson_id:
        name += " · замена"
    return name


def lesson_cells(v: crm.LessonView, number: int) -> tuple[str, ...]:
    lesson = v.lesson
    when = f"{DAYS[lesson.scheduled_date.weekday()]} {lesson.scheduled_date:%d.%m} "
    when += lesson_time_label(lesson)
    status = lesson_status_label(lesson)
    if lesson.status == "planned":
        status = "Факт?" if lesson.scheduled_date < crm.local_today(lesson.timezone) else "План"
    if lesson.certainty != "confirmed":
        status += " · уточнить"
    elif lesson.status == "planned" and lesson.local_start is not None:
        status += " · подтверждено"
    return (
        str(number),
        when,
        f"{v.student.name} · {v.subject.name}" + (" · замена" if lesson.replaces_lesson_id else ""),
        v.course.teacher_name,
        status,
    )


def calendar_row(v: crm.LessonView, number: int, *, bold: bool) -> tuple[str, ...] | BoldRow:
    cells = lesson_cells(v, number)
    return BoldRow(cells) if bold else cells


LESSON_COLUMNS = ("№", "Когда", "Ученик · предмет", "Учитель", "Статус")


def lesson_time_label(item: Lesson | ScheduleRule) -> str:
    if item.local_start is not None:
        return item.local_start.strftime("%H:%M")
    if item.lesson_number is not None:
        return f"урок {item.lesson_number}"
    return "время?"


async def subject_material_rows(
    session: AsyncSession, actor: User, subject_id: int, *, textbooks: bool = False
) -> list[list[InlineKeyboardButton]]:
    counts = await materials.category_counts(
        session, await materials.current_query(session, actor, subject_id)
    )
    total = sum(counts.values())
    rows = []
    if total:
        rows.append([button(f"Материалы предмета · {total}", f"c:materials:{subject_id}:0")])
    books = counts.get("textbook", 0)
    if textbooks and books:
        label = "Учебник" if books == 1 else f"Учебники · {books}"
        rows.append([button(label, f"c:materials:{subject_id}:0:textbook:0")])
    return rows


async def lesson_material_rows(
    session: AsyncSession, actor: User, subject_id: int, lesson_id: int
) -> list[list[InlineKeyboardButton]]:
    counts = await materials.category_counts(
        session, await materials.current_query(session, actor, subject_id, lesson_id=lesson_id)
    )
    total = sum(counts.values())
    if not total:
        return []
    return [[button(f"Материалы урока · {total}", f"c:materials:{subject_id}:0:all:{lesson_id}")]]


def button(label: str, data: str) -> InlineKeyboardButton:
    return InlineKeyboardButton(text=label[:100], callback_data=data)


def keyboard(
    rows: list[list[InlineKeyboardButton]], back: str | None = "c:home"
) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[*rows, *([[button("Назад", back)]] if back else [])]
    )


def paged_rows(
    items: list[InlineKeyboardButton], page: int, prefix: str
) -> list[list[InlineKeyboardButton]]:
    page = max(0, min(page, max(0, (len(items) - 1) // PAGE_SIZE)))
    rows = [[item] for item in items[page * PAGE_SIZE : (page + 1) * PAGE_SIZE]]
    nav = []
    if page:
        nav.append(button("Предыдущие", f"{prefix}:{page - 1}"))
    if (page + 1) * PAGE_SIZE < len(items):
        nav.append(button("Следующие", f"{prefix}:{page + 1}"))
    if nav:
        rows.append(nav)
    return rows


def escaped_text(text: str) -> str:
    # Split before escaping, so even long uploaded text cannot split an HTML entity or tag.
    return "\n".join(
        escape(line[i : i + 450])
        for line in text.splitlines()
        for i in range(0, max(1, len(line)), 450)
    )


def page_offset(page: int, size: int = PAGE_SIZE) -> int:
    if not 0 <= page <= 100000:
        raise ValueError("Страница недоступна.")
    return page * size


def database_page(
    items: list[InlineKeyboardButton], page: int, prefix: str
) -> list[list[InlineKeyboardButton]]:
    rows = [[item] for item in items[:PAGE_SIZE]]
    navigation = []
    if page:
        navigation.append(button("Предыдущие", f"{prefix}:{page - 1}"))
    if len(items) > PAGE_SIZE:
        navigation.append(button("Следующие", f"{prefix}:{page + 1}"))
    if navigation:
        rows.append(navigation)
    return rows


async def send_page(
    message: Message,
    text: str,
    markup: InlineKeyboardMarkup | None = None,
    *,
    replace: bool = False,
) -> None:
    chunks: list[str] = []
    current = ""
    for line in text.splitlines():
        if len(current) + len(line) + 1 > 3500:
            chunks.append(current)
            current = ""
        current += ("\n" if current else "") + line
    if current:
        chunks.append(current)
    if replace and chunks:
        assert message.bot is not None
        try:
            await message.bot.edit_message_text(
                chat_id=message.chat.id,
                message_id=message.message_id,
                text=chunks[0],
                parse_mode="HTML",
                reply_markup=markup if len(chunks) == 1 else None,
            )
        except TelegramBadRequest as exc:
            reason = exc.message.lower()
            if "message is not modified" not in reason:
                if not any(
                    s in reason
                    for s in (
                        "message to edit not found",
                        "message can't be edited",
                        "message_id_invalid",
                    )
                ):
                    raise
                await message.answer(chunks[0], reply_markup=markup if len(chunks) == 1 else None)
        chunks = chunks[1:]
        if not chunks:
            return
    for chunk in chunks[:-1]:
        await message.answer(chunk)
    await message.answer(chunks[-1] if chunks else "Пока нет записей.", reply_markup=markup)


def root_keyboard(role: str) -> ReplyKeyboardMarkup:
    rows = [["Сегодня", "Мои занятия на неделю" if role in {"admin", "teacher"} else "Расписание"]]
    if role == "teacher":
        rows.extend([["Расписание", "Задания"], ["Мои курсы", "Ещё"]])
    elif role == "student":
        rows = [["Мои ближайшие задания"], ["Сегодня", "Расписание"], ["Предметы", "Ещё"]]
    elif role == "admin":
        rows.extend(
            [["Все уроки сегодня"], ["Расписание", "Задания"], ["Ученики", "Оплаты"], ["Ещё"]]
        )
    else:
        rows.extend([["Задания", "Прогресс"], ["Дети", "Оплаты"], ["Ещё"]])
    return ReplyKeyboardMarkup(
        keyboard=[[KeyboardButton(text=t) for t in row] for row in rows],
        resize_keyboard=True,
        is_persistent=True,
    )


async def home(message: Message, app: Application, user: User) -> None:
    from app.crm.dashboard import day_page, homework_page, students_for

    async with app.sessions() as session, session.begin():
        students = await students_for(session, user, own=user.role in {"admin", "teacher"})
    title = {
        "admin": "Кабинет учителя",
        "parent": "Семейный кабинет",
        "student": "Мой учебный день",
        "teacher": "Кабинет преподавателя",
    }[user.role]
    names = ", ".join(s.name for s in students[:8])
    text = f"<b>{title}</b>\n"
    if names:
        text += escape(names) + ("…" if len(students) > 8 else "") + "\n\n"
    text += (
        "«Сегодня» — все ваши уроки дня. «Мои занятия на неделю» — ваша неделя по обоим детям."
        if user.role == "admin"
        else "Неделя ваших уроков — в «Мои занятия на неделю»."
        if user.role == "teacher"
        else "Ближайшие домашки — ниже. Открой задание, материалы или сразу сдай работу."
        if user.role == "student"
        else "Сегодня — занятия дня. Неделя — в разделе «Расписание»."
    )
    await message.answer(text, reply_markup=root_keyboard(user.role))
    async with app.sessions() as session, session.begin():
        if user.role == "student":
            await homework_page(message, app, session, user)
        else:
            await day_page(message, app, session, user, history=user.role == "admin")


async def students_page(
    message: Message, session: AsyncSession, actor: User, page: int = 0
) -> None:
    students = await crm.visible_students(session, actor, schedule=True)
    items = [button(s.name, f"c:student:{s.student_id}") for s in students]
    rows = paged_rows(items, page, "c:students")
    if actor.role == "admin":
        rows.append([button("Добавить ученика", "c:newstudent")])
    await send_page(
        message,
        "<b>Ученики</b>" if actor.role in {"admin", "teacher"} else "<b>Дети</b>",
        keyboard(rows),
    )


async def student_page(
    message: Message, session: AsyncSession, actor: User, student_id: int
) -> None:
    student = await crm.require_student(session, actor, student_id, schedule=True)
    parents = (
        await session.scalars(
            select(User.display_name)
            .join(GuardianStudent, GuardianStudent.guardian_id == User.id)
            .where(GuardianStudent.student_id == student_id)
        )
    ).all()
    rows = [
        [
            button("Расписание", f"c:week:{student_id}:0:0"),
            button("Предметы", f"c:subjects:{student_id}"),
        ],
        [button("Домашние задания", f"c:hwlist:{student_id}:0:0")],
        [
            button(
                "Незакрытые задания" if actor.role == "parent" else "Незакрытые задания / ревизия",
                f"j:revision:{student_id}:0:0",
            )
        ],
        [button("Прогресс", f"j:studentreport:{student_id}")],
    ]
    if actor.role != "teacher":
        rows.append([button("Ревизии и следующие шаги", f"c:notes:{student_id}:0")])
    if actor.role == "admin":
        rows.extend(
            [
                [button("Подключить родителя", f"c:parent:{student_id}")],
                [button("Создать счёт для оплаты", f"c:newaccount:{student_id}")],
            ]
        )
    text = f"<b>{escape(student.name)}</b>"
    if parents and actor.role != "teacher":
        text += "\nРодители: " + escape(", ".join(parents))
    await send_page(message, text, keyboard(rows, "c:students:0"))


async def subjects_page(
    message: Message,
    session: AsyncSession,
    actor: User,
    student_id: int,
    *,
    school: bool = False,
) -> None:
    student = await crm.require_student(session, actor, student_id, schedule=True)
    family_read = await crm.can_read_family_homework(session, actor, student_id)
    query = (
        select(StudentSubject, Subject)
        .join(Subject, Subject.code == StudentSubject.subject_code)
        .where(StudentSubject.student_id == student_id)
        .order_by(Subject.name)
    )
    if actor.role == "teacher" and not family_read:
        query = query.where(
            select(Course.id)
            .where(Course.subject_id == StudentSubject.id, Course.teacher_user_id == actor.id)
            .exists()
        )
    elif actor.role != "admin":
        # Hide an empty subject after its last course was archived, while keeping
        # teacher access to the archive and any subject with actual learning work.
        any_course = select(Course.id).where(Course.subject_id == StudentSubject.id).exists()
        active_course = (
            select(Course.id)
            .where(Course.subject_id == StudentSubject.id, Course.is_active.is_(True))
            .exists()
        )
        homework = select(Homework.id).where(Homework.subject_id == StudentSubject.id).exists()
        material = (
            select(SubjectMaterial.id)
            .where(
                SubjectMaterial.subject_id == StudentSubject.id, SubjectMaterial.is_active.is_(True)
            )
            .exists()
        )
        module = (
            select(SubjectModule.subject_id)
            .where(SubjectModule.subject_id == StudentSubject.id, SubjectModule.enabled.is_(True))
            .exists()
        )
        query = query.where(~any_course | active_course | homework | module | material)
    rows = (await session.execute(query)).all()
    school_rows = [(ss, s) for ss, s in rows if s.code.startswith("school_")]
    visible = (
        school_rows if school else [(ss, s) for ss, s in rows if not s.code.startswith("school_")]
    )
    buttons = [[button(subject.name, f"c:subject:{ss.id}")] for ss, subject in visible]
    if school_rows and not school:
        buttons.append(
            [button(f"Школьные предметы · {len(school_rows)}", f"c:schoolsubjects:{student_id}")]
        )
    if actor.role == "admin" and not school:
        buttons.append([button("Добавить предмет", f"c:addsubject:{student_id}")])
    await send_page(
        message,
        f"<b>{'Школа' if school else 'Предметы'} · {escape(student.name)}</b>",
        keyboard(buttons, f"c:subjects:{student_id}" if school else f"c:student:{student_id}"),
    )


async def subject_page(
    message: Message, app: Application, session: AsyncSession, actor: User, subject_id: int
) -> None:
    ss = await crm.require_subject(session, actor, subject_id, read_only=True)
    student = await crm.require_student(session, actor, ss.student_id, schedule=True)
    family_read = await crm.can_read_family_homework(session, actor, ss.student_id)
    from app.crm.journal import available_sections

    subject = await session.get(Subject, ss.subject_code)
    assert subject
    program, assessments = await available_sections(session, actor, subject_id)
    assignments = (
        await session.scalars(
            select(SubjectModule).where(
                SubjectModule.subject_id == subject_id, SubjectModule.enabled.is_(True)
            )
        )
    ).all()
    allowed = {a.topic_id for a in assignments} if actor.role != "teacher" else set()
    material_rows = await subject_material_rows(session, actor, subject_id, textbooks=True)
    rows = [
        [subject_homework_button(subject_id)],
        *material_rows,
        [
            button("Что прошли", f"j:choose:{subject_id}:history"),
            *([button("Программа", f"j:choose:{subject_id}:program")] if program else []),
        ],
        [
            button("Итоги месяца", f"j:choose:{subject_id}:summary"),
            *([button("Проверочные", f"j:choose:{subject_id}:assessments")] if assessments else []),
        ],
    ]
    for index, topic in enumerate(app.registry.enabled_topics()):
        if topic.metadata.topic_id in allowed:
            title = topic.content(topic.metadata.title_key)
            if actor.role == "student":
                rows.append([button(title, f"c:module:{subject_id}:{index}")])
            else:
                rows.append(
                    [button("Прогресс: " + title, f"c:moduleprogress:{subject_id}:{index}")]
                )
    course_query = select(Course).where(Course.subject_id == subject_id, Course.is_active.is_(True))
    if actor.role == "teacher" and not family_read:
        course_query = course_query.where(Course.teacher_user_id == actor.id)
    courses = (await session.scalars(course_query.order_by(Course.id))).all()
    if not material_rows and (
        actor.role == "admin"
        or actor.role == "teacher"
        and any(c.teacher_user_id == actor.id for c in courses)
    ):
        rows.insert(1, [button("Добавить материал", f"c:materials:{subject_id}:0")])
    rows.extend(
        [
            [
                button(
                    ("Обсуждается: " if c.planning_status == "proposed" else "Занятия: ")
                    + c.teacher_name,
                    f"c:course:{c.id}",
                )
            ]
            for c in courses
        ]
    )
    if actor.role != "teacher" or any(c.teacher_user_id == actor.id for c in courses):
        rows.append([button("Записать домашнее задание", f"c:newhw:{subject_id}")])
    if actor.role == "admin":
        rows.extend(
            [
                [button("Добавить преподавателя / курс", f"c:newcourse:{subject_id}")],
                [button("Настроить учебные модули", f"c:modules:{subject_id}")],
            ]
        )
        archived = await session.scalar(
            select(Course.id)
            .where(Course.subject_id == subject_id, Course.is_active.is_(False))
            .limit(1)
        )
        if archived:
            rows.append([button("Архив курсов", f"c:archived:{subject_id}")])
    await send_page(
        message,
        f"<b>{escape(subject.name)} · {escape(student.name)}</b>",
        keyboard(rows, f"c:subjects:{ss.student_id}"),
    )


async def lesson_course_picker(
    message: Message, session: AsyncSession, actor: User, page: int = 0, *, manage: bool = False
) -> None:
    crm.require_staff(actor)
    query = (
        select(Course, Subject, StudentProfile)
        .join(StudentSubject, StudentSubject.id == Course.subject_id)
        .join(Subject, Subject.code == StudentSubject.subject_code)
        .join(StudentProfile, StudentProfile.student_id == StudentSubject.student_id)
        .join(User, User.id == StudentProfile.student_id)
        .where(Course.is_active.is_(True), User.is_active.is_(True), User.role == "student")
    )
    if actor.role == "teacher" or manage:
        query = query.where(Course.teacher_user_id == actor.id)
    courses = (
        await session.execute(
            query.order_by(StudentProfile.name, Subject.name, Course.id)
            .offset(page_offset(page))
            .limit(PAGE_SIZE + 1)
        )
    ).all()
    rows = database_page(
        [
            button(
                f"{s.name} · {subject.name}" + ("" if manage else f" · {c.teacher_name}"),
                f"c:course:{c.id}" if manage else f"c:onelesson:{c.id}",
            )
            for c, subject, s in courses
        ],
        page,
        "c:mycourses" if manage else "c:addlesson",
    )
    description = (
        "Откройте курс, чтобы добавить урок, домашку или изменить расписание."
        if manage
        else "Выберите ученика и курс."
    )
    if not courses:
        description = "Курсы ещё не назначены. Обратитесь к владельцу бота."
    await send_page(
        message,
        ("<b>Мои курсы</b>\n" if manage else "<b>Добавить занятие</b>\n") + description,
        keyboard(rows),
    )


def lesson_label(view: crm.LessonView) -> str:
    lesson = view.lesson
    clock = lesson_time_label(lesson)
    mark = " · предварительно" if lesson.certainty == "tentative" else ""
    if lesson.status in {"completed", "cancelled", "missed"}:
        mark += " · " + LESSON_STATUSES[lesson.status].lower()
    return (
        f"{lesson.scheduled_date:%d.%m} {clock} · {view.student.name} · {view.subject.name}{mark}"
    )


async def week_page(
    message: Message,
    app: Application,
    session: AsyncSession,
    actor: User,
    student_id: int = 0,
    offset: int = 0,
    page: int = 0,
    own_only: bool = False,
) -> None:
    if not -52 <= offset <= 52:
        raise ValueError("Выберите неделю в пределах года.")
    timezone = app.settings.default_timezone
    if student_id:
        timezone = (
            await crm.require_student(session, actor, student_id, schedule=not own_only)
        ).timezone
    start = crm.week_start(crm.local_today(timezone)) + timedelta(weeks=offset)
    end = start + timedelta(days=6)
    lessons = await crm.list_lessons(session, actor, start, end, student_id or None, own_only)
    prefix = "c:ownweek" if own_only else "c:week"
    title = "Мои занятия" if own_only else "Расписание"
    title += f" · {start:%d.%m}–{end:%d.%m.%Y}"
    ids = (
        [student_id]
        if student_id
        else [
            s.student_id for s in await crm.visible_students(session, actor, schedule=not own_only)
        ]
    )
    uncertain = (
        await session.execute(
            select(Course, Subject, StudentProfile)
            .join(StudentSubject, StudentSubject.id == Course.subject_id)
            .join(Subject, Subject.code == StudentSubject.subject_code)
            .join(StudentProfile, StudentProfile.student_id == StudentSubject.student_id)
            .where(
                StudentSubject.student_id.in_(ids),
                Course.is_active.is_(True),
                crm.teacher_schedule_scope(actor.id, own_only=own_only)
                if own_only or actor.role == "teacher"
                else true(),
                ~select(ScheduleRule.id)
                .where(
                    ScheduleRule.course_id == Course.id,
                    ScheduleRule.weekday.is_not(None),
                    ScheduleRule.certainty != "unscheduled",
                    ScheduleRule.valid_from <= end,
                    ScheduleRule.valid_until.is_(None) | (ScheduleRule.valid_until >= start),
                )
                .exists(),
            )
            .order_by(Course.id)
        )
    ).all()
    extra_tables = []
    if uncertain:
        extra_tables.append(
            Table(
                ("№", "Ученик · предмет", "Учитель", "Статус"),
                [
                    (
                        f"Б{i}",
                        f"{student.name} · {subject.name}",
                        c.teacher_name,
                        "Обсуждается" if c.planning_status == "proposed" else "Время?",
                    )
                    for i, (c, subject, student) in enumerate(uncertain[:8], 1)
                ],
                "Без постоянного расписания",
                collapsed=True,
            )
        )
    summary = (
        "Нажмите номер, чтобы открыть занятие."
        if lessons or uncertain
        else "Занятий на эту неделю нет."
    )
    # Rich messages support a complete weekly table. The old eight-row page and
    # regular-message size guard unnecessarily fragmented even a family's week.
    # Keep a bounded page for large school-wide views, with every row accessible.
    now = datetime.now(UTC)
    cells = [
        calendar_row(
            view,
            number,
            bold=view.lesson.scheduled_date == crm.local_today(view.lesson.timezone, now),
        )
        for number, view in enumerate(lessons, 1)
    ]
    groups: list[list[tuple[str, ...] | BoldRow]] = []
    current: list[tuple[str, ...] | BoldRow] = []
    for cell in cells:
        candidate = [*current, cell]
        packets = render_tables(
            title,
            [Table(LESSON_COLUMNS, candidate), *extra_tables],
            summary=summary,
            limit=WEEK_MESSAGE_LIMIT,
        )
        if current and (len(candidate) > WEEK_BUTTON_LIMIT or len(packets) > 1):
            groups.append(current)
            current = [cell]
        else:
            current = candidate
    groups.append(current)
    page = max(0, min(page, len(groups) - 1))
    selected = groups[page]
    first = sum(len(group) for group in groups[:page])
    rows = numbered_rows(
        [
            button(str(first + i), f"c:lesson:{view.lesson.id}")
            for i, view in enumerate(lessons[first : first + len(selected)], 1)
        ]
    )
    if len(groups) > 1:
        navigation = []
        if page:
            navigation.append(
                button("Предыдущие занятия", f"{prefix}:{student_id}:{offset}:{page - 1}")
            )
        if page + 1 < len(groups):
            navigation.append(
                button("Следующие занятия", f"{prefix}:{student_id}:{offset}:{page + 1}")
            )
        rows.append(navigation)
    if uncertain:
        rows.extend(
            numbered_rows(
                [
                    button(f"Б{i}", f"c:course:{c.id}")
                    for i, (c, _, _) in enumerate(uncertain[:8], 1)
                ]
            )
        )
    rows.append(
        [
            button("Неделя раньше", f"{prefix}:{student_id}:{offset - 1}:0"),
            button("Неделя позже", f"{prefix}:{student_id}:{offset + 1}:0"),
        ]
    )
    rows.append([button("Текущая неделя", f"{prefix}:{student_id}:0:0")])
    await send_tables(
        message,
        title,
        [Table(LESSON_COLUMNS, selected), *extra_tables],
        keyboard(rows),
        summary=summary,
        limit=WEEK_MESSAGE_LIMIT,
    )


async def next_page(
    message: Message, app: Application, session: AsyncSession, actor: User, page: int = 0
) -> None:
    now = datetime.now(UTC)
    today = crm.local_today(app.settings.default_timezone, now)
    lessons = await crm.list_lessons(
        session, actor, today - timedelta(days=2), today + timedelta(days=28)
    )
    today_lessons: list[tuple[crm.LessonView, bool]] = []
    yesterday_lessons: list[tuple[crm.LessonView, bool]] = []
    future_lessons: list[tuple[crm.LessonView, bool]] = []
    for view in lessons:
        lesson = view.lesson
        if lesson.status in {"cancelled", "missed"}:
            continue
        local_today = crm.local_today(lesson.timezone, now)
        if lesson.scheduled_date == local_today:
            start = crm.lesson_start_at(lesson)
            remaining = lesson.status == "planned" and start is not None and start > now
            today_lessons.append((view, remaining))
        elif lesson.scheduled_date == local_today - timedelta(days=1):
            yesterday_lessons.append((view, False))
        elif lesson.scheduled_date > local_today and lesson.status == "planned":
            future_lessons.append((view, False))
    yesterday_lessons.reverse()
    offset = page_offset(page, NEXT_PAGE_SIZE)
    groups = (
        ("Сегодня", today_lessons),
        ("Вчера", yesterday_lessons),
        ("Предстоящие", future_lessons),
    )
    selected: list[crm.LessonView] = []
    tables = []
    first = 0
    for title, group in groups:
        window = group[max(0, offset - first) : max(0, offset + NEXT_PAGE_SIZE - first)]
        if window:
            tables.append(
                Table(
                    LESSON_COLUMNS,
                    [
                        calendar_row(view, i, bold=bold)
                        for i, (view, bold) in enumerate(window, offset + len(selected) + 1)
                    ],
                    title,
                )
            )
            selected.extend(view for view, _ in window)
        first += len(group)
    rows = numbered_rows(
        [
            button(str(i), f"c:lesson:{view.lesson.id}")
            for i, view in enumerate(selected, offset + 1)
        ]
    )
    nav = []
    if page:
        nav.append(button("← Предыдущие", f"c:next:{page - 1}"))
    if offset + NEXT_PAGE_SIZE < first:
        nav.append(button("Следующие →", f"c:next:{page + 1}"))
    if nav:
        rows.append(nav)
    await send_tables(
        message,
        "Ближайшие занятия",
        tables,
        keyboard(rows),
        summary="Нажмите номер для подробностей." if selected else "Ближайших занятий нет.",
        limit=WEEK_MESSAGE_LIMIT,
    )


async def upcoming_lesson_buttons(
    session: AsyncSession, actor: User, view: crm.LessonView
) -> list[list[InlineKeyboardButton]]:
    upcoming = await crm.next_course_lesson(session, actor, view.course.id)
    if upcoming:
        rows = [[button("Ближайший урок", f"c:upcominglesson:{view.lesson.id}")]]
        if (
            actor.role != "teacher"
            or view.course.teacher_user_id == actor.id
            or await crm.can_read_family_homework(session, actor, view.student.student_id)
        ):
            rows.append([button("Домашка к ближайшему уроку", f"c:upcominghw:{view.lesson.id}")])
        return rows
    return (
        [[button("Мои ближайшие задания", "d:hw:0:active:0:0:nearest")]]
        if actor.role == "student"
        else []
    )


def subject_homework_button(subject_id: int) -> InlineKeyboardButton:
    return button("Все задания по предмету", HomeworkContext("subject", scope_id=subject_id).back)


def lesson_action_buttons(
    lesson: Lesson, now: datetime | None = None
) -> list[list[InlineKeyboardButton]]:
    if lesson.status == "cancelled":
        return []
    if not crm.lesson_has_started(lesson, now) and lesson.status != "completed":
        return [
            [
                button("Перенести", f"c:move:{lesson.id}"),
                button("Отменить на эту дату", f"h:lesson:{lesson.id}"),
            ]
        ]
    if lesson.status in {"completed", "missed"}:
        return [[button("Изменить статус", f"c:lessonresult:{lesson.id}")]]
    return [
        [
            button("Перенести", f"c:move:{lesson.id}"),
            button("Не состоялся", f"c:lessonmiss:{lesson.id}"),
        ]
    ]


async def lesson_page(
    message: Message,
    session: AsyncSession,
    actor: User,
    lesson_id: int,
    *,
    back: str = "c:home",
    more: bool = False,
    replace: bool = False,
) -> None:
    v = await crm.lesson_view(session, actor, lesson_id)
    lesson = v.lesson
    staff = actor.role in {"admin", "teacher"}
    own_or_admin = staff and (actor.role == "admin" or v.course.teacher_user_id == actor.id)
    can_view_history = own_or_admin or (
        actor.role == "teacher"
        and await crm.can_read_family_homework(session, actor, v.student.student_id)
    )
    history = crm.lesson_is_history(lesson)
    upcoming_rows = await upcoming_lesson_buttons(session, actor, v) if history else []
    text = f"<b>{escape(v.subject.name)} · {escape(v.student.name)}</b>\n"
    if lesson.is_superseded:
        text = "<b>История · заменённая запись</b>\n\n" + text
    clock = lesson_time_label(lesson)
    text += f"{DAYS[lesson.scheduled_date.weekday()]} {lesson.scheduled_date:%d.%m.%Y} · {clock}"
    text += f"\n{escape(v.course.teacher_name)} · {FORMATS.get(v.course.format, 'Формат?')}"
    if lesson.is_superseded:
        text += (
            "\n\nЭта запись заменена при изменении постоянного расписания."
            "\nАктуальные занятия показаны в обновлённой неделе."
        )
        await send_page(
            message,
            text,
            keyboard(
                [
                    *upcoming_rows,
                    *([[subject_homework_button(v.course.subject_id)]] if can_view_history else []),
                    [button("Открыть актуальное расписание", f"c:lessonweek:{lesson.id}")],
                    [button("Постоянное расписание", f"c:course:{v.course.id}")],
                ]
            ),
        )
        return
    text += "\n" + (
        "✓ Урок состоялся" if lesson.status == "completed" else lesson_status_label(lesson)
    )
    if lesson.cancellation_reason:
        rows = []
        if own_or_admin:
            rows.append([button("Вернуть в расписание", f"c:restorelesson:{lesson.id}")])
        rows.extend(await upcoming_lesson_buttons(session, actor, v))
        await send_page(message, text, keyboard(rows, back), replace=replace)
        return
    if lesson.replaces_lesson_id:
        original = await session.get(Lesson, lesson.replaces_lesson_id)
        if original:
            text += f"\nВзамен урока от {original.scheduled_date:%d.%m.%Y}."
    makeup = await session.scalar(select(Lesson).where(Lesson.replaces_lesson_id == lesson.id))
    linked_rows = []
    if lesson.replaces_lesson_id:
        linked_rows.append([button("Исходный урок", f"c:lesson:{lesson.replaces_lesson_id}")])
    if makeup:
        text += f"\nЗамена: {makeup.scheduled_date:%d.%m.%Y} · {lesson_time_label(makeup)}"
        text += f" · {lesson_status_label(makeup).lower()}."
        linked_rows.append([button("Открыть замену", f"c:lesson:{makeup.id}")])
    if lesson.certainty == "tentative":
        text += "\nРасписание предварительное."
    if lesson.topic:
        text += "\n\n<b>Тема</b>\n" + escaped_text(
            lesson.topic if more else short(lesson.topic, 400)
        )
    outcome = await session.get(LessonOutcome, lesson.id)
    if outcome:
        text += "\n\n<b>Фактически прошли</b>\n" + escaped_text(short(outcome.actual_topics, 500))
        if outcome.observation:
            text += "\n" + escaped_text(short(outcome.observation, 300))
    notes = visible_notes(lesson.notes or v.course.notes)
    if notes and more:
        text += "\n\n" + escaped_text(notes)
    schedule_rows = [
        [button("Расписание на неделю этого урока", f"c:lessonweek:{lesson.id}")],
        [button("Курс и расписание", f"c:course:{v.course.id}")],
    ]
    if actor.role == "teacher" and v.course.teacher_user_id != actor.id:
        schedule_rows = [*linked_rows, *upcoming_rows, *schedule_rows]
        if can_view_history:
            subject_id = v.course.subject_id
            schedule_rows = [
                [button("Домашка к этому уроку", f"c:lessonhwlist:{lesson.id}:0")],
                [subject_homework_button(subject_id)],
                *await lesson_material_rows(session, actor, subject_id, lesson.id),
                *await subject_material_rows(session, actor, subject_id),
                *schedule_rows,
            ]
        await send_page(message, text, keyboard(schedule_rows, back), replace=replace)
        return
    reports = (
        await session.execute(
            select(LessonReport, User.display_name)
            .outerjoin(User, User.id == LessonReport.actor_id)
            .where(LessonReport.lesson_id == lesson.id)
            .order_by(LessonReport.id.desc())
            .limit(5)
        )
    ).all()
    if reports and more:
        text += "\n\n<b>Отметки участников</b>"
        for report, name in reports:
            text += "\n" + escape(
                f"{name or 'Удалённый аккаунт'}: {LESSON_STATUSES[report.status]}"
            )
    label = "Подтвердить" if actor.role in {"admin", "teacher"} else "Сообщить"
    has_homework = bool(
        (await crm.homework_for_lessons(session, actor, [v], include_issued=False))[lesson.id]
    )
    homework_action = (
        f"c:lessonhwlist:{lesson.id}:0"
        if has_homework or not staff
        else f"c:newlessonhw:{lesson.id}"
    )
    rows = [
        [
            button(
                "✓ Состоялось" if lesson.status == "completed" else f"{label}: состоялось",
                "d:noop" if lesson.status == "completed" else f"c:report:{lesson.id}:completed",
            )
        ],
        [
            button(
                "Домашка к этому уроку"
                if history or has_homework or not staff
                else "Добавить домашку",
                f"c:lessonhwlist:{lesson.id}:0" if history else homework_action,
            )
        ],
    ]
    if history:
        if lesson.status == "completed":
            rows.pop(0)
        rows = [*upcoming_rows, *rows]
    if staff:
        rows.extend(lesson_action_buttons(lesson))
        if lesson.status == "missed" and not makeup:
            rows.append([button("Назначить замену", f"c:makeup:{lesson.id}")])
        rows.append([subject_homework_button(v.course.subject_id)])
        rows.append([button("Записать итоги урока", f"j:editoutcome:{lesson.id}")])
        rows.append([button("Добавить материал урока", f"j:lessonmaterial:{lesson.id}")])
    rows.extend(linked_rows)
    rows.extend(await lesson_material_rows(session, actor, v.course.subject_id, lesson.id))
    rows.append([button("Итоги и пройденные темы", f"j:outcome:{lesson.id}")])
    rows.extend(await subject_material_rows(session, actor, v.course.subject_id))
    if actor.role in {"admin", "teacher"}:
        if lesson.status == "cancelled":
            rows.insert(0, [button("Вернуть в расписание", f"c:restorelesson:{lesson.id}")])
        if lesson.certainty == "tentative":
            rows.insert(0, [button("Подтвердить время занятия", f"c:confirmtime:{lesson.id}")])
        if more:
            rows.extend(
                [
                    [button("Записать тему", f"c:topic:{lesson.id}")],
                    [button("Добавить домашку", f"c:newlessonhw:{lesson.id}")],
                    [button("Выдано на этом уроке", f"c:issuedhwlist:{lesson.id}:0")],
                    [button("Факт не подтверждён", f"c:report:{lesson.id}:unknown")],
                ]
            )
    if more:
        rows.extend(
            [
                [
                    button(f"{label}: отменено", f"c:report:{lesson.id}:cancelled"),
                    *(
                        [button(f"{label}: не состоялся", f"c:report:{lesson.id}:missed")]
                        if not staff and crm.lesson_has_started(lesson)
                        else []
                    ),
                ],
                *([[subject_homework_button(v.course.subject_id)]] if not staff else []),
                *schedule_rows,
            ]
        )
    else:
        more_link = (
            f"d:lessonmore:{lesson.id}:{back[6:]}"
            if back.startswith("d:day:")
            else f"c:lessonmore:{lesson.id}"
        )
        if back.startswith("d:ownweek:"):
            more_link = f"d:ownlessonmore:{lesson.id}:{back[10:]}"
        rows.append([button("Подробнее и другие действия", more_link)])
    changes = (
        await session.scalars(
            select(CrmEvent)
            .where(CrmEvent.entity == "lesson", CrmEvent.entity_id == lesson.id)
            .order_by(CrmEvent.id.desc())
            .limit(3)
        )
    ).all()
    if changes and more:
        text += "\n\n<b>Последние изменения</b>\n" + "\n".join(
            escaped_text(e.description) for e in changes
        )
    await send_page(message, text, keyboard(rows, back), replace=replace)


async def course_page(message: Message, session: AsyncSession, actor: User, course_id: int) -> None:
    from app.crm.journal import available_sections

    c = await crm.require_course(session, actor, course_id, schedule=True)
    ss = await session.get(StudentSubject, c.subject_id)
    assert ss is not None
    subject = await session.get(Subject, ss.subject_code)
    assert subject
    rules = (
        await session.scalars(
            select(ScheduleRule)
            .where(
                ScheduleRule.course_id == c.id,
                ScheduleRule.valid_until.is_(None)
                | (ScheduleRule.valid_until >= crm.local_today(c.timezone)),
            )
            .order_by(ScheduleRule.id)
        )
    ).all()
    cells = []
    confirmations = []
    details = [("Описание курса", visible_notes(c.notes))]
    for rule in rules:
        if rule.certainty == "unscheduled":
            continue
        day = DAYS[rule.weekday] if rule.weekday is not None else "День не назначен"
        clock = lesson_time_label(rule)
        cells.append(
            (
                day,
                clock,
                "Еженедельно" if rule.interval_weeks == 1 else "Через неделю",
                f"{rule.valid_from:%d.%m.%Y}",
                "Уточнить" if rule.certainty == "tentative" else "Подтверждено",
            )
        )
        if rule.notes:
            details.append((f"Уточнения · {day} {clock}", visible_notes(rule.notes)))
        if rule.certainty == "tentative":
            confirmations.append(
                [button(f"Подтвердить {day} · {clock}", f"c:confirmrule:{c.id}:{rule.id}")]
            )
    rows = []
    read_only = actor.role == "teacher" and c.teacher_user_id != actor.id
    if actor.role in {"admin", "teacher"} and c.is_active and not read_only:
        rows.extend(confirmations)
        rows.extend(
            [
                [button("Добавить разовое занятие", f"c:onelesson:{c.id}")],
                [button("Изменить постоянное расписание", f"c:rule:{c.id}")],
                [button("Добавить домашку", f"c:newcoursehw:{c.id}")],
                [button("Изменить описание курса", f"c:coursenote:{c.id}")],
            ]
        )
        if actor.role == "admin":
            rows.extend(
                [
                    [button("Доступ преподавателя", f"c:assignteacher:{c.id}")],
                    [button("Настройки курса", f"c:editcourse:{c.id}")],
                    [button("Убрать курс из расписания", f"c:archive:{c.id}")],
                ]
            )
    if not read_only or await crm.can_read_family_homework(session, actor, ss.student_id):
        rows.append([button("Домашние задания курса", f"c:coursehwlist:{c.id}:0")])
        rows.extend(await subject_material_rows(session, actor, ss.id))
        program, assessments = await available_sections(session, actor, ss.id, c.id)
        rows += [
            [
                button("Что прошли", f"j:history:{c.id}:0"),
                *([button("Программа", f"j:program:{c.id}:0")] if program else []),
            ],
            [
                button("Итоги месяца", f"j:summary:{c.id}:0"),
                *([button("Проверочные", f"j:assessments:{c.id}:0")] if assessments else []),
            ],
        ]

    tables = [Table(("День", "Время", "Повтор", "С", "Статус"), cells)] if c.is_active else []
    if not c.is_active:
        history = (
            await session.scalars(
                select(Lesson)
                .where(Lesson.course_id == c.id)
                .order_by(Lesson.scheduled_date.desc(), Lesson.id.desc())
                .limit(8)
            )
        ).all()
        tables.append(
            Table(
                ("Дата", "Время", "Статус"),
                [
                    (
                        f"{lesson.scheduled_date:%d.%m.%Y}",
                        lesson.local_start.strftime("%H:%M") if lesson.local_start else "—",
                        "Заменено расписанием"
                        if lesson.is_superseded
                        else lesson_status_label(lesson),
                    )
                    for lesson in history
                ],
                "Сохранённые записи",
            )
        )
        if actor.role == "admin":
            rows.append([button("Вернуть курс в расписание", f"c:restore:{c.id}")])
    await send_tables(
        message,
        f"{subject.name} · {c.teacher_name}",
        tables,
        keyboard(rows, f"c:week:{ss.student_id}:0:0" if read_only else f"c:subject:{ss.id}"),
        summary=(
            FORMATS.get(c.format, "Формат?")
            + (" · Курс в архиве" if not c.is_active else "")
            + (" · Без постоянного расписания" if c.is_active and not cells else "")
        ),
        details=details,
    )


async def archived_courses(
    message: Message, session: AsyncSession, actor: User, subject_id: int
) -> None:
    crm.require_admin(actor)
    await crm.require_subject(session, actor, subject_id)
    courses = (
        await session.scalars(
            select(Course)
            .where(Course.subject_id == subject_id, Course.is_active.is_(False))
            .order_by(Course.id)
        )
    ).all()
    await send_page(
        message,
        "<b>Архив курсов</b>",
        keyboard(
            [[button(c.teacher_name, f"c:course:{c.id}")] for c in courses],
            f"c:subject:{subject_id}",
        ),
    )


async def homework_list(
    message: Message,
    session: AsyncSession,
    actor: User,
    student_id: int = 0,
    subject_id: int = 0,
    page: int = 0,
    *,
    course_id: int = 0,
    lesson_id: int = 0,
    issued_only: bool = False,
) -> None:
    if lesson_id and not issued_only:
        await lesson_homework_page(message, session, actor, lesson_id, page)
        return
    if issued_only:
        crm.require_staff(actor)
    profile = None
    scoped_subject = None
    can_add = actor.role != "teacher"
    if student_id:
        profile = await crm.require_student(session, actor, student_id, schedule=True)
    ids = (
        [student_id]
        if student_id
        else [s.student_id for s in await crm.visible_students(session, actor, schedule=True)]
    )
    query = (
        select(Homework, Subject, StudentProfile)
        .join(StudentSubject, StudentSubject.id == Homework.subject_id)
        .join(Subject, Subject.code == StudentSubject.subject_code)
        .join(StudentProfile, StudentProfile.student_id == StudentSubject.student_id)
        .where(StudentSubject.student_id.in_(ids))
    )
    if subject_id:
        scoped_subject = await crm.require_subject(session, actor, subject_id, read_only=True)
        query = query.where(Homework.subject_id == subject_id)
        if actor.role == "teacher":
            can_add = (
                await session.scalar(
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
    title = "Домашние задания"
    context = HomeworkContext("student", page, scope_id=student_id)
    back = f"c:student:{student_id}" if student_id else "c:home"
    if subject_id:
        context = HomeworkContext("subject", page, scope_id=subject_id)
        back = f"c:subject:{subject_id}"
    if course_id:
        course = await crm.require_course(session, actor, course_id, schedule=True)
        scoped_subject = await crm.require_subject(
            session, actor, course.subject_id, read_only=True
        )
        can_add = course.is_active and (
            actor.role != "teacher" or course.teacher_user_id == actor.id
        )
        query = query.where(Homework.course_id == course_id)
        context = HomeworkContext("course", page, scope_id=course_id)
        back = f"c:course:{course_id}"
        title += f" · {course.teacher_name}"
    if lesson_id:
        view = await crm.lesson_view(session, actor, lesson_id)
        scoped_subject = await crm.require_subject(
            session, actor, view.course.subject_id, read_only=True
        )
        can_add = actor.role != "teacher" or view.course.teacher_user_id == actor.id
        query = query.where(Homework.lesson_id == lesson_id)
        context = HomeworkContext("issued", page, scope_id=lesson_id)
        back = f"c:lesson:{lesson_id}"
        title = f"Выдано на уроке · {view.lesson.scheduled_date:%d.%m.%Y}"
    if scoped_subject:
        subject = await session.get(Subject, scoped_subject.subject_code)
        profile = await crm.require_student(
            session, actor, scoped_subject.student_id, schedule=True
        )
        assert subject
        title += f" · {subject.name}"
    if profile:
        title += f" · {profile.name}"
    if actor.role == "teacher":
        query = query.where(crm.teacher_homework_scope(actor.id))
    if actor.role in {"admin", "teacher"}:
        query = query.order_by(Homework.assigned_on.desc(), Homework.id.desc())
    else:
        query = query.order_by(
            Homework.status.in_(crm.CLOSED_HOMEWORK_STATUSES),
            Homework.due_date.asc().nulls_last(),
            Homework.id.desc(),
        )
    records = (await session.execute(query.offset(page_offset(page)).limit(PAGE_SIZE + 1))).all()
    selected = records[:PAGE_SIZE]
    deadlines = {h.id: await homework_due_label(session, h) for h, _, _ in selected}
    attachment_counts: dict[int, int] = {}
    if selected:
        attachment_counts = dict(
            (
                await session.execute(
                    select(HomeworkAttachment.homework_id, func.count())
                    .where(
                        HomeworkAttachment.homework_id.in_([h.id for h, _, _ in selected]),
                        HomeworkAttachment.submission_id.is_(None),
                    )
                    .group_by(HomeworkAttachment.homework_id)
                )
            )
            .tuples()
            .all()
        )
    items = [
        button(
            short(journal.task_label(h), 59) + (" 📎" if h.id in attachment_counts else ""),
            f"c:homework:{h.id}:{context.tail}",
        )
        for h, _, _ in records
    ]
    rows = database_page(items, page, context.back.rsplit(":", 1)[0])
    if lesson_id and actor.role in {"admin", "teacher"} and can_add:
        rows.append([button("Добавить домашку", f"c:newlessonhw:{lesson_id}")])
    elif course_id and can_add:
        rows.append([button("Записать задание", f"c:newcoursehw:{course_id}")])
    elif subject_id and can_add:
        rows.append([button("Записать задание", f"c:newhw:{subject_id}")])
    cells = []
    for h, subject, student in selected:
        name = journal.task_label(h)
        if not scoped_subject:
            name = f"{subject.name} · {name}"
        if not profile:
            name = f"{student.name} · {name}"
        files = attachment_counts.get(h.id, 0)
        cells.append(
            (
                short(name, 64) + (f" 📎 {files}" if files else ""),
                f"{h.assigned_on:%d.%m.%y}",
                deadlines[h.id],
                journal.acceptance_label(h),
            )
        )
    await send_tables(
        message,
        title,
        [Table(("Задание", "Задано", "Срок", "Статус"), cells)] if cells else [],
        keyboard(rows, back),
        summary="" if cells else "Записанных заданий нет.",
    )


async def lesson_homework_page(
    message: Message, session: AsyncSession, actor: User, lesson_id: int, page: int = 0
) -> None:
    view = await crm.lesson_view(session, actor, lesson_id)
    await crm.require_subject(session, actor, view.course.subject_id, read_only=True)
    tasks = (await crm.homework_for_lessons(session, actor, [view], include_issued=False))[
        lesson_id
    ]
    history = crm.lesson_is_history(view.lesson)
    if actor.role == "student" and not history:
        tasks = [h for h in tasks if h.status not in crm.ACCEPTED_HOMEWORK_STATUSES]
    tasks.sort(key=lambda h: (h.status in crm.ACCEPTED_HOMEWORK_STATUSES, -h.id))
    offset = page_offset(page)
    selected = tasks[offset : offset + PAGE_SIZE]
    context = HomeworkContext(page=page, lesson_id=lesson_id)
    rows = await upcoming_lesson_buttons(session, actor, view) if history else []
    rows += [[button(short(h.title, 65), f"c:homework:{h.id}:{context.tail}")] for h in selected]
    nav = []
    if page:
        nav.append(button("← Задания", f"c:lessonhwlist:{lesson_id}:{page - 1}"))
    if offset + PAGE_SIZE < len(tasks):
        nav.append(button("Задания →", f"c:lessonhwlist:{lesson_id}:{page + 1}"))
    if nav:
        rows.append(nav)
    if actor.role == "admin" or (
        actor.role == "teacher" and view.course.teacher_user_id == actor.id
    ):
        rows.append([button("Добавить домашку", f"c:newlessonhw:{lesson_id}")])
    if actor.role in {"admin", "teacher"}:
        rows.append([subject_homework_button(view.course.subject_id)])
    tables = (
        [
            Table(
                ("Задание", "Принятие"),
                [(journal.task_label(h), journal.acceptance_label(h)) for h in selected],
            )
        ]
        if selected
        else []
    )
    summary = "" if tasks else "Заданий к этому уроку нет."
    title = (
        f"Домашка к уроку {view.lesson.scheduled_date:%d.%m.%Y} · {view.subject.name}"
        f" · {lesson_time_label(view.lesson)}"
    )
    await send_tables(
        message, title, tables, keyboard(rows, f"c:lesson:{lesson_id}"), summary=summary
    )


async def homework_due_label(session: AsyncSession, homework: Homework) -> str:
    if homework.kind == "assessment" and homework.assessment_mode == "lesson":
        lesson = await session.get(Lesson, homework.lesson_id) if homework.lesson_id else None
        return (
            f"На уроке {lesson.scheduled_date:%d.%m.%Y} · {lesson_time_label(lesson)}"
            if lesson
            else "На уроке (дата уточняется)"
        )
    day, lesson = await crm.homework_deadline(session, homework)
    if day is None:
        return "К следующему уроку (ещё не назначен)" if homework.due_kind == "next_lesson" else "—"
    result = day.strftime("%d.%m.%Y")
    if lesson and lesson.local_start:
        result += " " + lesson.local_start.strftime("%H:%M")
    if lesson and lesson.is_superseded:
        result += " · расписание изменено"
    elif lesson and lesson.status == "cancelled":
        result += " · урок отменён"
    elif lesson and lesson.certainty != "confirmed":
        result += " · предварительно"
    return result


async def homework_page(
    message: Message,
    session: AsyncSession,
    actor: User,
    homework_id: int,
    *,
    show_history: bool = False,
    context: HomeworkContext | None = None,
) -> None:
    h = await crm.require_homework(session, actor, homework_id, read_only=True)
    ss = await crm.require_subject(session, actor, h.subject_id, read_only=True)
    student = await crm.require_student(session, actor, ss.student_id, schedule=True)
    course = await session.get(Course, h.course_id) if h.course_id else None
    can_manage = actor.role == "admin" or bool(
        actor.role == "teacher" and course and course.teacher_user_id == actor.id
    )
    subject = await session.get(Subject, ss.subject_code)
    assert subject
    files = (
        await session.scalars(
            select(HomeworkAttachment).where(
                HomeworkAttachment.homework_id == h.id,
                HomeworkAttachment.submission_id.is_(None),
            )
        )
    ).all()
    image_files = bool(files) and all(
        f.kind == "photo"
        or (f.filename or "").lower().endswith((".png", ".jpg", ".jpeg", ".webp", ".gif"))
        for f in files
    )
    if actor.role == "student" and context is None:
        due, _ = await crm.homework_deadline(session, h)
        section = (
            "archive"
            if h.status in crm.CLOSED_HOMEWORK_STATUSES
            else "submitted"
            if h.status == "submitted"
            else "debts"
            if due and due < crm.local_today(student.timezone)
            else "active"
        )
        context = HomeworkContext(section)
    tail = ":" + context.tail if context else ""
    due_label = await homework_due_label(session, h)
    text = f"<b>{escape(h.title)}</b>\n{escape(student.name)} · {escape(subject.name)}"
    if actor.role == "student" and course:
        text += " · " + escape(course.teacher_name)
    if h.kind == "assessment" and h.assessment_mode == "lesson":
        text += "\n" + escape(due_label)
    elif due_label == "—":
        text += "\nБез срока"
    elif h.due_kind in {"lesson", "next_lesson"} and due_label[:1].isdigit():
        text += "\nК уроку " + escape(due_label)
    else:
        text += "\n" + escape(due_label)
    text += "\nПринятие: " + journal.acceptance_label(h)
    if h.status in crm.ACCEPTED_HOMEWORK_STATUSES and (h.accepted_by_id or h.accepted_at):
        reviewer = await session.get(User, h.accepted_by_id) if h.accepted_by_id else None
        if reviewer:
            text += " · " + escape(reviewer.display_name)
        if h.accepted_at:
            text += f" · {h.accepted_at.astimezone(ZoneInfo(student.timezone)):%d.%m.%Y}"
    if h.kind == "assessment":
        text += "\n<b>Проверочная</b> · " + (
            "На уроке" if h.assessment_mode == "lesson" else "На дом"
        )
        text += "\nТемы: " + escaped_text(h.assessment_topics)
        if h.grade is not None:
            text += f"\nОценка: {h.grade}"
        if h.points:
            text += "\nБаллы: " + escape(h.points)
        if h.previous_homework_id:
            text += "\nПовторная работа; предыдущий результат сохранён."
    if h.feedback:
        text += "\n\n<b>Комментарий преподавателя</b>\n" + escaped_text(h.feedback)
    due, _ = await crm.homework_deadline(session, h)
    if due and due < crm.local_today(student.timezone) and h.status == "assigned":
        text += " · срок прошёл"
    if h.description.strip():
        text += "\n\n" + escaped_text(h.description)
    if files:
        if actor.role == "student" and not h.description.strip():
            text += (
                "Условие на прикреплённой картинке."
                if image_files and len(files) == 1
                else "Условие на прикреплённых картинках."
                if image_files
                else "Условие находится в прикреплённом PDF."
                if all(
                    f.kind == "document" and (f.filename or "").lower().endswith(".pdf")
                    for f in files
                )
                else "Условие находится в прикреплённых материалах."
            )
        text += "\n\nФайлы задания:\n" + "\n".join(
            escape(f.filename or media.ATTACHMENT_LABELS[f.kind]) for f in files
        )
    if h.source and h.source.casefold() != "учитель":
        text += "\n\nИсточник: " + escaped_text(h.source)
    if can_manage and h.teacher_notes:
        text += "\n\n<b>Ключ и заметки учителя</b>\n" + escaped_text(h.teacher_notes)
    submissions = (
        await session.scalars(
            select(HomeworkSubmission)
            .where(HomeworkSubmission.homework_id == h.id)
            .order_by(HomeworkSubmission.id.desc())
            .limit(5)
        )
    ).all()
    rows = []
    if can_manage:
        if h.status != "cancelled":
            if h.status != "checked":
                rows.append([button("Принять", f"j:accept:{h.id}:{h.review_version}")])
            if h.status != "partial":
                rows.append([button("Принять частично", f"j:partial:{h.id}:{h.review_version}")])
            if h.status in crm.ACCEPTED_HOMEWORK_STATUSES:
                rows.append([button("Отменить принятие", f"j:reopen:{h.id}:{h.review_version}")])
            else:
                rows.append([button("Нужна доработка", f"j:revise:{h.id}:{h.review_version}")])
        else:
            rows.append([button("Вернуть задание", f"j:reopen:{h.id}:{h.review_version}")])
        if h.kind == "assessment" and h.status != "cancelled":
            rows += [
                [button("Выставить оценку / баллы", f"j:grade:{h.id}:{h.review_version}")],
                [button("Назначить повторную", f"j:retake:{h.id}")],
            ]
    if h.previous_homework_id:
        rows.append([button("Предыдущая проверочная", f"c:homework:{h.previous_homework_id}")])
    if actor.role == "student" and files:
        rows.append(
            [
                button(
                    "Открыть картинку"
                    if image_files and len(files) == 1
                    else "Открыть картинки"
                    if image_files
                    else "Открыть материалы задания",
                    f"c:files:{h.id}:0{tail}",
                )
            ]
        )
    if actor.role == "student" and h.status not in crm.CLOSED_HOMEWORK_STATUSES:
        rows.append(
            [
                button(
                    "Отправить исправленную работу"
                    if h.status == "revision"
                    else "Отправить новую версию"
                    if h.status == "submitted"
                    else "Отправить работу",
                    f"c:submit:{h.id}{tail}",
                )
            ]
        )
    if actor.role != "student" and files:
        rows.append([button("Материалы задания", f"c:files:{h.id}:0{tail}")])
    rows.extend(await subject_material_rows(session, actor, ss.id))
    if actor.role == "student" and submissions and not show_history:
        if submissions[0].feedback:
            text += "\n\n<b>Комментарий учителя</b>\n" + escaped_text(submissions[0].feedback)
        rows.append([button("Мои сдачи и комментарии", f"c:hwhistory:{h.id}{tail}")])
    for submission in reversed(submissions) if actor.role != "student" or show_history else []:
        local = submission.created_at.astimezone(ZoneInfo(student.timezone))
        text += f"\n\n<b>Работа от {local:%d.%m.%Y %H:%M}</b>\n"
        text += escaped_text(submission.text)
        if submission.feedback:
            text += "\n<b>Проверка учителя</b>\n" + escaped_text(submission.feedback)
        rows.append(
            [button(f"Файлы работы №{submission.id}", f"c:files:{h.id}:{submission.id}{tail}")]
        )
    if can_manage:
        if submissions and h.status != "cancelled":
            rows.append(
                [button("Проверить последнюю работу", f"c:review:{h.id}:{submissions[0].id}")]
            )
        rows.append([button("Изменить срок", f"c:hwdate:{h.id}")])
        if h.status != "cancelled":
            rows.append([button("Изменить текст задания", f"c:hwtext:{h.id}")])
            rows.append([button("Снять задание", f"j:cancel:{h.id}:{h.review_version}")])
    reviews = (
        await session.execute(
            select(HomeworkReview, User.display_name)
            .outerjoin(User, User.id == HomeworkReview.actor_id)
            .where(HomeworkReview.homework_id == h.id)
            .order_by(HomeworkReview.version.desc())
            .limit(8)
        )
    ).all()
    if reviews and (show_history or actor.role != "student"):
        text += "\n\n<b>История проверок</b>"
        for review, name in reviews:
            review_day = review.created_at.astimezone(ZoneInfo(student.timezone))
            text += (
                f"\n{review_day:%d.%m.%Y} · {escape(name or 'Преподаватель')}: "
                + journal.DECISIONS[review.decision]
            )
            if review.grade is not None:
                text += f" Оценка: {review.grade}."
            if review.points:
                text += " " + escape(review.points)
            if review.feedback:
                text += "\n" + escaped_text(short(review.feedback, 500))
    if reviews and actor.role == "student" and not show_history and not submissions:
        rows.append([button("История проверок", f"c:hwhistory:{h.id}{tail}")])
    if h.topic_id:
        rows.append([button("Открыть учебные модули предмета", f"c:subject:{ss.id}")])
    if context is None:
        context = HomeworkContext("subject", scope_id=ss.id)
    if actor.role == "student":
        rows.append(
            [button("К заданию", f"c:homework:{h.id}{tail}")]
            if show_history
            else [button(context.back_label, context.back)]
        )
        await send_page(message, text, keyboard(rows, None))
    else:
        rows.append([button(context.back_label, context.back)])
        await send_page(message, text, keyboard(rows, None))


async def files_page(
    message: Message,
    session: AsyncSession,
    actor: User,
    homework_id: int,
    submission_id: int = 0,
    *,
    context: HomeworkContext | None = None,
) -> None:
    await crm.require_homework(session, actor, homework_id, read_only=True)
    query = select(HomeworkAttachment).where(HomeworkAttachment.homework_id == homework_id)
    query = (
        query.where(HomeworkAttachment.submission_id == submission_id)
        if submission_id
        else query.where(HomeworkAttachment.submission_id.is_(None))
    )
    files = (await session.scalars(query.order_by(HomeworkAttachment.id).limit(20))).all()
    markup = keyboard(
        [
            [
                button(
                    "К заданию",
                    f"c:homework:{homework_id}" + (":" + context.tail if context else ""),
                )
            ]
        ],
        None,
    )
    if not files:
        await message.answer("Прикреплённых файлов нет.", reply_markup=markup)
    for index, file in enumerate(files):
        await media.send(
            message,
            file.kind,
            file.file_id,
            **({"reply_markup": markup} if index == len(files) - 1 else {}),
        )


async def notes_page(
    message: Message, session: AsyncSession, actor: User, student_id: int, page: int = 0
) -> None:
    if actor.role == "teacher":
        raise crm.AccessDenied("Ревизии доступны владельцу бота и семье.")
    student = await crm.require_student(session, actor, student_id)
    notes = (
        await session.scalars(
            select(SupervisionNote)
            .where(
                SupervisionNote.student_id == student_id,
                SupervisionNote.visibility.in_(
                    {"family", "adults", "teacher"}
                    if actor.role == "admin"
                    else {"family", "adults"}
                    if actor.role == "parent"
                    else {"family"}
                ),
            )
            .order_by(SupervisionNote.date.desc(), SupervisionNote.id.desc())
            .offset(page_offset(page))
            .limit(PAGE_SIZE + 1)
        )
    ).all()
    rows = numbered_page(
        [button(str(page_offset(page) + i), f"c:note:{n.id}") for i, n in enumerate(notes, 1)],
        page,
        f"c:notes:{student_id}",
    )
    if actor.role == "admin":
        rows.append([button("Записать ревизию", f"c:newnote:{student_id}")])
    await send_tables(
        message,
        f"Ревизии · {student.name}",
        [
            Table(
                ("№", "Дата", "Задача", "Статус", "Срок"),
                [
                    (
                        str(page_offset(page) + i),
                        f"{n.date:%d.%m}",
                        short(n.task),
                        "Дело" if n.kind == "task" else NOTE_STATUSES[n.status],
                        n.due_date.strftime("%d.%m") if n.due_date else "—",
                    )
                    for i, n in enumerate(notes[:PAGE_SIZE], 1)
                ],
            )
        ],
        keyboard(rows, f"c:student:{student_id}"),
        summary="Нажмите номер для подробностей." if notes else "Записей пока нет.",
    )


async def note_page(message: Message, session: AsyncSession, actor: User, note_id: int) -> None:
    if actor.role == "teacher":
        raise crm.AccessDenied("Ревизии доступны владельцу бота и семье.")
    n = await session.get(SupervisionNote, note_id)
    if n is None:
        raise crm.AccessDenied("Ревизия недоступна.")
    student = await crm.require_student(session, actor, n.student_id)
    if (n.visibility == "teacher" and actor.role != "admin") or (
        n.visibility == "adults" and actor.role == "student"
    ):
        raise crm.AccessDenied("Эта запись недоступна.")
    text = f"<b>{escape(student.name)} · {n.date:%d.%m.%Y}</b>\n{NOTE_STATUSES[n.status]}"
    for label, value in (
        ("Что проверяем", n.task),
        ("Что ребёнок показал", n.evidence),
        ("Следующий шаг", n.next_step),
    ):
        text += f"\n\n<b>{label}</b>\n" + (escaped_text(value) if value else "Не записано")
    text += "\nСрок следующего шага: " + (
        n.due_date.strftime("%d.%m.%Y") if n.due_date else "не указан"
    )
    rows = [[button("Записать результат", f"c:editnote:{n.id}")]] if actor.role == "admin" else []
    await send_page(message, text, keyboard(rows, f"c:notes:{student.student_id}:0"))


async def accounts_page(message: Message, session: AsyncSession, actor: User) -> None:
    if actor.role not in {"admin", "parent"}:
        raise crm.AccessDenied("Оплаты доступны учителю и родителю.")
    query = select(BillingAccount).order_by(BillingAccount.id)
    if actor.role == "parent":
        query = query.where(BillingAccount.payer_id == actor.id)
    accounts = (await session.scalars(query)).all()
    await send_page(
        message,
        "<b>Оплаты</b>\nВыберите счёт семьи."
        if accounts
        else "Счетов пока нет. Учитель может создать счёт в карточке ученика.",
        keyboard([[button(a.title, f"c:account:{a.id}:0")] for a in accounts]),
    )


async def account_page(
    message: Message, session: AsyncSession, actor: User, account_id: int, page: int = 0
) -> None:
    a = await crm.require_account(session, actor, account_id)
    totals = await crm.account_totals(session, actor, account_id)
    balance = [("Подтверждённый остаток", f"{totals['balance']:.2f} {a.currency}")]
    if totals["pending_charge"]:
        balance.append(("Начисления на сверке", f"{totals['pending_charge']:.2f} {a.currency}"))
    if totals["pending_payment"]:
        balance.append(
            ("Платежи на подтверждении", f"{totals['pending_payment']:.2f} {a.currency}")
        )
    tables = [Table(("Показатель", "Сумма"), balance)]
    details = [("Условия и история счёта", a.notes)]
    plans = (
        await session.scalars(
            select(MonthlyPlan)
            .where(MonthlyPlan.account_id == a.id, MonthlyPlan.status != "inactive")
            .order_by(MonthlyPlan.valid_from, MonthlyPlan.id)
        )
    ).all()
    rows = []
    for plan in plans:
        label = "Согласовано" if plan.status == "agreed" else "Предложение, не долг"
        details.append((f"Условия {plan.amount:.2f} / месяц · {label}", plan.description))
        if plan.status == "proposed":
            rows.append(
                [button(f"Согласовать {plan.amount:.2f} / месяц", f"c:agreeplan:{plan.id}")]
            )
        elif actor.role == "admin":
            rows.append([button(f"Начислить месяц по {plan.amount:.2f}", f"c:month:{plan.id}")])
    if plans:
        tables.append(
            Table(
                ("В месяц", "С", "Статус"),
                [
                    (
                        f"{p.amount:.2f} {a.currency}",
                        f"{p.valid_from:%d.%m.%Y}",
                        "Согласовано" if p.status == "agreed" else "Предложение, не долг",
                    )
                    for p in plans
                ],
                "Месячный фикс",
            )
        )
    entries = (
        await session.scalars(
            select(BillingEntry)
            .where(BillingEntry.account_id == a.id)
            .order_by(BillingEntry.occurred_on.desc().nulls_last(), BillingEntry.id.desc())
            .offset(page_offset(page))
            .limit(PAGE_SIZE + 1)
        )
    ).all()
    entry_buttons = []
    cells = []
    for i, e in enumerate(entries, 1):
        sign = "+" if e.kind == "charge" else "−"
        day = e.occurred_on.strftime("%d.%m") if e.occurred_on else "Дата не установлена"
        status = {"pending": "на сверке", "confirmed": "подтверждено", "void": "отменено"}[e.status]
        entry_buttons.append(button(str(page_offset(page) + i), f"c:entry:{e.id}"))
        if i <= PAGE_SIZE:
            cells.append(
                (
                    str(page_offset(page) + i),
                    day,
                    f"{sign}{e.amount:.2f} {a.currency}",
                    status,
                    short(e.description, 60),
                )
            )
    tables.append(Table(("№", "Дата", "Сумма", "Статус", "Операция"), cells, "Операции"))
    rows.extend(numbered_page(entry_buttons, page, f"c:account:{a.id}"))
    rows.append([button("Записать платёж", f"c:payment:{a.id}")])
    if actor.role == "admin":
        rows.extend(
            [
                [button("Добавить начисление", f"c:charge:{a.id}")],
                [button("Предложить месячный фикс", f"c:newplan:{a.id}")],
                [button("Добавить ребёнка в счёт", f"c:accountchild:{a.id}")],
            ]
        )
    await send_tables(
        message,
        a.title,
        tables,
        keyboard(rows, "c:accounts"),
        summary=(
            "Остаток: плюс — к оплате, минус — аванс. На сверке — отдельно. "
            "Фикс начисляется вручную."
        ),
        details=details,
    )


async def entry_page(message: Message, session: AsyncSession, actor: User, entry_id: int) -> None:
    entry = await session.get(BillingEntry, entry_id)
    if entry is None:
        raise crm.AccessDenied("Операция недоступна.")
    account = await crm.require_account(session, actor, entry.account_id)
    title = "Начисление" if entry.kind == "charge" else "Платёж"
    status = {
        "confirmed": "Подтверждено",
        "pending": "На сверке, не включено в остаток",
        "void": "Отменено",
    }[entry.status]
    text = f"<b>{title}: {entry.amount:.2f} {escape(account.currency)}</b>\n{status}"
    text += "\nДата: " + (
        entry.occurred_on.strftime("%d.%m.%Y") if entry.occurred_on else "не установлена"
    )
    text += "\n\n" + escaped_text(entry.description)
    rows = []
    if actor.role == "admin" and entry.status != "void":
        if entry.status == "pending":
            rows.append([button("Подтвердить операцию", f"c:entrystatus:{entry.id}:confirmed")])
        rows.append([button("Отменить операцию", f"c:entrystatus:{entry.id}:void")])
    await send_page(message, text, keyboard(rows, f"c:account:{account.id}:0"))
