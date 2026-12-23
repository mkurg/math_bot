from __future__ import annotations

from datetime import UTC, date, datetime, time
from typing import Any, Self, cast
from unittest.mock import AsyncMock

import pytest

from app.crm import dashboard
from app.database.crm_models import Homework, HomeworkAttachment, Lesson
from app.handlers import crm as handlers
from app.services import crm
from tests.test_crm import modules as modules
from tests.test_crm_dashboard import links, payload
from tests.test_crm_forms import Driver
from tests.test_crm_teachers import teacher_family


def freeze(monkeypatch: Any, day: int, hour: int = 17) -> None:
    class Frozen(datetime):
        @classmethod
        def now(cls, tz: Any = None) -> Self:
            return cls.fromtimestamp(datetime(2026, 11, day, hour, tzinfo=UTC).timestamp(), tz)

    monkeypatch.setattr(crm, "datetime", Frozen)


async def history_family(db_sessions: Any, modules: Any, monkeypatch: Any) -> dict[str, Any]:
    freeze(monkeypatch, 22)
    f = await teacher_family(db_sessions, modules)
    async with db_sessions() as session, session.begin():
        owner = f["users"]["999"]
        course = f["primary"]
        for key, day in (("source", 9), ("past", 16), ("upcoming", 23), ("later", 30)):
            f[key] = await crm.create_lesson(
                session, owner, course.id, date(2026, 11, day), time(9)
            )
        f["past"].status = "completed"
        for key, title, source, due, status in (
            ("accepted", "PHONE_PASSPORT", "source", "past", "checked"),
            ("license", "SOFTWARE_LICENSE", "source", "upcoming", "assigned"),
            ("issued", "ISSUED_FOR_LATER", "upcoming", "later", "assigned"),
            ("accepted_future", "ALREADY_ACCEPTED", "source", "upcoming", "checked"),
        ):
            task = await crm.create_homework(
                session,
                owner,
                course.subject_id,
                title,
                "Condition",
                None,
                course_id=course.id,
                lesson_id=f[source].id,
                due_choice=f"lesson:{f[due].id}",
            )
            task.status = status
            f[key] = task
        f["dated"] = await crm.create_homework(
            session,
            owner,
            course.subject_id,
            "MANUAL_DEADLINE",
            "Condition",
            date(2026, 11, 23),
            course_id=course.id,
        )
        cancelled = await crm.create_lesson(session, owner, course.id, date(2026, 11, 22), time(20))
        cancelled.status = "cancelled"
    return f


@pytest.mark.asyncio
async def test_old_lesson_has_history_and_dynamic_links_to_due_homework(
    db_sessions: Any, modules: Any, monkeypatch: Any
) -> None:
    f = await history_family(db_sessions, modules, monkeypatch)
    child = Driver(f, "100")
    await child.click(f"c:lesson:{f['past'].id}")
    card = cast(AsyncMock, child.message.answer).await_args
    assert card is not None and "✓ Урок состоялся" in card.args[0]
    assert f"c:upcominglesson:{f['past'].id}" in links(card)
    shortcut = f"c:upcominghw:{f['past'].id}"
    assert shortcut in links(card)
    await child.click(shortcut)
    page = cast(Any, child.message.bot).send_rich_message.await_args
    assert "23.11.2026" in payload(page)
    assert "SOFTWARE_LICENSE" in payload(page) and "MANUAL_DEADLINE" in payload(page)
    assert all(
        s not in payload(page) for s in ("PHONE_PASSPORT", "ISSUED_FOR_LATER", "ALREADY_ACCEPTED")
    )
    task_link = next(s for s in links(page) if s.startswith(f"c:homework:{f['license'].id}:"))
    await child.click(task_link)
    task_card = cast(AsyncMock, child.message.answer).await_args
    assert task_card is not None
    assert f"c:lessonhwlist:{f['upcoming'].id}:0" in links(task_card)
    # The very same shortcut in an old Telegram message resolves again when clicked.
    freeze(monkeypatch, 24)
    await child.click(shortcut)
    later = cast(Any, child.message.bot).send_rich_message.await_args
    assert "30.11.2026" in payload(later) and "ISSUED_FOR_LATER" in payload(later)
    assert "SOFTWARE_LICENSE" not in payload(later)
    async with db_sessions() as session:
        h = await session.get(Homework, f["license"].id)
        assert h and h.lesson_id == f["source"].id and h.due_lesson_id == f["upcoming"].id


@pytest.mark.asyncio
async def test_teacher_opens_full_subject_history_and_returns_from_old_task_files(
    db_sessions: Any, modules: Any, monkeypatch: Any
) -> None:
    f = await history_family(db_sessions, modules, monkeypatch)
    owner = Driver(f)
    subject_id = f["primary"].subject_id
    older = f["accepted"]
    async with db_sessions() as session, session.begin():
        stored = await session.get(Homework, older.id)
        assert stored
        stored.assigned_on = date(2026, 11, 4)
        session.add(
            HomeworkAttachment(
                homework_id=older.id, kind="document", file_id="lesson-pdf", filename="task.pdf"
            )
        )
        for index in range(8):
            await crm.create_homework(
                session,
                owner.user,
                subject_id,
                f"NEWER_TASK_{index}",
                "Condition",
                date(2026, 11, 30),
                course_id=f["primary"].id,
            )
    subject_link = f"c:hwlist:0:{subject_id}:0"
    await owner.click(f"c:subject:{subject_id}")
    assert subject_link in links(cast(AsyncMock, owner.message.answer).await_args)
    await owner.click(f"c:lesson:{f['past'].id}")
    lesson_card = cast(AsyncMock, owner.message.answer).await_args
    assert subject_link in links(lesson_card)
    await owner.click(f"c:lessonhwlist:{f['past'].id}:0")
    lesson_tasks = cast(Any, owner.message.bot).send_rich_message.await_args
    assert "PHONE_PASSPORT" in payload(lesson_tasks)
    assert "NEWER_TASK_7" not in payload(lesson_tasks)
    assert subject_link in links(lesson_tasks)
    await owner.click(subject_link)
    latest = cast(Any, owner.message.bot).send_rich_message.await_args
    assert "NEWER_TASK_7" in payload(latest) and "PHONE_PASSPORT" not in payload(latest)
    page_two = f"c:hwlist:0:{subject_id}:1"
    assert page_two in links(latest)
    await owner.click(page_two)
    history = cast(Any, owner.message.bot).send_rich_message.await_args
    assert "PHONE_PASSPORT" in payload(history) and "Принято" in payload(history)
    task = next(
        button
        for row in history.kwargs["reply_markup"].inline_keyboard
        for button in row
        if button.text.startswith("PHONE_PASSPORT")
    )
    assert "📎" in task.text
    await owner.click(task.callback_data)
    homework = cast(AsyncMock, owner.message.answer).await_args
    assert homework is not None and "task.pdf" in homework.args[0]
    assert page_two in links(homework)
    files_link = next(link for link in links(homework) if link.startswith(f"c:files:{older.id}:"))
    await owner.click(files_link)
    sent = cast(AsyncMock, owner.message.answer_document)
    sent.assert_awaited_once()
    assert sent.await_args.args == ("lesson-pdf",)
    assert task.callback_data in links(sent.await_args)


@pytest.mark.asyncio
async def test_sunday_default_opens_next_week_but_explicit_current_week_stays_available(
    db_sessions: Any, modules: Any, monkeypatch: Any
) -> None:
    f = await history_family(db_sessions, modules, monkeypatch)
    child = Driver(f, "100")
    cast(Any, child.message).text = "Расписание на неделю"
    await handlers.root_message(child.message, f["app"], child.state)
    page = cast(Any, child.message.bot).send_rich_message.await_args
    assert "23.11–29.11.2026" in payload(page) and "Открыта следующая неделя" in payload(page)
    await child.click(dashboard.week_link(child.user.id, 0))
    explicit = cast(Any, child.message.bot).edit_message_text.await_args
    assert "16.11–22.11.2026" in payload(explicit)
    assert "Открыта следующая неделя" not in payload(explicit)
    async with db_sessions() as session, session.begin():
        await crm.create_lesson(
            session, f["users"]["999"], f["primary"].id, date(2026, 11, 22), time(20)
        )
    await child.click(dashboard.week_link(child.user.id, None))
    pending = cast(Any, child.message.bot).edit_message_text.await_args
    assert "16.11–22.11.2026" in payload(pending) and "20:00" in payload(pending)
    assert "Открыта следующая неделя" not in payload(pending)


@pytest.mark.asyncio
async def test_history_navigation_obeys_course_scope_and_handles_no_future_lesson(
    db_sessions: Any, modules: Any, monkeypatch: Any
) -> None:
    f = await history_family(db_sessions, modules, monkeypatch)
    other_child = Driver(f, "200")
    for action in ("upcominglesson", "upcominghw", "issuedhwlist"):
        suffix = ":0" if action == "issuedhwlist" else ""
        await other_child.click(f"c:{action}:{f['past'].id}{suffix}")
        assert not cast(Any, other_child.message.bot).send_rich_message.await_args_list
    child = Driver(f, "100")
    await child.click(f"c:issuedhwlist:{f['source'].id}:0")
    assert not cast(Any, child.message.bot).send_rich_message.await_args_list
    async with db_sessions() as session, session.begin():
        for key in ("upcoming", "later"):
            lesson = await session.get(Lesson, f[key].id)
            assert lesson
            lesson.status = "cancelled"
    await child.click(f"c:upcominghw:{f['past'].id}")
    empty = cast(AsyncMock, child.message.answer).await_args
    assert empty is not None and "пока не назначен" in empty.args[0]


@pytest.mark.parametrize(
    "day,clock,status,now,expected",
    [
        (16, time(9), "completed", datetime(2026, 11, 22, 17, tzinfo=UTC), True),
        (23, time(9), "planned", datetime(2026, 11, 22, 17, tzinfo=UTC), False),
        (23, time(9), "completed", datetime(2026, 11, 23, 8, 10, tzinfo=UTC), False),
        (23, time(9), "planned", datetime(2026, 11, 23, 9, tzinfo=UTC), True),
        (23, None, "completed", datetime(2026, 11, 23, 9, tzinfo=UTC), True),
    ],
)
def test_history_uses_actual_lesson_time_not_early_attendance_mark(
    day: int, clock: time | None, status: str, now: datetime, expected: bool
) -> None:
    lesson = Lesson(
        scheduled_date=date(2026, 11, day),
        local_start=clock,
        timezone="Europe/Podgorica",
        status=status,
        is_superseded=False,
    )
    assert crm.lesson_is_history(lesson, now) is expected
