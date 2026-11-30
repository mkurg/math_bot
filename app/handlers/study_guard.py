from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import Any

from aiogram import BaseMiddleware
from aiogram.types import CallbackQuery, Message, TelegramObject
from sqlalchemy import select

from app.bot import Application
from app.database.crm_models import StudentSubject, SubjectModule
from app.services.users import get_user


class StudyGuard(BaseMiddleware):
    """Old study callbacks cannot bypass parent roles or module assignments."""

    async def __call__(
        self,
        handler: Callable[[TelegramObject, dict[str, Any]], Awaitable[Any]],
        event: TelegramObject,
        data: dict[str, Any],
    ) -> Any:
        if not isinstance(event, (Message, CallbackQuery)) or event.from_user is None:
            return None
        app: Application = data["app"]
        async with app.sessions() as session:
            user = await get_user(session, event.from_user.id)
            allowed = bool(user and user.is_active and user.can_study)
            if allowed and user and user.role == "student":
                allowed = (
                    await session.scalar(
                        select(SubjectModule.topic_id)
                        .join(StudentSubject, StudentSubject.id == SubjectModule.subject_id)
                        .where(
                            StudentSubject.student_id == user.id,
                            SubjectModule.topic_id == user.selected_topic_id,
                            SubjectModule.enabled.is_(True),
                        )
                        .limit(1)
                    )
                    is not None
                )
        if not allowed:
            if isinstance(event, CallbackQuery):
                await event.answer(
                    "Откройте назначенный модуль внутри своего предмета.", show_alert=True
                )
            else:
                await event.answer("Учебные модули находятся внутри предметов. Главное меню: /menu")
            return None
        return await handler(event, data)
