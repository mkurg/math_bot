from __future__ import annotations

from datetime import UTC, date, datetime, time
from typing import Any, cast
from unittest.mock import AsyncMock

import pytest
from sqlalchemy import select

from app.crm import dashboard, ui
from app.database.crm_models import Homework
from app.handlers import crm as handlers
from app.services import crm
from tests.test_crm import modules as modules
from tests.test_crm_forms import Driver
from tests.test_crm_teachers import teacher_family


class FrozenDateTime(datetime):
    @classmethod
    def now(cls, tz: Any = None) -> FrozenDateTime:
        return cls(2026, 11, 4, 12, tzinfo=UTC).astimezone(tz or UTC)


async def deadline_family(db_sessions: Any, modules: Any, monkeypatch: Any) -> dict[str, Any]:
    monkeypatch.setattr(crm, "datetime", FrozenDateTime)
    monkeypatch.setattr(handlers, "datetime", FrozenDateTime)
    f = await teacher_family(db_sessions, modules)
    async with db_sessions() as session, session.begin():
        for label, day, status, course in [
            ("next", 6, "planned", f["primary"]),
            ("later", 13, "planned", f["primary"]),
            ("last", 20, "planned", f["primary"]),
            ("cancelled", 5, "cancelled", f["primary"]),
            ("foreign_next", 5, "planned", f["foreign"]),
        ]:
            f[label] = await crm.create_lesson(
                session, f["users"]["999"], course.id, date(2026, 11, day), time(14), status=status
            )
    return f


@pytest.mark.asyncio
async def test_default_deadline_is_own_next_lesson_and_follows_rescheduling(
    db_sessions: Any, modules: Any, monkeypatch: Any
) -> None:
    f = await deadline_family(db_sessions, modules, monkeypatch)
    async with db_sessions() as session, session.begin():
        teacher = f["teacher"]
        upcoming = await crm.upcoming_homework_lessons(
            session, teacher, f["primary"].subject_id, course_id=f["primary"].id
        )
        assert [v.id for v in upcoming] == [f[k].id for k in ("next", "later", "last")]
        h = await crm.create_homework(
            session,
            teacher,
            f["primary"].subject_id,
            "Auto",
            "Read",
            None,
            course_id=f["primary"].id,
            due_choice="next",
        )
        assert h.due_kind == "next_lesson" and h.due_lesson_id == f["next"].id
        assert h.due_date == date(2026, 11, 6)
        await crm.move_lesson(session, teacher, f["next"].id, date(2026, 11, 8), time(16))
        await session.flush()
        assert h.due_date == date(2026, 11, 8)
        assert "08.11.2026 16:00" in await ui.homework_due_label(session, h)
        await crm.report_lesson(session, teacher, f["next"].id, "completed")
        assert (await crm.homework_deadline(session, h))[0] == date(2026, 11, 8)


@pytest.mark.asyncio
async def test_pending_ad_hoc_deadline_resolves_when_teacher_adds_lesson(
    db_sessions: Any, modules: Any, monkeypatch: Any
) -> None:
    f = await deadline_family(db_sessions, modules, monkeypatch)
    async with db_sessions() as session, session.begin():
        h = await crm.create_homework(
            session,
            f["teacher"],
            f["younger"].subject_id,
            "Pending",
            "Read",
            None,
            course_id=f["younger"].id,
            due_choice="next",
        )
        assert h.due_date is None and h.due_lesson_id is None and h.due_kind == "next_lesson"
        h.created_at = FrozenDateTime.now(UTC)
        assert "ещё не назначен" in await ui.homework_due_label(session, h)
        next_lesson = await crm.create_lesson(
            session, f["teacher"], f["younger"].id, date(2026, 11, 7), time(19)
        )
        day, lesson = await crm.homework_deadline(session, h)
        assert day == date(2026, 11, 7) and lesson and lesson.id == next_lesson.id
        await crm.report_lesson(session, f["teacher"], next_lesson.id, "completed")
        await crm.create_lesson(
            session, f["teacher"], f["younger"].id, date(2026, 11, 14), time(19)
        )
        assert (await crm.homework_deadline(session, h))[0] == date(2026, 11, 7)


@pytest.mark.asyncio
async def test_assignment_from_future_lesson_is_due_after_that_lesson(
    db_sessions: Any, modules: Any, monkeypatch: Any
) -> None:
    f = await deadline_family(db_sessions, modules, monkeypatch)
    async with db_sessions() as session, session.begin():
        h = await crm.create_homework(
            session,
            f["teacher"],
            f["primary"].subject_id,
            "After source",
            "Read",
            None,
            course_id=f["primary"].id,
            lesson_id=f["later"].id,
            due_choice="next",
        )
        assert h.due_lesson_id == f["last"].id
        await crm.report_lesson(session, f["teacher"], f["last"].id, "cancelled")
        assert (await crm.homework_deadline(session, h))[0] is None


@pytest.mark.asyncio
async def test_deadline_form_has_nearest_lessons_manual_date_and_no_deadline(
    db_sessions: Any, modules: Any, monkeypatch: Any
) -> None:
    f = await deadline_family(db_sessions, modules, monkeypatch)
    teacher = Driver(f, "771")
    await teacher.click(f"c:newcoursehw:{f['primary'].id}")
    await teacher.fill({"title": "Form auto", "work": "Read", "topic_id": "none"})
    data = await teacher.state.get_data()
    assert data["values"]["due_date"] == f"lesson:{f['next'].id}"
    await teacher.click("c:formdeadline")
    data = await teacher.state.get_data()
    spec = data["fields"][data["index"]]
    assert spec["kind"] == "deadline"
    assert spec["options"][0][0] == f"lesson:{f['next'].id}"
    later_index = next(
        i for i, (code, _) in enumerate(spec["options"]) if code == f"lesson:{f['later'].id}"
    )
    await teacher.click(f"c:pick:{later_index}")
    await teacher.save()
    async with db_sessions() as session:
        h = await session.scalar(select(Homework).where(Homework.title == "Form auto"))
        assert h and h.due_lesson_id == f["later"].id and h.due_date == date(2026, 11, 13)
    await teacher.click(f"c:hwdate:{h.id}")
    await teacher.text("15.11.2026")
    await teacher.save()
    async with db_sessions() as session:
        h = await crm.require_homework(session, f["teacher"], h.id)
        assert h.due_kind == "date" and h.due_lesson_id is None and h.due_date == date(2026, 11, 15)
    await teacher.click(f"c:hwdate:{h.id}")
    data = await teacher.state.get_data()
    spec = data["fields"][data["index"]]
    none_index = next(i for i, (code, _) in enumerate(spec["options"]) if code == "none")
    await teacher.click(f"c:pick:{none_index}")
    await teacher.save()
    async with db_sessions() as session:
        h = await crm.require_homework(session, f["teacher"], h.id)
        assert h.due_kind == "none" and h.due_date is None and h.due_lesson_id is None


@pytest.mark.asyncio
@pytest.mark.parametrize("role", ["999", "771"])
async def test_edit_nearest_button_saves_shown_lesson_even_if_it_is_the_source(
    db_sessions: Any, modules: Any, monkeypatch: Any, role: str
) -> None:
    f = await deadline_family(db_sessions, modules, monkeypatch)
    teacher = Driver(f, role)
    async with db_sessions() as session, session.begin():
        h = await crm.create_homework(
            session,
            teacher.user,
            f["primary"].subject_id,
            "Wrong future deadline",
            "Read",
            None,
            course_id=f["primary"].id,
            lesson_id=f["next"].id,
            due_choice=f"lesson:{f['later'].id}",
        )
    await teacher.click(f"c:hwdate:{h.id}")
    data = await teacher.state.get_data()
    options = data["fields"][data["index"]]["options"]
    assert options[0][0] == f"lesson:{f['next'].id}"
    assert "06.11" in options[0][1]
    await teacher.click("c:pick:0")
    preview_call = cast(AsyncMock, teacher.message.answer).await_args
    assert preview_call is not None
    preview = preview_call.args[0]
    assert "06.11" in preview
    await teacher.save()
    async with db_sessions() as session:
        stored = await session.get(Homework, h.id)
        assert stored and stored.due_lesson_id == f["next"].id
        assert stored.due_date == date(2026, 11, 6)
        view = await crm.lesson_view(session, teacher.user, f["next"].id)
        assert (await dashboard.homework_labels(session, teacher.user, [view]))[view.lesson.id] == (
            "Есть",
            "Нет",
        )


@pytest.mark.asyncio
async def test_legacy_open_deadline_edit_resolves_next_without_issuing_lesson(
    db_sessions: Any, modules: Any, monkeypatch: Any
) -> None:
    f = await deadline_family(db_sessions, modules, monkeypatch)
    async with db_sessions() as session, session.begin():
        h = await crm.create_homework(
            session,
            f["teacher"],
            f["primary"].subject_id,
            "Legacy open form",
            "Read",
            None,
            course_id=f["primary"].id,
            lesson_id=f["next"].id,
            due_choice="next",
        )
        assert h.due_lesson_id == f["later"].id
        await crm.set_homework_deadline(session, f["teacher"], h.id, "next")
        assert h.due_lesson_id == f["next"].id and h.due_date == date(2026, 11, 6)


@pytest.mark.asyncio
@pytest.mark.parametrize("source_kind", ["future", "started", "completed"])
async def test_new_homework_default_depends_on_whether_source_has_started(
    db_sessions: Any, modules: Any, monkeypatch: Any, source_kind: str
) -> None:
    f = await deadline_family(db_sessions, modules, monkeypatch)
    teacher = Driver(f, "771")
    source = f["later"]
    if source_kind != "future":
        async with db_sessions() as session, session.begin():
            source = await crm.create_lesson(
                session,
                teacher.user,
                f["primary"].id,
                date(2026, 11, 4),
                time(12, 45),
                status="completed" if source_kind == "completed" else "planned",
            )
    target = source if source_kind == "future" else f["next"]
    await teacher.click(f"c:newlessonhw:{source.id}")
    await teacher.fill({"title": "Source default", "work": "Read", "topic_id": "none"})
    data = await teacher.state.get_data()
    assert data["values"]["due_date"] == f"lesson:{target.id}"
    preview_call = cast(AsyncMock, teacher.message.answer).await_args
    assert preview_call is not None
    preview = preview_call.args[0]
    assert target.scheduled_date.strftime("%d.%m") in preview
    await teacher.save()
    async with db_sessions() as session:
        h = await session.scalar(select(Homework).where(Homework.title == "Source default"))
        assert h and h.due_lesson_id == target.id and h.lesson_id == source.id


@pytest.mark.asyncio
async def test_deadline_changes_cannot_target_foreign_lessons_or_homework(
    db_sessions: Any, modules: Any, monkeypatch: Any
) -> None:
    f = await deadline_family(db_sessions, modules, monkeypatch)
    async with db_sessions() as session, session.begin():
        for actor, homework_id, choice in [
            (f["teacher"], f["foreign_hw"].id, "none"),
            (f["teacher"], f["own_hw"].id, f"lesson:{f['foreign_next'].id}"),
            (f["users"]["500"], f["own_hw"].id, "none"),
        ]:
            with pytest.raises(crm.AccessDenied):
                await crm.set_homework_deadline(session, actor, homework_id, choice)
        with pytest.raises(ValueError, match="отменено"):
            await crm.set_homework_deadline(
                session, f["teacher"], f["own_hw"].id, f"lesson:{f['cancelled'].id}"
            )
