from aiogram import F, Router
from aiogram.filters import CommandStart
from aiogram.filters.command import CommandObject
from aiogram.fsm.context import FSMContext
from aiogram.types import (
    Message,
)

from app.bot import Application
from app.services.users import create_student, get_user, touch_user

router = Router(name="start")


@router.message(CommandStart())
async def start(
    message: Message, command: CommandObject, app: Application, state: FSMContext | None = None
) -> None:
    if state:
        await state.clear()
    if message.chat.type != "private":
        await message.answer(app.text("private_only", app.settings.default_topic_id))
        return
    if message.from_user is None:
        return
    async with app.sessions() as session, session.begin():
        user = await get_user(session, message.from_user.id)
        if user and user.is_active:
            touch_user(
                user,
                message.chat.id,
                message.from_user.first_name,
                message.from_user.username,
            )
            from app.crm.ui import home

            user.study_mode = False
            await home(message, app, user)
            return
        if user and user.role != "student":
            await message.answer("Доступ отключён. Обратитесь к владельцу бота.")
            return
        argument = command.args or ""
        valid = argument.startswith("join_") and await app.invitations.validate(
            session, argument.removeprefix("join_")
        )
        if not valid:
            await message.answer(app.text("invite_required", app.settings.default_topic_id))
            return
        user = await create_student(
            session,
            telegram_user_id=message.from_user.id,
            telegram_chat_id=message.chat.id,
            first_name=message.from_user.first_name,
            username=message.from_user.username,
        )
    from app.crm.ui import home

    await home(message, app, user)


@router.message(F.chat.type != "private")
async def group_message(message: Message, app: Application) -> None:
    await message.answer(app.text("private_only", app.settings.default_topic_id))
