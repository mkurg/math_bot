from typing import cast

from aiogram import F, Router
from aiogram.filters import Command
from aiogram.types import CallbackQuery, Message

from app.bot import Application
from app.handlers.common import actor, callback_actor, show_main_menu
from app.keyboards.common import TEACHER_MENU_LABEL, main_menu_action

router = Router(name="menu")


@router.message(Command("menu"))
async def menu_command(message: Message, app: Application) -> None:
    async with app.sessions() as session, session.begin():
        user = await actor(session, message)
    if user:
        from app.crm.ui import home

        await home(message, app, user)
    else:
        await message.answer(app.text("invite_required", app.settings.default_topic_id))


@router.callback_query(F.data == "m:menu")
async def menu_callback(callback: CallbackQuery, app: Application) -> None:
    await callback.answer()
    if callback.message:
        async with app.sessions() as session, session.begin():
            user = await callback_actor(session, callback)
        if user:
            if not user.can_study:
                from app.crm.ui import home

                await home(cast(Message, callback.message), app, user)
                return
            await show_main_menu(
                callback.message,
                app,
                user.selected_topic_id,
                student_id=user.id,
                teacher_mode=user.role == "admin",
            )


@router.message(Command("help"))
async def help_command(message: Message, app: Application) -> None:
    async with app.sessions() as session, session.begin():
        user = await actor(session, message)
    await message.answer(
        "/menu — главное меню\n/schedule — выбрать ребёнка и открыть неделю\n"
        "/next — занятия сегодня\n/homework — актуальные домашние задания\n"
        "/subjects — предметы и учебные модули\n/cancel — отменить ввод\n"
        "/admin — инструменты учителя"
        if user
        else app.text("invite_required")
    )


@router.message(F.text)
async def unexpected_text(message: Message, app: Application) -> None:
    async with app.sessions() as session, session.begin():
        user = await actor(session, message)
    if not user:
        await message.answer(app.text("invite_required", app.settings.default_topic_id))
        return
    if user.role == "admin" and message.text == TEACHER_MENU_LABEL:
        from app.handlers.admin import admin_menu

        await admin_menu(message, app)
        return
    if not user.can_study:
        from app.crm.ui import home

        await home(message, app, user)
        return
    action = main_menu_action(app.registry.get(user.selected_topic_id), message.text or "")
    if action == "practice":
        from app.handlers.practice import show_practice

        await show_practice(message, app, user.selected_topic_id, user.id)
        return
    if action == "learn":
        from app.handlers.learning import show_learning

        await show_learning(message, app, user.selected_topic_id, user.id)
        return
    if action == "tests":
        from app.handlers.tests import show_tests

        await show_tests(message, app, user.selected_topic_id, user.id)
        return
    if action == "daily":
        from app.handlers.daily import daily_task

        await daily_task(message, app)
        return
    if action == "progress":
        from app.handlers.progress import progress

        await progress(message, app)
        return
    if action == "settings":
        from app.handlers.settings import settings_menu

        await settings_menu(message, app)
        return
    from app.crm.ui import home

    await home(message, app, user)
