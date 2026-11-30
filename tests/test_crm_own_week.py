from __future__ import annotations

import re
from datetime import date, time
from typing import Any, cast
from unittest.mock import AsyncMock

import pytest
from sqlalchemy import select

from app.crm import dashboard, ui
from app.database.crm_models import Course, Homework, StudentSubject
from app.handlers import crm as handlers
from app.services import crm
from tests.test_crm import modules as modules
from tests.test_crm_dashboard import dashboard_family, links, payload
from tests.test_crm_forms import Driver


@pytest.mark.asyncio
async def test_owner_has_direct_full_day_and_both_children_own_week(
    db_sessions: Any,
    modules: Any,
    monkeypatch: Any,
) -> None:
    f = await dashboard_family(db_sessions, modules, monkeypatch)
    owner = Driver(f)
    async with db_sessions() as session, session.begin():
        younger = await session.scalar(
            select(Course)
            .join(StudentSubject)
            .where(
                StudentSubject.student_id == f["users"]["200"].id,
                Course.teacher_user_id == owner.user.id,
            )
        )
        assert younger
        morning = await crm.create_lesson(
            session, owner.user, f["course"].id, date(2026, 11, 11), time(9)
        )
        evening = await crm.create_lesson(
            session, owner.user, younger.id, date(2026, 11, 11), time(19)
        )
        own_profiles = await dashboard.students_for(session, owner.user, own=True)
        assert {s.student_id for s in own_profiles} == {f["users"]["100"].id, f["users"]["200"].id}
        expected = await crm.list_lessons(
            session, owner.user, date(2026, 11, 9), date(2026, 11, 15), own_only=True
        )
        own_ids = {v.lesson.id for v in expected}
    assert [b.text for b in ui.root_keyboard("admin").keyboard[0]] == [
        "Сегодня",
        "Мои занятия на неделю",
    ]
    cast(Any, owner.message).text = "Сегодня"
    await handlers.root_message(owner.message, f["app"], owner.state)
    today = cast(Any, owner.message.bot).send_rich_message.await_args
    assert any(x.startswith(f"d:lesson:{morning.id}:") for x in links(today))
    assert any(x.startswith(f"d:lesson:{evening.id}:") for x in links(today))
    assert "CSBH" not in payload(today) and "школа" not in payload(today)
    assert "Задания" in payload(today) and "Принято" in payload(today)
    cast(Any, owner.message).text = "Мои занятия на неделю"
    await handlers.root_message(owner.message, f["app"], owner.state)
    week = cast(Any, owner.message.bot).send_rich_message.await_args
    assert "Выберите ребёнка" not in payload(week)
    assert {int(x.split(":")[2]) for x in links(week) if x.startswith("d:ownlesson:")} == own_ids
    assert "Older" in payload(week) and "Younger" in payload(week) and "CSBH" not in payload(week)
    await owner.click("c:mycourses:0")
    courses = cast(AsyncMock, owner.message.answer).await_args
    async with db_sessions() as session:
        expected_courses = set(
            await session.scalars(
                select(Course.id).where(
                    Course.teacher_user_id == owner.user.id, Course.is_active.is_(True)
                )
            )
        )
    assert {
        int(x.split(":")[2]) for x in links(courses) if x.startswith("c:course:")
    } == expected_courses
    # Owner can still administer other teachers and school through the general course picker.
    await owner.click("c:addlesson:0")
    all_courses = cast(AsyncMock, owner.message.answer).await_args
    assert any(x == f"c:onelesson:{f['primary'].id}" for x in links(all_courses))


@pytest.mark.asyncio
async def test_week_homework_counts_only_due_tasks_once(
    db_sessions: Any,
    modules: Any,
    monkeypatch: Any,
) -> None:
    f = await dashboard_family(db_sessions, modules, monkeypatch)
    owner = Driver(f)
    async with db_sessions() as session, session.begin():
        course = f["course"]
        source = await crm.create_lesson(
            session, owner.user, course.id, date(2026, 11, 10), time(16)
        )
        target = await crm.create_lesson(
            session, owner.user, course.id, date(2026, 11, 11), time(14)
        )
        later = await crm.create_lesson(
            session, owner.user, course.id, date(2026, 11, 12), time(14)
        )
        tasks = []
        for title, origin, deadline, status in (
            ("DUE_SUBMITTED", source, target, "submitted"),
            ("ISSUED_NOT_SUBMITTED", target, later, "assigned"),
            ("CANCELLED_TASK", target, later, "cancelled"),
            ("BOTH_LINKS_ACCEPTED", target, target, "checked"),
        ):
            h = await crm.create_homework(
                session,
                owner.user,
                course.subject_id,
                title,
                "Work",
                None,
                course_id=course.id,
                lesson_id=origin.id,
                due_choice=f"lesson:{deadline.id}",
            )
            h.status = status
            tasks.append(h)
        foreign = Course(
            subject_id=course.subject_id,
            teacher_name="Other",
            teacher_user_id=f["other_teacher"].id,
        )
        session.add(foreign)
        await session.flush()
        await crm.create_homework(
            session,
            owner.user,
            course.subject_id,
            "FOREIGN_COURSE_TASK",
            "Private",
            date(2026, 11, 11),
            course_id=foreign.id,
        )
    await owner.click("d:ownweek:0:0")
    week = cast(Any, owner.message.bot).edit_message_text.await_args
    row = next(r for r in re.findall(r"<tr>.*?</tr>", payload(week)) if "Ср 11.11 14:00" in r)
    assert "Есть · 2" in row and "<td><b>1 из 2</b></td>" in row
    await owner.click(f"d:ownlesson:{target.id}:0:0")
    card = cast(Any, owner.message.bot).edit_message_text.await_args
    assert links(card)[-1] == "d:ownweek:0:0"
    assert f"c:lessonhwlist:{target.id}:0" in links(card)
    await owner.click(f"d:ownlessonmore:{target.id}:0:0")
    detail = cast(Any, owner.message.bot).edit_message_text.await_args
    assert links(detail)[-1] == f"d:ownlesson:{target.id}:0:0"
    await owner.click(f"c:lessonhwlist:{target.id}:0")
    tasks_page = cast(Any, owner.message.bot).send_rich_message.await_args
    assert all(title in payload(tasks_page) for title in ("DUE_SUBMITTED", "BOTH_LINKS_ACCEPTED"))
    assert "ISSUED_NOT_SUBMITTED" not in payload(tasks_page)
    assert "CANCELLED_TASK" not in payload(tasks_page) and "FOREIGN_COURSE_TASK" not in payload(
        tasks_page
    )
    async with db_sessions() as session:
        assert [(await session.get(Homework, h.id)).status for h in tasks] == [
            "submitted",
            "assigned",
            "cancelled",
            "checked",
        ]


@pytest.mark.asyncio
async def test_own_week_stays_owned_while_paging_and_legacy_link_uses_same_view(
    db_sessions: Any,
    modules: Any,
    monkeypatch: Any,
) -> None:
    f = await dashboard_family(db_sessions, modules, monkeypatch)
    owner = Driver(f)
    async with db_sessions() as session, session.begin():
        for n in range(18):
            await crm.create_lesson(
                session, owner.user, f["course"].id, date(2026, 11, 12), time(n)
            )
        expected = {
            v.lesson.id
            for v in await crm.list_lessons(
                session, owner.user, date(2026, 11, 9), date(2026, 11, 15), own_only=True
            )
        }
    found: set[int] = set()
    for page in (0, 1):
        await owner.click(f"d:ownweek:0:{page}")
        view = cast(Any, owner.message.bot).edit_message_text.await_args
        found.update(int(x.split(":")[2]) for x in links(view) if x.startswith("d:ownlesson:"))
        assert len(payload(view)) < 7000 and all(len(x.encode()) <= 64 for x in links(view))
    assert found == expected
    await owner.click("c:ownweek:0:0:0")
    assert "Мои занятия" in payload(cast(Any, owner.message.bot).edit_message_text.await_args)
    parent = Driver(f, "500")
    await parent.click("d:ownweek:0:0")
    cast(Any, parent.message.bot).edit_message_text.assert_not_awaited()
    await owner.click(f"d:ownlesson:{f['other'].id}:0:0")
    call = cast(AsyncMock, owner.message.answer).await_args
    assert call is not None and "другого преподавателя" in call.args[0]
