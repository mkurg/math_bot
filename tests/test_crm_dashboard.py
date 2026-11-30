from __future__ import annotations

from datetime import UTC, date, datetime, time
from decimal import Decimal
from typing import Any, Self, cast
from unittest.mock import AsyncMock

import pytest
from aiogram.exceptions import TelegramBadRequest, TelegramNetworkError
from aiogram.methods import EditMessageText

from app.crm import dashboard, ui
from app.crm.compact import Table, send_panel
from app.database.crm_models import (
    BillingAccount,
    BillingEntry,
    Course,
    Homework,
    ScheduleRule,
    StudentSubject,
    Subject,
    TeacherScheduleAccess,
)
from app.services import crm
from tests.test_crm import modules as modules
from tests.test_crm_forms import Driver
from tests.test_crm_teachers import teacher_family
from tests.test_handlers import fake_message


def links(call: Any) -> list[str]:
    return [b.callback_data for row in call.kwargs["reply_markup"].inline_keyboard for b in row]


def payload(call: Any) -> str:
    return str(call.kwargs["rich_message"].html)


async def dashboard_family(db_sessions: Any, modules: Any, monkeypatch: Any) -> dict[str, Any]:
    f = await teacher_family(db_sessions, modules)

    class Frozen(datetime):
        @classmethod
        def now(cls, tz: Any = None) -> Self:
            return cls.fromtimestamp(datetime(2026, 11, 11, 12, tzinfo=UTC).timestamp(), tz)

    monkeypatch.setattr(dashboard, "datetime", Frozen)
    monkeypatch.setattr(crm, "datetime", Frozen)
    monkeypatch.setattr(crm, "local_today", lambda timezone, now=None: date(2026, 11, 11))
    async with db_sessions() as session, session.begin():
        admin = f["users"]["999"]
        for label, course, day, clock in (
            ("past", f["primary"], date(2026, 11, 11), time(9)),
            ("current", f["primary"], date(2026, 11, 11), time(12, 45)),
            ("next", f["primary"], date(2026, 11, 11), time(14)),
            ("other", f["foreign"], date(2026, 11, 11), time(15)),
            ("yesterday", f["primary"], date(2026, 11, 10), time(10)),
        ):
            f[label] = await crm.create_lesson(session, admin, course.id, day, clock)
        session.add(Subject(code="school_csbh", name="CSBH jezik i književnost"))
        await session.flush()
        ss = StudentSubject(student_id=f["users"]["200"].id, subject_code="school_csbh")
        session.add(ss)
        await session.flush()
        school = Course(subject_id=ss.id, teacher_name="Škola")
        session.add(school)
        await session.flush()
        session.add_all(
            [
                ScheduleRule(
                    course_id=school.id,
                    weekday=2,
                    lesson_number=n,
                    valid_from=date(2026, 11, 9),
                    certainty="confirmed",
                )
                for n in range(1, 6)
            ]
        )
        session.add_all(
            [
                TeacherScheduleAccess(
                    teacher_id=f["teacher"].id,
                    student_id=f["users"][uid].id,
                    can_read_homework=True,
                )
                for uid in ("100", "200")
            ]
        )
    return f


@pytest.mark.asyncio
async def test_today_scopes_history_school_and_named_lesson_buttons(
    db_sessions: Any, modules: Any, monkeypatch: Any
) -> None:
    f = await dashboard_family(db_sessions, modules, monkeypatch)
    async with db_sessions() as session, session.begin():
        m = fake_message(771)
        await dashboard.day_page(m, f["app"], session, f["teacher"])
        call = cast(Any, m.bot).send_rich_message.await_args
        buttons = links(call)
        assert any(s.startswith(f"d:lesson:{f['current'].id}:") for s in buttons)
        assert any(s.startswith(f"d:lesson:{f['next'].id}:") for s in buttons)
        assert not any(
            s.startswith(f"d:lesson:{f[k].id}:")
            for k in ("past", "other", "yesterday")
            for s in buttons
        )
        assert "CSBH" not in payload(call)
        m = fake_message(500)
        await dashboard.day_page(m, f["app"], session, f["users"]["500"])
        call = cast(Any, m.bot).send_rich_message.await_args
        assert "школа: 5 уроков" in payload(call) and "CSBH" not in payload(call)
        assert "<td><b>14:00</b></td>" in payload(call)
        assert any(s.startswith(f"d:lesson:{f['other'].id}:") for s in links(call))
        child = f["users"]["200"].id
        await dashboard.day_page(
            m, f["app"], session, f["users"]["500"], school=child, history=True, replace=True
        )
        expanded = cast(Any, m.bot).edit_message_text.await_args
        assert "CSBH jezik i književnost" in payload(expanded)
        assert any(s.startswith(f"d:lesson:{f['past'].id}:") for s in links(expanded))
        assert all(len(s.encode()) <= 64 for s in links(expanded))
        await dashboard.day_page(
            m, f["app"], session, f["users"]["500"], student=child, school=child, replace=True
        )
        expanded = cast(Any, m.bot).edit_message_text.await_args
        assert all(f"урок {n}" in payload(expanded) for n in range(1, 6))
        cast(Any, m.bot).send_rich_message.assert_awaited_once()


@pytest.mark.asyncio
@pytest.mark.parametrize("role", ["admin", "parent"])
async def test_full_day_keeps_evening_lessons_after_eight_rows(
    db_sessions: Any, modules: Any, monkeypatch: Any, role: str
) -> None:
    f = await dashboard_family(db_sessions, modules, monkeypatch)
    admin = f["users"]["999"]
    viewer = admin if role == "admin" else f["users"]["500"]
    async with db_sessions() as session, session.begin():
        kristen = Course(subject_id=f["primary"].subject_id, teacher_name="Кристен")
        session.add(kristen)
        await session.flush()
        for hour in range(10, 17):
            await crm.create_lesson(session, admin, f["foreign"].id, date(2026, 11, 11), time(hour))
        evening = await crm.create_lesson(
            session, admin, kristen.id, date(2026, 11, 11), time(17, 30), certainty="tentative"
        )
        all_views = await crm.list_lessons(session, viewer, date(2026, 11, 11), date(2026, 11, 11))
        expected = {v.lesson.id for v in all_views if not dashboard.school_lesson(v)}
        assert len(expected) > 8
        message = fake_message(999)
        await dashboard.day_page(
            message, f["app"], session, viewer, own=False, history=True, family=role == "admin"
        )
        call = cast(Any, message.bot).send_rich_message.await_args
        shown = {int(s.split(":")[2]) for s in links(call) if s and s.startswith("d:lesson:")}
        assert shown == expected and evening.id in shown
        assert "17:30" in payload(call) and "Кристен" in payload(call)
        assert "школа: 5 уроков" in payload(call) and "CSBH" not in payload(call)
        assert not any(
            b.text == "Занятия →"
            for row in call.kwargs["reply_markup"].inline_keyboard
            for b in row
        )
        cast(Any, message.bot).send_rich_message.assert_awaited_once()
        await dashboard.week_page(message, f["app"], session, viewer, student=f["users"]["100"].id)
        assert "17:30" in payload(cast(Any, message.bot).send_rich_message.await_args)


@pytest.mark.asyncio
async def test_oversized_day_pages_are_explicit_and_keep_every_lesson(
    db_sessions: Any, modules: Any, monkeypatch: Any
) -> None:
    f = await dashboard_family(db_sessions, modules, monkeypatch)
    viewer = f["users"]["500"]
    async with db_sessions() as session, session.begin():
        course = Course(subject_id=f["primary"].subject_id, teacher_name="<&" * 50)
        session.add(course)
        await session.flush()
        for i in range(36):
            await crm.create_lesson(
                session,
                f["users"]["999"],
                course.id,
                date(2026, 11, 11),
                time(8 + i // 4, i % 4 * 15),
            )
        all_views = await crm.list_lessons(session, viewer, date(2026, 11, 11), date(2026, 11, 11))
        expected = {v.lesson.id for v in all_views if not dashboard.school_lesson(v)}
        message = fake_message(500)
        seen: set[int] = set()
        for page in range(40):
            await dashboard.day_page(
                message, f["app"], session, viewer, own=False, history=True, page=page
            )
            call = cast(Any, message.bot).send_rich_message.await_args
            shown = {int(s.split(":")[2]) for s in links(call) if s and s.startswith("d:lesson:")}
            assert shown and not seen.intersection(shown)
            seen.update(shown)
            assert "страница" in payload(call) and "Занятий нет" not in payload(call)
            assert len(payload(call)) <= 7000
            assert all(len(s.encode()) <= 64 for s in links(call) if s)
            if not any(
                b.text == "Занятия →"
                for row in call.kwargs["reply_markup"].inline_keyboard
                for b in row
            ):
                break
        else:
            pytest.fail("Daily pagination did not finish")
        assert page > 0 and seen == expected
        cast(Any, message.bot).send_rich_message.side_effect = TelegramBadRequest(
            method=EditMessageText(chat_id=500, message_id=1, text="test"),
            message="rich messages unsupported",
        )
        await dashboard.day_page(message, f["app"], session, viewer, own=False, history=True)
        fallback = cast(AsyncMock, message.answer).await_args
        assert fallback is not None
        assert len(fallback.args[0]) <= 4096


@pytest.mark.parametrize("tuesday,week", [(3, "B"), (10, "A"), (17, "B"), (24, "A")])
def test_ivan_music_rotation_matches_supplied_a_b_weeks(tuesday: int, week: str) -> None:
    day = date(2026, 11, tuesday)
    rules = [
        ("Сольфеджио", 2, "15:50", 1),
        ("Фортепиано", 9, "15:00", 2),
        ("Вокал", 9, "16:35", 2),
        ("Фортепиано", 2, "16:35", 2),
        ("Вокал", 2, "17:25", 2),
    ]
    actual = {}
    for subject, anchor, clock, interval in rules:
        rule = ScheduleRule(
            weekday=1,
            valid_from=date(2026, 11, anchor),
            local_start=time.fromisoformat(clock),
            interval_weeks=interval,
            certainty="confirmed",
        )
        if crm.rule_dates(rule, day, day):
            actual[subject] = clock
    assert crm.calendar_week(day) == week
    assert actual == {
        "Сольфеджио": "15:50",
        "Фортепиано": "15:00" if week == "A" else "16:35",
        "Вокал": "16:35" if week == "A" else "17:25",
    }


@pytest.mark.asyncio
async def test_week_is_child_picker_then_seven_days_and_filters_edit_same_message(
    db_sessions: Any, modules: Any, monkeypatch: Any
) -> None:
    f = await dashboard_family(db_sessions, modules, monkeypatch)
    parent = Driver(f, "500")
    async with db_sessions() as session, session.begin():
        await dashboard.week_page(parent.message, f["app"], session, parent.user)
    first = cast(Any, parent.message.bot).send_rich_message.await_args
    assert "Выберите ребёнка" in payload(first) and "<table" not in payload(first)
    child = f["users"]["200"].id
    await parent.click(dashboard.week_link(child))
    weekly = cast(Any, parent.message.bot).edit_message_text.await_args
    assert payload(weekly).count("<tr>") == 8
    assert "Школа · 5" in payload(weekly) and "CSBH" not in payload(weekly)
    assert len(payload(weekly)) < 3000
    await parent.click(dashboard.week_link(child, 1))
    await parent.click(dashboard.day_link(date(2026, 11, 11), child))
    for call in cast(Any, parent.message.bot).edit_message_text.await_args_list:
        assert call.kwargs["message_id"] == 1
    cast(Any, parent.message.bot).send_rich_message.assert_awaited_once()
    # School lessons are one click away, and the lesson's back button restores this day.
    await parent.click(dashboard.day_link(date(2026, 11, 11), child, school=child))
    school = cast(Any, parent.message.bot).edit_message_text.await_args
    lesson = next(s for s in links(school) if s.startswith("d:lesson:"))
    await parent.click(lesson)
    card = cast(Any, parent.message.bot).edit_message_text.await_args
    assert "CSBH" in card.kwargs["text"]
    assert links(card)[-1] == dashboard.day_link(date(2026, 11, 11), child, school=child)
    await parent.click(links(card)[-1])
    assert "CSBH" in payload(cast(Any, parent.message.bot).edit_message_text.await_args)


@pytest.mark.asyncio
async def test_dashboard_read_grants_do_not_grant_writes_finance_or_other_children(
    db_sessions: Any, modules: Any, monkeypatch: Any
) -> None:
    f = await dashboard_family(db_sessions, modules, monkeypatch)
    teacher = Driver(f, "771")
    child = f["users"]["100"].id
    await teacher.click(f"d:lesson:{f['other'].id}:20261111:{child}:0:0:0:0")
    card = cast(Any, teacher.message.bot).edit_message_text.await_args
    assert not any(s.startswith(("c:report:", "c:move:", "c:newlessonhw:")) for s in links(card))
    for callback in (
        "d:payments:0",
        dashboard.week_link(f["users"]["300"].id),
        f"c:move:{f['other'].id}",
    ):
        await teacher.click(callback)
        assert await teacher.state.get_state() is None
    parent = Driver(f, "500")
    await parent.click(dashboard.day_link(date(2026, 11, 11), own=True))
    assert cast(AsyncMock, parent.message.answer).await_args
    async with db_sessions() as session:
        h = await session.get(Homework, f["foreign_hw"].id)
        assert h and h.status == "assigned"


@pytest.mark.asyncio
async def test_homework_defaults_to_active_with_separate_archive_and_student_filter(
    db_sessions: Any, modules: Any, monkeypatch: Any
) -> None:
    f = await dashboard_family(db_sessions, modules, monkeypatch)
    async with db_sessions() as session, session.begin():
        h = await session.get(Homework, f["own_hw"].id)
        assert h
        h.status = "checked"
    teacher = Driver(f, "771")
    await teacher.click("d:hw:0:active:0:0")
    active = cast(Any, teacher.message.bot).edit_message_text.await_args
    assert "FOREIGN_HOMEWORK" in payload(active) and "UNSCOPED_HOMEWORK" in payload(active)
    assert "OWN_HOMEWORK" not in payload(active) and "FOREIGN_KEY" not in payload(active)
    await teacher.click("d:hw:0:archive:0:0")
    assert "OWN_HOMEWORK" in payload(cast(Any, teacher.message.bot).edit_message_text.await_args)
    await teacher.click(f"d:hw:{f['users']['200'].id}:active:0:0")
    assert "FOREIGN_HOMEWORK" not in payload(
        cast(Any, teacher.message.bot).edit_message_text.await_args
    )


@pytest.mark.asyncio
async def test_payment_summary_keeps_old_debt_separate_from_current_month_and_pending(
    db_sessions: Any, modules: Any, monkeypatch: Any
) -> None:
    f = await dashboard_family(db_sessions, modules, monkeypatch)
    async with db_sessions() as session, session.begin():
        session.add_all(
            [
                BillingEntry(
                    account_id=f["account"].id,
                    kind="charge",
                    amount=Decimal(312),
                    period=date(2026, 11, 1),
                    description="November",
                    status="confirmed",
                ),
                BillingEntry(
                    account_id=f["account"].id,
                    kind="payment",
                    amount=Decimal(100),
                    occurred_on=date(2026, 11, 10),
                    description="Transfer",
                    status="confirmed",
                ),
                BillingAccount(title="OTHER_FAMILY_PRIVATE", payer_id=f["users"]["600"].id),
            ]
        )
    parent = Driver(f, "500")
    await parent.click("d:payments:0")
    html = payload(cast(Any, parent.message.bot).edit_message_text.await_args)
    assert "Начислено за 11.2026" in html and "312.00" in html and "100.00" in html
    assert "248.00" in html and "12.00" in html and "На сверке" in html
    assert "OTHER_FAMILY_PRIVATE" not in html


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "reason", ["message is not modified", "message to edit not found", "unsupported rich_message"]
)
async def test_navigation_edit_retries_only_when_needed(reason: str) -> None:
    m = fake_message(500)
    method = EditMessageText(chat_id=500, message_id=1, text="test")
    bot = cast(Any, m.bot)
    bot.edit_message_text.side_effect = [TelegramBadRequest(method=method, message=reason), True]
    await send_panel(
        m, "Today", [Table(("Time", "Lesson"), [("14:00", "Math")])], ui.keyboard([]), replace=True
    )
    assert bot.send_rich_message.await_count == (1 if "not found" in reason else 0)
    assert bot.edit_message_text.await_count == (2 if "rich" in reason else 1)
    cast(AsyncMock, m.answer).assert_not_awaited()


@pytest.mark.asyncio
async def test_navigation_network_failure_does_not_duplicate_calendar() -> None:
    m = fake_message(500)
    method = EditMessageText(chat_id=500, message_id=1, text="test")
    bot = cast(Any, m.bot)
    bot.edit_message_text.side_effect = TelegramNetworkError(method=method, message="offline")
    with pytest.raises(TelegramNetworkError):
        await send_panel(m, "Today", [], ui.keyboard([]), replace=True)
    bot.send_rich_message.assert_not_awaited()


@pytest.mark.asyncio
async def test_school_subjects_are_grouped_and_lesson_actions_keep_primary_order(
    db_sessions: Any,
    modules: Any,
    monkeypatch: Any,
) -> None:
    f = await dashboard_family(db_sessions, modules, monkeypatch)
    parent = Driver(f, "500")
    child = f["users"]["200"].id
    await parent.click(f"c:subjects:{child}")
    normal = cast(AsyncMock, parent.message.answer).await_args
    assert normal is not None
    assert "CSBH" not in " ".join(
        b.text for row in normal.kwargs["reply_markup"].inline_keyboard for b in row
    )
    assert f"c:schoolsubjects:{child}" in links(normal)
    await parent.click(f"c:schoolsubjects:{child}")
    school = cast(AsyncMock, parent.message.answer).await_args
    assert school is not None
    assert "CSBH" in " ".join(
        b.text for row in school.kwargs["reply_markup"].inline_keyboard for b in row
    )
    teacher = Driver(f, "771")
    await teacher.click(f"c:lesson:{f['next'].id}")
    primary = cast(AsyncMock, teacher.message.answer).await_args
    assert links(primary)[:3] == [
        f"c:report:{f['next'].id}:completed",
        f"c:newlessonhw:{f['next'].id}",
        f"c:move:{f['next'].id}",
    ]
    assert not any(s.endswith(":cancelled") for s in links(primary))
    await teacher.click(f"c:lessonmore:{f['next'].id}")
    more = cast(AsyncMock, teacher.message.answer).await_args
    assert f"c:report:{f['next'].id}:cancelled" in links(more)
    assert f"c:course:{f['primary'].id}" in links(more)


@pytest.mark.asyncio
@pytest.mark.parametrize("child", ["100", "200"])
async def test_week_lists_every_non_school_lesson_without_more_or_cell_truncation(
    db_sessions: Any,
    modules: Any,
    monkeypatch: Any,
    child: str,
) -> None:
    f = await dashboard_family(db_sessions, modules, monkeypatch)
    names = [
        "Информатика",
        "Русский",
        "Театральный кружок",
        "Математика",
        "Английский",
        "История и словесность",
    ]
    async with db_sessions() as session, session.begin():
        for n, name in enumerate(names):
            code = f"full_week_{n}"
            session.add(Subject(code=code, name=name))
            await session.flush()
            ss = StudentSubject(student_id=f["users"][child].id, subject_code=code)
            session.add(ss)
            await session.flush()
            course = Course(subject_id=ss.id, teacher_name="External")
            session.add(course)
            await session.flush()
            session.add(
                ScheduleRule(
                    course_id=course.id,
                    weekday=2,
                    local_start=time(9 + n),
                    valid_from=date(2026, 11, 9),
                    certainty="confirmed",
                )
            )
    parent = Driver(f, "500")
    await parent.click(dashboard.week_link(f["users"][child].id))
    call = cast(Any, parent.message.bot).edit_message_text.await_args
    html = payload(call)
    assert all(f"{9 + n:02d}:00 {name}" in html for n, name in enumerate(names))
    assert "ещё " not in html and "…" not in html
    assert html.count("<tr>") == 8 and len(html) < 7000
    if child == "200":
        assert "Школа · 5" in html and "CSBH" not in html
