from __future__ import annotations

from pathlib import Path
from random import Random
from types import SimpleNamespace
from typing import cast
from unittest.mock import AsyncMock

import pytest
from aiogram.types import CallbackQuery, InlineKeyboardMarkup, Message
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.bot import Application
from app.content.loader import ContentCatalog
from app.database.models import PracticeSession, Question, StudentSettings, User
from app.handlers import (
    admin,
    daily,
    learning,
    menu,
    practice,
    privacy,
    progress,
    questions,
    settings,
)
from app.handlers import tests as test_handlers
from app.keyboards.common import TEACHER_MENU_LABEL
from app.services.invitations import InvitationService
from app.services.sessions import independent_question
from tests.test_integration import registry, seed_student
from tests.test_integration import settings as integration_settings


def fake_message(telegram_id: int, bot: AsyncMock | None = None) -> Message:
    bot = bot or AsyncMock()
    value = SimpleNamespace(
        message_id=1,
        from_user=SimpleNamespace(
            id=telegram_id,
            first_name="Student",
            username="student",
        ),
        chat=SimpleNamespace(id=telegram_id, type="private"),
        bot=bot,
        answer=AsyncMock(),
        answer_photo=AsyncMock(),
        answer_document=AsyncMock(),
        answer_audio=AsyncMock(),
        answer_video=AsyncMock(),
        answer_voice=AsyncMock(),
        answer_video_note=AsyncMock(),
        answer_animation=AsyncMock(),
        edit_reply_markup=AsyncMock(),
    )
    return cast(Message, value)


def fake_callback(
    message: Message, data: str, telegram_id: int, bot: AsyncMock | None = None
) -> CallbackQuery:
    bot = bot or cast(AsyncMock, message.bot)
    value = SimpleNamespace(
        from_user=SimpleNamespace(
            id=telegram_id,
            first_name="Student",
            username="student",
        ),
        message=message,
        data=data,
        bot=bot,
        answer=AsyncMock(),
    )
    return cast(CallbackQuery, value)


def make_app(
    maker: async_sessionmaker[AsyncSession],
    *,
    with_numeral: bool = False,
    with_algebra: bool = False,
    with_python: bool = False,
) -> Application:
    configured = integration_settings()
    return Application(
        configured,
        maker,
        registry(
            with_numeral=with_numeral,
            with_algebra=with_algebra,
            with_python=with_python,
        ),
        ContentCatalog(Path(__file__).parents[1] / "app" / "content" / "core" / "strings.yaml"),
        InvitationService(configured.bot_token, configured.bot_username),
    )


@pytest.mark.asyncio
async def test_student_menu_practice_question_and_daily_handlers(
    db_sessions: async_sessionmaker[AsyncSession],
) -> None:
    student = await seed_student(db_sessions)
    app = make_app(db_sessions)
    bot = AsyncMock()
    message = fake_message(student.telegram_user_id, bot)

    await menu.menu_command(message, app)
    await menu.help_command(message, app)
    await practice.practice_menu(message, app)
    await learning.learning_menu(message, app)
    await test_handlers.test_menu(message, app)
    await progress.progress(message, app)
    await settings.settings_menu(message, app)
    await privacy.privacy(message, app)
    assert cast(AsyncMock, message.answer).await_count >= 8
    rendered_messages = [
        call.args[0]
        for call in cast(AsyncMock, message.answer).await_args_list
        if call.args and isinstance(call.args[0], str)
    ]
    assert any("Мой учебный день" in text for text in rendered_messages)
    assert any("Мой прогресс" in text for text in rendered_messages)
    practice_call = next(
        call
        for call in cast(AsyncMock, message.answer).await_args_list
        if call.args and call.args[0] == "Выбери режим тренировки:"
    )
    practice_markup = practice_call.kwargs["reply_markup"]
    assert isinstance(practice_markup, InlineKeyboardMarkup)
    practice_labels = [row[0].text for row in practice_markup.inline_keyboard]
    assert "🚗 Задачи на движение — 6 вопросов" in practice_labels
    assert "📐 Площадь прямоугольника — 6 вопросов" in practice_labels
    assert any(
        isinstance(call.kwargs.get("reply_markup"), InlineKeyboardMarkup)
        and call.kwargs["reply_markup"].inline_keyboard[0][0].callback_data == "pm:weak"
        for call in cast(AsyncMock, message.answer).await_args_list
    )

    await practice.practice_callback(
        fake_callback(message, "m:practice", student.telegram_user_id, bot), app
    )
    await practice.choose_mode(
        fake_callback(message, "pm:movement", student.telegram_user_id, bot), app
    )
    async with db_sessions() as session:
        movement_session = await session.scalar(
            select(PracticeSession).where(
                PracticeSession.user_id == student.id,
                PracticeSession.status == "active",
            )
        )
        assert movement_session
        assert movement_session.mode_id == "movement"
        assert movement_session.planned_question_count == 6
    await practice.choose_mode(
        fake_callback(message, "pm:rectangle", student.telegram_user_id, bot), app
    )
    async with db_sessions() as session:
        rectangle_session = await session.scalar(
            select(PracticeSession).where(
                PracticeSession.user_id == student.id,
                PracticeSession.status == "active",
            )
        )
        assert rectangle_session
        assert rectangle_session.mode_id == "rectangle"
        assert rectangle_session.planned_question_count == 6
    await practice.choose_mode(
        fake_callback(message, "pm:table", student.telegram_user_id, bot), app
    )
    await practice.choose_practice_table(
        fake_callback(message, "pt:7", student.telegram_user_id, bot), app
    )
    assert cast(AsyncMock, message.answer).await_count >= 11
    assert any(
        "<b>A</b>" in call.args[0] and "Вопрос 1 из" in call.args[0]
        for call in cast(AsyncMock, message.answer).await_args_list
        if call.args and isinstance(call.args[0], str)
    )

    for _ in range(10):
        async with db_sessions() as session:
            stored = await session.scalar(
                select(User).where(User.telegram_user_id == student.telegram_user_id)
            )
            assert stored
            active = await session.scalar(
                select(PracticeSession).where(
                    PracticeSession.user_id == stored.id,
                    PracticeSession.status == "active",
                )
            )
            if not active:
                break
            question = await session.scalar(
                select(Question).where(
                    Question.session_id == active.id, Question.status == "pending"
                )
            )
            assert question
            correct_index = next(
                index
                for index, option in enumerate(question.options)
                if option["value"] == question.correct_answer
            )
        answer_callback = fake_callback(
            message,
            f"a:{question.public_id}:{correct_index}",
            student.telegram_user_id,
            bot,
        )
        await questions.answer(answer_callback, app)
        if active.answered_count + 1 < active.planned_question_count:
            await questions.next_answer(
                fake_callback(
                    message,
                    f"n:{question.public_id}",
                    student.telegram_user_id,
                    bot,
                ),
                app,
            )

    await daily.daily_task(message, app)
    await daily.daily_task(message, app)
    await daily.one_more(fake_callback(message, "daily:more", student.telegram_user_id, bot), app)
    await settings.settings_callback(
        fake_callback(message, "m:settings", student.telegram_user_id, bot), app
    )
    await settings.set_frequency(
        fake_callback(message, "sf:DAILY", student.telegram_user_id, bot), app
    )
    await settings.set_hour(fake_callback(message, "sh:17", student.telegram_user_id, bot), app)


@pytest.mark.asyncio
async def test_learning_test_privacy_and_admin_handlers(
    db_sessions: async_sessionmaker[AsyncSession],
) -> None:
    student = await seed_student(db_sessions)
    app = make_app(db_sessions)
    bot = AsyncMock()
    student_message = fake_message(student.telegram_user_id, bot)

    await learning.learning_unit(
        fake_callback(student_message, "lu:6", student.telegram_user_id, bot), app
    )
    await learning.learning_image(
        fake_callback(student_message, "li:6", student.telegram_user_id, bot), app
    )
    await learning.learning_division(
        fake_callback(student_message, "ld:6", student.telegram_user_id, bot), app
    )
    await learning.learning_practice(
        fake_callback(student_message, "lp:6", student.telegram_user_id, bot), app
    )
    await test_handlers.choose_test(
        fake_callback(student_message, "tm:division", student.telegram_user_id, bot), app
    )
    async with db_sessions() as session:
        active_test = await session.scalar(
            select(PracticeSession).where(
                PracticeSession.user_id == student.id,
                PracticeSession.session_kind == "test",
                PracticeSession.status == "active",
            )
        )
        assert active_test
    await test_handlers.abandon_test_ask(
        fake_callback(student_message, f"tx:{active_test.id}", student.telegram_user_id, bot),
        app,
    )
    await test_handlers.abandon_test_confirm(
        fake_callback(student_message, f"txc:{active_test.id}", student.telegram_user_id, bot),
        app,
    )

    configured = integration_settings()
    admin_message = fake_message(configured.admin_telegram_id, bot)
    await admin.admin_menu(admin_message, app)
    await admin.admin_menu_callback(
        fake_callback(admin_message, "ad:menu", configured.admin_telegram_id, bot), app
    )
    await admin.student_list(
        fake_callback(admin_message, "ad:students:0", configured.admin_telegram_id, bot), app
    )
    await admin.student_detail(
        fake_callback(admin_message, f"adstu:{student.id}", configured.admin_telegram_id, bot),
        app,
    )
    await admin.student_reminder_menu(
        fake_callback(admin_message, f"adsf:{student.id}", configured.admin_telegram_id, bot),
        app,
    )
    await admin.set_student_frequency(
        fake_callback(
            admin_message,
            f"adsfv:{student.id}:WEEKDAYS",
            configured.admin_telegram_id,
            bot,
        ),
        app,
    )
    await admin.set_student_hour(
        fake_callback(
            admin_message,
            f"adsh:{student.id}:16",
            configured.admin_telegram_id,
            bot,
        ),
        app,
    )
    await admin.group_progress(
        fake_callback(admin_message, "ad:group", configured.admin_telegram_id, bot), app
    )
    await admin.defaults_menu(
        fake_callback(admin_message, "ad:defaults", configured.admin_telegram_id, bot), app
    )
    await admin.set_default_frequency(
        fake_callback(admin_message, "adf:MWF", configured.admin_telegram_id, bot), app
    )
    await admin.set_default_hour(
        fake_callback(admin_message, "adh:18", configured.admin_telegram_id, bot), app
    )
    await admin.apply_defaults_ask(
        fake_callback(admin_message, "adapply:ask", configured.admin_telegram_id, bot), app
    )
    await admin.apply_defaults(
        fake_callback(admin_message, "adapply:yes", configured.admin_telegram_id, bot), app
    )
    await admin.invite_menu(
        fake_callback(admin_message, "ad:invite", configured.admin_telegram_id, bot), app
    )
    await admin.invite_ask(
        fake_callback(admin_message, "adi:ask", configured.admin_telegram_id, bot), app
    )
    await admin.invite_rotate(
        fake_callback(admin_message, "adi:yes", configured.admin_telegram_id, bot), app
    )

    await privacy.delete_me(student_message, app)
    await privacy.delete_confirmation(
        fake_callback(student_message, "del:no", student.telegram_user_id, bot), app
    )
    await privacy.delete_confirmation(
        fake_callback(student_message, "del:yes", student.telegram_user_id, bot), app
    )
    async with db_sessions() as session:
        assert await session.get(User, student.id) is None


@pytest.mark.asyncio
async def test_numeral_student_pad_hint_menus_and_admin_assignment(
    db_sessions: async_sessionmaker[AsyncSession],
) -> None:
    student = await seed_student(db_sessions, telegram_id=303)
    app = make_app(db_sessions, with_numeral=True)
    bot = AsyncMock()
    message = fake_message(student.telegram_user_id, bot)
    async with db_sessions() as session, session.begin():
        stored = await session.get(User, student.id)
        assert stored
        stored.selected_topic_id = "numeral_systems"

    await menu.menu_command(message, app)
    await practice.practice_menu(message, app)
    await learning.learning_menu(message, app)
    await test_handlers.test_menu(message, app)
    assert cast(AsyncMock, message.answer).await_count == 4
    menu_markup = cast(AsyncMock, message.answer).await_args_list[0].kwargs["reply_markup"]
    assert menu_markup.keyboard[0][0].text == "Мои ближайшие задания"
    practice_markup = cast(AsyncMock, message.answer).await_args_list[1].kwargs["reply_markup"]
    tier_labels = [row[0].text for row in practice_markup.inline_keyboard[:3]]
    assert tier_labels == [
        "🌱 Tier 1 — Foundations (5)",
        "🧩 Tier 2 — Guided grouping (6)",
        "🏔 Tier 3 — Full curriculum (8)",
    ]
    await learning.learning_unit(fake_callback(message, "lu:7", student.telegram_user_id, bot), app)
    await learning.learning_image(
        fake_callback(message, "li:7", student.telegram_user_id, bot), app
    )

    topic = app.registry.get("numeral_systems")
    generated = topic.generate_question("hexadecimal:dec_to_hex", "direct_conversion", Random(9))
    async with db_sessions() as session, session.begin():
        question = independent_question(generated, student.id)
        session.add(question)
        await session.flush()
        public_id = question.public_id
    await questions.show_hint(
        fake_callback(message, f"h:{public_id}", student.telegram_user_id, bot), app
    )
    await questions.numeral_pad(
        fake_callback(
            message,
            f"p:{public_id}:{generated.correct_answer['value']}:s",
            student.telegram_user_id,
            bot,
        ),
        app,
    )
    async with db_sessions() as session:
        answered = await session.scalar(select(Question).where(Question.public_id == public_id))
        assert answered and answered.status == "answered"
        assert answered.prompt_payload["hint_count"] == 1

    configured = integration_settings()
    admin_message = fake_message(configured.admin_telegram_id, bot)
    await admin.student_topic_menu(
        fake_callback(
            admin_message,
            f"adta:{student.id}",
            configured.admin_telegram_id,
            bot,
        ),
        app,
    )
    await admin.set_student_topic(
        fake_callback(
            admin_message,
            f"adtv:{student.id}:0",
            configured.admin_telegram_id,
            bot,
        ),
        app,
    )
    async with db_sessions() as session:
        reassigned = await session.get(User, student.id)
        assert reassigned and reassigned.selected_topic_id == "times_tables"


@pytest.mark.asyncio
async def test_russian_algebra_theory_reply_button_opens_all_units(
    db_sessions: async_sessionmaker[AsyncSession],
) -> None:
    student = await seed_student(db_sessions, telegram_id=305)
    app = make_app(db_sessions, with_algebra=True)
    bot = AsyncMock()
    message = fake_message(student.telegram_user_id, bot)
    async with db_sessions() as session, session.begin():
        stored = await session.get(User, student.id)
        assert stored
        stored.selected_topic_id = "algebraic_expressions"

    assert "📚 Теория" in learning.LEARNING_MENU_LABELS
    await menu.menu_command(message, app)
    main_markup = cast(AsyncMock, message.answer).await_args_list[0].kwargs["reply_markup"]
    assert main_markup.keyboard[0][0].text == "Мои ближайшие задания"

    await learning.learning_menu(message, app)
    theory_call = cast(AsyncMock, message.answer).await_args_list[1]
    assert theory_call.args[0] == "Изучай темы по порядку или вернись к нужной:"
    theory_markup = theory_call.kwargs["reply_markup"]
    assert isinstance(theory_markup, InlineKeyboardMarkup)
    assert len(theory_markup.inline_keyboard) == 16
    assert all(len(row) == 1 for row in theory_markup.inline_keyboard)
    assert [row[0].callback_data for row in theory_markup.inline_keyboard[:15]] == [
        f"lu:{index}" for index in range(15)
    ]

    await learning.learning_unit(fake_callback(message, "lu:0", student.telegram_user_id, bot), app)
    learning_response = cast(AsyncMock, message.answer).await_args
    assert learning_response is not None
    assert "Из чего состоит выражение" in learning_response.args[0]


@pytest.mark.asyncio
async def test_teacher_can_assign_python_to_self_and_practice_without_losing_admin_role(
    db_sessions: async_sessionmaker[AsyncSession],
) -> None:
    await seed_student(db_sessions, telegram_id=410)
    app = make_app(db_sessions, with_python=True)
    telegram_id = integration_settings().admin_telegram_id
    bot = AsyncMock()
    message = fake_message(telegram_id, bot)

    await admin.self_topic_menu(fake_callback(message, "ad:self", telegram_id, bot), app)
    self_menu_response = cast(AsyncMock, message.answer).await_args
    assert self_menu_response is not None
    chooser = self_menu_response.kwargs["reply_markup"]
    assert chooser.inline_keyboard[1][0].callback_data == "adself:1"

    await admin.choose_self_topic(fake_callback(message, "adself:1", telegram_id, bot), app)
    async with db_sessions() as session:
        own_user = await session.scalar(select(User).where(User.telegram_user_id == telegram_id))
        assert own_user and own_user.role == "admin"
        assert own_user.study_mode and own_user.selected_topic_id == "python_foundations"
        own_id = own_user.id
        own_settings = await session.get(StudentSettings, own_id)
        assert own_settings is not None
        assert not own_settings.reminders_enabled
    own_menu_response = cast(AsyncMock, message.answer).await_args
    assert own_menu_response is not None
    own_menu = own_menu_response.kwargs["reply_markup"]
    assert own_menu.keyboard[-1][0].text == TEACHER_MENU_LABEL

    cast(SimpleNamespace, message).text = "▶️ Практика Python"
    await menu.unexpected_text(message, app)
    practice_response = cast(AsyncMock, message.answer).await_args
    assert practice_response is not None
    assert practice_response.args[0] == app.text("practice.title", "python_foundations")
    await practice.choose_mode(fake_callback(message, "pm:diagnostic", telegram_id, bot), app)
    async with db_sessions() as session:
        own_question = await session.scalar(
            select(Question).where(Question.user_id == own_id, Question.status == "pending")
        )
        assert own_question and own_question.topic_id == "python_foundations"

    await admin.admin_menu(message, app)
    async with db_sessions() as session:
        own_user = await session.get(User, own_id)
        assert own_user and own_user.role == "admin" and not own_user.study_mode
        assert own_user.selected_topic_id == "python_foundations"


@pytest.mark.asyncio
async def test_python_catalog_opens_late_tasks_for_student_without_unlocks(
    db_sessions: async_sessionmaker[AsyncSession],
) -> None:
    student = await seed_student(db_sessions, telegram_id=411)
    async with db_sessions() as session, session.begin():
        own_user = await session.get(User, student.id)
        assert own_user is not None
        own_user.selected_topic_id = "python_foundations"
    app = make_app(db_sessions, with_python=True)
    bot = AsyncMock()
    message = fake_message(student.telegram_user_id, bot)

    await practice.show_practice(message, app, "python_foundations")
    menu_call = cast(AsyncMock, message.answer).await_args
    assert menu_call is not None
    menu_markup = menu_call.kwargs["reply_markup"]
    assert any(
        button.callback_data == "pc:0" for row in menu_markup.inline_keyboard for button in row
    )
    await practice.catalog_page(fake_callback(message, "pc:6", student.telegram_user_id, bot), app)
    await practice.catalog_skill(
        fake_callback(message, "ps:52", student.telegram_user_id, bot), app
    )
    skill_call = cast(AsyncMock, message.answer).await_args
    assert skill_call is not None
    skill_markup = skill_call.kwargs["reply_markup"]
    assert {row[0].callback_data for row in skill_markup.inline_keyboard[:3]} == {
        "pq:52:recognize",
        "pq:52:predict",
        "pq:52:apply",
    }
    await practice.catalog_question(
        fake_callback(message, "pq:52:apply", student.telegram_user_id, bot), app
    )
    async with db_sessions() as session:
        question = await session.scalar(
            select(Question).where(Question.user_id == student.id, Question.status == "pending")
        )
        assert question is not None
        assert question.skill_key == "GAME.CRITICAL_COUNTER"
        assert question.question_type == "apply"
