import html
import logging
from datetime import datetime
from zoneinfo import ZoneInfo

from aiogram import Bot, Router
from aiogram.filters import Command, StateFilter
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import Message
from sqlalchemy import select

from config import ADMINS, TG_GROUP_ID, TG_THEME_ID, TIMEZONE
from database import Homework, Session

logger = logging.getLogger(__name__)

router = Router()

# Формат, в котором пользователь вводит дату сдачи ДЗ
DATE_FORMAT = "%d.%m.%Y"
DATE_HINT = "ДД.ММ.ГГГГ, например 07.09.2026"

CAPTION_LIMIT = 1024    # лимит Telegram на подпись к медиа
HW_TEXT_LIMIT = 3500    # обрезаем текст ДЗ, чтобы влезть в 4096 символов

# тип вложения -> (метод бота, имя аргумента с файлом)
MEDIA_SENDERS = {
    "photo": ("send_photo", "photo"),
    "video": ("send_video", "video"),
    "voice": ("send_voice", "voice"),
    "audio": ("send_audio", "audio"),
    "document": ("send_document", "document"),
}

HELP_TEXT = (
    "<b>Команды для работы с домашними заданиями:</b>\n\n"
    "/hw — эта подсказка\n"
    "/hw_view {id} — показать ДЗ по его id\n"
    "/hw_view_all — показать вообще все ДЗ из базы\n"
    "/hw_add — добавить новое ДЗ (пошагово спрошу предмет, затем текст "
    "с вложением одним сообщением, и дату сдачи) [только админы]\n"
    "/hw_active {id} true/false — включить/выключить (сдано) ДЗ "
    "[только админы]\n"
    "/hw_send {id} — принудительно отправить ДЗ в группу [только админы]\n"
    "/cancel — отменить текущее добавление ДЗ\n\n"
    f"Формат даты для /hw_add: {DATE_HINT}"
)


def is_admin(user_id: int) -> bool:
    """Проверка, что пользователь есть в списке администраторов."""
    return user_id in ADMINS


def message_is_from_admin(message: Message) -> bool:
    """То же, но по сообщению (у from_user может быть None)."""
    return message.from_user is not None and is_admin(message.from_user.id)


def thread_id_of(message: Message) -> int | None:
    """
    id темы, только если сообщение действительно написано в теме форума.
    В обычных супергруппах message_thread_id тоже бывает заполнен (у
    ответов), но отправка в такой "тред" даёт ошибку thread not found.
    """
    return message.message_thread_id if message.is_topic_message else None


def format_homework_full(hw: Homework) -> str:
    """Полная карточка ДЗ — для /hw_view и рассылки."""
    status = "✅ активно" if hw.is_active else "❌ сдано / архив"
    due = hw.due_date.strftime(DATE_FORMAT) if hw.due_date else "не указана"

    body = hw.text or "-"
    if len(body) > HW_TEXT_LIMIT:
        body = body[:HW_TEXT_LIMIT] + "…"

    # Текст и предмет вводят пользователи — экранируем для HTML
    return (
        f"<b>Домашнее задание #{hw.id}</b>\n"
        f"Предмет: {html.escape(hw.subject)}\n"
        f"Задание: {html.escape(body)}\n"
        f"Сдать до: {due}\n"
        f"Статус: {status}"
    )


def format_homework_short(hw: Homework) -> str:
    """Короткая строка для /hw_view_all — чтобы не заспамить список."""
    status_emoji = "✅" if hw.is_active else "❌"
    due = hw.due_date.strftime(DATE_FORMAT) if hw.due_date else "—"
    return (
        f"{status_emoji} <b>#{hw.id}</b> | "
        f"{html.escape(hw.subject)} | до {due}"
    )


async def deliver_homework(
    bot: Bot,
    hw: Homework,
    chat_id: int,
    message_thread_id: int | None = None,
) -> None:
    """
    Единая точка отправки ДЗ в Telegram (текст + вложение, если есть).
    Используется и в /hw_send, и в /hw_view, и в фоновой рассылке, чтобы
    логика отправки не дублировалась.
    """
    text = format_homework_full(hw)
    target = {"chat_id": chat_id, "message_thread_id": message_thread_id}

    sender = MEDIA_SENDERS.get(hw.media_type) if hw.media_id else None
    if sender:
        method_name, arg_name = sender
        # Подпись к медиа ограничена 1024 символами: если карточка не
        # влезает, отправляем вложение без подписи, а текст — отдельно.
        caption_fits = len(text) <= CAPTION_LIMIT
        try:
            await getattr(bot, method_name)(
                **target,
                **{arg_name: hw.media_id},
                caption=text if caption_fits else None,
            )
        except Exception as e:
            # Если file_id протух или Telegram не смог его отдать — не
            # молчим, а отправляем хотя бы текст, чтобы ДЗ не потерялось.
            logger.error("Не удалось отправить вложение к ДЗ #%s: %s",
                         hw.id, e)
        else:
            if not caption_fits:
                await bot.send_message(**target, text=text)
            return

    # Вложения нет (или его отправка не удалась) — просто текст
    await bot.send_message(**target, text=text)


# ---------------------------------------------------------------------------
# /hw — подсказка по командам
# ---------------------------------------------------------------------------
@router.message(Command("hw"))
async def cmd_hw_help(message: Message) -> None:
    await message.reply(HELP_TEXT)


# ---------------------------------------------------------------------------
# /hw_view {id} — одно ДЗ по id
# ---------------------------------------------------------------------------
@router.message(Command("hw_view"))
async def cmd_hw_view(message: Message) -> None:
    args = (message.text or "").split(maxsplit=1)
    if len(args) < 2 or not args[1].strip().isdigit():
        await message.reply(
            "⚠️ Использование: /hw_view {id}, например: /hw_view 3"
        )
        return

    hw_id = int(args[1].strip())

    async with Session() as session:
        hw = await session.get(Homework, hw_id)

    if not hw:
        await message.reply(f"ДЗ с id {hw_id} не найдено.")
        return

    # Отправляем карточку ДЗ (с вложением, если есть) туда, откуда пришла
    # команда
    await deliver_homework(
        message.bot,
        hw,
        chat_id=message.chat.id,
        message_thread_id=thread_id_of(message),
    )


# ---------------------------------------------------------------------------
# /hw_view_all — все ДЗ разом (короткий список)
# ---------------------------------------------------------------------------
@router.message(Command("hw_view_all"))
async def cmd_hw_view_all(message: Message) -> None:
    async with Session() as session:
        result = await session.execute(
            select(Homework).order_by(Homework.due_date.asc())
        )
        all_hw = result.scalars().all()

    if not all_hw:
        await message.reply("В базе пока нет ни одного ДЗ.")
        return

    # Telegram режет сообщения примерно на 4096 символов —
    # заранее делим список на пачки
    max_chunk_len = 3500
    header = "<b>Список всех ДЗ:</b>\n\n"
    chunks: list[str] = []
    current = header

    for hw in all_hw:
        line = format_homework_short(hw) + "\n"
        # `current != ""` — чтобы не отправить пустую пачку
        if current and len(current) + len(line) > max_chunk_len:
            chunks.append(current)
            current = ""
        current += line

    if current:
        chunks.append(current)

    for chunk in chunks:
        await message.answer(chunk)


# ---------------------------------------------------------------------------
# /hw_add — добавление ДЗ через FSM (пошаговый диалог)
# ---------------------------------------------------------------------------
class AddHomeworkStates(StatesGroup):
    waiting_subject = State()
    # текст ДЗ и вложение (если есть) — одним сообщением
    waiting_text_and_media = State()
    waiting_date = State()


@router.message(Command("cancel"), StateFilter("*"))
async def cmd_cancel(message: Message, state: FSMContext) -> None:
    """Отмена текущего диалога добавления ДЗ (в любом состоянии FSM)."""
    current_state = await state.get_state()
    if current_state is None:
        # пользователь не в процессе диалога — отменять нечего
        return
    await state.clear()
    await message.answer("Действие отменено ❌")


@router.message(Command("hw_add"))
async def cmd_hw_add_start(message: Message, state: FSMContext) -> None:
    if not message_is_from_admin(message):
        await message.reply("⛔ Эта команда доступна только администраторам.")
        return

    await state.set_state(AddHomeworkStates.waiting_subject)
    await message.answer(
        "Добавляем новое ДЗ 📚\n\nПо какому предмету задано ДЗ?\n\n"
        "(в любой момент можно отменить через /cancel)"
    )


@router.message(AddHomeworkStates.waiting_subject)
async def hw_add_subject(message: Message, state: FSMContext) -> None:
    if not message.text:
        await message.reply("Введи название предмета текстом, пожалуйста.")
        return

    await state.update_data(subject=message.text.strip())
    await state.set_state(AddHomeworkStates.waiting_text_and_media)
    await message.answer(
        "Что нужно сделать? Пришли текст задания.\n\n"
        "Если к ДЗ нужно приложить фото/видео/файл/аудио/голосовое — "
        "отправь его этим же сообщением, а текст задания укажи как подпись "
        "к нему (у голосовых подпись не нужна)."
    )


@router.message(AddHomeworkStates.waiting_text_and_media)
async def hw_add_text_and_media(message: Message, state: FSMContext) -> None:
    """
    Текст ДЗ и вложение приходят одним сообщением:
    - если вложения нет — текст задания берём из message.text;
    - если вложение есть — текст задания это подпись (message.caption),
      а id и тип вложения запоминаем для повторной отправки.
    """
    media_id = None
    media_type = None

    if message.photo:
        # у фото несколько размеров, берём последний (лучшее качество)
        media_id = message.photo[-1].file_id
        media_type = "photo"
    elif message.video:
        media_id = message.video.file_id
        media_type = "video"
    elif message.voice:
        media_id = message.voice.file_id
        media_type = "voice"
    elif message.audio:
        # file_id аудио нельзя отправить как voice — храним как audio
        media_id = message.audio.file_id
        media_type = "audio"
    elif message.document:
        media_id = message.document.file_id
        media_type = "document"

    # текст задания: при наличии вложения — подпись к нему, иначе текст
    homework_text = message.caption if media_id else message.text
    homework_text = homework_text.strip() if homework_text else ""

    # У голосовых сообщений в Telegram не бывает подписи, поэтому для них
    # пустой текст допустим.
    if not homework_text and media_type != "voice":
        if media_id:
            await message.reply(
                "К вложению нужна подпись с текстом задания. "
                "Пришли его ещё раз, но уже с подписью."
            )
        else:
            await message.reply(
                "Опиши задание текстом (или пришли вложение с подписью), "
                "пожалуйста."
            )
        return

    await state.update_data(
        text=homework_text, media_id=media_id, media_type=media_type
    )
    await state.set_state(AddHomeworkStates.waiting_date)
    await message.answer(
        f"До какой даты нужно сдать ДЗ?\nФормат: {DATE_HINT}"
    )


@router.message(AddHomeworkStates.waiting_date)
async def hw_add_date(message: Message, state: FSMContext) -> None:
    raw_date = (message.text or "").strip()
    try:
        due_date = datetime.strptime(raw_date, DATE_FORMAT)
    except ValueError:
        await message.reply(
            f"Не могу разобрать дату 😕 Пришли её в формате {DATE_HINT}"
        )
        return

    # Дату в прошлом отклоняем: по ней ДЗ никогда не попадёт в рассылку
    # (чаще всего это опечатка в годе)
    today = datetime.now(ZoneInfo(TIMEZONE)).date()
    if due_date.date() < today:
        await message.reply(
            "Эта дата уже прошла 😕 Пришли дату сдачи не раньше сегодняшней."
        )
        return

    data = await state.get_data()

    async with Session() as session:
        hw = Homework(
            subject=data["subject"],
            text=data["text"],
            due_date=due_date,
            media_id=data.get("media_id"),
            media_type=data.get("media_type"),
            is_active=True,
        )
        session.add(hw)
        await session.commit()
        # чтобы получить сгенерированный id до закрытия сессии
        await session.refresh(hw)
        hw_id = hw.id

    await state.clear()
    await message.answer(
        f"✅ ДЗ #{hw_id} по предмету «{html.escape(data['subject'])}» "
        "успешно добавлено!\n"
        "Напомню о нём в чате за день до срока сдачи."
    )


# ---------------------------------------------------------------------------
# /hw_active {id} true/false — включить/выключить ДЗ вручную (только админы)
# ---------------------------------------------------------------------------
@router.message(Command("hw_active"))
async def cmd_hw_active(message: Message) -> None:
    if not message_is_from_admin(message):
        await message.reply("⛔ Эта команда доступна только администраторам.")
        return

    args = (message.text or "").split()
    if (
        len(args) != 3
        or not args[1].isdigit()
        or args[2].lower() not in ("true", "false")
    ):
        await message.reply(
            "⚠️ Использование: /hw_active {id} true/false\n"
            "Например: /hw_active 5 false"
        )
        return

    hw_id = int(args[1])
    new_value = args[2].lower() == "true"

    async with Session() as session:
        hw = await session.get(Homework, hw_id)
        if not hw:
            await message.reply(f"ДЗ с id {hw_id} не найдено.")
            return
        hw.is_active = new_value
        await session.commit()

    status_text = "активно ✅" if new_value else "сдано / архив ❌"
    await message.answer(f"Статус ДЗ #{hw_id} изменён на: {status_text}")


# ---------------------------------------------------------------------------
# /hw_send {id} — принудительно отправить ДЗ в группу (только админы)
# ---------------------------------------------------------------------------
@router.message(Command("hw_send"))
async def cmd_hw_send(message: Message) -> None:
    # Раньше проверки прав здесь не было, хотя команда админская
    if not message_is_from_admin(message):
        await message.reply("⛔ Эта команда доступна только администраторам.")
        return

    args = (message.text or "").split()
    if len(args) != 2 or not args[1].isdigit():
        await message.reply("⚠️ Использование: /hw_send {id}")
        return

    hw_id = int(args[1])

    async with Session() as session:
        hw = await session.get(Homework, hw_id)

    if not hw:
        await message.reply(f"ДЗ с id {hw_id} не найдено.")
        return

    await deliver_homework(
        message.bot, hw, chat_id=TG_GROUP_ID, message_thread_id=TG_THEME_ID
    )
    await message.reply(f"✅ ДЗ #{hw_id} отправлено в группу.")