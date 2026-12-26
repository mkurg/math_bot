from __future__ import annotations

import asyncio
import re
from datetime import UTC, date, datetime, time, timedelta
from typing import Any, Self, cast
from unittest.mock import AsyncMock

import pytest
from aiogram import Bot
from sqlalchemy import select

from app.crm import dashboard, ui
from app.database.crm_models import Course, Homework, HomeworkAttachment, Lesson, ScheduleRule
from app.services import crm
from app.workers.lesson_prompts import deliver_lesson_prompts, due_prompt
from tests.test_crm import modules as modules
from tests.test_crm import seed_family
from tests.test_crm_forms import Driver
from tests.test_crm_teachers import teacher_family
from tests.test_handlers import fake_message


def callbacks(markup: Any) -> list[str]:
    return [button.callback_data for row in markup.inline_keyboard for button in row]


@pytest.mark.asyncio
async def test_replaced_schedule_records_do_not_look_like_cancellations(
    db_sessions: Any, modules: Any, monkeypatch: Any
) -> None:
    f = await seed_family(db_sessions, modules)
    monkeypatch.setattr(crm, "local_today", lambda timezone, now=None: date(2026, 11, 5))
    owner = Driver(f)
    async with db_sessions() as session, session.begin():
        rule = await session.scalar(
            select(ScheduleRule).where(ScheduleRule.source_key == "test-family:mon")
        )
        assert rule
        course = await session.get(Course, rule.course_id)
        assert course
        old = await session.scalar(
            select(Lesson).where(
                Lesson.rule_id == rule.id, Lesson.scheduled_date == date(2026, 11, 9)
            )
        )
        assert old
        old.notes, old.topic = "Original note", "Original topic"
        replacement = await crm.replace_rule(
            session,
            owner.user,
            rule.course_id,
            rule_id=rule.id,
            weekday=0,
            local_start=time(9),
            valid_from=date(2026, 11, 5),
            certainty="confirmed",
            replace_all=False,
        )
        views = await crm.list_lessons(session, owner.user, date(2026, 11, 9), date(2026, 11, 9))
        current = [v.lesson for v in views if v.course.id == rule.course_id]
        assert len(current) == 1 and current[0].rule_id == replacement.id
        assert current[0].status == "planned" and current[0].id != old.id
        assert old.is_superseded and old.notes == "Original note" and old.topic == "Original topic"
        with pytest.raises(ValueError, match="старая запись"):
            await crm.restore_lesson(session, owner.user, old.id)
    await owner.click(f"c:confirmtime:{old.id}")
    reply = cast(AsyncMock, owner.message.answer).await_args
    assert reply and "запись заменена" in reply.args[0]
    assert callbacks(reply.kwargs["reply_markup"]) == [
        f"c:upcominglesson:{old.id}",
        f"c:upcominghw:{old.id}",
        f"c:hwlist:0:{course.subject_id}:0",
        f"c:lessonweek:{old.id}",
        f"c:course:{rule.course_id}",
        "c:home",
    ]
    assert await owner.state.get_state() is None


@pytest.mark.asyncio
async def test_cancelled_lesson_can_be_restored_in_two_clicks_with_own_course_scope(
    db_sessions: Any, modules: Any
) -> None:
    f = await teacher_family(db_sessions, modules)
    teacher = Driver(f, "771")
    async with db_sessions() as session, session.begin():
        lesson = await crm.require_lesson(session, teacher.user, f["own_lesson"].id)
        before = (lesson.scheduled_date, lesson.local_start, lesson.rule_id, lesson.notes)
        await crm.report_lesson(session, teacher.user, lesson.id, "cancelled")
    await teacher.click(f"c:lesson:{lesson.id}")
    reply = cast(AsyncMock, teacher.message.answer).await_args
    assert reply and f"c:restorelesson:{lesson.id}" in callbacks(reply.kwargs["reply_markup"])
    await teacher.click(f"c:restorelesson:{lesson.id}")
    await teacher.save()
    async with db_sessions() as session, session.begin():
        restored = await crm.require_lesson(session, teacher.user, lesson.id)
        assert restored.status == "planned" and not restored.is_superseded
        assert before == (
            restored.scheduled_date,
            restored.local_start,
            restored.rule_id,
            restored.notes,
        )
        with pytest.raises(crm.AccessDenied):
            await crm.restore_lesson(session, teacher.user, f["foreign_lesson"].id)
        with pytest.raises(crm.AccessDenied):
            await crm.restore_lesson(session, f["users"]["500"], lesson.id)


@pytest.mark.asyncio
async def test_quick_confirmation_changes_certainty_in_place(
    db_sessions: Any, modules: Any, monkeypatch: Any
) -> None:
    f = await seed_family(db_sessions, modules)
    monkeypatch.setattr(crm, "local_today", lambda timezone, now=None: date(2026, 11, 5))
    admin, parent = Driver(f), Driver(f, "500")
    async with db_sessions() as session:
        rule = await session.scalar(
            select(ScheduleRule).where(ScheduleRule.source_key == "test-family:mon")
        )
        assert rule
        ids = list(
            await session.scalars(
                select(Lesson.id).where(Lesson.rule_id == rule.id).order_by(Lesson.scheduled_date)
            )
        )
    await parent.click(f"c:confirmtime:{ids[0]}")
    async with db_sessions() as session:
        lesson = await session.get(Lesson, ids[0])
        assert lesson and lesson.certainty == "tentative"
    await admin.click(f"c:confirmtime:{ids[0]}")
    card = cast(AsyncMock, admin.message.answer).await_args
    assert card is not None
    assert "Расписание предварительное." not in card.args[0]
    assert f"c:confirmtime:{ids[0]}" not in callbacks(card.kwargs["reply_markup"])
    assert f"c:lessonmore:{ids[0]}" in callbacks(card.kwargs["reply_markup"])
    await admin.click(f"c:lessonmore:{ids[0]}")
    details = cast(AsyncMock, admin.message.answer).await_args
    assert details is not None
    assert f"c:lessonweek:{ids[0]}" in callbacks(details.kwargs["reply_markup"])
    await admin.click(f"c:lessonweek:{ids[0]}")
    week = cast(Any, admin.message.bot).edit_message_text.await_args
    html = week.kwargs["rich_message"].html
    assert "09.11–15.11.2026" in html
    await admin.click(f"d:day:20261109:{f['users']['100'].id}:0:0:0:0")
    day = cast(Any, admin.message.bot).edit_message_text.await_args.kwargs["rich_message"].html
    row = next(row for row in re.findall(r"<tr>.*?</tr>", day) if "Информатика" in row)
    assert "09:00" in row and "время уточняется" not in row
    async with db_sessions() as session:
        slots = list(await session.scalars(select(Lesson).where(Lesson.rule_id == rule.id)))
        assert {slot.id for slot in slots if slot.certainty == "confirmed"} == {ids[0]}
    await admin.click(f"c:confirmrule:{rule.course_id}:{rule.id}")
    await admin.click(f"c:confirmrule:{rule.course_id}:{rule.id}")
    assert await admin.state.get_state() is None
    async with db_sessions() as session, session.begin():
        stored = await session.get(ScheduleRule, rule.id)
        assert stored and stored.certainty == "confirmed"
        assert (stored.valid_from, stored.local_start, stored.valid_until) == (
            rule.valid_from,
            rule.local_start,
            None,
        )
        slots = list(await session.scalars(select(Lesson).where(Lesson.rule_id == rule.id)))
        assert {slot.id for slot in slots} == set(ids)
        assert all(slot.status == "planned" and slot.certainty == "confirmed" for slot in slots)
        later = await crm.list_lessons(session, admin.user, date(2026, 12, 7), date(2026, 12, 7))
        assert any(v.lesson.rule_id == rule.id and v.lesson.certainty == "confirmed" for v in later)


@pytest.mark.asyncio
async def test_recent_lessons_at_top_and_homework_can_be_corrected(
    db_sessions: Any, modules: Any, monkeypatch: Any
) -> None:
    f = await seed_family(db_sessions, modules)
    admin = Driver(f)
    now = datetime(2026, 11, 11, 8, tzinfo=UTC)

    class FrozenDateTime(datetime):
        @classmethod
        def now(cls, tz: Any = None) -> Self:
            return cls.fromtimestamp(now.timestamp(), tz)

    monkeypatch.setattr(ui, "datetime", FrozenDateTime)
    async with db_sessions() as session, session.begin():
        started = await crm.create_lesson(
            session, admin.user, f["course"].id, date(2026, 11, 11), time(9)
        )
        later_today = await crm.create_lesson(
            session, admin.user, f["course"].id, date(2026, 11, 11), time(15)
        )
        older = await crm.create_lesson(
            session, admin.user, f["course"].id, date(2026, 11, 9), time(23)
        )
        h = await crm.create_homework(
            session,
            admin.user,
            f["course"].subject_id,
            "Homework",
            "Old text",
            None,
            course_id=f["course"].id,
            lesson_id=started.id,
            attachments=[dict(file_id="file", kind="document", filename="worksheet.pdf")],
        )
    message = fake_message(999)
    async with db_sessions() as session, session.begin():
        await ui.next_page(message, f["app"], session, admin.user)
    rich = cast(Any, message.bot).send_rich_message.await_args
    html = rich.kwargs["rich_message"].html
    assert (
        html.index("<b>Сегодня</b>") < html.index("<b>Вчера</b>") < html.index("<b>Предстоящие</b>")
    )
    assert "<td><b>Ср 11.11 15:00</b></td>" in html
    assert "<td>Ср 11.11 09:00</td>" in html
    assert "<td>Вт 10.11 09:00</td>" in html
    links = callbacks(rich.kwargs["reply_markup"])
    assert links[0] == f"c:lesson:{started.id}"
    assert links[1] == f"c:lesson:{later_today.id}"
    assert f"c:lesson:{f['lesson'].id}" in links
    assert f"c:lesson:{older.id}" not in links
    original_today = crm.local_today
    monkeypatch.setattr(
        crm, "local_today", lambda zone, timestamp=None: original_today(zone, timestamp or now)
    )
    async with db_sessions() as session, session.begin():
        await ui.week_page(message, f["app"], session, admin.user)
    week = cast(Any, message.bot).send_rich_message.await_args.kwargs["rich_message"].html
    assert "<td><b>Ср 11.11 09:00</b></td>" in week
    assert "<td>Вт 10.11 09:00</td>" in week
    await admin.click(f"c:lessonhwlist:{started.id}:0")
    await admin.click(f"c:hwtext:{h.id}")
    await admin.fill({"description": "Corrected text"})
    await admin.save()
    async with db_sessions() as session:
        updated = await session.get(Homework, h.id)
        attachment = await session.scalar(
            select(HomeworkAttachment).where(HomeworkAttachment.homework_id == h.id)
        )
        assert (
            updated and updated.description == "Corrected text" and updated.lesson_id == started.id
        )
        assert attachment and attachment.file_id == "file"


@pytest.mark.asyncio
async def test_prompts_are_owner_only_at_start_and_45_minutes(
    db_sessions: Any, modules: Any
) -> None:
    f = await seed_family(db_sessions, modules)
    app, admin = f["app"], f["users"]["999"]
    start = datetime(2026, 12, 14, 12, tzinfo=UTC)
    async with db_sessions() as session, session.begin():
        rule = await crm.replace_rule(
            session,
            admin,
            f["course"].id,
            weekday=0,
            local_start=time(13),
            valid_from=start.date(),
        )
        external = await session.scalar(select(Course).where(Course.teacher_name == "External"))
        assert external
        await crm.create_lesson(session, admin, external.id, start.date(), time(13))
        await crm.create_lesson(
            session,
            admin,
            f["course"].id,
            start.date(),
            time(13),
            status="cancelled",
        )
    transport = AsyncMock()
    bot = cast(Bot, transport)
    assert await deliver_lesson_prompts(bot, app, start - timedelta(minutes=1)) == 0
    assert (
        sum(await asyncio.gather(*(deliver_lesson_prompts(bot, app, start) for _ in range(2)))) == 1
    )
    async with db_sessions() as session, session.begin():
        lesson = await session.scalar(
            select(Lesson).where(Lesson.rule_id == rule.id, Lesson.scheduled_date == start.date())
        )
        assert lesson and lesson.start_prompt_at == start and lesson.followup_prompt_at is None
        await crm.report_lesson(session, admin, lesson.id, "completed")
    assert await deliver_lesson_prompts(bot, app, start + timedelta(minutes=44)) == 0
    followup = start + timedelta(minutes=45)
    assert await deliver_lesson_prompts(bot, app, followup) == 1
    assert await deliver_lesson_prompts(bot, app, followup + timedelta(minutes=1)) == 0
    opening, closing = transport.send_message.await_args_list
    assert opening.args[0] == closing.args[0] == admin.telegram_chat_id
    assert "Начало занятия" in opening.args[1] and "После занятия" in closing.args[1]
    assert f"c:report:{lesson.id}:completed" in callbacks(opening.kwargs["reply_markup"])
    assert f"c:lessonmiss:{lesson.id}" in callbacks(opening.kwargs["reply_markup"])
    assert f"c:move:{lesson.id}" in callbacks(opening.kwargs["reply_markup"])
    assert f"c:newlessonhw:{lesson.id}" in callbacks(closing.kwargs["reply_markup"])
    async with db_sessions() as session:
        stored = await session.get(Lesson, lesson.id)
        assert stored and stored.followup_prompt_at == followup and stored.status == "completed"


@pytest.mark.asyncio
async def test_missed_lesson_keeps_history_and_can_get_a_separate_makeup(
    db_sessions: Any, modules: Any, monkeypatch: Any
) -> None:
    start = datetime(2026, 12, 11, 8, tzinfo=UTC)

    class FrozenDateTime(datetime):
        @classmethod
        def now(cls, tz: Any = None) -> Self:
            return cls.fromtimestamp(start.timestamp(), tz)

    monkeypatch.setattr(crm, "datetime", FrozenDateTime)
    f = await seed_family(db_sessions, modules)
    owner, parent = Driver(f), Driver(f, "500")
    course = f["course"]
    async with db_sessions() as session, session.begin():
        original = await crm.create_lesson(
            session, owner.user, course.id, start.date(), time(9), topic="Recorded topic"
        )
        original.duration_minutes = 45
        homework = await crm.create_homework(
            session,
            owner.user,
            course.subject_id,
            "Keep original deadline",
            "Work",
            None,
            course_id=course.id,
            due_choice=f"lesson:{original.id}",
        )
    await owner.click(f"c:lessonmiss:{original.id}")
    reason_menu = cast(AsyncMock, owner.message.answer).await_args
    assert reason_menu and f"c:markmiss:{original.id}:student_ill" in callbacks(
        reason_menu.kwargs["reply_markup"]
    )
    await parent.click(f"c:markmiss:{original.id}:student_ill")
    async with db_sessions() as session:
        lesson = await session.get(Lesson, original.id)
        assert lesson and lesson.status == "planned"
    await owner.click(f"c:markmiss:{original.id}:student_ill")
    card = cast(AsyncMock, owner.message.answer).await_args
    assert card and "Не состоялся · болезнь ученика" in card.args[0]
    assert f"c:makeup:{original.id}" in callbacks(card.kwargs["reply_markup"])
    assert f"c:move:{original.id}" not in callbacks(card.kwargs["reply_markup"])
    async with db_sessions() as session, session.begin():
        lesson = await session.get(Lesson, original.id)
        assert lesson and due_prompt(lesson, start + timedelta(minutes=45)) is None
        with pytest.raises(ValueError, match="назначьте замену"):
            await crm.move_lesson(session, owner.user, lesson.id, date(2026, 12, 12), time(10))
        await dashboard.week_page(
            parent.message, f["app"], session, parent.user, f["users"]["100"].id, 0
        )
        week = cast(Any, parent.message.bot).send_rich_message.await_args
        assert "не состоялся · болезнь ученика" in week.kwargs["rich_message"].html
    await owner.click(f"c:makeup:{original.id}")
    await owner.fill({"day": "12.12.2026", "clock": "10"})
    await owner.save()
    async with db_sessions() as session, session.begin():
        kept = await session.get(Lesson, original.id)
        makeup = await session.scalar(
            select(Lesson).where(Lesson.replaces_lesson_id == original.id)
        )
        assert kept and kept.status == "missed" and kept.scheduled_date == start.date()
        assert kept.missed_reason == "student_ill"
        assert makeup and makeup.status == "planned" and makeup.rule_id is None
        assert makeup.scheduled_date == date(2026, 12, 12) and makeup.local_start == time(10)
        assert makeup.duration_minutes == 45 and makeup.topic == "Recorded topic"
        stored = await session.get(Homework, homework.id)
        assert stored and stored.due_date == start.date() and stored.due_lesson_id == kept.id
        with pytest.raises(ValueError, match="Замена уже назначена"):
            await crm.schedule_makeup(session, owner.user, kept.id, date(2026, 12, 13), time(10))
    await owner.click(f"c:lesson:{original.id}")
    original_card = cast(AsyncMock, owner.message.answer).await_args
    assert original_card and f"c:lesson:{makeup.id}" in callbacks(
        original_card.kwargs["reply_markup"]
    )
    await parent.click(f"c:lesson:{makeup.id}")
    replacement_card = cast(AsyncMock, parent.message.answer).await_args
    assert replacement_card and "Взамен урока от 11.12.2026" in replacement_card.args[0]
    assert f"c:lesson:{original.id}" in callbacks(replacement_card.kwargs["reply_markup"])


@pytest.mark.asyncio
async def test_planned_holiday_preserves_fixed_deadline_and_rolls_forward_next_lesson(
    db_sessions: Any, modules: Any, monkeypatch: Any
) -> None:
    start = datetime(2026, 12, 23, 8, tzinfo=UTC)

    class FrozenDateTime(datetime):
        @classmethod
        def now(cls, tz: Any = None) -> Self:
            return cls.fromtimestamp(start.timestamp(), tz)

    monkeypatch.setattr(crm, "datetime", FrozenDateTime)
    f = await seed_family(db_sessions, modules)
    owner, parent = Driver(f), Driver(f, "500")
    course = f["course"]
    christmas = date(2026, 12, 25)
    async with db_sessions() as session, session.begin():
        lesson = await crm.create_lesson(session, owner.user, course.id, christmas, time(9))
        later = await crm.create_lesson(session, owner.user, course.id, christmas, time(11))
        fixed = await crm.create_homework(
            session,
            owner.user,
            course.subject_id,
            "Fixed deadline",
            "",
            None,
            course_id=course.id,
            due_choice=f"lesson:{lesson.id}",
        )
        rolling = await crm.create_homework(
            session,
            owner.user,
            course.subject_id,
            "Next lesson",
            "",
            None,
            course_id=course.id,
            due_choice=f"lesson:{lesson.id}",
        )
        rolling.due_kind = "next_lesson"
        rolling.created_at = start
        with pytest.raises(ValueError, match="ещё не начался"):
            await crm.report_lesson(session, owner.user, lesson.id, "missed")
        with pytest.raises(crm.AccessDenied):
            await crm.cancel_lessons(session, parent.user, [lesson.id], "holiday")
        await crm.cancel_lessons(session, owner.user, [lesson.id], "holiday")
    async with db_sessions() as session, session.begin():
        cancelled = await session.get(Lesson, lesson.id)
        assert cancelled and cancelled.status == "cancelled"
        assert cancelled.cancellation_reason == "holiday"
        assert due_prompt(cancelled, datetime(2026, 12, 25, 8, tzinfo=UTC)) is None
        saved_fixed = await session.get(Homework, fixed.id)
        saved_rolling = await session.get(Homework, rolling.id)
        assert saved_fixed and saved_rolling
        assert (await crm.homework_deadline(session, saved_fixed))[1].id == lesson.id
        assert (await crm.homework_deadline(session, saved_rolling))[1].id == later.id
        await crm.restore_lesson(session, owner.user, lesson.id)
        assert cancelled.status == "planned" and cancelled.cancellation_reason is None
