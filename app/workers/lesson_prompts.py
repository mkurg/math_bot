from __future__ import annotations

import logging
from datetime import UTC, datetime, timedelta
from html import escape

from aiogram import Bot
from aiogram.exceptions import TelegramAPIError, TelegramForbiddenError, TelegramRetryAfter
from sqlalchemy import select

from app.bot import Application
from app.crm.ui import button, keyboard, lesson_action_buttons
from app.database.crm_models import Course, Homework, Lesson
from app.database.models import User
from app.services import crm

logger = logging.getLogger(__name__)
FOLLOWUP_DELAY = timedelta(minutes=45)
FOLLOWUP_WINDOW = timedelta(hours=2)
ELIGIBLE_STATUSES = {"planned", "completed", "unknown"}


def due_prompt(lesson: Lesson, now: datetime) -> str | None:
    start = crm.lesson_start_at(lesson)
    if start is None or lesson.is_superseded or lesson.status not in ELIGIBLE_STATUSES:
        return None
    elapsed = now - start
    if timedelta(0) <= elapsed < FOLLOWUP_DELAY and lesson.start_prompt_at is None:
        return "start"
    if (
        FOLLOWUP_DELAY <= elapsed < FOLLOWUP_DELAY + FOLLOWUP_WINDOW
        and lesson.followup_prompt_at is None
    ):
        return "followup"
    return None


async def deliver_lesson_prompts(bot: Bot, app: Application, now: datetime | None = None) -> int:
    now = now or datetime.now(UTC)
    async with app.sessions() as session, session.begin():
        owner = await session.scalar(
            select(User).where(
                User.telegram_user_id == app.settings.admin_telegram_id,
                User.role == "admin",
                User.is_active.is_(True),
            )
        )
        if owner is None:
            return 0
        owner_id, chat_id = owner.id, owner.telegram_chat_id
        today = now.date()
        lessons = await crm.list_lessons(
            session,
            owner,
            today - timedelta(days=1),
            today + timedelta(days=1),
            own_only=True,
        )
        candidates = [view for view in lessons if due_prompt(view.lesson, now)]

    sent = 0
    for view in candidates:
        try:
            if await _send_prompt(bot, app, owner_id, chat_id, view, now):
                sent += 1
        except TelegramRetryAfter:
            break
        except TelegramAPIError as exc:
            logger.warning("Lesson prompt %s failed (%s)", view.lesson.id, type(exc).__name__)
    return sent


async def _send_prompt(
    bot: Bot, app: Application, owner_id: int, chat_id: int, view: crm.LessonView, now: datetime
) -> bool:
    async with app.sessions() as session, session.begin():
        lesson = await session.scalar(
            select(Lesson)
            .join(Course)
            .where(
                Lesson.id == view.lesson.id,
                Course.teacher_user_id == owner_id,
                Course.is_active.is_(True),
            )
            .with_for_update(of=Lesson, skip_locked=True)
        )
        if lesson is None or not (phase := due_prompt(lesson, now)):
            return False

        homework = await session.scalar(
            select(Homework.id)
            .where(Homework.lesson_id == lesson.id, Homework.status != "cancelled")
            .limit(1)
        )
        rows = []
        if lesson.status != "completed":
            rows.append([button("Состоялся", f"c:report:{lesson.id}:completed")])
        rows.extend(lesson_action_buttons(lesson, now))
        if homework:
            rows.append([button("Выданные задания", f"c:issuedhwlist:{lesson.id}:0")])
        else:
            rows.append([button("Загрузить домашку", f"c:newlessonhw:{lesson.id}")])
        rows.append([button("Открыть занятие", f"c:lesson:{lesson.id}")])

        title = "Начало занятия" if phase == "start" else "После занятия"
        text = (
            f"<b>{title}</b>\n{escape(view.student.name)} · {escape(view.subject.name)}\n"
            f"{lesson.scheduled_date:%d.%m} в {lesson.local_start:%H:%M}"
        )
        delivered = True
        try:
            await bot.send_message(chat_id, text, reply_markup=keyboard(rows), request_timeout=8)
        except TelegramForbiddenError:
            delivered = False
            logger.warning("Owner chat unavailable for lesson prompt %s", lesson.id)
        if phase == "start":
            lesson.start_prompt_at = now
        else:
            lesson.followup_prompt_at = now
        return delivered
