from __future__ import annotations

from collections.abc import AsyncGenerator
from datetime import UTC, datetime
from typing import Any, TypeVar, cast

import pytest
from aiogram import Bot, Dispatcher
from aiogram.client.session.base import BaseSession
from aiogram.fsm.storage.memory import SimpleEventIsolation
from aiogram.methods import (
    EditMessageReplyMarkup,
    EditMessageText,
    GetMe,
    SendDocument,
    SendMessage,
    SendPhoto,
    SendRichMessage,
    TelegramMethod,
)
from aiogram.types import CallbackQuery, Chat, InlineKeyboardMarkup, Message, PhotoSize, Update
from aiogram.types import User as TelegramUser
from sqlalchemy import func, select

from app.database.crm_models import Homework, HomeworkSubmission, Lesson
from app.database.models import PracticeSession, User
from app.handlers import build_router
from app.services import crm
from tests.test_crm import modules as modules
from tests.test_crm import seed_family

T = TypeVar("T")


class RecordingSession(BaseSession):
    """Run real aiogram routing and Telegram methods without any external messages."""

    def __init__(self) -> None:
        super().__init__()
        self.calls: list[TelegramMethod[Any]] = []
        self.downloads = 0

    async def close(self) -> None:
        pass

    async def make_request(
        self,
        bot: Bot,
        method: TelegramMethod[T],
        timeout: int | None = None,  # noqa: ASYNC109
    ) -> T:
        self.calls.append(method)
        if isinstance(method, GetMe):
            return cast(
                T, TelegramUser(id=bot.id, first_name="TimesBot", username="TimesBot", is_bot=True)
            )
        if isinstance(
            method,
            (
                SendMessage,
                SendPhoto,
                SendDocument,
                EditMessageReplyMarkup,
                SendRichMessage,
                EditMessageText,
            ),
        ):
            return cast(
                T,
                Message(
                    message_id=len(self.calls),
                    date=datetime.now(UTC),
                    chat=Chat(id=int(method.chat_id or 1), type="private"),
                    from_user=TelegramUser(id=bot.id, first_name="TimesBot", is_bot=True),
                    text=method.text if isinstance(method, SendMessage) else None,
                ),
            )
        return cast(T, True)

    async def stream_content(
        self,
        url: str,
        headers: dict[str, Any] | None = None,
        timeout: int = 30,  # noqa: ASYNC109 - BaseSession interface
        chunk_size: int = 65536,
        raise_for_status: bool = True,
    ) -> AsyncGenerator[bytes]:
        self.downloads += 1
        yield b""


@pytest.mark.asyncio
async def test_complete_routing_homework_flow_and_parent_study_guard(
    db_sessions: Any, modules: Any
) -> None:
    f = await seed_family(db_sessions, modules)
    recording = RecordingSession()
    bot = Bot(f["app"].settings.bot_token, session=recording)
    dispatcher = Dispatcher(events_isolation=SimpleEventIsolation())
    dispatcher.include_router(build_router())
    sequence = 0

    async def update(
        telegram_id: int,
        text: str = "",
        callback: str | None = None,
        photo: bool = False,
        source_id: int | None = None,
    ) -> None:
        nonlocal sequence
        sequence += 1
        user = TelegramUser(id=telegram_id, first_name=f"User {telegram_id}", is_bot=False)
        message = Message(
            message_id=source_id or sequence,
            date=datetime.now(UTC),
            chat=Chat(id=telegram_id, type="private"),
            from_user=user,
            text=text if not photo else None,
            caption=text if photo else None,
            photo=[
                PhotoSize(
                    file_id="telegram-photo", file_unique_id="unique-photo", width=100, height=100
                )
            ]
            if photo
            else None,
        )
        payload = (
            Update(
                update_id=sequence,
                callback_query=CallbackQuery(
                    id=str(sequence),
                    from_user=user,
                    chat_instance="test",
                    message=message,
                    data=callback,
                ),
            )
            if callback
            else Update(update_id=sequence, message=message)
        )
        await dispatcher.feed_update(bot, payload, app=f["app"])

    child_id = f["users"]["100"].id
    subject_id = f["subjects"][(child_id, "math")]
    await update(999, "/start")
    assert any(isinstance(c, SendMessage) and "Кабинет учителя" in c.text for c in recording.calls)
    await update(999, callback=f"c:newhw:{subject_id}")
    await update(999, "Dispatch homework")
    await update(999, "Solve 1+1")
    await update(999, callback="c:workdone")
    await update(999, callback="c:skip")
    await update(999, callback="c:default")
    await update(999, callback="c:save")
    await update(999, callback="c:save")
    async with db_sessions() as session:
        h = await session.scalar(select(Homework).where(Homework.title == "Dispatch homework"))
        assert h
        assert (
            await session.scalar(select(func.count(Homework.id)).where(Homework.title == h.title))
            == 1
        )
    await update(100, "/start")
    await update(100, callback=f"c:submit:{h.id}")
    await update(100, "2", photo=True)
    await update(100, callback="c:workdone")
    await update(100, callback="c:save")
    async with db_sessions() as session:
        submission = await session.scalar(
            select(HomeworkSubmission).where(HomeworkSubmission.homework_id == h.id)
        )
        assert submission
        stored = await session.get(Homework, h.id)
        assert stored and stored.status == "submitted"
    await update(999, callback=f"c:review:{h.id}:{submission.id}")
    await update(999, callback="c:pick:0")
    await update(999, "Correct answer")
    await update(999, callback="c:save")
    await update(500, "/start")
    await update(500, callback=f"c:homework:{h.id}")
    assert any(
        isinstance(c, SendMessage) and "Correct answer" in c.text for c in recording.calls[-3:]
    )
    await update(500, callback=f"c:files:{h.id}:{submission.id}")
    assert any(isinstance(c, SendPhoto) and c.photo == "telegram-photo" for c in recording.calls)
    assert recording.downloads == 0
    async with db_sessions() as session:
        count = await session.scalar(select(func.count(PracticeSession.id)))
    await update(500, "/practice")
    await update(500, callback="pm:quick")
    async with db_sessions() as session:
        assert await session.scalar(select(func.count(PracticeSession.id))) == count
    info_subject = f["subjects"][(child_id, "informatics")]
    await update(100, callback=f"c:module:{info_subject}:4")
    await update(100, "/practice")
    assert any(
        isinstance(c, SendMessage)
        and c.text == modules.get("python_foundations").content("practice.title")
        and isinstance(c.reply_markup, InlineKeyboardMarkup)
        and any(b.callback_data == "pc:0" for row in c.reply_markup.inline_keyboard for b in row)
        for c in recording.calls[-3:]
    )
    await update(100, "🏠 Главное меню")
    await update(100, "/subjects")
    await update(500, "/schedule")
    await update(500, "/next")
    await update(500, "/homework")
    before_navigation = len(recording.calls)
    await update(500, callback=f"d:week:{child_id}:0:0", source_id=77)
    await update(500, callback=f"d:week:{child_id}:1:0", source_id=77)
    await update(500, callback=f"d:day:20261111:{child_id}:0:0:0:0", source_id=77)
    edits = [c for c in recording.calls[before_navigation:] if isinstance(c, EditMessageText)]
    assert len(edits) == 3 and all(c.message_id == 77 and c.rich_message for c in edits)
    assert not any(
        isinstance(c, (SendMessage, SendRichMessage)) for c in recording.calls[before_navigation:]
    )
    async with db_sessions() as session, session.begin():
        teacher = await crm.assign_course_teacher(
            session, f["users"]["999"], f["course"].id, 771, "Grisha"
        )
        assert teacher and teacher.role == "teacher"
    await update(771, "/start")
    assert any(
        isinstance(c, SendMessage) and "Кабинет преподавателя" in c.text
        for c in recording.calls[-2:]
    )
    await update(771, "Добавить занятие")
    assert any(
        isinstance(c, SendMessage) and "Выберите ученика и курс" in c.text
        for c in recording.calls[-2:]
    )
    await update(771, callback=f"c:onelesson:{f['course'].id}")
    await update(771, "2026-11-04")
    await update(771, "19:00")
    await update(771, callback="c:pick:0")
    await update(771, "Teacher routed lesson")
    await update(771, callback="c:save")
    await update(771, callback="c:save")
    async with db_sessions() as session:
        routed = (
            await session.scalars(select(Lesson).where(Lesson.topic == "Teacher routed lesson"))
        ).all()
        assert len(routed) == 1 and routed[0].course_id == f["course"].id
    await update(771, callback=f"c:report:{routed[0].id}:completed")
    await update(771, callback="c:save")
    async with db_sessions() as session:
        lesson = await session.get(Lesson, routed[0].id)
        assert lesson and lesson.status == "completed"
        count = await session.scalar(select(func.count(PracticeSession.id)))
    await update(771, callback="m:menu")
    await update(771, "/practice")
    await update(771, callback="pm:quick")
    async with db_sessions() as session:
        assert await session.scalar(select(func.count(PracticeSession.id))) == count
    before = len(recording.calls)
    await update(771, "/schedule")
    assert any(
        isinstance(c, SendRichMessage) and "<table" in (c.rich_message.html or "")
        for c in recording.calls[before:]
    )
    await update(771, "Тренажёры")
    assert any(
        isinstance(c, SendMessage) and "Выбери тренажёр" in c.text for c in recording.calls[-2:]
    )
    await update(771, callback="c:train:0")
    await update(771, "/practice")
    await update(771, callback="pm:quick")
    async with db_sessions() as session:
        personal_session = await session.scalar(
            select(PracticeSession).where(PracticeSession.user_id == teacher.id)
        )
        assert personal_session and personal_session.topic_id == "times_tables"
    await update(771, "🏠 Главное меню")
    async with db_sessions() as session:
        stored = await session.get(User, teacher.id)
        assert stored and stored.role == "teacher" and not stored.study_mode
    await update(771, "/admin")
    assert any(
        isinstance(c, SendMessage) and c.text == f["app"].content.get("admin.denied")
        for c in recording.calls[-2:]
    )
    async with db_sessions() as session, session.begin():
        stored = await session.get(User, child_id)
        assert stored
        stored.is_active = False
    start = len(recording.calls)
    await update(100, callback=f"c:homework:{h.id}")
    assert all(
        not isinstance(c, SendMessage) or "Correct answer" not in c.text
        for c in recording.calls[start:]
    )
    await dispatcher.storage.close()
    await bot.session.close()
