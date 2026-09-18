from aiogram import Router, F
from aiogram.types import Message
from aiogram.filters import Command

# Роутер для простых служебных команд Telegram-бота
# (в main.py подключается через tg_dp.include_router(...))
router = Router()


@router.message(F.text.lower() == "пинг")
async def cmd_ping(message: Message):
    """Проверка, что бот жив: на сообщение 'пинг' (в любом регистре) отвечает 'ПОНГ!'."""
    await message.reply("ПОНГ!")


@router.message(Command("user_info"))
async def cmd_user_info(message: Message):
    """
    /user_info — показывает user_id, username и имя.
    Если команду отправили ОТВЕТОМ на чьё-то сообщение — покажет данные того,
    кому отвечали. Если просто написали команду без ответа — покажет данные
    самого отправителя команды.
    """
    if message.reply_to_message and message.reply_to_message.from_user:
        # Команда отправлена ответом на чьё-то сообщение — берём данные из него
        target_user = message.reply_to_message.from_user

        username = target_user.username
        if username is None:
            username = ""

        # ВАЖНО: message.reply_to_message — это объект Message (то сообщение,
        # на которое ответили), а не метод! Вызывать его как функцию нельзя —
        # именно из-за этого была ошибка "'Message' object is not callable".
        # Чтобы ответить, нужно звать message.reply(...) — он отвечает
        # в чате на ТЕКУЩЕЕ сообщение, то есть на саму команду /user_info.
        await message.reply_to_message.reply(
            f"Его user_id: {target_user.id}\n"
            f"Его username: @{username}\n"
            f"Его ник: {target_user.first_name}\n"
        )
    else:
        # Ответа нет — значит спрашивают про самого себя
        username = message.from_user.username
        if username is None:
            username = ""

        await message.reply(
            f"Твой user_id: {message.from_user.id}\n"
            f"Твой username: @{username}\n"
            f"Твой ник: {message.from_user.first_name}\n"
        )

@router.message(F.text.lower() == "инфо")
async def cmd_info_user(message: Message):
    await message.reply(f"Вот все что можно узнать о тебе через BotAPI: {message.from_user}")