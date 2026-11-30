from __future__ import annotations

import logging
from datetime import UTC, datetime
from html import escape
from typing import TYPE_CHECKING

from aiogram import Bot
from aiogram.exceptions import TelegramAPIError
from aiogram.types import BufferedInputFile, InlineKeyboardMarkup

from app.database.models import PracticeSession, Question, StudentSettings, User
from app.keyboards.questions import answer_choices_text
from app.services.question_formatting import render_question_prompt
from app.services.telegram_html import button_labels, html_chunks

if TYPE_CHECKING:
    from app.bot import Application
    from app.services.answers import AnswerOutcome

logger = logging.getLogger(__name__)

MAX_CONTEXT_LENGTH = 12_000
MAX_TELEGRAM_CHUNK = 3_700


def _chunks(value: str, size: int = MAX_TELEGRAM_CHUNK) -> tuple[str, ...]:
    if len(value) <= size:
        return (value,)
    chunks: list[str] = []
    remaining = value
    while remaining:
        split_at = min(size, len(remaining))
        if split_at < len(remaining):
            newline = remaining.rfind("\n", 0, split_at)
            if newline > size // 2:
                split_at = newline
        chunks.append(remaining[:split_at])
        remaining = remaining[split_at:].lstrip("\n")
    return tuple(chunks)


async def _safe_send(bot: Bot, chat_id: int, text: str) -> None:
    try:
        for chunk in html_chunks(text):
            await bot.send_message(chat_id=chat_id, text=chunk, parse_mode="HTML")
    except TelegramAPIError as exc:
        logger.warning("live lesson delivery failed: %s", type(exc).__name__)


async def record_live_event(
    bot: Bot | None,
    app: Application,
    student_id: int,
    event_type: str,
    title: str,
    body: str,
    *,
    body_html: bool = False,
    keyboard: InlineKeyboardMarkup | None = None,
) -> None:
    """Persist the student's latest activity and mirror it when live mode is active."""
    now = datetime.now(UTC)
    body = body if body_html else body[:MAX_CONTEXT_LENGTH]
    buttons = [[b.text for b in row] for row in keyboard.inline_keyboard] if keyboard else []
    async with app.sessions() as session, session.begin():
        student = await session.get(User, student_id)
        settings = await session.get(StudentSettings, student_id, with_for_update=True)
        if not student or student.role != "student" or not settings:
            return
        settings.live_context = {
            "event_type": event_type,
            "title": title,
            "body": body,
            "body_format": "html" if body_html else "plain",
            "buttons": buttons,
            "updated_at": now.isoformat(),
        }
        enabled = settings.live_lesson_enabled
        student_name = student.display_name
    if not enabled or bot is None:
        return
    header = f"🎥 Урок в реальном времени · {escape(student_name)}\n<b>{escape(title)}</b>"
    display = body if body_html else escape(body)
    if buttons:
        display += "\n\n" + button_labels(buttons)
    await _safe_send(bot, app.settings.admin_telegram_id, f"{header}\n\n{display}")


async def replay_live_context(bot: Bot | None, chat_id: int, context: dict[str, object]) -> None:
    if not bot or not context:
        return
    body = str(context.get("body", ""))
    display = body if context.get("body_format") == "html" else escape(body)
    raw_buttons = context.get("buttons", [])
    if isinstance(raw_buttons, list):
        buttons = [[str(b) for b in row] for row in raw_buttons if isinstance(row, list)]
        if buttons:
            display += "\n\n" + button_labels(buttons)
    title = escape(str(context.get("title", "")))
    await _safe_send(bot, chat_id, f"<b>Последний экран ученика · {title}</b>\n\n{display}")


async def mirror_photo(
    bot: Bot | None,
    app: Application,
    student_id: int,
    data: bytes,
    title: str,
    *,
    filename: str = "material.png",
) -> None:
    """Send the teacher the same visual material currently shown to the student."""
    if bot is None:
        return
    async with app.sessions() as session:
        student = await session.get(User, student_id)
        settings = await session.get(StudentSettings, student_id)
        if not student or not settings or not settings.live_lesson_enabled:
            return
        student_name = student.display_name
    try:
        await bot.send_photo(
            chat_id=app.settings.admin_telegram_id,
            photo=BufferedInputFile(data, filename=filename),
            caption=f"🎥 {escape(title)} · {escape(student_name)}",
        )
    except TelegramAPIError as exc:
        logger.warning("live lesson photo delivery failed: %s", type(exc).__name__)


def _definition_title(app: Application, session: PracticeSession) -> str:
    topic = app.registry.get(session.topic_id)
    if session.session_kind == "test":
        test_definition = next(
            (item for item in topic.test_definitions() if item.test_id == session.mode_id),
            None,
        )
        prefix = "Проверочная"
        label = topic.content(test_definition.title_key) if test_definition else session.mode_id
    else:
        practice_definition = next(
            (item for item in topic.practice_modes() if item.mode_id == session.mode_id),
            None,
        )
        prefix = "Тренировка"
        label = (
            topic.content(practice_definition.title_key) if practice_definition else session.mode_id
        )
    return f"{prefix}: {label}"


async def mirror_question(
    bot: Bot | None,
    app: Application,
    question: Question,
    practice_session: PracticeSession | None,
    *,
    daily: bool,
    rendered_html: str | None = None,
    keyboard: InlineKeyboardMarkup | None = None,
) -> None:
    prompt = render_question_prompt(question.prompt_payload)
    options = answer_choices_text(question)
    if daily:
        title = "Задание дня"
        position = ""
    elif practice_session:
        title = _definition_title(app, practice_session)
        position = f"\n\nВопрос {question.position} из {practice_session.planned_question_count}"
    else:
        title = "Вопрос"
        position = ""
    body = prompt
    if options:
        body += f"\n\n{options}"
    body += position
    await record_live_event(
        bot,
        app,
        question.user_id,
        "question",
        title,
        rendered_html if rendered_html is not None else body,
        body_html=True,
        keyboard=keyboard,
    )


def _answer_label(question: Question, answer: dict[str, object]) -> str:
    for option in question.options:
        if option.get("value") == answer:
            return str(option.get("label", answer.get("value", "")))
    return str(answer.get("value", ""))


async def mirror_answer(bot: Bot | None, app: Application, outcome: AnswerOutcome) -> None:
    question = outcome.question
    selected = _answer_label(question, outcome.selected_answer)
    correct = _answer_label(question, question.correct_answer)
    verdict = "✅ Верно" if outcome.evaluation.is_correct else "🌱 Ошибка"
    body = (
        f"{render_question_prompt(question.prompt_payload)}\n\n"
        f"{answer_choices_text(question)}\n\n"
        f"Ответ ученика: <pre>{escape(selected)}</pre>\n"
        f"Результат: {verdict}\n"
        f"Правильный ответ: <pre>{escape(correct)}</pre>\n\n"
        f"{escape(str(outcome.evaluation.feedback_payload.get('equation', '')))}"
    )
    if outcome.session:
        body += (
            f"\n\nОтвечено {outcome.session.answered_count} из "
            f"{outcome.session.planned_question_count}"
        )
    await record_live_event(
        bot, app, question.user_id, "answer", "Ответ ученика", body, body_html=True
    )


async def notify_student_live_status(
    bot: Bot | None, student_chat_id: int, *, enabled: bool
) -> None:
    if bot is None:
        return
    text = (
        "👩‍🏫 Учитель подключился к индивидуальному уроку. "
        "Он видит открытые материалы, вопросы и твои ответы."
        if enabled
        else "Индивидуальный урок завершён. Трансляция действий учителю выключена."
    )
    await _safe_send(bot, student_chat_id, text)
