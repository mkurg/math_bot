from __future__ import annotations

from datetime import UTC, date, datetime, time, timedelta
from html.parser import HTMLParser
from typing import Any, cast
from unittest.mock import AsyncMock

import pytest
from aiogram.exceptions import TelegramBadRequest, TelegramNetworkError, TelegramNotFound
from aiogram.methods import SendRichMessage
from aiogram.types import InputRichMessage
from sqlalchemy import func, select

from app.crm import ui
from app.crm.compact import Table, send_tables, table_blocks
from app.database.crm_models import Course, HomeworkSubmission, Lesson, ScheduleRule
from app.services import crm
from tests.test_crm import history_fingerprint, seed_family
from tests.test_crm import modules as modules
from tests.test_crm_forms import Driver
from tests.test_handlers import fake_message


def rich_text(message: Any) -> str:
    return "".join(
        c.kwargs["rich_message"].html for c in message.bot.send_rich_message.await_args_list
    )


@pytest.mark.asyncio
async def test_school_periods_keep_order_without_inventing_clock_times(
    db_sessions: Any, modules: Any, monkeypatch: Any
) -> None:
    f = await seed_family(db_sessions, modules)
    monkeypatch.setattr(crm, "local_today", lambda timezone, now=None: date(2026, 11, 11))
    async with db_sessions() as session, session.begin():
        school = Course(subject_id=f["course"].subject_id, teacher_name="Škola", format="offline")
        session.add(school)
        await session.flush()
        # Insert in reverse order so the calendar must sort by the actual period number.
        session.add_all(
            [
                ScheduleRule(
                    course_id=school.id,
                    weekday=2,
                    lesson_number=n,
                    local_start=None,
                    valid_from=date(2026, 11, 9),
                    certainty="confirmed",
                )
                for n in (5, 1, 3, 2, 4)
            ]
        )
    async with db_sessions() as session, session.begin():
        lessons = await crm.list_lessons(
            session, f["users"]["500"], date(2026, 11, 9), date(2026, 11, 15)
        )
        periods = [v.lesson for v in lessons if v.course.id == school.id]
        assert [p.lesson_number for p in periods] == [1, 2, 3, 4, 5]
        assert all(p.local_start is None and p.certainty == "confirmed" for p in periods)
        message = fake_message(500)
        await ui.week_page(message, f["app"], session, f["users"]["500"])
        html = rich_text(message)
        assert all(f"урок {n}" in html for n in range(1, 6))
        await ui.course_page(message, session, f["users"]["500"], school.id)
        assert "Škola" in rich_text(message)
        await ui.lesson_page(message, session, f["users"]["500"], periods[0].id)
        assert "урок 1" in rich_text(message)
        # Editing an existing period must not silently discard its position in the day.
        rule_id = periods[0].rule_id
        assert rule_id is not None
        await crm.replace_rule(
            session,
            f["users"]["999"],
            school.id,
            weekday=3,
            local_start=None,
            valid_from=date(2026, 11, 16),
            rule_id=rule_id,
        )
        later = await crm.list_lessons(
            session, f["users"]["500"], date(2026, 11, 16), date(2026, 11, 22)
        )
        assert any(
            v.course.id == school.id
            and v.lesson.scheduled_date == date(2026, 11, 19)
            and v.lesson.lesson_number == 1
            for v in later
        )


def test_tables_escape_cells_and_split_between_complete_rows() -> None:
    blocks = table_blocks(Table(("№", "Task <&>"), [(str(i), "<&" * 70) for i in range(60)]))
    assert len(blocks) > 1
    for html, plain in blocks:
        assert len(html) <= 3500
        assert html.count("<table") == html.count("</table>") == 1
        assert html.count("<tr>") == html.count("</tr>")
        assert "&lt;&amp;" in html and "<&" not in html
        assert "Task <&>" in plain
        HTMLParser().feed(html)
    assert sum(html.count("<td>") // 2 for html, _ in blocks) == 60


@pytest.mark.asyncio
@pytest.mark.parametrize("error", [TelegramBadRequest, TelegramNotFound])
async def test_table_fallback_retains_controls_and_values(error: Any) -> None:
    message = fake_message(500)
    method = SendRichMessage(chat_id=500, rich_message=InputRichMessage(html="<p>test</p>"))
    cast(Any, message.bot).send_rich_message.side_effect = error(
        method=method, message="Bad Request: unsupported rich message method"
    )
    markup = ui.keyboard([[ui.button("1", "c:lesson:123")]])
    await send_tables(message, "Schedule", [Table(("Time", "Child"), [("17:30", "A<&>")])], markup)
    sent = cast(AsyncMock, message.answer).await_args_list
    assert "17:30" in sent[0].args[0] and "A&lt;&amp;&gt;" in sent[0].args[0]
    assert sent[-1].kwargs["reply_markup"] == markup


@pytest.mark.asyncio
async def test_transport_failure_is_not_retried_as_another_message() -> None:
    message = fake_message(500)
    method = SendRichMessage(chat_id=500, rich_message=InputRichMessage(html="<p>test</p>"))
    cast(Any, message.bot).send_rich_message.side_effect = TelegramNetworkError(
        method=method, message="timeout"
    )
    with pytest.raises(TelegramNetworkError):
        await send_tables(message, "Schedule", [], ui.keyboard([]))
    cast(AsyncMock, message.answer).assert_not_awaited()


@pytest.mark.asyncio
async def test_crm_tables_keep_privacy_dates_and_numbered_navigation(
    db_sessions: Any, modules: Any, monkeypatch: Any
) -> None:
    f = await seed_family(db_sessions, modules)
    monkeypatch.setattr(crm, "local_today", lambda timezone, now=None: date(2026, 11, 4))
    parent, child = f["users"]["500"], f["users"]["100"]
    async with db_sessions() as session, session.begin():
        course = await session.get(Course, f["course"].id)
        assert course
        course.notes = "Keep this note\n" + ui.TIMEZONE_IMPORT_NOTE
        session.add(
            HomeworkSubmission(
                homework_id=f["homework"].id,
                author_id=child.id,
                text="Submission",
                created_at=datetime(2026, 11, 4, 12, 30, tzinfo=UTC),
            )
        )
    async with db_sessions() as session:
        message = fake_message(500)
        await ui.week_page(message, f["app"], session, parent)
        await ui.homework_list(message, session, parent)
        await ui.notes_page(message, session, parent, child.id)
        await ui.account_page(message, session, parent, f["account"].id)
        await ui.course_page(message, session, parent, f["course"].id)
        payload = rich_text(message)
        assert payload.count("<table bordered striped compact>") >= 6
        assert "36.00" in payload and "12.00" in payload
        assert "Предложение, не долг" in payload and "<details>" in payload
        assert "TEACHER_ONLY" not in payload and "PRIVATE_ANSWER_KEY" not in payload
        assert "Keep this note" in payload
        assert "Europe/" not in payload and "часовой пояс" not in payload
        calls = cast(Any, message.bot).send_rich_message.await_args_list
        for call in calls:
            html = call.kwargs["rich_message"].html
            limit = ui.WEEK_MESSAGE_LIMIT if "Расписание ·" in html else 3500
            assert len(html) <= limit
            markup = call.kwargs.get("reply_markup")
            if markup:
                assert all(
                    len(b.callback_data.encode()) <= 64
                    for row in markup.inline_keyboard
                    for b in row
                    if b.callback_data
                )
        await ui.homework_page(message, session, parent, f["homework"].id)
        ordinary = "".join(c.args[0] for c in cast(AsyncMock, message.answer).await_args_list)
        assert "04.11.2026 13:30" in ordinary and "UTC" not in ordinary
        assert "Europe/" not in ordinary


@pytest.mark.asyncio
async def test_entire_family_week_is_one_message_with_every_lesson_button(
    db_sessions: Any, modules: Any, monkeypatch: Any
) -> None:
    f = await seed_family(db_sessions, modules)
    monkeypatch.setattr(crm, "local_today", lambda timezone, now=None: date(2026, 11, 4))
    async with db_sessions() as session, session.begin():
        session.add_all(
            [
                Lesson(
                    course_id=f["course"].id,
                    scheduled_date=date(2026, 11, 2) + timedelta(days=i % 7),
                    local_start=time(8 + i // 7),
                    timezone="Europe/Podgorica",
                )
                for i in range(25)
            ]
        )
    async with db_sessions() as session, session.begin():
        actor = f["users"]["500"]
        expected = await crm.list_lessons(session, actor, date(2026, 11, 2), date(2026, 11, 8))
        assert len(expected) > 25
        message = fake_message(500)
        await ui.week_page(message, f["app"], session, actor)
        calls = cast(Any, message.bot).send_rich_message.await_args_list
        assert len(calls) == 1
        cast(AsyncMock, message.answer).assert_not_awaited()
        html = calls[0].kwargs["rich_message"].html
        assert "<details><summary>Без постоянного расписания</summary>" in html
        assert len(html) <= ui.WEEK_MESSAGE_LIMIT
        buttons = [b for row in calls[0].kwargs["reply_markup"].inline_keyboard for b in row]
        assert {b.callback_data for b in buttons if b.callback_data.startswith("c:lesson:")} == {
            f"c:lesson:{v.lesson.id}" for v in expected
        }
        assert not any("Следующие занятия" == b.text for b in buttons)
        assert all(len(b.callback_data.encode()) <= 64 for b in buttons if b.callback_data)


@pytest.mark.asyncio
async def test_large_school_calendar_has_single_message_pages_and_no_lost_rows(
    db_sessions: Any, modules: Any, monkeypatch: Any
) -> None:
    f = await seed_family(db_sessions, modules)
    monkeypatch.setattr(crm, "local_today", lambda timezone, now=None: date(2026, 11, 4))
    async with db_sessions() as session, session.begin():
        course = await session.get(Course, f["course"].id)
        assert course
        course.teacher_name = "<&" * 60
        session.add_all(
            [
                Lesson(
                    course_id=course.id,
                    scheduled_date=date(2026, 11, 2) + timedelta(days=i % 7),
                    local_start=time(8 + (i // 7) % 14, (i // 98) * 5),
                    timezone=course.timezone,
                )
                for i in range(130)
            ]
        )
    async with db_sessions() as session, session.begin():
        actor = f["users"]["500"]
        expected = await crm.list_lessons(session, actor, date(2026, 11, 2), date(2026, 11, 8))
        seen: set[str] = set()
        for page in range(30):
            message = fake_message(500)
            await ui.week_page(message, f["app"], session, actor, page=page)
            calls = cast(Any, message.bot).send_rich_message.await_args_list
            assert len(calls) == 1
            assert len(calls[0].kwargs["rich_message"].html) <= ui.WEEK_MESSAGE_LIMIT
            buttons = [b for row in calls[0].kwargs["reply_markup"].inline_keyboard for b in row]
            lesson_ids = {
                b.callback_data for b in buttons if b.callback_data.startswith("c:lesson:")
            }
            assert not seen.intersection(lesson_ids)
            seen.update(lesson_ids)
            assert len(lesson_ids) <= ui.WEEK_BUTTON_LIMIT
            if not any(b.text == "Следующие занятия" for b in buttons):
                break
        else:
            pytest.fail("Calendar pagination did not terminate")
        assert seen == {f"c:lesson:{v.lesson.id}" for v in expected}


@pytest.mark.asyncio
async def test_regular_message_fallback_does_not_split_a_short_table_into_many_replies() -> None:
    message = fake_message(500)
    method = SendRichMessage(chat_id=500, rich_message=InputRichMessage(html="<p>test</p>"))
    cast(Any, message.bot).send_rich_message.side_effect = TelegramBadRequest(
        method=method, message="unsupported rich message method"
    )
    await send_tables(
        message,
        "Week",
        [Table(("Time", "Subject"), [("10:00", "Russian <&>") for _ in range(30)])],
        ui.keyboard([]),
    )
    cast(AsyncMock, message.answer).assert_awaited_once()
    call = cast(AsyncMock, message.answer).await_args
    assert call is not None and "Russian &lt;&amp;&gt;" in call.args[0]


@pytest.mark.asyncio
async def test_archived_courses_disappear_and_do_not_regenerate_or_erase_history(
    db_sessions: Any, modules: Any
) -> None:
    f = await seed_family(db_sessions, modules)
    admin, parent = f["users"]["999"], f["users"]["500"]
    async with db_sessions() as session, session.begin():
        before = await history_fingerprint(session)
        course_id = f["course"].id
        with pytest.raises(crm.AccessDenied):
            await crm.set_course_active(session, parent, course_id, False)
        total = await session.scalar(
            select(func.count(Lesson.id)).where(Lesson.course_id == course_id)
        )
        await crm.set_course_active(session, admin, course_id, False)
        views = await crm.list_lessons(session, parent, date(2026, 11, 1), date(2026, 12, 31))
        assert not any(v.course.id == course_id for v in views)
        assert (
            await session.scalar(select(func.count(Lesson.id)).where(Lesson.course_id == course_id))
            == total
        )
        assert await history_fingerprint(session) == before
        with pytest.raises(ValueError, match="архива"):
            await crm.replace_rule(
                session,
                admin,
                course_id,
                weekday=1,
                local_start=None,
                valid_from=date(2026, 11, 10),
            )
        await crm.set_course_active(session, admin, course_id, True)
        assert any(
            v.course.id == course_id
            for v in await crm.list_lessons(session, parent, date(2026, 11, 1), date(2026, 11, 30))
        )


@pytest.mark.asyncio
async def test_course_archive_buttons_and_hidden_timezone_in_forms(
    db_sessions: Any, modules: Any
) -> None:
    f = await seed_family(db_sessions, modules)
    teacher = Driver(f)
    course_id = f["course"].id
    await teacher.click(f"c:archive:{course_id}")
    async with db_sessions() as session:
        stored = await session.get(Course, course_id)
        assert stored and stored.is_active
    await teacher.click(f"c:archiveyes:{course_id}")
    async with db_sessions() as session:
        stored = await session.get(Course, course_id)
        assert stored and not stored.is_active
    await teacher.click(f"c:restore:{course_id}")
    await teacher.click(f"c:editcourse:{course_id}")
    data = await teacher.state.get_data()
    assert data["values"]["timezone"] == f["course"].timezone
    assert all(spec["key"] != "timezone" for spec in data["fields"])
