from __future__ import annotations

from datetime import date
from html import escape
from typing import Any

from aiogram.fsm.context import FSMContext
from aiogram.types import Message
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.bot import Application
from app.crm import ui
from app.crm.compact import short
from app.database.crm_models import (
    Course,
    CourseTopic,
    Homework,
    Lesson,
    LessonOutcome,
    LessonTopic,
    StudentSubject,
    Subject,
    SubjectMaterial,
)
from app.database.models import User
from app.services import crm, journal, materials

SIZE = 8


def nav_rows(prefix: str, page: int, more: bool) -> list[list[Any]]:
    row = [ui.button("←", f"{prefix}:{page - 1}")] if page else []
    if more:
        row.append(ui.button("→", f"{prefix}:{page + 1}"))
    return [row] if row else []


async def header(session: AsyncSession, actor: User, course_id: int) -> tuple[Course, str]:
    course = await journal.course_for_read(session, actor, course_id)
    ss = await crm.require_subject(session, actor, course.subject_id, read_only=True)
    student = await crm.require_student(session, actor, ss.student_id, schedule=True)
    subject = await session.get(Subject, ss.subject_code)
    assert subject
    return course, escape(f"{student.name} · {subject.name}\n{course.teacher_name}")


def manages(actor: User, course: Course) -> bool:
    return actor.role == "admin" or (actor.role == "teacher" and course.teacher_user_id == actor.id)


async def choose_course(
    message: Message, session: AsyncSession, actor: User, subject_id: int, section: str
) -> None:
    ss = await crm.require_subject(session, actor, subject_id, read_only=True)
    query = select(Course).where(Course.subject_id == subject_id)
    if actor.role == "teacher" and not await crm.can_read_family_homework(
        session, actor, ss.student_id
    ):
        query = query.where(Course.teacher_user_id == actor.id)
    courses = (await session.scalars(query.order_by(Course.is_active.desc(), Course.id))).all()
    if len(courses) == 1:
        await course_page(message, session, actor, courses[0].id, section)
        return
    await ui.send_page(
        message,
        "<b>Выберите преподавателя / курс</b>",
        ui.keyboard(
            [
                [
                    ui.button(
                        c.teacher_name + (" · архив" if not c.is_active else ""),
                        f"j:{section}:{c.id}:0",
                    )
                ]
                for c in courses
            ],
            f"c:subject:{subject_id}",
        ),
    )


async def course_page(
    message: Message,
    session: AsyncSession,
    actor: User,
    course_id: int,
    section: str,
    page: int = 0,
) -> None:
    if section == "history":
        await history_page(message, session, actor, course_id, page)
    elif section == "program":
        await program_page(message, session, actor, course_id, page)
    elif section == "assessments":
        await assessments_page(message, session, actor, course_id, page)
    else:
        await summary_page(message, session, actor, course_id, page)


async def history_page(
    message: Message, session: AsyncSession, actor: User, course_id: int, page: int = 0
) -> None:
    course, title = await header(session, actor, course_id)
    records = (
        await session.execute(
            select(Lesson, LessonOutcome)
            .outerjoin(LessonOutcome, LessonOutcome.lesson_id == Lesson.id)
            .where(
                Lesson.course_id == course_id,
                Lesson.status == "completed",
                Lesson.is_superseded.is_(False),
            )
            .order_by(
                func.coalesce(LessonOutcome.taught_on, Lesson.scheduled_date).desc(),
                Lesson.id.desc(),
            )
            .offset(ui.page_offset(page, SIZE))
            .limit(SIZE + 1)
        )
    ).all()
    lines = [f"<b>Что прошли</b>\n{title}"]
    rows = []
    for lesson, outcome in records[:SIZE]:
        day = outcome.taught_on if outcome else lesson.scheduled_date
        visible_materials = await materials.visible_query(session, actor, course.subject_id)
        presentation = await session.scalar(
            visible_materials.where(
                SubjectMaterial.lesson_id == lesson.id, SubjectMaterial.kind == "presentation"
            )
            .order_by(SubjectMaterial.id.desc())
            .limit(1)
        )
        topics = (
            outcome.actual_topics
            if outcome
            else lesson.topic or (presentation.title if presentation else "Тема не записана")
        )
        lines.append(f"\n<b>{day:%d.%m.%Y}</b> · {escape(short(topics, 220))}")
        lines.append(
            escape(short(outcome.observation, 180))
            if outcome and outcome.observation
            else "Результат пока не зафиксирован."
        )
        if not outcome and presentation and not lesson.topic:
            lines.append(
                "Тема указана по презентации; что успели пройти, преподаватель ещё не уточнил."
            )
        if not presentation:
            lines.append("Презентация пока не добавлена.")
        rows.append([ui.button(f"{day:%d.%m} · {short(topics, 45)}", f"j:outcome:{lesson.id}")])
    if not records:
        lines.append("\nПодтверждённых состоявшихся уроков пока нет. План доступен отдельно.")
    rows += nav_rows(f"j:history:{course_id}", page, len(records) > SIZE)
    rows += [
        [
            ui.button("Программа", f"j:program:{course_id}:0"),
            ui.button("Итоги месяца", f"j:summary:{course_id}:0"),
        ]
    ]
    if manages(actor, course):
        rows.append([ui.button("Выбрать урок для итогов", f"j:picklesson:{course_id}:outcome:0")])
    await ui.send_page(
        message, "\n".join(lines), ui.keyboard(rows, f"c:subject:{course.subject_id}")
    )


async def outcome_page(
    message: Message, session: AsyncSession, actor: User, lesson_id: int
) -> None:
    lesson = await session.get(Lesson, lesson_id)
    if not lesson or lesson.is_superseded:
        raise crm.AccessDenied("Урок недоступен.")
    course, title = await header(session, actor, lesson.course_id)
    outcome = await session.get(LessonOutcome, lesson_id)
    day = outcome.taught_on if outcome else lesson.scheduled_date
    text = f"<b>Итоги урока</b>\n{title}\n{day:%d.%m.%Y}"
    if outcome:
        for label, value in (
            ("Что прошли", outcome.actual_topics),
            ("Наблюдение преподавателя", outcome.observation),
            ("Дальше", outcome.next_step),
        ):
            text += f"\n\n<b>{label}</b>\n" + ui.escaped_text(value or "Пока не записано")
    else:
        text += "\n\nИтоги ещё не записаны. Плановая тема не означает, что её успели пройти."
    rows = [
        [ui.button("Материалы урока", f"c:materials:{course.subject_id}:0:all:{lesson_id}")],
        [ui.button("Задания к уроку", f"c:lessonhwlist:{lesson_id}:0")],
    ]
    if manages(actor, course):
        rows.append([ui.button("Записать / изменить итоги", f"j:editoutcome:{lesson_id}")])
        if outcome and lesson.status == "completed":
            rows.append([ui.button("Отметить темы программы", f"j:linktopics:{lesson_id}:0")])
    await ui.send_page(message, text, ui.keyboard(rows, f"j:history:{course.id}:0"))


async def program_page(
    message: Message, session: AsyncSession, actor: User, course_id: int, page: int = 0
) -> None:
    course, title = await header(session, actor, course_id)
    topics = (
        await session.scalars(
            select(CourseTopic)
            .where(CourseTopic.course_id == course_id, CourseTopic.is_active.is_(True))
            .order_by(
                CourseTopic.position, CourseTopic.planned_date.asc().nulls_last(), CourseTopic.id
            )
            .offset(ui.page_offset(page, SIZE))
            .limit(SIZE + 1)
        )
    ).all()
    lines = [
        f"<b>Программа</b>\n{title}\n\nДаты — ориентир. "
        "Пройденное отмечает преподаватель по итогам уроков."
    ]
    rows = []
    for topic in topics[:SIZE]:
        links = (
            await session.execute(
                select(LessonTopic, LessonOutcome.taught_on)
                .join(LessonOutcome, LessonOutcome.lesson_id == LessonTopic.lesson_id)
                .join(Lesson, Lesson.id == LessonTopic.lesson_id)
                .where(
                    LessonTopic.topic_id == topic.id,
                    Lesson.status == "completed",
                    Lesson.is_superseded.is_(False),
                )
                .order_by(LessonOutcome.taught_on)
            )
        ).all()
        mark = (
            "✓ Прошли"
            if any(link.coverage == "covered" for link, _ in links)
            else "◐ Начали"
            if links
            else "○ Запланировано"
        )
        lines.append(
            f"\n<b>{escape(topic.title)}</b>\n{mark}"
            + (f" · план {topic.planned_date:%d.%m.%Y}" if topic.planned_date else "")
        )
        if links:
            lines.append("Занимались: " + ", ".join(f"{day:%d.%m.%Y}" for _, day in links))
        rows.append([ui.button(short(topic.title, 60), f"j:topic:{topic.id}")])
    if not topics:
        lines.append(
            "\nПрограмма пока не добавлена. История проведённых уроков сохраняется отдельно."
        )
    rows += nav_rows(f"j:program:{course_id}", page, len(topics) > SIZE)
    rows.append([ui.button("План PDF и материалы", f"c:materials:{course.subject_id}:0:plan:0")])
    if manages(actor, course):
        rows.append([ui.button("Добавить тему", f"j:edittopic:{course.id}:0")])
    await ui.send_page(
        message, "\n".join(lines), ui.keyboard(rows, f"c:subject:{course.subject_id}")
    )


def month_period(offset: int, today: date) -> tuple[date, date]:
    index = today.year * 12 + today.month - 1 + offset
    first = date(index // 12, index % 12 + 1, 1)
    following = date((index + 1) // 12, (index + 1) % 12 + 1, 1)
    return first, following


async def summary_page(
    message: Message, session: AsyncSession, actor: User, course_id: int, offset: int = 0
) -> None:
    course, title = await header(session, actor, course_id)
    if abs(offset) > 120:
        raise ValueError("Выберите месяц в пределах десяти лет.")
    first, following = month_period(offset, crm.local_today(course.timezone))
    outcomes = (
        await session.scalars(
            select(LessonOutcome)
            .join(Lesson, Lesson.id == LessonOutcome.lesson_id)
            .where(
                Lesson.course_id == course.id,
                Lesson.status == "completed",
                Lesson.is_superseded.is_(False),
                LessonOutcome.taught_on >= first,
                LessonOutcome.taught_on < following,
            )
            .order_by(LessonOutcome.taught_on, LessonOutcome.lesson_id)
        )
    ).all()
    tasks = (
        await session.scalars(
            select(Homework).where(
                Homework.course_id == course.id,
                Homework.assigned_on >= first,
                Homework.assigned_on < following,
            )
        )
    ).all()
    lines = [f"<b>Итоги · {first:%m.%Y}</b>\n{title}\n\n<b>Что изучали</b>"]
    lines += [f"{r.taught_on:%d.%m} · {escape(short(r.actual_topics, 170))}" for r in outcomes]
    if not outcomes:
        lines.append("Фактические итоги за этот месяц пока не записаны.")
    legacy_lessons = (
        await session.scalars(
            select(Lesson)
            .outerjoin(LessonOutcome, LessonOutcome.lesson_id == Lesson.id)
            .where(
                Lesson.course_id == course.id,
                Lesson.status == "completed",
                Lesson.is_superseded.is_(False),
                Lesson.scheduled_date >= first,
                Lesson.scheduled_date < following,
                LessonOutcome.lesson_id.is_(None),
            )
            .order_by(Lesson.scheduled_date)
        )
    ).all()
    if legacy_lessons:
        lines.append("\n<b>Состоявшиеся уроки · итоги ещё не уточнены</b>")
        visible_materials = await materials.visible_query(session, actor, course.subject_id)
        for lesson in legacy_lessons:
            presentation_title = await session.scalar(
                visible_materials.with_only_columns(SubjectMaterial.title)
                .where(
                    SubjectMaterial.lesson_id == lesson.id, SubjectMaterial.kind == "presentation"
                )
                .order_by(SubjectMaterial.id.desc())
                .limit(1)
            )
            label = lesson.topic or presentation_title or "Тема пока не записана"
            lines.append(f"{lesson.scheduled_date:%d.%m} · {escape(short(label, 170))}")
        lines.append("Название материала показывает подготовленную тему, а не объём пройденного.")
    if outcomes:
        last = outcomes[-1]
        lines += [
            "\n<b>По последней записи преподавателя</b>",
            ui.escaped_text(short(last.observation, 500) or "Результат пока не зафиксирован."),
            "\n<b>Дальше</b>",
            ui.escaped_text(short(last.next_step, 400) or "Пока не записано."),
        ]
    for kind, label in (
        ("homework", "Домашки, выданные в этом месяце"),
        ("assessment", "Проверочные, назначенные в этом месяце"),
    ):
        items = [h for h in tasks if h.kind == kind]
        lines += [
            f"\n<b>{label}</b>",
            f"Принято: {sum(h.status == 'checked' for h in items)} из {len(items)}. "
            f"Ещё не закрыто: {sum(h.status not in {'checked', 'cancelled'} for h in items)}. "
            f"Снято: {sum(h.status == 'cancelled' for h in items)}.",
        ]
        if kind == "assessment":
            lines += [
                f"{escape(short(h.title, 80))}: "
                f"{h.grade if h.grade is not None else 'без оценки'} · "
                f"{journal.acceptance_label(h)}"
                for h in items[:5]
            ]
    rows = [
        [
            ui.button("← Месяц", f"j:summary:{course.id}:{offset - 1}"),
            ui.button("Месяц →", f"j:summary:{course.id}:{offset + 1}"),
        ],
        [ui.button("Уроки и материалы", f"j:history:{course.id}:0")],
        [ui.button("Незакрытые задания", f"j:revisioncourse:{course.id}:0")],
        [ui.button("Программа", f"j:program:{course.id}:0")],
    ]
    await ui.send_page(
        message, "\n".join(lines), ui.keyboard(rows, f"c:subject:{course.subject_id}")
    )


async def assessments_page(
    message: Message, session: AsyncSession, actor: User, course_id: int, page: int = 0
) -> None:
    course, title = await header(session, actor, course_id)
    items = (
        await session.scalars(
            select(Homework)
            .where(Homework.course_id == course.id, Homework.kind == "assessment")
            .order_by(Homework.assigned_on.desc(), Homework.id.desc())
            .offset(ui.page_offset(page, SIZE))
            .limit(SIZE + 1)
        )
    ).all()
    lines, rows = [f"<b>Проверочные</b>\n{title}"], []
    for h in items[:SIZE]:
        lines.append(
            f"\n{escape(h.title)}\n{journal.acceptance_label(h)} · "
            f"оценка: {h.grade if h.grade is not None else 'не выставлена'}"
        )
        rows.append([ui.button(short(h.title, 60), f"c:homework:{h.id}")])
    if not items:
        lines.append("\nПроверочных пока нет.")
    rows += nav_rows(f"j:assessments:{course.id}", page, len(items) > SIZE)
    if manages(actor, course):
        rows.append([ui.button("Назначить проверочную", f"j:newassessment:{course.id}")])
    await ui.send_page(
        message, "\n".join(lines), ui.keyboard(rows, f"c:subject:{course.subject_id}")
    )


async def revision_page(
    message: Message,
    session: AsyncSession,
    actor: User,
    student_id: int,
    page: int = 0,
    *,
    course_id: int = 0,
    all_courses: bool = False,
) -> None:
    profile = await crm.require_student(session, actor, student_id, schedule=True)
    query = (
        select(Homework)
        .join(StudentSubject, StudentSubject.id == Homework.subject_id)
        .where(
            StudentSubject.student_id == student_id,
            Homework.status.not_in(("checked", "cancelled")),
        )
    )
    if course_id:
        await journal.course_for_read(session, actor, course_id)
        query = query.where(Homework.course_id == course_id)
    elif actor.role in {"teacher", "admin"} and not all_courses:
        query = query.where(
            Homework.course_id.in_(select(Course.id).where(Course.teacher_user_id == actor.id))
        )
    elif actor.role == "teacher":
        query = query.where(crm.teacher_homework_scope(actor.id))
    items = list((await session.scalars(query)).all())
    deadlines = {h.id: await crm.homework_deadline(session, h) for h in items}
    # A classroom assessment has no homework deadline; its lesson remains visible on its card.
    items.sort(key=lambda h: (deadlines[h.id][0] or date.max, h.id))
    today = crm.local_today(profile.timezone)
    lines = [
        f"<b>Незакрытые задания · {escape(profile.name)}</b>",
        "Отсутствие принятия не означает, что работа не выполнена.",
        f"\nВсего: {len(items)}. Нужна доработка: {sum(h.status == 'revision' for h in items)}.",
    ]
    rows = []
    for h in items[ui.page_offset(page, SIZE) : ui.page_offset(page, SIZE) + SIZE]:
        due = deadlines[h.id][0]
        lines.append(
            f"\n<b>{escape(short(journal.task_label(h), 120))}</b>\n{journal.acceptance_label(h)}"
        )
        if due:
            lines.append(
                ("Срок прошёл, принятие не отмечено · " if due < today else "К: ")
                + f"{due:%d.%m.%Y}"
            )
        elif h.kind == "assessment" and h.assessment_mode == "lesson":
            lines.append("Проверочная на уроке; в долг автоматически не записывается.")
        rows.append([ui.button(short(h.title, 60), f"c:homework:{h.id}")])
    if not items:
        lines.append("\nНезакрытых заданий нет.")
    prefix = (
        f"j:revisioncourse:{course_id}"
        if course_id
        else f"j:revision:{student_id}:{int(all_courses)}"
    )
    rows += nav_rows(prefix, page, len(items) > (page + 1) * SIZE)
    if actor.role in {"admin", "teacher"}:
        rows.append(
            [
                ui.button(
                    "Все предметы" if not all_courses else "Мои предметы",
                    f"j:revision:{student_id}:{int(not all_courses)}:0",
                )
            ]
        )
        rows += [
            [ui.button("Записать итог ревизии", f"c:newnote:{student_id}")],
            [ui.button("История ревизий", f"c:notes:{student_id}:0")],
        ]
    await ui.send_page(message, "\n".join(lines), ui.keyboard(rows, f"c:student:{student_id}"))


async def save_form(session: AsyncSession, actor: User, data: dict[str, Any]) -> tuple[str, int]:
    kind, p, v = data["kind"], data["payload"], data["values"]
    if kind == "journal_material_search":
        await crm.require_subject(session, actor, p["subject_id"], read_only=True)
        if len(v["query"]) > 200:
            raise ValueError("Поисковый запрос — до 200 символов.")
        return "materialsearch", p["subject_id"]
    if kind == "journal_outcome":
        await journal.save_outcome(
            session,
            actor,
            p["lesson_id"],
            v["topics"],
            v.get("observation") or "",
            v.get("next_step") or "",
            date.fromisoformat(v["day"]),
        )
        return "lesson", p["lesson_id"]
    if kind == "journal_topic":
        await journal.save_topic(
            session,
            actor,
            p["course_id"],
            v["title"],
            v.get("description") or "",
            date.fromisoformat(v["day"]) if v.get("day") else None,
            topic_id=p.get("topic_id"),
        )
        return "journalprogram", p["course_id"]
    if kind in {"journal_revision", "journal_cancel", "journal_grade"}:
        decision = {
            "journal_revision": "revision",
            "journal_cancel": "cancelled",
            "journal_grade": "graded",
        }[kind]
        await journal.review_assignment(
            session,
            actor,
            p["homework_id"],
            decision,
            expected_version=p["version"],
            feedback=v.get("feedback"),
            grade=int(v["grade"]) if v.get("grade") not in {None, "none"} else None,
            points=v.get("points"),
        )
        return "homework", p["homework_id"]
    if kind == "journal_assessment":
        h = await journal.create_assessment(
            session,
            actor,
            p["course_id"],
            v["title"],
            v["topics"],
            v.get("work") or "",
            v["mode"],
            v.get("due_date") or "none",
            lesson_id=int(v["lesson_id"]) if v.get("lesson_id") else None,
            attachments=data["attachments"],
            previous_homework_id=p.get("previous_homework_id"),
        )
        return "homework", h.id
    if kind == "journal_material":
        m = await materials.create_material(
            session,
            actor,
            p["subject_id"],
            v["title"],
            v.get("work") or "",
            data["attachments"],
            p.get("course_id"),
            kind=v["material_kind"],
            visibility=v["visibility"],
            material_date=date.fromisoformat(v["day"]) if v.get("day") else None,
            lesson_id=p.get("lesson_id"),
            previous_material_id=p.get("previous_material_id"),
        )
        return "material", m.id
    raise ValueError("Форма недоступна.")


async def navigate(
    message: Message,
    app: Application,
    session: AsyncSession,
    actor: User,
    state: FSMContext,
    args: list[str],
) -> None:
    from app.handlers.crm import begin_form, deadline_options, field

    action, rest = args[0], args[1:]
    ident = int(rest[0])
    await state.clear()
    if action == "choose":
        await choose_course(message, session, actor, ident, rest[1])
    elif action == "searchmaterial":
        await crm.require_subject(session, actor, ident, read_only=True)
        await begin_form(
            message,
            state,
            "journal_material_search",
            {"subject_id": ident},
            [field("query", "Название или тема материала")],
            "Найти материал",
        )
    elif action == "studentreport":
        profile = await crm.require_student(session, actor, ident, schedule=True)
        query = (
            select(Course)
            .join(StudentSubject, StudentSubject.id == Course.subject_id)
            .where(StudentSubject.student_id == ident)
        )
        if actor.role == "teacher" and not await crm.can_read_family_homework(
            session, actor, ident
        ):
            query = query.where(Course.teacher_user_id == actor.id)
        courses = (await session.scalars(query.order_by(Course.is_active.desc(), Course.id))).all()
        rows, lines = [], [f"<b>Итоги по предметам · {escape(profile.name)}</b>"]
        for course in courses:
            ss = await session.get(StudentSubject, course.subject_id)
            assert ss
            subject = await session.get(Subject, ss.subject_code)
            assert subject
            last = await session.scalar(
                select(LessonOutcome)
                .join(Lesson, Lesson.id == LessonOutcome.lesson_id)
                .where(
                    Lesson.course_id == course.id,
                    Lesson.status == "completed",
                    Lesson.is_superseded.is_(False),
                )
                .order_by(LessonOutcome.taught_on.desc())
                .limit(1)
            )
            tasks = (
                await session.scalars(
                    select(Homework).where(
                        Homework.course_id == course.id,
                        Homework.status.not_in(("checked", "cancelled")),
                    )
                )
            ).all()
            lines.append(
                f"\n<b>{escape(subject.name)} · {escape(course.teacher_name)}</b>\n"
                + (
                    f"{last.taught_on:%d.%m.%Y} · {escape(short(last.actual_topics, 150))}"
                    if last
                    else "Фактические итоги пока не записаны."
                )
                + f"\nНезакрытых заданий: {len(tasks)}"
            )
            rows.append(
                [
                    ui.button(
                        short(subject.name + " · " + course.teacher_name, 60),
                        f"j:summary:{course.id}:0",
                    )
                ]
            )
        await ui.send_page(message, "\n".join(lines), ui.keyboard(rows, f"c:student:{ident}"))
    elif action in {"history", "program", "summary", "assessments"}:
        await course_page(
            message, session, actor, ident, action, int(rest[1]) if len(rest) > 1 else 0
        )
    elif action == "outcome":
        await outcome_page(message, session, actor, ident)
    elif action == "revision":
        await revision_page(
            message, session, actor, ident, int(rest[2]), all_courses=bool(int(rest[1]))
        )
    elif action == "revisioncourse":
        course = await journal.course_for_read(session, actor, ident)
        ss = await crm.require_subject(session, actor, course.subject_id, read_only=True)
        await revision_page(message, session, actor, ss.student_id, int(rest[1]), course_id=ident)
    elif action in {"accept", "reopen"}:
        await journal.review_assignment(
            session,
            actor,
            ident,
            "accepted" if action == "accept" else "reopened",
            expected_version=int(rest[1]),
        )
        await ui.homework_page(message, session, actor, ident)
    elif action in {"revise", "cancel", "grade"}:
        crm.require_staff(actor)
        h = await crm.require_homework(session, actor, ident)
        version = int(rest[1])
        if h.review_version != version:
            raise ValueError("Карточка устарела. Откройте задание заново.")
        fields = [
            field(
                "feedback",
                "Что нужно исправить?" if action == "revise" else "Причина снятия задания",
            )
        ]
        if action == "grade":
            if h.kind != "assessment":
                raise ValueError("Это не проверочная.")
            fields = [
                field(
                    "grade",
                    "Оценка",
                    "choice",
                    options=[(str(n), str(n)) for n in (2, 3, 4, 5)] + [("none", "Без оценки")],
                ),
                field("points", "Баллы, например 8 из 10", optional=True),
                field("feedback", "Комментарий", optional=True),
            ]
        await begin_form(
            message,
            state,
            "journal_" + {"revise": "revision", "cancel": "cancel", "grade": "grade"}[action],
            {"homework_id": ident, "version": version},
            fields,
            "Проверка задания",
        )
    elif action == "editoutcome":
        crm.require_staff(actor)
        lesson = await crm.require_lesson(session, actor, ident)
        record = await session.get(LessonOutcome, ident)
        default_topics = record.actual_topics if record else lesson.topic
        if not default_topics:
            course = await crm.require_course(session, actor, lesson.course_id)
            visible_materials = await materials.visible_query(session, actor, course.subject_id)
            default_topics = (
                await session.scalar(
                    visible_materials.with_only_columns(SubjectMaterial.title)
                    .where(
                        SubjectMaterial.lesson_id == lesson.id,
                        SubjectMaterial.kind == "presentation",
                    )
                    .order_by(SubjectMaterial.id.desc())
                    .limit(1)
                )
                or ""
            )
        await begin_form(
            message,
            state,
            "journal_outcome",
            {"lesson_id": ident},
            [
                field(
                    "day",
                    "Дата проведённого урока",
                    "date",
                    default=(record.taught_on if record else lesson.scheduled_date).isoformat(),
                    auto_default=True,
                ),
                field(
                    "topics",
                    "Что фактически прошли? Можно несколько тем, по одной в строке.",
                    default=default_topics or None,
                ),
                field(
                    "observation",
                    "Что получается, что трудно?",
                    optional=True,
                    default=record.observation if record else None,
                ),
                field(
                    "next_step",
                    "Что дальше?",
                    optional=True,
                    default=record.next_step if record else None,
                ),
            ],
            "Итоги состоявшегося урока",
        )
    elif action == "edittopic":
        crm.require_staff(actor)
        course = await crm.require_course(session, actor, ident)
        topic = await session.get(CourseTopic, int(rest[1])) if int(rest[1]) else None
        if topic and topic.course_id != course.id:
            raise crm.AccessDenied("Тема недоступна.")
        await begin_form(
            message,
            state,
            "journal_topic",
            {"course_id": ident, "topic_id": topic.id if topic else None},
            [
                field("title", "Тема", default=topic.title if topic else None),
                field(
                    "description",
                    "Что планируем изучить / научиться делать?",
                    optional=True,
                    default=topic.description if topic else None,
                ),
                field(
                    "day",
                    "Ориентировочная дата",
                    "date",
                    optional=True,
                    default=topic.planned_date.isoformat()
                    if topic and topic.planned_date
                    else None,
                ),
            ],
            "Тема программы",
        )
    elif action == "topic":
        topic = await session.get(CourseTopic, ident)
        if not topic:
            raise crm.AccessDenied("Тема недоступна.")
        course, title = await header(session, actor, topic.course_id)
        rows = (
            [[ui.button("Изменить тему", f"j:edittopic:{course.id}:{topic.id}")]]
            if manages(actor, course)
            else []
        )
        await ui.send_page(
            message,
            f"<b>{escape(topic.title)}</b>\n{title}\n\n" + ui.escaped_text(topic.description),
            ui.keyboard(rows, f"j:program:{course.id}:0"),
        )
    elif action in {"linktopics", "link"}:
        crm.require_staff(actor)
        lesson = await crm.require_lesson(session, actor, ident)
        if action == "link":
            await journal.link_topic(session, actor, ident, int(rest[1]), rest[2])
            await outcome_page(message, session, actor, ident)
            return
        page = int(rest[1])
        topics = (
            await session.scalars(
                select(CourseTopic)
                .where(CourseTopic.course_id == lesson.course_id, CourseTopic.is_active.is_(True))
                .order_by(CourseTopic.position, CourseTopic.id)
                .offset(ui.page_offset(page, SIZE))
                .limit(SIZE + 1)
            )
        ).all()
        rows = [
            [
                ui.button("Начали · " + short(t.title, 35), f"j:link:{ident}:{t.id}:started"),
                ui.button("Прошли", f"j:link:{ident}:{t.id}:covered"),
            ]
            for t in topics[:SIZE]
        ]
        rows += nav_rows(f"j:linktopics:{ident}", page, len(topics) > SIZE)
        await ui.send_page(
            message,
            "<b>Темы программы на этом уроке</b>\nВыберите только фактически пройденное.",
            ui.keyboard(rows, f"j:outcome:{ident}"),
        )
    elif action == "picklesson":
        crm.require_staff(actor)
        course = await crm.require_course(session, actor, ident)
        target, page = rest[1], int(rest[2])
        records = (
            await session.scalars(
                select(Lesson)
                .where(
                    Lesson.course_id == ident,
                    Lesson.is_superseded.is_(False),
                    Lesson.status.not_in(("cancelled", "missed")),
                    Lesson.scheduled_date <= crm.local_today(course.timezone),
                )
                .order_by(Lesson.scheduled_date.desc(), Lesson.id.desc())
                .offset(ui.page_offset(page, SIZE))
                .limit(SIZE + 1)
            )
        ).all()
        rows = [
            [
                ui.button(
                    f"{r.scheduled_date:%d.%m.%Y} · {short(r.topic or 'Урок', 40)}",
                    f"j:editoutcome:{r.id}",
                )
            ]
            for r in records[:SIZE]
        ]
        rows += nav_rows(f"j:picklesson:{ident}:{target}", page, len(records) > SIZE)
        await ui.send_page(
            message, "<b>Выберите проведённый урок</b>", ui.keyboard(rows, f"j:history:{ident}:0")
        )
    elif action in {"newassessment", "retake"}:
        crm.require_staff(actor)
        previous = await crm.require_homework(session, actor, ident) if action == "retake" else None
        course = await crm.require_course(
            session, actor, previous.course_id if previous and previous.course_id else ident
        )
        lessons = (
            await session.scalars(
                select(Lesson)
                .where(
                    Lesson.course_id == course.id,
                    Lesson.is_superseded.is_(False),
                    Lesson.status.not_in(("cancelled", "missed")),
                )
                .order_by(Lesson.scheduled_date.desc())
                .limit(40)
            )
        ).all()
        await begin_form(
            message,
            state,
            "journal_assessment",
            {"course_id": course.id, "previous_homework_id": previous.id if previous else None},
            [
                field(
                    "title",
                    "Название проверочной",
                    default=("Повторная · " + previous.title)[:200] if previous else None,
                ),
                field(
                    "topics",
                    "Какие пройденные темы проверяем?",
                    default=previous.assessment_topics if previous else None,
                ),
                field(
                    "mode",
                    "Где проводится работа?",
                    "choice",
                    options=[("lesson", "На уроке"), ("home", "На дом")],
                ),
                field(
                    "lesson_id",
                    "На каком уроке?",
                    "choice",
                    options=[
                        (
                            str(r.id),
                            f"{r.scheduled_date:%d.%m.%Y} · {short(r.topic or 'Урок', 30)}",
                        )
                        for r in lessons
                    ],
                    when=("mode", "lesson"),
                ),
                field("work", "Условие и материалы", "work"),
                field(
                    "due_date",
                    "Срок домашней проверочной",
                    "deadline",
                    options=await deadline_options(session, actor, course.subject_id, course.id),
                    optional=True,
                    when=("mode", "home"),
                ),
            ],
            "Назначить проверочную",
        )
    elif action in {"newmaterial", "newversion", "lessonmaterial"}:
        crm.require_staff(actor)
        previous_material = (
            await materials.require_material(session, actor, ident, manage=True)
            if action == "newversion"
            else None
        )
        material_lesson = (
            await crm.require_lesson(session, actor, ident) if action == "lessonmaterial" else None
        )
        course = await crm.require_course(
            session,
            actor,
            material_lesson.course_id
            if material_lesson
            else previous_material.course_id
            if previous_material and previous_material.course_id
            else ident,
        )
        await begin_form(
            message,
            state,
            "journal_material",
            {
                "subject_id": course.subject_id,
                "course_id": course.id,
                "lesson_id": (
                    material_lesson.id
                    if material_lesson
                    else previous_material.lesson_id
                    if previous_material
                    else None
                ),
                "previous_material_id": previous_material.id if previous_material else None,
            },
            [
                field(
                    "title",
                    "Название материала",
                    default=previous_material.title if previous_material else None,
                ),
                field(
                    "material_kind",
                    "Вид материала",
                    "choice",
                    options=[
                        ("presentation", "Презентация"),
                        ("textbook", "Учебник"),
                        ("reference", "Памятка / теория"),
                        ("audio", "Аудио"),
                        ("plan", "Программа PDF"),
                        ("other", "Другой материал"),
                    ],
                    default=previous_material.kind if previous_material else "presentation",
                ),
                field(
                    "visibility",
                    "Кому доступно?",
                    "choice",
                    options=[
                        ("family", "Ученику, родителям и преподавателю"),
                        ("teacher", "Только преподавателю"),
                    ],
                    default=previous_material.visibility if previous_material else "family",
                ),
                field(
                    "day",
                    "Дата урока / материала",
                    "date",
                    optional=True,
                    default=(
                        material_lesson.scheduled_date.isoformat()
                        if material_lesson
                        else previous_material.material_date.isoformat()
                        if previous_material and previous_material.material_date
                        else None
                    ),
                ),
                field("work", "Пришлите файл в этот чат. Канал не нужен.", "work"),
            ],
            "Добавить материал",
        )
    elif action == "publish":
        item = await materials.require_material(session, actor, ident, manage=True)
        item.visibility = "family"
        await crm.event(session, actor, "material", ident, "Материал открыт ученику и родителям.")
        from app.crm.materials import material_page

        await material_page(message, session, actor, ident)
    else:
        raise ValueError("Раздел журнала недоступен.")
