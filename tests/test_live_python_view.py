from __future__ import annotations

from html import escape
from html.parser import HTMLParser
from pathlib import Path
from typing import Any, cast
from unittest.mock import AsyncMock

import pytest

from app.bot import Application
from app.content.loader import ContentCatalog
from app.database.models import StudentSettings, User
from app.handlers import admin, learning
from app.handlers.common import send_question
from app.services.invitations import InvitationService
from app.services.sessions import next_question, start_session
from app.services.telegram_html import html_chunks
from tests.test_handlers import fake_callback, fake_message
from tests.test_integration import registry, seed_student, settings


class VisibleHTML(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.tags: list[str] = []
        self.text: list[str] = []

    def handle_starttag(self, tag: str, attrs: Any) -> None:
        self.tags.append(tag)

    def handle_endtag(self, tag: str) -> None:
        assert self.tags.pop() == tag

    def handle_data(self, data: str) -> None:
        self.text.append(data)


def test_html_chunks_preserve_long_code_and_entities_without_raw_markup_or_lost_indent() -> None:
    code = 'if x < 10:\n    print("🔎 & проверка")\n' * 350
    html = '<b>Программа</b>\n<pre><code class="language-python">' + escape(code) + "</code></pre>"
    chunks = html_chunks(html)
    assert len(chunks) > 1
    decoded = []
    for chunk in chunks:
        assert len(chunk.encode("utf-16-le")) // 2 <= 3700
        parser = VisibleHTML()
        parser.feed(chunk)
        parser.close()
        assert not parser.tags
        decoded.extend(parser.text)
    assert "".join(decoded) == "Программа\n" + code


@pytest.mark.asyncio
async def test_live_python_theory_question_and_reconnection_use_student_html_and_button_labels(
    db_sessions: Any,
) -> None:
    student = await seed_student(db_sessions, telegram_id=913)
    config = settings().model_copy(update={"enabled_topic_ids": "times_tables,python_foundations"})
    reg = registry(with_python=True)
    app = Application(
        config,
        db_sessions,
        reg,
        ContentCatalog(Path(__file__).parents[1] / "app/content/core/strings.yaml"),
        InvitationService(config.bot_token, config.bot_username),
    )
    async with db_sessions() as session, session.begin():
        user = await session.get(User, student.id)
        assert user
        user.selected_topic_id = "python_foundations"
        st = await session.get(StudentSettings, student.id)
        assert st
        st.live_lesson_enabled = True
    bot = AsyncMock()
    message = fake_message(student.telegram_user_id, bot)
    await learning.learning_unit(fake_callback(message, "lu:0", student.telegram_user_id, bot), app)
    student_html = cast(Any, message.answer).await_args.args[0]
    teacher = "".join(
        c.kwargs["text"]
        for c in bot.send_message.await_args_list
        if c.kwargs["chat_id"] == config.admin_telegram_id
    )
    assert student_html in teacher and '<pre><code class="language-python">' in teacher
    assert "&lt;pre" not in teacher and "[" in teacher
    assert all(c.kwargs.get("parse_mode") == "HTML" for c in bot.send_message.await_args_list)
    async with db_sessions() as session, session.begin():
        user = await session.get(User, student.id)
        assert user
        practice = await start_session(session, reg, user, "predict_output", "practice")
        question = await next_question(session, reg, practice)
        assert question
        st = await session.get(StudentSettings, student.id)
        assert st
        st.live_lesson_enabled = False
    bot.send_message.reset_mock()
    cast(AsyncMock, message.answer).reset_mock()
    await send_question(bot, message, app, question, practice)
    shown = cast(Any, message.answer).await_args.args[0]
    async with db_sessions() as session:
        st = await session.get(StudentSettings, student.id)
        assert st
        assert st.live_context["body"] == shown and st.live_context["body_format"] == "html"
    bot.send_message.assert_not_awaited()
    teacher_message = fake_message(config.admin_telegram_id, bot)
    await admin.toggle_live_lesson(
        fake_callback(teacher_message, f"adlive:{student.id}", config.admin_telegram_id, bot), app
    )
    replay = "".join(
        c.kwargs["text"]
        for c in bot.send_message.await_args_list
        if c.kwargs["chat_id"] == config.admin_telegram_id
    )
    assert shown in replay and "[A]" in replay and "[B]" in replay
    assert "&lt;pre" not in replay
    assert all(
        "reply_markup" not in c.kwargs
        for c in bot.send_message.await_args_list
        if c.kwargs["chat_id"] == config.admin_telegram_id
    )
