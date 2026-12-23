from __future__ import annotations

from datetime import date, time
from typing import Any, cast
from unittest.mock import AsyncMock

import pytest
from sqlalchemy import select

from app.crm import materials as material_ui
from app.crm import ui
from app.database.crm_models import (
    Course,
    Homework,
    MaterialAttachment,
    StudentSubject,
    Subject,
    SubjectMaterial,
)
from app.handlers import crm as handlers
from app.services import crm, materials
from tests.test_crm import modules as modules
from tests.test_crm_dashboard import dashboard_family, links, payload
from tests.test_crm_forms import Driver


@pytest.mark.asyncio
async def test_student_big_homework_button_sorts_effective_deadlines_and_has_direct_actions(
    db_sessions: Any, modules: Any, monkeypatch: Any
) -> None:
    f = await dashboard_family(db_sessions, modules, monkeypatch)
    admin = f["users"]["999"]
    student = Driver(f, "100")
    async with db_sessions() as session, session.begin():
        for title, due in (("EARLY_DUE", date(2026, 11, 12)), ("LATE_DUE", date(2026, 11, 20))):
            h = await crm.create_homework(
                session,
                admin,
                f["primary"].subject_id,
                title,
                "Task",
                due,
                course_id=f["primary"].id,
            )
            f[title] = h
        pending = await crm.create_homework(
            session,
            admin,
            f["primary"].subject_id,
            "WAITING_REVIEW",
            "Done",
            date(2026, 11, 10),
            course_id=f["primary"].id,
        )
        pending.status = "submitted"
        lesson = await crm.create_lesson(
            session, admin, f["primary"].id, date(2026, 11, 13), time(10)
        )
        await crm.create_homework(
            session,
            admin,
            f["primary"].subject_id,
            "MOVED_DEADLINE",
            "Task",
            None,
            course_id=f["primary"].id,
            due_choice=f"lesson:{lesson.id}",
        )
        await crm.move_lesson(session, admin, lesson.id, date(2026, 11, 21), time(10))
    assert [b.text for b in ui.root_keyboard("student").keyboard[0]] == ["Мои ближайшие задания"]
    cast(Any, student.message).text = "Мои ближайшие домашки"
    await handlers.root_message(student.message, f["app"], student.state)
    page = cast(Any, student.message.bot).send_rich_message.await_args
    assert "WAITING_REVIEW" not in payload(page)
    ordered = [
        b
        for row in page.kwargs["reply_markup"].inline_keyboard
        for b in row
        if b.callback_data and b.callback_data.startswith("c:homework:")
    ]
    titles = [b.text for b in ordered]
    assert next(i for i, s in enumerate(titles) if "EARLY_DUE" in s) < next(
        i for i, s in enumerate(titles) if "LATE_DUE" in s
    )
    task = next(s for s in links(page) if s.startswith(f"c:homework:{f['EARLY_DUE'].id}:"))
    await student.click(task)
    card = cast(AsyncMock, student.message.answer).await_args
    assert card is not None
    assert any(s.startswith(f"c:submit:{f['EARLY_DUE'].id}:") for s in links(card))
    await student.click("d:hw:0:active:0:0:new")
    assert "MOVED_DEADLINE" in payload(cast(Any, student.message.bot).edit_message_text.await_args)
    await student.click("d:hw:0:submitted:0:0:nearest")
    assert "WAITING_REVIEW" in payload(cast(Any, student.message.bot).edit_message_text.await_args)
    await student.click(f"c:submit:{f['EARLY_DUE'].id}")
    await student.fill({"work": "MY_FINISHED_WORK"}, document=True)
    await student.save()
    async with db_sessions() as session:
        assert (await session.get(Homework, f["EARLY_DUE"].id)).status == "submitted"


@pytest.mark.parametrize(
    "day,expected",
    [
        (date(2026, 11, 2), "B"),
        (date(2026, 11, 9), "A"),
        (date(2026, 11, 13), "A"),
        (date(2026, 11, 16), "B"),
        (date(2027, 1, 4), "A"),
    ],
)
def test_calendar_week_cycle(day: date, expected: str) -> None:
    assert crm.calendar_week(day) == expected


@pytest.mark.asyncio
async def test_owner_family_today_is_one_click_all_subjects_with_persistent_scope(
    db_sessions: Any, modules: Any, monkeypatch: Any
) -> None:
    f = await dashboard_family(db_sessions, modules, monkeypatch)
    owner = Driver(f)
    async with db_sessions() as session, session.begin():
        ss = await session.scalar(
            select(StudentSubject).where(StudentSubject.student_id == f["users"]["300"].id).limit(1)
        )
        assert ss
        other = Course(subject_id=ss.id, teacher_name="UNRELATED_PERSON")
        session.add(other)
        await session.flush()
        await crm.create_lesson(session, owner.user, other.id, date(2026, 11, 11), time(14))
    cast(Any, owner.message).text = "Все уроки сегодня"
    await handlers.root_message(owner.message, f["app"], owner.state)
    page = cast(Any, owner.message.bot).send_rich_message.await_args
    assert "Other" in payload(page) and "школа: 5 уроков" in payload(page)
    assert "UNRELATED_PERSON" not in payload(page)
    assert "Неделя A" in payload(page)
    callback = next(x for x in links(page) if x and x.startswith("d:day:") and x.endswith(":f"))
    await owner.click(callback)
    assert "Все уроки детей" in payload(cast(Any, owner.message.bot).edit_message_text.await_args)
    targets = [b.url for row in page.kwargs["reply_markup"].inline_keyboard for b in row if b.url]
    assert len(targets) == 2
    parent = Driver(f, "500")
    cast(Any, parent.message).text = "Все уроки сегодня"
    await handlers.root_message(parent.message, f["app"], parent.state)
    cast(Any, parent.message.bot).send_rich_message.assert_not_awaited()


@pytest.mark.asyncio
async def test_subject_material_upload_download_permissions_and_archive(
    db_sessions: Any, modules: Any, monkeypatch: Any
) -> None:
    f = await dashboard_family(db_sessions, modules, monkeypatch)
    owner = Driver(f)
    teacher = Driver(f, "771")
    child = Driver(f, "100")
    subject = f["primary"].subject_id
    await owner.click(f"c:newmaterial:{subject}")
    await owner.fill(
        {"title": "Учебник и атлас", "work": "https://example.org/chapter"}, document=True
    )
    await owner.save()
    async with db_sessions() as session:
        item = await session.scalar(
            select(SubjectMaterial).where(SubjectMaterial.title == "Учебник и атлас")
        )
        assert item
        assert item.course_id is None
        file = await session.scalar(
            select(MaterialAttachment).where(MaterialAttachment.material_id == item.id)
        )
        assert file.file_id == "document-file-id"
        with pytest.raises(crm.AccessDenied):
            await materials.archive_material(session, f["teacher"], item.id)
        with pytest.raises(crm.AccessDenied):
            await materials.require_material(session, f["users"]["300"], item.id)
    await child.click(f"c:materials:{subject}:0")
    assert f"c:material:{item.id}" in links(cast(AsyncMock, child.message.answer).await_args)
    await child.click(f"c:materialfiles:{item.id}")
    sent = cast(AsyncMock, child.message.answer_document)
    sent.assert_awaited_once()
    assert sent.await_args.args == ("document-file-id",)
    assert f"c:material:{item.id}" in links(sent.await_args)
    await teacher.click(f"c:newmaterial:{subject}")
    await teacher.fill({"title": "Карта", "work": "Read"})
    await teacher.save()
    async with db_sessions() as session, session.begin():
        owned = await session.scalar(
            select(SubjectMaterial).where(SubjectMaterial.title == "Карта")
        )
        assert owned.course_id == f["primary"].id
        with pytest.raises(crm.AccessDenied):
            await materials.archive_material(session, f["other_teacher"], owned.id)
    await owner.click(f"c:materialarchiveyes:{item.id}")
    async with db_sessions() as session:
        assert not (await session.get(SubjectMaterial, item.id)).is_active
        assert await session.get(MaterialAttachment, file.id)


@pytest.mark.asyncio
async def test_material_links_count_only_visible_current_entries_and_hide_empty_sections(
    db_sessions: Any, modules: Any, monkeypatch: Any
) -> None:
    f = await dashboard_family(db_sessions, modules, monkeypatch)
    owner, child, parent = Driver(f), Driver(f, "100"), Driver(f, "500")
    course, lesson = f["primary"], f["next"]
    subject_id = course.subject_id
    async with db_sessions() as session, session.begin():
        book = await materials.create_material(
            session,
            owner.user,
            subject_id,
            "Учебник",
            "",
            [{"file_id": "book", "kind": "document"}],
            kind="textbook",
        )
        slides = await materials.create_material(
            session,
            owner.user,
            subject_id,
            "Слайды",
            "Описание",
            [],
            course.id,
            kind="presentation",
            lesson_id=lesson.id,
        )
        await materials.create_material(
            session,
            owner.user,
            subject_id,
            "Новые слайды",
            "Описание",
            [],
            course.id,
            kind="presentation",
            lesson_id=lesson.id,
            visibility="teacher",
            previous_material_id=slides.id,
        )
        await materials.create_material(
            session,
            owner.user,
            subject_id,
            "Личная запись",
            "Описание",
            [],
            course.id,
            kind="audio",
            visibility="teacher",
        )
    for reader in (owner, child, parent):
        await reader.click(f"c:subject:{subject_id}")
        call = cast(AsyncMock, reader.message.answer).await_args
        assert f"c:materials:{subject_id}:0:textbook:0" in links(call)
        async with db_sessions() as session:
            await material_ui.list_page(reader.message, session, reader.user, subject_id)
        call = cast(AsyncMock, reader.message.answer).await_args
        buttons = {b.text for row in call.kwargs["reply_markup"].inline_keyboard for b in row}
        assert "Презентации · 1" in buttons and "Учебники · 1" in buttons
        assert "Аудио · 1" in buttons if reader is owner else "Аудио · 1" not in buttons
        assert not any("Программа PDF" in b or "Памятки" in b for b in buttons)
        assert f"c:material:{book.id}" in links(call)
        assert (f"c:material:{slides.id}" in links(call)) == (reader is not owner)
        await reader.click(f"c:lesson:{lesson.id}")
        call = cast(AsyncMock, reader.message.answer).await_args
        assert f"c:materials:{subject_id}:0:all:{lesson.id}" in links(call)
        await reader.click(f"c:materials:{subject_id}:0:all:{lesson.id}")
        call = cast(AsyncMock, reader.message.answer).await_args
        assert f"c:materials:{subject_id}:0:presentation:{lesson.id}" not in links(call)
        assert "📎 К материалу прикреплён файл." not in call.args[0]
        assert f"c:material:{book.id}" not in links(call)
        assert f"c:materials:{subject_id}:0:textbook:0" not in links(call)


@pytest.mark.asyncio
async def test_resources_remain_discoverable_after_the_last_course_is_archived(
    db_sessions: Any, modules: Any, monkeypatch: Any
) -> None:
    f = await dashboard_family(db_sessions, modules, monkeypatch)
    async with db_sessions() as session, session.begin():
        session.add(Subject(code="old_subject", name="Старый учебник"))
        await session.flush()
        ss = StudentSubject(student_id=f["users"]["100"].id, subject_code="old_subject")
        session.add(ss)
        await session.flush()
        course = Course(
            subject_id=ss.id,
            teacher_name="Owner",
            teacher_user_id=f["users"]["999"].id,
            is_active=False,
        )
        session.add(course)
        await session.flush()
        await materials.create_material(
            session, f["users"]["999"], ss.id, "Атлас", "https://example.org", []
        )
    child = Driver(f, "100")
    await child.click(f"c:subjects:{f['users']['100'].id}")
    assert f"c:subject:{ss.id}" in links(cast(AsyncMock, child.message.answer).await_args)
