from aiogram import F, Router
from aiogram.filters import Command
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message

from app.bot import Application
from app.handlers.common import actor, callback_actor, show_main_menu
from app.services.privacy import delete_student_data

router = Router(name="privacy")


@router.message(Command("privacy"))
async def privacy(message: Message, app: Application) -> None:
    async with app.sessions() as session, session.begin():
        user = await actor(session, message)
    await message.answer(
        "Бот хранит Telegram ID и имя, учебные ответы и прогресс, расписание, темы уроков, "
        "домашние задания и проверки, отметки участников, ревизии и записи об оплате. "
        "Фото и файлы передаются через Telegram; на сервере сохраняются их идентификаторы.\n\n"
        "Ученик видит свои данные. Родитель видит только подключённых детей; расчёты доступны "
        "плательщику и учителю. Ключи ответов и личные заметки учителя ученикам и родителям "
        "не показываются. Учитель управляет доступом.\n\n"
        "Ученик может удалить свой профиль и связанную учебную историю командой /delete_me. "
        "Финансовый журнал семейного счёта остаётся у плательщика и учителя."
        if user
        else app.text("invite_required")
    )


@router.message(Command("delete_me"))
async def delete_me(message: Message, app: Application) -> None:
    async with app.sessions() as session, session.begin():
        user = await actor(session, message)
    if not user or user.role != "student":
        return
    keyboard = InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text=app.text("delete.confirm", user.selected_topic_id),
                    callback_data="del:yes",
                )
            ],
            [
                InlineKeyboardButton(
                    text=app.text("delete.cancel", user.selected_topic_id),
                    callback_data="del:no",
                )
            ],
        ]
    )
    await message.answer(app.text("delete.warning", user.selected_topic_id), reply_markup=keyboard)


@router.callback_query(F.data.startswith("del:"))
async def delete_confirmation(callback: CallbackQuery, app: Application) -> None:
    await callback.answer()
    if not callback.message or not callback.data:
        return
    if callback.data == "del:no":
        async with app.sessions() as session, session.begin():
            user = await callback_actor(session, callback)
        if user:
            await show_main_menu(callback.message, app, user.selected_topic_id, student_id=user.id)
        return
    async with app.sessions() as session, session.begin():
        user = await callback_actor(session, callback)
        if not user or user.role != "student":
            return
        topic_id = user.selected_topic_id
        await delete_student_data(session, user)
    await callback.message.answer(app.text("delete.done", topic_id))
