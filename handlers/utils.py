import html

from aiogram import F, Router
from aiogram.filters import Command
from aiogram.types import Message, User

# Роутер для простых служебных команд Telegram-бота
# (в main.py подключается через tg_dp.include_router(...))
router = Router()


def _describe_user(user: User, whose: str) -> str:
    """
    Текст с данными пользователя. Всё, что ввёл сам пользователь (имя,
    username), экранируется: бот работает с parse_mode="HTML", и символы
    < > & в имени иначе приводят к ошибке отправки.
    """
    username = f"@{user.username}" if user.username else "нет"
    return (
        f"{whose} user_id: {user.id}\n"
        f"{whose} username: {html.escape(username)}\n"
        f"{whose} ник: {html.escape(user.first_name or '')}\n"
    )


@router.message(F.text.lower() == "пинг")
async def cmd_ping(message: Message) -> None:
    """Проверка, что бот жив: на 'пинг' (в любом регистре) отвечает 'ПОНГ!'."""
    await message.reply("ПОНГ!")


@router.message(Command("user_info"))
async def cmd_user_info(message: Message) -> None:
    """
    /user_info — показывает user_id, username и имя.
    Если команду отправили ОТВЕТОМ на чьё-то сообщение — покажет данные
    того, кому отвечали. Иначе — данные самого отправителя команды.
    """
    reply = message.reply_to_message
    if reply and reply.from_user:
        # Отвечаем на саму команду (message.reply), а не на чужое сообщение
        await message.reply(_describe_user(reply.from_user, "Его"))
    elif message.from_user:
        await message.reply(_describe_user(message.from_user, "Твой"))


@router.message(F.text.lower() == "инфо")
async def cmd_info_user(message: Message) -> None:
    """Показывает всё, что Bot API знает об отправителе."""
    if message.from_user is None:
        return
    await message.reply(
        "Вот все что можно узнать о тебе через BotAPI: "
        f"{html.escape(str(message.from_user))}"
    )