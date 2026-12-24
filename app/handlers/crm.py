from __future__ import annotations

import logging
import secrets
from collections.abc import Awaitable, Callable
from datetime import UTC, date, datetime, time
from html import escape
from typing import Any, cast
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from aiogram import F, Router
from aiogram.exceptions import TelegramAPIError
from aiogram.filters import Command
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, Message
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.bot import Application
from app.crm import dashboard, holidays, ui
from app.crm import journal as journal_ui
from app.crm import materials as material_ui
from app.crm.homework_context import HomeworkContext
from app.database.crm_models import (
    AccountStudent,
    BillingAccount,
    BillingEntry,
    Course,
    GuardianStudent,
    HomeworkSubmission,
    Lesson,
    MonthlyPlan,
    ScheduleRule,
    StudentProfile,
    Subject,
    SubjectModule,
    SupervisionNote,
)
from app.database.models import User
from app.handlers.common import actor, callback_actor, show_main_menu
from app.handlers.progress import render_progress
from app.services import attachments as media
from app.services import crm, materials
from app.services.statistics import progress_for_topic
from app.services.telegram_html import html_chunks
from app.services.users import create_student, enter_personal_study

logger = logging.getLogger(__name__)
router = Router(name="crm")


class Form(StatesGroup):
    value = State()
    confirm = State()


class Holiday(StatesGroup):
    dates = State()
    selected = State()


def field(
    key: str,
    label: str,
    kind: str = "text",
    *,
    optional: bool = False,
    options: list[tuple[str, str]] | None = None,
    default: str | None = None,
    when: tuple[str, str] | None = None,
    auto_default: bool = False,
) -> dict[str, Any]:
    return dict(
        key=key,
        label=label,
        kind=kind,
        optional=optional,
        options=options or [],
        default=default,
        when=when,
        auto_default=auto_default,
    )


def parse_date(value: str, month: bool = False, *, current_year: int | None = None) -> date:
    value = value.strip()
    if not month and value.count(".") == 1:
        year = current_year if current_year is not None else crm.local_today("Europe/Zurich").year
        value = f"{value}.{year}"
    formats = ("%Y-%m", "%m.%Y") if month else ("%Y-%m-%d", "%d.%m.%Y", "%d.%m.%y")
    for fmt in formats:
        try:
            result = datetime.strptime(value, fmt).date()
            if not 2000 <= result.year <= 2100:
                break
            return result.replace(day=1) if month else result
        except ValueError:
            pass
    raise ValueError(
        "Введите месяц как 11.2026." if month else "Введите дату как 7.11 или 07.11.2026."
    )


def parse_value(spec: dict[str, Any], value: str, *, current_year: int | None = None) -> str | None:
    value = value.strip()
    if value == "-" and spec["optional"]:
        return None
    if not value:
        raise ValueError("Введите значение или нажмите кнопку под сообщением.")
    kind = spec["kind"]
    if kind == "deadline":
        if value in {"next", "none"}:
            return value
        if value.startswith("lesson:") and value.split(":", 1)[1].isdecimal():
            return value
        return parse_date(value, current_year=current_year).isoformat()
    if kind in {"date", "month"}:
        return parse_date(value, kind == "month", current_year=current_year).isoformat()
    if kind == "time":
        try:
            clock = (
                time(int(value))
                if len(value) <= 2 and value.isascii() and value.isdecimal()
                else time.fromisoformat(value)
            )
            if clock.tzinfo or clock.second or clock.microsecond:
                raise ValueError
            return clock.isoformat(timespec="minutes")
        except ValueError as exc:
            raise ValueError("Введите время как 9 или 09:00.") from exc
    if kind == "money":
        return str(crm.money_amount(value))
    if kind == "integer":
        if not value.isdecimal() or not 0 < int(value) < 2**53:
            raise ValueError("Введите положительное целое число.")
        return str(int(value))
    if kind == "zone":
        try:
            ZoneInfo(value)
        except (ZoneInfoNotFoundError, ValueError) as exc:
            raise ValueError(
                "Укажите часовой пояс, например Europe/Podgorica или Europe/Zurich."
            ) from exc
    if kind == "choice" and value not in {str(o[0]) for o in spec["options"]}:
        raise ValueError("Выберите один из вариантов кнопкой.")
    maximum = (
        128 if spec["key"] in {"name", "teacher_name"} else 200 if spec["key"] == "title" else 12000
    )
    if len(value) > maximum:
        raise ValueError(f"Сократите текст до {maximum} символов.")
    return value


async def begin_form(
    message: Message,
    state: FSMContext,
    kind: str,
    payload: dict[str, Any],
    fields: list[dict[str, Any]],
    title: str,
    *,
    initial_values: dict[str, Any] | None = None,
) -> None:
    await state.set_data(
        dict(
            kind=kind,
            payload=payload,
            fields=fields,
            index=0,
            values=initial_values or {},
            attachments=[],
            title=title,
        )
    )
    await prompt(message, state)


async def submission_preview(message: Message, state: FSMContext) -> None:
    data = await state.get_data()
    text = (
        "<b>Отправить работу по заданию «"
        + escape(data["title"].removeprefix("Сдать: "))
        + "»?</b>"
    )
    work = data["values"].get("work") or ""
    attachments = data["attachments"]
    if work:
        text += "\n\n" + ui.escaped_text(work)
    if attachments:
        text += f"\n\nПрикреплено файлов: {len(attachments)}"
        text += "\n" + "\n".join(
            escape(a.get("filename") or media.ATTACHMENT_LABELS[a["kind"]]) for a in attachments
        )
    if not work and not attachments:
        text += "\n\nСначала пришли текст, фото или файл с выполненной работой."
    payload = data["payload"]
    token = f"{payload['homework_id']}:{payload['draft_id']}"
    rows = (
        [[ui.button("Отправить учителю", f"c:sendsubmission:{token}")]]
        if work or attachments
        else []
    )
    rows += [
        [ui.button("Добавить ещё", f"c:submissionmore:{token}")],
        [ui.button("Отмена", "c:cancel")],
    ]
    markup = ui.keyboard(rows, None)
    if (
        len(attachments) == 1
        and attachments[0]["kind"] != "video_note"
        and len(text.encode("utf-16-le")) // 2 <= 900
    ):
        attachment = attachments[0]
        await media.send(
            message, attachment["kind"], attachment["file_id"], caption=text, reply_markup=markup
        )
    else:
        if len(attachments) == 1 and attachments[0]["kind"] == "video_note":
            await media.send(message, "video_note", attachments[0]["file_id"])
        chunks = html_chunks(text)
        for index, chunk in enumerate(chunks):
            await message.answer(
                chunk,
                parse_mode="HTML",
                reply_markup=markup if index == len(chunks) - 1 else None,
            )


async def prompt(message: Message, state: FSMContext) -> None:
    data = await state.get_data()
    fields, index = data["fields"], data["index"]
    while index < len(fields):
        spec = fields[index]
        if spec.get("auto_default") and spec["default"] is not None:
            data["values"].setdefault(spec["key"], spec["default"])
            index += 1
            continue
        if data.get("editing_deadline") and spec["key"] in data["values"]:
            index += 1
            continue
        condition = fields[index].get("when")
        if not condition or data["values"].get(condition[0]) == condition[1]:
            break
        index += 1
    await state.update_data(index=index, values=data["values"])
    if index >= len(fields):
        await state.set_state(Form.confirm)
        if data["kind"] == "submission":
            await submission_preview(message, state)
            return
        lines = [f"<b>{escape(data['title'])}</b>"]
        for spec in fields:
            key = spec["key"]
            if key not in data["values"]:
                continue
            value = data["values"][key]
            if spec["kind"] in {"choice", "deadline"}:
                value = next((label for code, label in spec["options"] if code == value), value)
            lines.append(
                "\n" + escape(spec["label"]) + "\n" + ui.escaped_text(str(value or "Не указано"))
            )
        if data["attachments"]:
            lines.append(f"\nПрикреплено файлов: {len(data['attachments'])}")
        rows = [[ui.button("Сохранить", "c:save")]]
        if data["kind"] == "homework":
            rows.append([ui.button("Изменить срок", "c:formdeadline")])
        await state.update_data(editing_deadline=False)
        await ui.send_page(message, "\n".join(lines), ui.keyboard(rows, "c:cancel"))
        return
    await state.set_state(Form.value)
    spec = fields[index]
    rows = []
    text = f"<b>{escape(data['title'])}</b>\n\n{escape(spec['label'])}"
    if spec["kind"] == "work":
        if data["kind"] == "submission":
            await ui.send_page(
                message,
                text + "\nПришли готовое решение текстом, фото, документом, аудио или видео. "
                "Можно несколько сообщений. После загрузки нажми «Отправить учителю».",
                ui.keyboard([[ui.button("Отмена", "c:cancel")]], None),
            )
            return
        text += (
            "\nПришлите текст, фото, документ, аудио или видео. "
            "Можно несколько сообщений, до 20 файлов. "
            "Затем нажмите «Готово»."
        )
        rows.append([ui.button("Готово", "c:workdone")])
    else:
        if spec["kind"] in {"date", "deadline", "month", "time", "zone"}:
            text += (
                "\nПример: "
                + {
                    "date": "7.11 или 07.11.2026",
                    "deadline": "7.11 или 07.11.2026 (можно ввести вручную)",
                    "month": "11.2026",
                    "time": "9 или 09:00",
                    "zone": "Europe/Podgorica",
                }[spec["kind"]]
            )
        for i, (_, label) in enumerate(spec["options"]):
            rows.append([ui.button(label, f"c:pick:{i}")])
        if spec["default"] is not None:
            default_label = next(
                (label for code, label in spec["options"] if code == spec["default"]),
                spec["default"],
            )
            text += "\nТекущее значение: " + ui.escaped_text(default_label)
            rows.append([ui.button("Оставить это значение", "c:default")])
        if spec["optional"]:
            rows.append([ui.button("Не указано / пропустить", "c:skip")])
    await ui.send_page(message, text, ui.keyboard(rows, "c:cancel"))


async def accept_value(
    message: Message, state: FSMContext, value: str | None, *, current_year: int | None = None
) -> None:
    data = await state.get_data()
    spec = data["fields"][data["index"]]
    parsed = parse_value(spec, value or "-", current_year=current_year)
    values = data["values"]
    values[spec["key"]] = parsed
    await state.update_data(values=values, index=data["index"] + 1)
    await prompt(message, state)


async def save_form(app: Application, user: User, data: dict[str, Any]) -> tuple[str, int]:
    p, v, kind = data["payload"], data["values"], data["kind"]

    def day(key: str) -> date | None:
        return date.fromisoformat(v[key]) if v.get(key) else None

    def clock(key: str) -> time | None:
        return time.fromisoformat(v[key]) if v.get(key) else None

    async with app.sessions() as session, session.begin():
        if kind.startswith("journal_"):
            return await journal_ui.save_form(session, user, data)
        if kind == "material":
            item = await materials.create_material(
                session,
                user,
                p["subject_id"],
                v["title"],
                v.get("work") or "",
                data["attachments"],
                int(v["course_id"]) if v.get("course_id") else p.get("course_id"),
            )
            return "material", item.id
        if kind == "homework":
            h = await crm.create_homework(
                session,
                user,
                p["subject_id"],
                v["title"],
                v.get("work") or "",
                None,
                attachments=data["attachments"],
                topic_id=None if v.get("topic_id") == "none" else v.get("topic_id"),
                course_id=p.get("course_id")
                or (int(v["course_id"]) if v.get("course_id") else None),
                lesson_id=p.get("lesson_id"),
                due_choice=v.get("due_date") or "none",
            )
            return "homework", h.id
        if kind == "submission":
            await crm.submit_homework(
                session, user, p["homework_id"], v.get("work") or "", data["attachments"]
            )
            return "homework", p["homework_id"]
        if kind == "review":
            await crm.review_homework(
                session,
                user,
                p["homework_id"],
                p["submission_id"],
                "partial" if v["verdict"] == "partial" else v["verdict"] == "accept",
                v["feedback"],
                expected_version=p.get("review_version"),
            )
            return "homework", p["homework_id"]
        if kind == "hwtext":
            crm.require_staff(user)
            h = await crm.require_homework(session, user, p["homework_id"], lock=True)
            if h.status == "cancelled":
                raise ValueError("Задание отменено.")
            h.description = v["description"]
            h.review_version += 1
            await crm.event(session, user, "homework", h.id, "Изменён текст задания.")
            return "homework", h.id
        if kind in {"hwdate", "cancelhw"}:
            crm.require_staff(user)
            h = await crm.require_homework(session, user, p["homework_id"], lock=True)
            if kind == "hwdate":
                await crm.set_homework_deadline(session, user, h.id, v.get("due_date") or "none")
            else:
                h.status = "cancelled"
            await crm.event(
                session,
                user,
                "homework",
                h.id,
                "Изменён срок." if kind == "hwdate" else "Задание отменено.",
            )
            return "homework", h.id
        if kind == "report":
            await crm.report_lesson(session, user, p["lesson_id"], p["status"])
            return "lesson", p["lesson_id"]
        if kind == "restorelesson":
            await crm.restore_lesson(session, user, p["lesson_id"])
            return "lesson", p["lesson_id"]
        if kind == "move":
            move_day = day("day")
            assert move_day is not None
            await crm.move_lesson(session, user, p["lesson_id"], move_day, clock("clock"))
            return "lesson", p["lesson_id"]
        if kind == "makeup":
            makeup_day, makeup_time = day("day"), clock("clock")
            assert makeup_day is not None and makeup_time is not None
            lesson = await crm.schedule_makeup(
                session, user, p["lesson_id"], makeup_day, makeup_time
            )
            return "lesson", lesson.id
        if kind == "topic":
            crm.require_staff(user)
            lesson = await crm.require_lesson(session, user, p["lesson_id"], lock=True)
            crm.ensure_current_lesson(lesson)
            lesson.topic = v.get("topic") or ""
            await crm.event(session, user, "lesson", lesson.id, "Обновлена тема занятия.")
            return "lesson", lesson.id
        if kind == "rule":
            valid_from = day("valid_from")
            assert valid_from
            await crm.replace_rule(
                session,
                user,
                p["course_id"],
                weekday=None if v["weekday"] == "none" else int(v["weekday"]),
                local_start=clock("clock"),
                valid_from=valid_from,
                interval_weeks=int(v["interval"]),
                certainty="unscheduled" if v["weekday"] == "none" else v["certainty"],
                duration_minutes=int(v["duration"]) if v.get("duration") else None,
                rule_id=p.get("rule_id"),
                replace_all=False,
            )
            return "course", p["course_id"]
        if kind == "onelesson":
            lesson_day = day("day")
            assert lesson_day
            lesson = await crm.create_lesson(
                session,
                user,
                p["course_id"],
                lesson_day,
                clock("clock"),
                certainty=v["certainty"],
                topic=v.get("topic") or "",
            )
            return "lesson", lesson.id
        if kind == "courseinfo":
            crm.require_admin(user)
            course = await crm.require_course(session, user, p["course_id"])
            if course.timezone != v["timezone"]:
                future = (
                    await session.scalars(
                        select(Lesson).where(
                            Lesson.course_id == course.id,
                            Lesson.status == "planned",
                            Lesson.scheduled_date >= crm.local_today(course.timezone),
                        )
                    )
                ).all()
                for lesson in future:
                    crm.validate_local_time(
                        lesson.scheduled_date, lesson.local_start, v["timezone"]
                    )
                    lesson.timezone = v["timezone"]
                    lesson.start_prompt_at = lesson.followup_prompt_at = None
            course.teacher_name = (
                user.display_name if v["teacher_kind"] == "me" else v["teacher_name"]
            )
            if v["teacher_kind"] == "me":
                course.teacher_user_id = user.id
            elif course.teacher_user_id == user.id:
                course.teacher_user_id = None
            course.format, course.timezone = v["format"], v["timezone"]
            course.planning_status = v["planning_status"]
            await crm.event(
                session,
                user,
                "course",
                course.id,
                "Обновлены настройки курса.",
            )
            return "course", course.id
        if kind == "course":
            crm.require_admin(user)
            await crm.require_subject(session, user, p["subject_id"])
            course = Course(
                subject_id=p["subject_id"],
                teacher_name=user.display_name if v["teacher_kind"] == "me" else v["teacher_name"],
                teacher_user_id=user.id if v["teacher_kind"] == "me" else None,
                format=v["format"],
                timezone=v["timezone"],
                notes=v.get("notes") or "",
            )
            session.add(course)
            await session.flush()
            return "course", course.id
        if kind == "coursenote":
            crm.require_staff(user)
            course = await crm.require_course(session, user, p["course_id"])
            course.notes = v.get("notes") or ""
            return "course", course.id
        if kind == "assignteacher":
            await crm.assign_course_teacher(
                session,
                user,
                p["course_id"],
                int(v["telegram_id"]) if v.get("telegram_id") else None,
                v.get("name") or "",
            )
            return "course", p["course_id"]
        if kind == "subject":
            crm.require_admin(user)
            await crm.require_student(session, user, p["student_id"])
            code = v.get("code")
            if code is None or code == "new":
                code = "custom_" + secrets.token_hex(6)
                session.add(Subject(code=code, name=v["name"]))
                await session.flush()
            subject = await crm.ensure_subject(session, p["student_id"], code)
            return "subject", subject.id
        if kind == "parent":
            await crm.link_parent(session, user, p["student_id"], int(v["telegram_id"]), v["name"])
            return "student", p["student_id"]
        if kind == "student":
            crm.require_admin(user)
            existing = await session.scalar(
                select(User).where(User.telegram_user_id == int(v["telegram_id"]))
            )
            if existing:
                if existing.role != "student":
                    raise ValueError("Этот Telegram ID уже используется родителем или учителем.")
                await crm.ensure_student_workspace(session, existing, v["timezone"])
                profile = await session.get(StudentProfile, existing.id)
                assert profile
                profile.name = v["name"]
                return "student", existing.id
            student = await create_student(
                session,
                telegram_user_id=int(v["telegram_id"]),
                telegram_chat_id=int(v["telegram_id"]),
                first_name=v["name"],
                username=None,
            )
            profile = await session.get(StudentProfile, student.id)
            assert profile
            profile.timezone = v["timezone"]
            from app.database.models import StudentSettings

            settings = await session.get(StudentSettings, student.id)
            assert settings
            settings.reminders_enabled = False
            return "student", student.id
        if kind == "account":
            crm.require_admin(user)
            await crm.require_student(session, user, p["student_id"])
            parent_id = int(v["payer_id"])
            if await session.get(GuardianStudent, (parent_id, p["student_id"])) is None:
                raise crm.AccessDenied("Этот родитель не связан с учеником.")
            account = BillingAccount(title=v["title"], payer_id=parent_id)
            session.add(account)
            await session.flush()
            session.add(AccountStudent(account_id=account.id, student_id=p["student_id"]))
            return "account", account.id
        if kind == "accountchild":
            crm.require_admin(user)
            account = await crm.require_account(session, user, p["account_id"])
            student_id = int(v["student_id"])
            await crm.require_student(session, user, student_id)
            if (
                not account.payer_id
                or await session.get(GuardianStudent, (account.payer_id, student_id)) is None
            ):
                raise crm.AccessDenied("Плательщик не связан с выбранным ребёнком.")
            await session.execute(
                insert(AccountStudent)
                .values(account_id=account.id, student_id=student_id)
                .on_conflict_do_nothing()
            )
            return "account", account.id
        if kind == "billing":
            payment_day = day("day")
            assert payment_day
            await crm.add_billing_entry(
                session,
                user,
                p["account_id"],
                p["kind"],
                crm.money_amount(v["amount"]),
                payment_day,
                v["description"],
            )
            return "account", p["account_id"]
        if kind == "entrystatus":
            await crm.set_entry_status(session, user, p["entry_id"], p["status"])
            return "entry", p["entry_id"]
        if kind == "plan":
            crm.require_admin(user)
            await crm.require_account(session, user, p["account_id"])
            session.add(
                MonthlyPlan(
                    account_id=p["account_id"],
                    amount=crm.money_amount(v["amount"]),
                    valid_from=day("valid_from"),
                    description=v["description"],
                    status="proposed",
                )
            )
            return "account", p["account_id"]
        if kind == "agreeplan":
            plan = await crm.agree_plan(session, user, p["plan_id"])
            return "account", plan.account_id
        if kind == "month":
            period = day("period")
            assert period
            entry = await crm.charge_month(session, user, p["plan_id"], period)
            return "entry", entry.id
        if kind == "note":
            note = await crm.add_supervision(
                session,
                user,
                p["student_id"],
                v["task"],
                v.get("evidence") or "",
                v["next_step"],
                day("due_date"),
                note_id=p.get("note_id"),
            )
            return "note", note.id
        if kind == "moduleaccess":
            crm.require_admin(user)
            await crm.require_subject(session, user, p["subject_id"])
            assignment = await session.get(
                SubjectModule, (p["subject_id"], p["topic_id"]), with_for_update=True
            )
            if assignment:
                assignment.enabled = p["enabled"]
            else:
                session.add(
                    SubjectModule(
                        subject_id=p["subject_id"], topic_id=p["topic_id"], enabled=p["enabled"]
                    )
                )
            return "subject", p["subject_id"]
        raise ValueError("Форма устарела. Откройте её снова.")


async def show_result(
    message: Message, app: Application, user: User, destination: str, ident: int
) -> None:
    async with app.sessions() as session, session.begin():
        if destination == "subject":
            await ui.subject_page(message, app, session, user, ident)
        else:
            methods: dict[str, Callable[[Message, AsyncSession, User, int], Awaitable[None]]] = {
                "material": material_ui.material_page,
                "homework": ui.homework_page,
                "lesson": ui.lesson_page,
                "course": ui.course_page,
                "student": ui.student_page,
                "account": ui.account_page,
                "entry": ui.entry_page,
                "note": ui.note_page,
                "journalprogram": journal_ui.program_page,
                "journalsummary": journal_ui.summary_page,
            }
            await methods[destination](message, session, user, ident)


async def deadline_options(
    session: AsyncSession,
    user: User,
    subject_id: int,
    course_id: int | None = None,
    after_lesson_id: int | None = None,
) -> list[tuple[str, str]]:
    lessons = await crm.upcoming_homework_lessons(
        session,
        user,
        subject_id,
        course_id=course_id,
        after_lesson_id=after_lesson_id,
    )
    source = await crm.require_lesson(session, user, after_lesson_id) if after_lesson_id else None
    if source and source.status == "planned" and not source.is_superseded:
        start = crm.lesson_start_at(source)
        if (start is not None and start > datetime.now(UTC)) or (
            start is None and source.scheduled_date >= crm.local_today(source.timezone)
        ):
            lessons = [source, *lessons][:5]

    def label(lesson: Lesson) -> str:
        clock = lesson.local_start.strftime("%H:%M") if lesson.local_start else "время?"
        return (
            f"{ui.DAYS[lesson.scheduled_date.weekday()]} {lesson.scheduled_date:%d.%m} · {clock}"
            + (" · предварительно" if lesson.certainty == "tentative" else "")
        )

    options = [
        (
            f"lesson:{lesson.id}",
            ("К этому уроку: " if source and lesson.id == source.id else "К ближайшему уроку: ")
            + label(lesson)
            if index == 0
            else label(lesson),
        )
        for index, lesson in enumerate(lessons)
    ]
    if not lessons:
        options.append(("next", "К следующему уроку (ещё не назначен)"))
    options.append(("none", "Без срока"))
    return options


async def navigation_form(
    message: Message,
    app: Application,
    session: AsyncSession,
    user: User,
    state: FSMContext,
    action: str,
    args: list[str],
) -> None:
    ident = int(args[0]) if args else 0
    if action == "newmaterial":
        crm.require_staff(user)
        ss = await crm.require_subject(session, user, ident)
        fields = [
            field("title", "Название материала"),
            field("work", "Текст, ссылка, фото или файлы", "work"),
        ]
        material_payload = {"subject_id": ss.id}
        if user.role == "teacher":
            courses = await crm.homework_courses(session, user, ss.id)
            if not courses:
                raise crm.AccessDenied("У вас нет своего курса по этому предмету.")
            if len(courses) == 1:
                material_payload["course_id"] = courses[0].id
            else:
                fields.insert(
                    0,
                    field(
                        "course_id",
                        "Для какого курса?",
                        "choice",
                        options=[(str(c.id), c.teacher_name) for c in courses],
                    ),
                )
        await begin_form(
            message, state, "material", material_payload, fields, "Новый материал предмета"
        )
        return
    if action in {"newhw", "newcoursehw", "newlessonhw"}:
        payload: dict[str, Any] = {}
        if action == "newlessonhw":
            lesson = await crm.require_lesson(session, user, ident)
            payload["lesson_id"] = lesson.id
            course = await crm.require_course(session, user, lesson.course_id)
            payload["course_id"] = course.id
            ident = course.subject_id
        elif action == "newcoursehw":
            course = await crm.require_course(session, user, ident)
            payload["course_id"] = course.id
            ident = course.subject_id
        ss = await crm.require_subject(session, user, ident)
        payload["subject_id"] = ss.id
        if not payload.get("course_id"):
            courses = await crm.homework_courses(session, user, ss.id)
            if not courses and user.role == "teacher":
                raise crm.AccessDenied("У вас нет активного курса по этому предмету.")
            if len(courses) == 1:
                payload["course_id"] = courses[0].id
            elif len(courses) > 1:
                await ui.send_page(
                    message,
                    "<b>Чьё домашнее задание?</b>",
                    ui.keyboard(
                        [[ui.button(c.teacher_name, f"c:newcoursehw:{c.id}")] for c in courses],
                        f"c:subject:{ss.id}",
                    ),
                )
                return
        deadlines = await deadline_options(
            session, user, ss.id, payload.get("course_id"), payload.get("lesson_id")
        )
        assignments = (
            await session.scalars(
                select(SubjectModule.topic_id).where(
                    SubjectModule.subject_id == ss.id, SubjectModule.enabled.is_(True)
                )
            )
        ).all()
        options = [("none", "Без учебного модуля")] + [
            (t.metadata.topic_id, t.content(t.metadata.title_key))
            for t in app.registry.enabled_topics()
            if t.metadata.topic_id in assignments
        ]
        await begin_form(
            message,
            state,
            "homework",
            payload,
            [
                field("title", "Название задания"),
                field("work", "Условие и материалы задания", "work"),
                field(
                    "due_date",
                    "Срок выполнения",
                    "deadline",
                    optional=True,
                    options=deadlines,
                    default=deadlines[0][0],
                    auto_default=True,
                ),
                field(
                    "topic_id",
                    "Связать с учебным модулем?",
                    "choice",
                    options=options,
                    default="none",
                ),
            ],
            "Новое домашнее задание",
        )
        return
    if action == "submit":
        h = await crm.require_homework(session, user, ident)
        if user.role != "student":
            raise crm.AccessDenied("Работу сдаёт сам ученик.")
        if h.status in crm.CLOSED_HOMEWORK_STATUSES:
            raise ValueError("Это задание уже закрыто.")
        await begin_form(
            message,
            state,
            "submission",
            {
                "homework_id": h.id,
                "draft_id": secrets.token_hex(4),
                "homework_context": HomeworkContext.parse(args[1:]).tail if len(args) > 1 else None,
            },
            [field("work", "Ваше решение", "work")],
            "Сдать: " + h.title,
        )
        return
    if action == "restorelesson":
        crm.require_staff(user)
        lesson = await crm.require_lesson(session, user, ident)
        crm.ensure_current_lesson(lesson)
        clock = lesson.local_start.strftime("%H:%M") if lesson.local_start else "без времени"
        await begin_form(
            message,
            state,
            "restorelesson",
            {"lesson_id": ident},
            [],
            f"Вернуть занятие в расписание? {lesson.scheduled_date:%d.%m.%Y} · {clock}",
        )
        return
    if action in {"lessonresult", "lessonmiss"}:
        crm.require_staff(user)
        lesson = await crm.require_lesson(session, user, ident)
        crm.ensure_current_lesson(lesson)
        if action == "lessonmiss":
            if not crm.lesson_has_started(lesson):
                await holidays.single_page(message, session, user, ident)
                return
            rows = [
                [ui.button(label or "Без причины", f"c:markmiss:{ident}:{reason}")]
                for reason, label in crm.MISSED_REASONS.items()
            ]
            text = "Почему урок не состоялся?"
        else:
            rows = [
                [ui.button("Состоялся", f"c:report:{ident}:completed")],
                [
                    ui.button(
                        "Изменить причину" if lesson.status == "missed" else "Не состоялся",
                        f"c:lessonmiss:{ident}",
                    )
                ],
                [ui.button("Факт не подтверждён", f"c:report:{ident}:unknown")],
            ]
            text = "Текущий статус · " + ui.lesson_status_label(lesson)
        await ui.send_page(message, escape(text), ui.keyboard(rows, f"c:lesson:{ident}"))
        return
    if action == "report":
        await crm.require_lesson(session, user, ident)
        status = args[1]
        if status not in {"completed", "cancelled", "missed", "unknown"}:
            raise ValueError("Неизвестный статус.")
        label = "Подтвердить" if user.role in {"admin", "teacher"} else "Сообщить учителю"
        await begin_form(
            message,
            state,
            "report",
            {"lesson_id": ident, "status": status},
            [],
            f"{label}: {ui.LESSON_STATUSES[status].lower()}",
        )
        return
    if action == "hwtext":
        crm.require_staff(user)
        h = await crm.require_homework(session, user, ident)
        if h.status == "cancelled":
            raise ValueError("Задание отменено.")
        await begin_form(
            message,
            state,
            "hwtext",
            {"homework_id": h.id},
            [field("description", "Пришли новый текст задания. Прикреплённые файлы сохранятся.")],
            "Изменить текст задания",
        )
        return
    if action == "agreeplan":
        plan = await session.get(MonthlyPlan, ident)
        if plan is None:
            raise crm.AccessDenied("Предложение недоступно.")
        account = await crm.require_account(session, user, plan.account_id)
        await begin_form(
            message,
            state,
            "agreeplan",
            {"plan_id": ident},
            [],
            f"Согласовать {plan.amount:.2f} {account.currency} в месяц "
            f"с {plan.valid_from:%d.%m.%Y}",
        )
        return
    if action in {"payment", "charge"}:
        account = await crm.require_account(session, user, ident)
        if action == "charge":
            crm.require_admin(user)
        title = "Записать платёж" if action == "payment" else "Добавить начисление"
        if user.role == "parent":
            title += " (учитель подтвердит получение)"
        await begin_form(
            message,
            state,
            "billing",
            {"account_id": account.id, "kind": "payment" if action == "payment" else "charge"},
            [
                field("amount", f"Сумма в {account.currency}", "money"),
                field(
                    "day",
                    "Дата операции",
                    "date",
                    default=crm.local_today(app.settings.default_timezone).isoformat(),
                ),
                field("description", "За что платёж / начисление?"),
            ],
            title,
        )
        return

    staff_actions = {
        "rule",
        "editrule",
        "addrule",
        "onelesson",
        "coursenote",
        "topic",
        "move",
        "makeup",
        "review",
        "hwdate",
        "cancelhw",
    }
    if action in staff_actions:
        crm.require_staff(user)
    else:
        crm.require_admin(user)
    if action == "newstudent":
        await begin_form(
            message,
            state,
            "student",
            {},
            [
                field("telegram_id", "Telegram ID ученика", "integer"),
                field("name", "Имя ученика"),
            ],
            "Добавить ученика",
            initial_values={"timezone": app.settings.default_timezone},
        )
    elif action == "parent":
        await crm.require_student(session, user, ident)
        await begin_form(
            message,
            state,
            "parent",
            {"student_id": ident},
            [
                field("telegram_id", "Telegram ID родителя", "integer"),
                field("name", "Имя родителя"),
            ],
            "Подключить родителя",
        )
    elif action == "addsubject":
        await crm.require_student(session, user, ident)
        subjects = (await session.scalars(select(Subject).order_by(Subject.name))).all()
        await begin_form(
            message,
            state,
            "subject",
            {"student_id": ident},
            [
                field(
                    "code",
                    "Выберите предмет",
                    "choice",
                    options=[(s.code, s.name) for s in subjects] + [("new", "Новый предмет")],
                ),
                field("name", "Название нового предмета", when=("code", "new")),
            ],
            "Добавить предмет",
        )
    elif action == "newcourse":
        ss = await crm.require_subject(session, user, ident)
        profile = await crm.require_student(session, user, ss.student_id)
        await begin_form(
            message,
            state,
            "course",
            {"subject_id": ident},
            [
                field(
                    "teacher_kind",
                    "Кто ведёт занятия?",
                    "choice",
                    options=[("me", "Я"), ("external", "Другой преподаватель")],
                ),
                field("teacher_name", "Имя преподавателя", when=("teacher_kind", "external")),
                field(
                    "format",
                    "Формат занятий",
                    "choice",
                    options=[("online", "Онлайн"), ("offline", "Очно"), ("unknown", "Не уточнён")],
                ),
                field("notes", "Описание курса, ссылка на встречу или уточнения", optional=True),
            ],
            "Добавить курс",
            initial_values={"timezone": profile.timezone},
        )
    elif action in {"rule", "editrule", "addrule"}:
        await crm.require_course(session, user, ident)
        existing_rules = (
            await session.scalars(
                select(ScheduleRule)
                .where(
                    ScheduleRule.course_id == ident,
                    ScheduleRule.certainty != "unscheduled",
                    ScheduleRule.valid_until.is_(None)
                    | (ScheduleRule.valid_until >= crm.local_today(app.settings.default_timezone)),
                )
                .order_by(ScheduleRule.id)
            )
        ).all()
        if action == "rule" and existing_rules:
            rows = [
                [
                    ui.button(
                        f"{ui.DAYS[r.weekday] if r.weekday is not None else 'День не назначен'} · "
                        f"{r.local_start.strftime('%H:%M') if r.local_start else 'Без времени'}",
                        f"c:editrule:{ident}:{r.id}",
                    )
                ]
                for r in existing_rules
            ]
            rows.append([ui.button("Добавить ещё один слот", f"c:addrule:{ident}")])
            await ui.send_page(
                message,
                "Какое повторяющееся занятие изменить?",
                ui.keyboard(rows, f"c:course:{ident}"),
            )
            return
        previous_rule = next(
            (r for r in existing_rules if action == "editrule" and r.id == int(args[1])), None
        )
        if action == "editrule" and previous_rule is None:
            raise ValueError("Повторяющееся занятие недоступно.")
        await begin_form(
            message,
            state,
            "rule",
            {"course_id": ident, "rule_id": previous_rule.id if previous_rule else None},
            [
                field(
                    "weekday",
                    "День недели",
                    "choice",
                    options=[(str(i), day) for i, day in enumerate(ui.DAYS)]
                    + [("none", "Пока не назначен")],
                ),
                field("clock", "Время начала", "time", optional=True),
                field(
                    "valid_from",
                    "С какой даты действует расписание? "
                    "Для недель А/Б укажите дату начала нужной недели.",
                    "date",
                    default=crm.local_today(app.settings.default_timezone).isoformat(),
                ),
                field(
                    "interval",
                    "Как часто повторяется занятие?",
                    "choice",
                    options=[("1", "Каждую неделю"), ("2", "Раз в две недели (А/Б)")],
                ),
                field(
                    "certainty",
                    "Расписание подтверждено?",
                    "choice",
                    options=[
                        ("confirmed", "Да, подтверждено"),
                        ("tentative", "Пока предварительное"),
                    ],
                ),
                field(
                    "duration",
                    "Продолжительность в минутах, если известна",
                    "integer",
                    optional=True,
                ),
            ],
            "Изменить постоянное расписание",
        )
    elif action == "onelesson":
        await crm.require_course(session, user, ident)
        await begin_form(
            message,
            state,
            "onelesson",
            {"course_id": ident},
            [
                field(
                    "day",
                    "Дата занятия",
                    "date",
                    default=crm.local_today(app.settings.default_timezone).isoformat(),
                ),
                field("clock", "Время начала", "time", optional=True),
                field(
                    "certainty",
                    "Занятие подтверждено?",
                    "choice",
                    options=[("confirmed", "Подтверждено"), ("tentative", "Предварительно")],
                ),
                field("topic", "Тема занятия", optional=True),
            ],
            "Разовое занятие",
        )
    elif action == "assignteacher":
        course = await crm.require_course(session, user, ident)
        teacher = (
            await session.get(User, course.teacher_user_id) if course.teacher_user_id else None
        )
        await begin_form(
            message,
            state,
            "assignteacher",
            {"course_id": ident},
            [
                field(
                    "telegram_id",
                    "Telegram ID преподавателя. Пропустить — отключить доступ.",
                    "integer",
                    optional=True,
                    default=str(teacher.telegram_user_id)
                    if teacher and teacher.role == "teacher"
                    else None,
                ),
                field("name", "Имя преподавателя", optional=True, default=course.teacher_name),
            ],
            "Доступ к этому курсу",
        )
    elif action == "editcourse":
        course = await crm.require_course(session, user, ident)
        await begin_form(
            message,
            state,
            "courseinfo",
            {"course_id": ident},
            [
                field(
                    "teacher_kind",
                    "Кто ведёт занятия?",
                    "choice",
                    options=[("me", "Я"), ("external", "Другой преподаватель")],
                    default="me" if course.teacher_user_id == user.id else "external",
                ),
                field(
                    "teacher_name",
                    "Имя преподавателя",
                    default=course.teacher_name,
                    when=("teacher_kind", "external"),
                ),
                field(
                    "format",
                    "Формат занятий",
                    "choice",
                    options=[("online", "Онлайн"), ("offline", "Очно"), ("unknown", "Не уточнён")],
                    default=course.format,
                ),
                field(
                    "planning_status",
                    "Курс назначен или обсуждается?",
                    "choice",
                    options=[("active", "Назначен"), ("proposed", "Обсуждается")],
                    default=course.planning_status,
                ),
            ],
            "Изменить данные курса",
            initial_values={"timezone": course.timezone},
        )
    elif action == "coursenote":
        course = await crm.require_course(session, user, ident)
        await begin_form(
            message,
            state,
            "coursenote",
            {"course_id": ident},
            [
                field(
                    "notes",
                    "Описание курса и уточнения",
                    optional=True,
                    default=course.notes or None,
                ),
            ],
            "Описание курса",
        )
    elif action in {"topic", "move", "makeup"}:
        lesson = await crm.require_lesson(session, user, ident)
        crm.ensure_current_lesson(lesson)
        if action == "move" and lesson.status == "missed":
            raise ValueError("Урок не состоялся. Назначьте замену из карточки урока.")
        if action == "makeup" and lesson.status != "missed":
            raise ValueError("Сначала отметьте, что исходный урок не состоялся.")
        fields = (
            [field("topic", "Тема занятия", optional=True, default=lesson.topic or None)]
            if action == "topic"
            else [
                field("day", "Дата замены" if action == "makeup" else "Новая дата занятия", "date"),
                field("clock", "Время начала", "time", optional=action == "move"),
            ]
        )
        await begin_form(
            message,
            state,
            action,
            {"lesson_id": ident},
            fields,
            {
                "topic": "Тема занятия",
                "move": "Перенос одного занятия",
                "makeup": f"Назначить замену урока от {lesson.scheduled_date:%d.%m.%Y}",
            }[action],
        )
    elif action == "review":
        h = await crm.require_homework(session, user, ident)
        sub = await session.get(HomeworkSubmission, int(args[1]))
        if not sub or sub.homework_id != h.id:
            raise ValueError("Работа недоступна.")
        await begin_form(
            message,
            state,
            "review",
            {"homework_id": h.id, "submission_id": sub.id, "review_version": h.review_version},
            [
                field(
                    "verdict",
                    "Результат проверки",
                    "choice",
                    options=[
                        ("accept", "Принять"),
                        ("partial", "Принять частично"),
                        ("revision", "Вернуть на доработку"),
                    ],
                ),
                field("feedback", "Комментарий ученику"),
            ],
            "Проверка домашней работы",
        )
    elif action in {"hwdate", "cancelhw"}:
        h = await crm.require_homework(session, user, ident)
        fields = (
            [
                field(
                    "due_date",
                    "Выберите занятие или введите дату вручную",
                    "deadline",
                    optional=True,
                    options=await deadline_options(session, user, h.subject_id, h.course_id),
                )
            ]
            if action == "hwdate"
            else []
        )
        await begin_form(
            message,
            state,
            action,
            {"homework_id": ident},
            fields,
            "Срок домашней работы" if action == "hwdate" else "Отменить домашнее задание",
        )
    elif action in {"newnote", "editnote"}:
        note = await session.get(SupervisionNote, ident) if action == "editnote" else None
        if action == "editnote" and note is None:
            raise ValueError("Ревизия недоступна.")
        student_id = note.student_id if note else ident
        await crm.require_student(session, user, student_id)
        await begin_form(
            message,
            state,
            "note",
            {"student_id": student_id, "note_id": note.id if note else None},
            [
                field("task", "Какие задания проверяем?", default=note.task if note else None),
                field(
                    "evidence",
                    "Что ребёнок показал? Если результат не видели, пропустите.",
                    optional=True,
                ),
                field("next_step", "Один следующий шаг"),
                field("due_date", "Срок следующего шага", "date", optional=True),
            ],
            "Ревизия заданий",
        )
    elif action == "newaccount":
        profile = await crm.require_student(session, user, ident)
        parents = (
            await session.scalars(
                select(User)
                .join(GuardianStudent, GuardianStudent.guardian_id == User.id)
                .where(GuardianStudent.student_id == ident, User.is_active.is_(True))
            )
        ).all()
        if not parents:
            raise ValueError("Сначала подключите родителя в карточке ученика.")
        await begin_form(
            message,
            state,
            "account",
            {"student_id": ident},
            [
                field("title", "Название счёта", default="Занятия: " + profile.name),
                field(
                    "payer_id",
                    "Кто оплачивает?",
                    "choice",
                    options=[(str(p.id), p.display_name) for p in parents],
                ),
            ],
            "Новый счёт семьи (EUR)",
        )
    elif action == "accountchild":
        account = await crm.require_account(session, user, ident)
        children = (
            await session.scalars(
                select(StudentProfile)
                .join(GuardianStudent, GuardianStudent.student_id == StudentProfile.student_id)
                .where(GuardianStudent.guardian_id == account.payer_id)
            )
        ).all()
        if not children:
            raise ValueError("У плательщика нет подключённых детей.")
        await begin_form(
            message,
            state,
            "accountchild",
            {"account_id": ident},
            [
                field(
                    "student_id",
                    "Добавить ребёнка в общий счёт",
                    "choice",
                    options=[(str(c.student_id), c.name) for c in children],
                ),
            ],
            "Состав семейного счёта",
        )
    elif action == "newplan":
        await crm.require_account(session, user, ident)
        await begin_form(
            message,
            state,
            "plan",
            {"account_id": ident},
            [
                field("amount", "Ежемесячная сумма в EUR", "money"),
                field("valid_from", "С какого месяца?", "month"),
                field("description", "Что входит в сумму и какие условия согласовать?"),
            ],
            "Предложить месячную оплату (не начисление)",
        )
    elif action == "month":
        plan = await session.get(MonthlyPlan, ident)
        if not plan:
            raise ValueError("Условия оплаты недоступны.")
        await crm.require_account(session, user, plan.account_id)
        await begin_form(
            message,
            state,
            "month",
            {"plan_id": ident},
            [field("period", "За какой месяц?", "month")],
            f"Начислить фиксированную оплату {plan.amount:.2f} EUR",
        )
    elif action == "entrystatus":
        entry = await session.get(BillingEntry, ident)
        if not entry:
            raise ValueError("Операция недоступна.")
        await crm.require_account(session, user, entry.account_id)
        if args[1] not in {"confirmed", "void"}:
            raise ValueError("Некорректный статус.")
        await begin_form(
            message,
            state,
            "entrystatus",
            {"entry_id": ident, "status": args[1]},
            [],
            ("Подтвердить" if args[1] == "confirmed" else "Отменить")
            + f" операцию {entry.amount:.2f} EUR: {entry.description}",
        )
    elif action in {"modules", "moduleaccess"}:
        await crm.require_subject(session, user, ident)
        topics = app.registry.enabled_topics()
        module_assignments = (
            await session.scalars(select(SubjectModule).where(SubjectModule.subject_id == ident))
        ).all()
        enabled = {a.topic_id for a in module_assignments if a.enabled}
        if action == "modules":
            rows = [
                [
                    ui.button(
                        ("Включён: " if t.metadata.topic_id in enabled else "Выключен: ")
                        + t.content(t.metadata.title_key),
                        f"c:moduleaccess:{ident}:{i}",
                    )
                ]
                for i, t in enumerate(topics)
            ]
            await ui.send_page(
                message,
                "<b>Учебные модули предмета</b>\n"
                "Изменение доступа сохраняет весь накопленный прогресс.",
                ui.keyboard(rows, f"c:subject:{ident}"),
            )
        else:
            index = int(args[1])
            if not 0 <= index < len(topics):
                raise ValueError("Модуль недоступен.")
            topic = topics[index]
            enable = topic.metadata.topic_id not in enabled
            await begin_form(
                message,
                state,
                "moduleaccess",
                {"subject_id": ident, "topic_id": topic.metadata.topic_id, "enabled": enable},
                [],
                ("Включить: " if enable else "Выключить: ")
                + topic.content(topic.metadata.title_key),
            )
    else:
        raise ValueError("Кнопка устарела. Откройте главное меню.")


@router.message(Command("menu", "schedule", "next", "homework", "subjects", "crm"))
@router.message(F.text.in_(ui.ROOT_LABELS))
async def root_message(message: Message, app: Application, state: FSMContext) -> None:
    await state.clear()
    async with app.sessions() as session, session.begin():
        user = await actor(session, message)
        if user and user.role in {"admin", "teacher"}:
            user.study_mode = False
    if not user:
        await message.answer(app.text("invite_required"))
        return
    text = (message.text or "").split("@", 1)[0]
    try:
        async with app.sessions() as session, session.begin():
            if text in {"/schedule", "Расписание на неделю", "Расписание"}:
                await dashboard.week_page(message, app, session, user)
            elif text in {"Мои занятия на неделю", "Мои занятия", "Моё расписание"}:
                await dashboard.own_week_page(message, app, session, user)
            elif text in {"/next", "Ближайшие занятия", "Сегодня"}:
                await dashboard.day_page(message, app, session, user, history=user.role == "admin")
            elif text == "Все уроки сегодня":
                await dashboard.day_page(
                    message, app, session, user, own=False, history=True, family=True
                )
            elif text in {
                "/homework",
                "Домашние задания",
                "Домашки",
                "Мои ближайшие домашки",
                "Задания",
                "Мои ближайшие задания",
            }:
                await dashboard.homework_page(message, app, session, user)
            elif text in {"/subjects", "Предметы"}:
                students = await crm.visible_students(session, user, schedule=True)
                if len(students) == 1:
                    await ui.subjects_page(message, session, user, students[0].student_id)
                else:
                    await ui.students_page(message, session, user)
            elif text in {"Ученики", "Дети"}:
                await ui.students_page(message, session, user)
            elif text == "Прогресс":
                await journal_ui.progress_picker(message, session, user)
            elif text == "Оплаты":
                await dashboard.payments_page(message, session, user)
            elif text == "Ещё":
                await dashboard.more_page(message, user)
            elif text == "Добавить занятие":
                await ui.lesson_course_picker(message, session, user)
            elif text == "Мои курсы":
                await ui.lesson_course_picker(message, session, user, manage=True)
            elif text == "Тренажёры" and user.role == "teacher":
                await ui.send_page(
                    message,
                    "Выбери тренажёр. Твои ответы сохраняются в личном прогрессе.",
                    ui.keyboard(
                        [
                            [ui.button(topic.content(topic.metadata.title_key), f"c:train:{index}")]
                            for index, topic in enumerate(app.registry.enabled_topics())
                        ]
                    ),
                )
            else:
                await ui.home(message, app, user)
    except (crm.AccessDenied, ValueError) as exc:
        await message.answer(escape(str(exc)), reply_markup=ui.keyboard([]))


@router.message(Command("cancel"))
async def cancel_command(message: Message, state: FSMContext) -> None:
    await state.clear()
    await message.answer("Ввод отменён.", reply_markup=ui.keyboard([]))


@router.message(Form.value, ~F.text.startswith("/"))
async def form_message(message: Message, app: Application, state: FSMContext) -> None:
    async with app.sessions() as session, session.begin():
        user = await actor(session, message)
    if not user:
        await state.clear()
        return
    data = await state.get_data()
    spec = data["fields"][data["index"]]
    try:
        if spec["kind"] == "work":
            attachments = data["attachments"]
            attachment = media.from_message(message)
            if attachment:
                if len(attachments) >= 20:
                    raise ValueError("В одной работе можно прикрепить до 20 файлов.")
                attachments.append(attachment)
            text = message.text or getattr(message, "caption", None) or ""
            if not text and not attachment:
                raise ValueError("Пришлите текст, фото, документ, аудио или видео.")
            values = data["values"]
            previous = values.get(spec["key"], "") or ""
            combined = "\n".join(t for t in (previous, text) if t)
            if len(combined) > 12000:
                raise ValueError("Общий текст слишком длинный. Прикрепите его файлом.")
            values[spec["key"]] = combined
            await state.update_data(values=values, attachments=attachments)
            if data["kind"] == "submission":
                await submission_preview(message, state)
            else:
                await message.answer(
                    f"Принято. Файлов: {len(attachments)}. Можно добавить ещё или нажать «Готово».",
                    reply_markup=ui.keyboard([[ui.button("Готово", "c:workdone")]], "c:cancel"),
                )
        elif message.text:
            await accept_value(
                message,
                state,
                message.text,
                current_year=crm.local_today(app.settings.default_timezone).year,
            )
        else:
            await message.answer("На этом шаге нужен текст или выбор кнопкой.")
    except ValueError as exc:
        await message.answer(escape(str(exc)))


@router.message(Form.confirm)
async def confirm_message(message: Message) -> None:
    await message.answer("Проверьте введённые данные и нажмите «Сохранить» или «Назад» для отмены.")


async def holiday_dates_prompt(message: Message, state: FSMContext) -> None:
    await state.clear()
    await state.set_state(Holiday.dates)
    await ui.send_page(
        message,
        "<b>Выходные</b>\nВведите даты через запятую. Например, 25.12, 01.01.2027, 07.01.2027.",
        ui.keyboard([], "d:ownweek:0:0"),
    )


@router.message(Holiday.dates, F.text)
async def holiday_dates(message: Message, app: Application, state: FSMContext) -> None:
    try:
        async with app.sessions() as session, session.begin():
            user = await actor(session, message)
            if user is None:
                raise crm.AccessDenied("Расписание недоступно.")
            crm.require_staff(user)
            today = crm.local_today(app.settings.default_timezone)
            days = sorted(
                {
                    parse_date(value, current_year=today.year)
                    for value in (message.text or "").replace("\n", ",").split(",")
                    if value.strip()
                }
            )
            holidays.check_dates(days, today)
            views = await holidays.candidates(session, user, days, own=True)
            data = dict(
                days=[day.isoformat() for day in days],
                own=True,
                selected=[v.lesson.id for v in views],
                expected={str(v.lesson.id): v.lesson.scheduled_date.isoformat() for v in views},
                token=secrets.token_hex(4),
                page=0,
            )
            await state.set_state(Holiday.selected)
            await state.set_data(data)
            await holidays.bulk_page(message, session, user, data)
    except (crm.AccessDenied, ValueError) as exc:
        await message.answer(escape(str(exc)))


@router.callback_query(F.data.startswith("h:"))
async def holiday_action(callback: CallbackQuery, app: Application, state: FSMContext) -> None:
    await callback.answer()
    if not callback.message or not callback.data:
        return
    message = cast(Message, callback.message)
    key, *args = callback.data.split(":")[1:]
    try:
        async with app.sessions() as session, session.begin():
            user = await callback_actor(session, callback)
            if user is None:
                raise crm.AccessDenied("Расписание недоступно.")
            crm.require_staff(user)
            if key == "dates":
                await holiday_dates_prompt(message, state)
                return
            if key == "lesson":
                await state.clear()
                await holidays.single_page(message, session, user, int(args[0]))
                return
            if key == "cancel":
                ident, day, reason = int(args[0]), date.fromisoformat(args[1]), args[2]
                lessons = await crm.cancel_lessons(
                    session, user, [ident], reason, expected_days={ident: day}
                )
            else:
                data = await state.get_data()
                if await state.get_state() != Holiday.selected.state or key != data.get("token"):
                    raise ValueError("Список устарел. Откройте «Выходные» заново.")
                action = args[0]
                if action == "scope":
                    crm.require_admin(user)
                    data.update(own=not data["own"], page=0)
                elif action == "page":
                    data["page"] = max(0, int(args[1]))
                elif action == "toggle":
                    ident = int(args[1])
                    views = await holidays.candidates(
                        session,
                        user,
                        [date.fromisoformat(day) for day in data["days"]],
                        own=data["own"],
                    )
                    v = next((v for v in views if v.lesson.id == ident), None)
                    if v is None:
                        raise ValueError("Занятие больше недоступно.")
                    if ident in data["selected"]:
                        data["selected"].remove(ident)
                    else:
                        data["selected"].append(ident)
                        data["expected"][str(ident)] = v.lesson.scheduled_date.isoformat()
                elif action != "save":
                    raise ValueError("Кнопка устарела.")
                if action != "save":
                    await state.set_data(data)
                    await holidays.bulk_page(message, session, user, data)
                    return
                views = await holidays.candidates(
                    session,
                    user,
                    [date.fromisoformat(day) for day in data["days"]],
                    own=data["own"],
                )
                shown = {v.lesson.id for v in views}
                selection = [ident for ident in data["selected"] if ident in shown]
                if not selection:
                    raise ValueError("Выберите занятия для отмены.")
                lessons = await crm.cancel_lessons(
                    session,
                    user,
                    selection,
                    "holiday",
                    expected_days={
                        i: date.fromisoformat(data["expected"][str(i)]) for i in selection
                    },
                )
        await state.clear()
        async with app.sessions() as session, session.begin():
            await holidays.receipt(
                message, session, lessons, lessons[0].cancellation_reason or "other"
            )
    except (crm.AccessDenied, ValueError) as exc:
        await message.answer(escape(str(exc)), reply_markup=ui.keyboard([], "d:ownweek:0:0"))


@router.callback_query(F.data.startswith("c:"))
@router.callback_query(F.data.startswith("d:"))
@router.callback_query(F.data.startswith("j:"))
async def navigate(callback: CallbackQuery, app: Application, state: FSMContext) -> None:
    await callback.answer()
    if not callback.message or not callback.data:
        return
    message = cast(Message, callback.message)
    async with app.sessions() as session, session.begin():
        user = await callback_actor(session, callback)
    if not user:
        await message.answer(app.text("invite_required"))
        return
    parts = callback.data.split(":")
    action, args = parts[1], parts[2:]
    try:
        if parts[0] == "j":
            async with app.sessions() as session, session.begin():
                await journal_ui.navigate(message, app, session, user, state, parts[1:])
            return
        if parts[0] == "d":
            if action == "noop":
                return
            await state.clear()
            async with app.sessions() as session, session.begin():
                if user.role in {"admin", "teacher"}:
                    stored = await session.get(User, user.id)
                    assert stored
                    stored.study_mode = False
                await dashboard.navigate(message, app, session, user, parts[1:])
            return
        if action in {"home", "cancel"}:
            await state.clear()
            if user.role in {"admin", "teacher"}:
                async with app.sessions() as session, session.begin():
                    stored = await session.get(User, user.id)
                    assert stored
                    stored.study_mode = False
            await ui.home(message, app, user)
            return
        if action in {
            "pick",
            "skip",
            "default",
            "workdone",
            "save",
            "formdeadline",
            "sendsubmission",
            "submissionmore",
        }:
            current = await state.get_state()
            data = await state.get_data()
            if action in {"sendsubmission", "submissionmore"}:
                if (
                    current not in {Form.value.state, Form.confirm.state}
                    or data.get("kind") != "submission"
                    or args != [str(data["payload"]["homework_id"]), data["payload"]["draft_id"]]
                ):
                    raise ValueError(
                        "Это кнопка другого или уже закрытого задания. "
                        "Откройте нужную работу снова."
                    )
                if action == "submissionmore":
                    await state.set_state(Form.value)
                    await state.update_data(index=0)
                    await message.answer(
                        "Пришли ещё текст, фото или файл. Они добавятся к этой работе.",
                        reply_markup=ui.keyboard([[ui.button("Отмена", "c:cancel")]], None),
                    )
                    return
            if action == "formdeadline":
                if current != Form.confirm.state or data.get("kind") != "homework":
                    raise ValueError("Форма уже закрыта.")
                index = next(
                    i for i, spec in enumerate(data["fields"]) if spec["key"] == "due_date"
                )
                data["fields"][index]["auto_default"] = False
                data["fields"][index]["default"] = data["values"].pop("due_date", None)
                await state.update_data(
                    fields=data["fields"], values=data["values"], index=index, editing_deadline=True
                )
                await prompt(message, state)
                return
            if action in {"save", "sendsubmission"}:
                if action == "save" and current != Form.confirm.state:
                    raise ValueError("Форма уже закрыта. Откройте её заново.")
                if data.get("kind") == "submission" and not (
                    data["values"].get("work") or data["attachments"]
                ):
                    raise ValueError("Сначала пришлите текст, фото или файл с выполненной работой.")
                destination, ident = await save_form(app, user, data)
                await state.clear()
                if data["kind"] == "submission":
                    await message.answer("Работа отправлена учителю. Ожидает проверки.")
                    origin = data["payload"].get("homework_context")
                    async with app.sessions() as session, session.begin():
                        await ui.homework_page(
                            message,
                            session,
                            user,
                            ident,
                            context=HomeworkContext.parse(origin.split(":")) if origin else None,
                        )
                else:
                    if destination == "materialsearch":
                        async with app.sessions() as session, session.begin():
                            await material_ui.list_page(
                                message, session, user, ident, search=data["values"]["query"]
                            )
                    else:
                        await message.answer("Сохранено.")
                        await show_result(message, app, user, destination, ident)
                return
            if current != Form.value.state:
                raise ValueError("Этот шаг уже завершён.")
            spec = data["fields"][data["index"]]
            if action == "workdone":
                if spec["kind"] != "work":
                    raise ValueError("Сейчас требуется другой ввод.")
                if (
                    data["kind"] == "submission"
                    and not data["values"].get("work")
                    and not data["attachments"]
                ):
                    raise ValueError("Сначала пришлите текст, фото или файл с выполненной работой.")
                await state.update_data(index=data["index"] + 1)
                await prompt(message, state)
            elif action == "pick":
                index = int(args[0])
                if not 0 <= index < len(spec["options"]):
                    raise ValueError("Вариант недоступен.")
                await accept_value(message, state, str(spec["options"][index][0]))
            elif action == "default":
                if spec["default"] is None:
                    raise ValueError("Нет текущего значения.")
                await accept_value(message, state, spec["default"])
            else:
                if not spec["optional"]:
                    raise ValueError("Этот шаг нельзя пропустить.")
                await accept_value(message, state, None)
            return
        await state.clear()
        if action == "markmiss":
            crm.require_staff(user)
            ident = int(args[0])
            async with app.sessions() as session, session.begin():
                await crm.report_lesson(session, user, ident, "missed", missed_reason=args[1])
            await show_result(message, app, user, "lesson", ident)
            return
        if action in {
            "report",
            "confirmtime",
            "move",
            "topic",
            "newlessonhw",
            "restorelesson",
            "makeup",
        }:
            async with app.sessions() as session, session.begin():
                lesson = await crm.require_lesson(session, user, int(args[0]))
                if lesson.is_superseded:
                    await ui.lesson_page(message, session, user, lesson.id)
                    return
        if action == "train":
            if user.role != "teacher":
                raise crm.AccessDenied("Личный режим доступен преподавателю.")
            index = int(args[0])
            topics = app.registry.enabled_topics()
            if not 0 <= index < len(topics):
                raise ValueError("Тренажёр недоступен.")
            topic_id = topics[index].metadata.topic_id
            async with app.sessions() as session, session.begin():
                teacher = await session.get(User, user.id, with_for_update=True)
                if not teacher or teacher.role != "teacher" or not teacher.is_active:
                    raise crm.AccessDenied("Личный режим доступен преподавателю.")
                await enter_personal_study(session, teacher, topic_id)
            await show_main_menu(message, app, topic_id, student_id=user.id)
            return
        if action in {"confirmtime", "confirmrule"}:
            ident = int(args[0])
            async with app.sessions() as session, session.begin():
                if action == "confirmtime":
                    await crm.confirm_lesson_schedule(session, user, ident)
                    destination = "lesson"
                else:
                    await crm.confirm_rule_schedule(session, user, ident, int(args[1]))
                    destination = "course"
            await show_result(message, app, user, destination, ident)
            return
        if action in {"hwsubmitted", "hwaccept"}:
            homework_id, latest_id = map(int, args)
            async with app.sessions() as session, session.begin():
                if action == "hwsubmitted":
                    await crm.mark_homework_submitted(session, user, homework_id, latest_id or None)
                else:
                    await crm.review_homework(
                        session, user, homework_id, latest_id or None, accepted=True, feedback=None
                    )
            await show_result(message, app, user, "homework", homework_id)
            return
        async with app.sessions() as session, session.begin():
            if action == "students":
                await ui.students_page(message, session, user, int(args[0]))
            elif action == "student":
                await ui.student_page(message, session, user, int(args[0]))
            elif action == "subjects":
                await ui.subjects_page(message, session, user, int(args[0]))
            elif action == "schoolsubjects":
                await ui.subjects_page(message, session, user, int(args[0]), school=True)
            elif action == "subject":
                await ui.subject_page(message, app, session, user, int(args[0]))
            elif action == "ownweek":
                await dashboard.own_week_page(
                    message, app, session, user, int(args[1]), replace=True
                )
            elif action == "week":
                await dashboard.week_page(
                    message,
                    app,
                    session,
                    user,
                    int(args[0]),
                    int(args[1]),
                    own=action == "ownweek",
                    replace=True,
                )
            elif action == "next":
                await dashboard.day_page(message, app, session, user, replace=True)
            elif action == "lesson":
                await ui.lesson_page(message, session, user, int(args[0]))
            elif action == "lessonmore":
                await ui.lesson_page(
                    message, session, user, int(args[0]), more=True, back=f"c:lesson:{args[0]}"
                )
            elif action in {"upcominglesson", "upcominghw"}:
                source = await crm.lesson_view(session, user, int(args[0]))
                upcoming = await crm.next_course_lesson(session, user, source.course.id)
                if upcoming is None:
                    await message.answer(
                        "Ближайший урок этого курса пока не назначен.",
                        reply_markup=ui.keyboard([], f"c:course:{source.course.id}"),
                    )
                elif action == "upcominghw":
                    await ui.lesson_homework_page(message, session, user, upcoming.id)
                else:
                    await ui.lesson_page(message, session, user, upcoming.id)
            elif action == "lessonweek":
                lesson_view = await crm.lesson_view(session, user, int(args[0]))
                today = crm.local_today(lesson_view.student.timezone)
                offset = (
                    crm.week_start(lesson_view.lesson.scheduled_date) - crm.week_start(today)
                ).days // 7
                await dashboard.week_page(
                    message,
                    app,
                    session,
                    user,
                    lesson_view.student.student_id,
                    offset,
                    replace=True,
                )
            elif action == "course":
                await ui.course_page(message, session, user, int(args[0]))
            elif action == "addlesson":
                await ui.lesson_course_picker(message, session, user, int(args[0]))
            elif action == "mycourses":
                await ui.lesson_course_picker(message, session, user, int(args[0]), manage=True)
            elif action == "trainers":
                crm.require_staff(user)
                if user.role != "teacher":
                    raise crm.AccessDenied("Откройте личный режим в инструментах учителя.")
                await ui.send_page(
                    message,
                    "Выбери тренажёр.",
                    ui.keyboard(
                        [
                            [ui.button(t.content(t.metadata.title_key), f"c:train:{i}")]
                            for i, t in enumerate(app.registry.enabled_topics())
                        ]
                    ),
                )
            elif action == "coursehwlist":
                course = await crm.require_course(session, user, int(args[0]), schedule=True)
                await ui.homework_list(
                    message, session, user, page=int(args[1]), course_id=course.id
                )
            elif action == "lessonhwlist":
                await ui.homework_list(
                    message, session, user, page=int(args[1]), lesson_id=int(args[0])
                )
            elif action == "issuedhwlist":
                await ui.homework_list(
                    message,
                    session,
                    user,
                    page=int(args[1]),
                    lesson_id=int(args[0]),
                    issued_only=True,
                )
            elif action == "archived":
                await ui.archived_courses(message, session, user, int(args[0]))
            elif action == "archive":
                crm.require_admin(user)
                course = await crm.require_course(session, user, int(args[0]))
                await message.answer(
                    "Убрать курс из расписания? История и учебный прогресс сохранятся.",
                    reply_markup=ui.keyboard(
                        [[ui.button("Убрать курс", f"c:archiveyes:{course.id}")]],
                        f"c:course:{course.id}",
                    ),
                )
            elif action in {"archiveyes", "restore"}:
                await crm.set_course_active(session, user, int(args[0]), action == "restore")
                await ui.course_page(message, session, user, int(args[0]))
            elif action == "hwlist":
                await ui.homework_list(message, session, user, *map(int, args))
            elif action == "homework":
                await ui.homework_page(
                    message,
                    session,
                    user,
                    int(args[0]),
                    context=HomeworkContext.parse(args[1:]) if len(args) > 1 else None,
                )
            elif action == "hwhistory":
                await ui.homework_page(
                    message,
                    session,
                    user,
                    int(args[0]),
                    show_history=True,
                    context=HomeworkContext.parse(args[1:]) if len(args) > 1 else None,
                )
            elif action == "materials":
                await material_ui.list_page(
                    message,
                    session,
                    user,
                    int(args[0]),
                    int(args[1]) if len(args) > 1 else 0,
                    kind=args[2] if len(args) > 2 else "all",
                    lesson_id=int(args[3]) if len(args) > 3 else 0,
                )
            elif action == "material":
                await material_ui.material_page(message, session, user, int(args[0]))
            elif action == "materialfiles":
                await material_ui.files_page(message, session, user, int(args[0]))
            elif action == "materialarchive":
                item = await materials.require_material(session, user, int(args[0]), manage=True)
                await message.answer(
                    "Убрать материал из списка?",
                    reply_markup=ui.keyboard(
                        [[ui.button("Убрать материал", f"c:materialarchiveyes:{item.id}")]],
                        f"c:material:{item.id}",
                    ),
                )
            elif action == "materialarchiveyes":
                item = await materials.require_material(session, user, int(args[0]), manage=True)
                await materials.archive_material(session, user, item.id)
                await material_ui.list_page(message, session, user, item.subject_id)
            elif action == "files":
                await ui.files_page(
                    message,
                    session,
                    user,
                    int(args[0]),
                    int(args[1]) if len(args) > 1 else 0,
                    context=HomeworkContext.parse(args[2:]) if len(args) > 2 else None,
                )
            elif action == "notes":
                await ui.notes_page(message, session, user, *map(int, args))
            elif action == "note":
                await ui.note_page(message, session, user, int(args[0]))
            elif action == "accounts":
                await dashboard.payments_page(message, session, user, replace=True)
            elif action == "account":
                await ui.account_page(message, session, user, *map(int, args))
            elif action == "entry":
                await ui.entry_page(message, session, user, int(args[0]))
            elif action in {"module", "moduleprogress"}:
                if user.role == "teacher":
                    raise crm.AccessDenied("Доступны только ваши занятия и задания.")
                subject_id, index = map(int, args)
                ss = await crm.require_subject(session, user, subject_id)
                topics = app.registry.enabled_topics()
                if not 0 <= index < len(topics):
                    raise ValueError("Модуль недоступен.")
                topic = topics[index]
                if action == "module":
                    stored = await session.get(User, user.id)
                    assert stored
                    await crm.set_module(session, stored, subject_id, topic.metadata.topic_id)
                    await show_main_menu(
                        message, app, stored.selected_topic_id, student_id=stored.id
                    )
                else:
                    view = await progress_for_topic(
                        session, app.registry, ss.student_id, topic.metadata.topic_id
                    )
                    await ui.send_page(
                        message,
                        render_progress(view, topic.content(topic.metadata.title_key)),
                        ui.keyboard([], f"c:subject:{subject_id}"),
                    )
            else:
                await navigation_form(message, app, session, user, state, action, args)
    except (crm.AccessDenied, ValueError, IndexError, KeyError) as exc:
        text = (
            str(exc) if isinstance(exc, ValueError) else "Кнопка устарела. Откройте раздел заново."
        )
        await message.answer(escape(text), reply_markup=ui.keyboard([]))
    except TelegramAPIError:
        logger.exception("CRM Telegram response failed")
        await message.answer("Не удалось отправить материал. Откройте раздел ещё раз.")
