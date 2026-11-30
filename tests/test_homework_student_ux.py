from __future__ import annotations

from datetime import date, time
from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import AsyncMock

import pytest
from sqlalchemy import func, select

from app.database.crm_models import Homework, HomeworkAttachment, HomeworkSubmission
from app.handlers import crm as handlers
from app.services import crm
from tests.test_crm import modules as modules
from tests.test_crm_dashboard import dashboard_family, links, payload
from tests.test_crm_forms import Driver


def last_text(driver: Driver) -> Any:
    call = cast(AsyncMock, driver.message.answer).await_args
    assert call is not None
    return call


@pytest.mark.asyncio
async def test_upcoming_excludes_debts_fits_more_than_five_and_resolves_moved_dates(
    db_sessions: Any, modules: Any, monkeypatch: Any
) -> None:
    f = await dashboard_family(db_sessions, modules, monkeypatch)
    child = Driver(f, "100")
    async with db_sessions() as session, session.begin():
        owner = f["users"]["999"]
        for i in range(8):
            await crm.create_homework(
                session,
                owner,
                f["primary"].subject_id,
                f"UPCOMING_{i}",
                "Do it",
                date(2026, 11, 11 + i),
                course_id=f["primary"].id,
            )
        await crm.create_homework(
            session,
            owner,
            f["primary"].subject_id,
            "OLD_DEBT",
            "Older task",
            date(2026, 11, 10),
            course_id=f["primary"].id,
        )
        lesson = await crm.create_lesson(
            session, owner, f["primary"].id, date(2026, 11, 10), time(9)
        )
        moved = await crm.create_homework(
            session,
            owner,
            f["primary"].subject_id,
            "MOVED_TO_FUTURE",
            "Move with the lesson",
            None,
            course_id=f["primary"].id,
            due_choice=f"lesson:{lesson.id}",
        )
        await crm.move_lesson(session, owner, lesson.id, date(2026, 11, 19), time(9))
    await child.click("d:hw:0:active:0:0:nearest")
    page = cast(Any, child.message.bot).edit_message_text.await_args
    assert all(f"UPCOMING_{i}" in payload(page) for i in range(8))
    assert "OLD_DEBT" not in payload(page) and "MOVED_TO_FUTURE" in payload(page)
    assert (
        payload(page).index("Сегодня")
        < payload(page).index("Завтра")
        < payload(page).index("Дальше")
    )
    await child.click("d:hw:0:debts:0:0:nearest")
    debts = cast(Any, child.message.bot).edit_message_text.await_args
    assert "OLD_DEBT" in payload(debts) and "MOVED_TO_FUTURE" not in payload(debts)
    assert not any(s.startswith(f"c:homework:{moved.id}:") for s in links(debts))
    async with db_sessions() as session:
        assert (await session.get(Homework, moved.id)).status == "assigned"


@pytest.mark.asyncio
async def test_page_sort_and_return_survive_card_and_attachment_navigation(
    db_sessions: Any, modules: Any, monkeypatch: Any
) -> None:
    f = await dashboard_family(db_sessions, modules, monkeypatch)
    child = Driver(f, "100")
    async with db_sessions() as session, session.begin():
        for i in range(32):
            await crm.create_homework(
                session,
                f["users"]["999"],
                f["primary"].subject_id,
                f"LONG_TASK_{i:02} " + "длинное название " * 8,
                "",
                date(2026, 11, 20),
                course_id=f["primary"].id,
                attachments=[{"file_id": "pdf-file", "kind": "document", "filename": "task.pdf"}],
            )
    await child.click("d:hw:0:active:0:1:new")
    page = cast(Any, child.message.bot).edit_message_text.await_args
    assert "страница 2/" in payload(page)
    task = next(s for s in links(page) if s.startswith("c:homework:"))
    assert task.endswith(":active:1:new")
    await child.click(task)
    card = last_text(child)
    assert "Условие находится в прикреплённом PDF" in card.args[0]
    assert "d:hw:0:active:0:1:new" in links(card)
    await child.click(next(s for s in links(card) if s.startswith("c:files:")))
    await child.click(links(last_text(child))[-1])
    await child.click("d:hw:0:active:0:1:new")
    back = cast(Any, child.message.bot).edit_message_text.await_args
    assert "страница 2/" in payload(back) and task in links(back)
    assert all(len(s.encode()) <= 64 for s in links(back) if s)
    assert len(payload(back)) <= 7000


@pytest.mark.asyncio
async def test_lesson_selects_homework_by_deadline_and_preserves_return(
    db_sessions: Any, modules: Any, monkeypatch: Any
) -> None:
    f = await dashboard_family(db_sessions, modules, monkeypatch)
    child = Driver(f, "100")
    async with db_sessions() as session, session.begin():
        owner = f["users"]["999"]
        target = f["current"]
        due = await crm.create_homework(
            session,
            owner,
            f["primary"].subject_id,
            "PREPARE_FOR_THIS_LESSON",
            "Old work",
            None,
            course_id=f["primary"].id,
            due_choice=f"lesson:{target.id}",
        )
        issued = await crm.create_homework(
            session,
            owner,
            f["primary"].subject_id,
            "ISSUED_DURING_THIS_LESSON",
            "New work",
            date(2026, 11, 18),
            course_id=f["primary"].id,
            lesson_id=target.id,
        )
    await child.click(f"c:lessonhwlist:{target.id}:0")
    call = cast(Any, child.message.bot).send_rich_message.await_args
    html = payload(call)
    assert "PREPARE_FOR_THIS_LESSON" in html and "ISSUED_DURING_THIS_LESSON" not in html
    await child.click(next(s for s in links(call) if s.startswith(f"c:homework:{due.id}:")))
    assert f"c:lessonhwlist:{target.id}:0" in links(last_text(child))
    teacher = Driver(f)
    await teacher.click(f"c:issuedhwlist:{target.id}:0")
    issued_page = cast(Any, teacher.message.bot).send_rich_message.await_args
    assert "ISSUED_DURING_THIS_LESSON" in payload(issued_page)
    assert "PREPARE_FOR_THIS_LESSON" not in payload(issued_page)
    async with db_sessions() as session:
        assert (await session.get(Homework, issued.id)).lesson_id == target.id


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["text", "photo", "document"])
async def test_submission_has_one_final_confirmation_and_cannot_duplicate_or_send_other_draft(
    db_sessions: Any, modules: Any, monkeypatch: Any, mode: str
) -> None:
    f = await dashboard_family(db_sessions, modules, monkeypatch)
    child = Driver(f, "100")
    async with db_sessions() as session, session.begin():
        h = await crm.create_homework(
            session,
            f["users"]["999"],
            f["primary"].subject_id,
            "ONE_CONFIRMATION",
            "Task",
            date(2026, 11, 12),
            course_id=f["primary"].id,
        )
    await child.click(f"c:submit:{h.id}:active:0:nearest")
    assert "Готово" not in last_text(child).args[0]
    assert not any(s.startswith("c:sendsubmission:") for s in links(last_text(child)))

    async def upload() -> Any:
        if mode == "text":
            await child.text("MY SOLUTION")
            preview = last_text(child)
        else:
            message = cast(Any, child.message)
            message.text, message.caption = None, None
            message.photo = [SimpleNamespace(file_id="answer-photo")] if mode == "photo" else None
            message.document = (
                SimpleNamespace(file_id="answer-document", file_name="answer.pdf")
                if mode == "document"
                else None
            )
            await handlers.form_message(child.message, f["app"], child.state)
            method = message.answer_photo if mode == "photo" else message.answer_document
            preview = method.await_args
            assert preview is not None and "Не указано" not in preview.kwargs["caption"]
        return preview

    preview = await upload()
    send = next(s for s in links(preview) if s.startswith("c:sendsubmission:"))
    async with db_sessions() as session:
        assert (
            await session.scalar(
                select(func.count(HomeworkSubmission.id)).where(
                    HomeworkSubmission.homework_id == h.id
                )
            )
            == 0
        )
    await child.click(f"c:submit:{h.id}:active:0:nearest")
    await child.click(send)
    assert "другого или уже закрытого задания" in last_text(child).args[0]
    preview = await upload()
    more = next(s for s in links(preview) if s.startswith("c:submissionmore:"))
    await child.click(more)
    await child.text("Additional explanation")
    message = cast(Any, child.message)
    preview = (
        last_text(child)
        if mode == "text"
        else message.answer_photo.await_args
        if mode == "photo"
        else message.answer_document.await_args
    )
    send = next(s for s in links(preview) if s.startswith("c:sendsubmission:"))
    await child.click(send)
    assert await child.state.get_state() is None
    assert any(
        "Работа отправлена учителю. Ожидает проверки." in str(c.args)
        for c in cast(AsyncMock, child.message.answer).await_args_list
    )
    await child.click(send)
    async with db_sessions() as session:
        assert (
            await session.scalar(
                select(func.count(HomeworkSubmission.id)).where(
                    HomeworkSubmission.homework_id == h.id
                )
            )
            == 1
        )
        assert (await session.get(Homework, h.id)).status == "submitted"
        assert await session.scalar(
            select(func.count(HomeworkAttachment.id)).where(
                HomeworkAttachment.homework_id == h.id,
                HomeworkAttachment.submission_id.is_not(None),
            )
        ) == (0 if mode == "text" else 1)
    await child.click("d:hw:0:active:0:0:nearest")
    assert "ONE_CONFIRMATION" not in payload(
        cast(Any, child.message.bot).edit_message_text.await_args
    )
    await child.click("d:hw:0:submitted:0:0:nearest")
    assert "ONE_CONFIRMATION" in payload(cast(Any, child.message.bot).edit_message_text.await_args)


@pytest.mark.asyncio
@pytest.mark.parametrize("kind,filename", [("photo", ""), ("document", "condition.png")])
async def test_image_only_condition_is_explicit_and_downloads_as_telegram_media(
    db_sessions: Any, modules: Any, monkeypatch: Any, kind: str, filename: str
) -> None:
    f = await dashboard_family(db_sessions, modules, monkeypatch)
    child = Driver(f, "100")
    async with db_sessions() as session, session.begin():
        h = await crm.create_homework(
            session,
            f["users"]["999"],
            f["primary"].subject_id,
            "IMAGE_CONDITION",
            "",
            date(2026, 11, 12),
            course_id=f["primary"].id,
            attachments=[{"file_id": "condition-image", "kind": kind, "filename": filename}],
        )
    await child.click(f"c:homework:{h.id}:active:0:nearest")
    card = last_text(child)
    assert "Условие на прикреплённой картинке" in card.args[0]
    assert any(
        b.text == "Открыть картинку"
        for row in card.kwargs["reply_markup"].inline_keyboard
        for b in row
    )
    await child.click(next(s for s in links(card) if s.startswith("c:files:")))
    method = (
        cast(Any, child.message).answer_photo
        if kind == "photo"
        else cast(Any, child.message).answer_document
    )
    assert method.await_args.args[0] == "condition-image"


@pytest.mark.asyncio
async def test_other_student_cannot_use_forged_homework_context_or_submission(
    db_sessions: Any, modules: Any, monkeypatch: Any
) -> None:
    f = await dashboard_family(db_sessions, modules, monkeypatch)
    child = Driver(f, "200")
    for action in ("homework", "submit"):
        await child.click(f"c:{action}:{f['own_hw'].id}:active:0:nearest")
        assert await child.state.get_state() is None
        assert "OWN_HOMEWORK" not in str(last_text(child).args)


@pytest.mark.asyncio
async def test_long_submission_preview_keeps_unicode_html_and_original_solution(
    db_sessions: Any, modules: Any, monkeypatch: Any
) -> None:
    f = await dashboard_family(db_sessions, modules, monkeypatch)
    child = Driver(f, "100")
    await child.click(f"c:submit:{f['own_hw'].id}")
    cast(AsyncMock, child.message.answer).reset_mock()
    work = "😀 <&> " * 1000
    await child.text(work)
    calls = cast(AsyncMock, child.message.answer).await_args_list
    assert len(calls) > 1
    assert all(len(c.args[0].encode("utf-16-le")) // 2 <= 3700 for c in calls)
    assert all(c.kwargs.get("reply_markup") is None for c in calls[:-1])
    send = next(s for s in links(calls[-1]) if s.startswith("c:sendsubmission:"))
    await child.click(send)
    async with db_sessions() as session:
        submission = await session.scalar(
            select(HomeworkSubmission).where(HomeworkSubmission.homework_id == f["own_hw"].id)
        )
        assert submission and submission.text == work
