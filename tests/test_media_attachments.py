from __future__ import annotations

from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import AsyncMock

import pytest
from sqlalchemy import select

from app.database.crm_models import (
    Homework,
    HomeworkAttachment,
    HomeworkSubmission,
    MaterialAttachment,
    SubjectMaterial,
)
from app.handlers import crm as handlers
from app.services import crm
from tests.test_crm import modules as modules
from tests.test_crm_forms import Driver
from tests.test_crm_teachers import teacher_family


async def upload(driver: Driver, kind: str) -> None:
    message = cast(Any, driver.message)
    message.text, message.caption = None, None
    setattr(message, kind, SimpleNamespace(file_id=kind + "-file-id", file_name=None))
    await handlers.form_message(driver.message, driver.family["app"], driver.state)


def assert_delivery(method: AsyncMock, kind: str, target: str) -> None:
    method.assert_awaited_once()
    call = method.await_args
    assert call and call.args == (kind + "-file-id",)
    assert call.kwargs["reply_markup"].inline_keyboard[0][0].callback_data == target


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["audio", "video", "voice", "video_note", "animation"])
async def test_native_media_survives_homework_submission_and_family_delivery(
    db_sessions: Any, modules: Any, kind: str
) -> None:
    f = await teacher_family(db_sessions, modules)
    teacher, child, parent = Driver(f, "771"), Driver(f, "100"), Driver(f, "500")
    await teacher.click(f"c:newcoursehw:{f['primary'].id}")
    await teacher.text("Media homework")
    await upload(teacher, kind)
    data = await teacher.state.get_data()
    assert data["attachments"] == [{"file_id": kind + "-file-id", "kind": kind, "filename": ""}]
    await teacher.click("c:workdone")
    await teacher.fill({"topic_id": "none"})
    await teacher.save()
    async with db_sessions() as session:
        h = await session.scalar(select(Homework).where(Homework.title == "Media homework"))
        assert h
        file = await session.scalar(
            select(HomeworkAttachment).where(HomeworkAttachment.homework_id == h.id)
        )
        assert file and file.kind == kind and file.submission_id is None
        with pytest.raises(crm.AccessDenied):
            await crm.require_homework(session, f["users"]["300"], h.id, read_only=True)
    for reader in (child, parent):
        await reader.click(f"c:files:{h.id}:0")
        method = cast(AsyncMock, getattr(reader.message, "answer_" + kind))
        assert_delivery(method, kind, f"c:homework:{h.id}")
    await child.click(f"c:submit:{h.id}")
    await upload(child, kind)
    preview = cast(AsyncMock, getattr(child.message, "answer_" + kind)).await_args
    assert preview is not None
    if kind == "video_note":
        assert "caption" not in preview.kwargs
        assert (
            "Отправить работу" in cast(AsyncMock, child.message.answer).await_args_list[-1].args[0]
        )
    else:
        assert "Отправить работу" in preview.kwargs["caption"]
    draft = (await child.state.get_data())["payload"]
    await child.click(f"c:sendsubmission:{h.id}:{draft['draft_id']}")
    assert await child.state.get_state() is None
    async with db_sessions() as session:
        submission = await session.scalar(
            select(HomeworkSubmission).where(HomeworkSubmission.homework_id == h.id)
        )
        assert submission
        file = await session.scalar(
            select(HomeworkAttachment).where(HomeworkAttachment.submission_id == submission.id)
        )
        assert file and file.kind == kind
    await teacher.click(f"c:files:{h.id}:{submission.id}")
    assert_delivery(
        cast(AsyncMock, getattr(teacher.message, "answer_" + kind)), kind, f"c:homework:{h.id}"
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["audio", "video", "voice", "video_note", "animation"])
async def test_native_media_can_be_subject_material(
    db_sessions: Any, modules: Any, kind: str
) -> None:
    f = await teacher_family(db_sessions, modules)
    teacher, child = Driver(f, "771"), Driver(f, "100")
    await teacher.click(f"c:newmaterial:{f['primary'].subject_id}")
    await teacher.text("Media resource")
    await upload(teacher, kind)
    await teacher.click("c:workdone")
    await teacher.save()
    async with db_sessions() as session:
        item = await session.scalar(
            select(SubjectMaterial).where(SubjectMaterial.title == "Media resource")
        )
        assert item
        file = await session.scalar(
            select(MaterialAttachment).where(MaterialAttachment.material_id == item.id)
        )
        assert file and file.kind == kind
    await child.click(f"c:materialfiles:{item.id}")
    assert_delivery(
        cast(AsyncMock, getattr(child.message, "answer_" + kind)), kind, f"c:material:{item.id}"
    )


@pytest.mark.asyncio
async def test_unsupported_message_is_not_acknowledged_as_an_attachment(
    db_sessions: Any, modules: Any
) -> None:
    f = await teacher_family(db_sessions, modules)
    teacher = Driver(f, "771")
    await teacher.click(f"c:newcoursehw:{f['primary'].id}")
    await teacher.text("Unsupported")
    message = cast(Any, teacher.message)
    message.text = None
    message.sticker = SimpleNamespace(file_id="sticker-id")
    await handlers.form_message(teacher.message, f["app"], teacher.state)
    assert not (await teacher.state.get_data())["attachments"]
    call = cast(AsyncMock, teacher.message.answer).await_args
    assert call and "Пришлите текст" in call.args[0] and "Принято" not in call.args[0]
