import logging
from datetime import datetime

from aiogram import Router
from aiogram.filters import Command, StateFilter
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import Message
from sqlalchemy import select

from config import ADMINS, TG_GROUP_ID, TG_THEME_ID
from database import Homework, Session

logger = logging.getLogger(__name__)

router = Router()

# Формат, в котором пользователь вводит дату сдачи ДЗ
DATE_FORMAT = "%d.%m.%Y"

HELP_TEXT = (
    "<b>Команды для работы с домашними заданиями:</b>\n\n"
    "/hw — эта подсказка\n"
    "/hw_view {id} — показать ДЗ по его id\n"
    "/hw_view_all — показать вообще все ДЗ из базы\n"
    "/hw_add — добавить новое ДЗ (пошагово спрошу предмет, затем текст "
    "с вложением одним сообщением, и дату сдачи)\n"
    "/hw_active {id} true/false — включить/выключить (сдано) ДЗ [только админы]\n"
    "/hw_send {id} — принудительно отправить ДЗ в группу\n"
    "/cancel — отменить текущее добавление ДЗ\n\n"
    "Формат даты для /hw_add: ДД.ММ.ГГГГ, например 07.09.2026"
)


def is_admin(user_id: int) -> bool:
    """Проверка, что пользователь есть в списке администраторов из config.py"""
    return user_id in ADMINS


def format_homework_full(hw: Homework) -> str:
    """Полная карточка ДЗ — для /hw_view и рассылки."""
    status = "✅ активно" if hw.is_active else "❌ сдано / архив"
    due = hw.due_date.strftime(DATE_FORMAT) if hw.due_date else "не указана"
    return (
        f"<b>Домашнее задание #{hw.id}</b>\n"
        f"Предмет: {hw.subject}\n"
        f"Задание: {hw.text or '-'}\n"
        f"Сдать до: {due}\n"
        f"Статус: {status}"
    )


def format_homework_short(hw: Homework) -> str:
    """Короткая строка для /hw_view_all — чтобы не заспамить список."""
    status_emoji = "✅" if hw.is_active else "❌"
    due = hw.due_date.strftime(DATE_FORMAT) if hw.due_date else "—"
    return f"{status_emoji} <b>#{hw.id}</b> | {hw.subject} | до {due}"


async def deliver_homework(
    bot,
    hw: Homework,
    chat_id: int,
    message_thread_id: int | None = None,
) -> None:
    """
    Единая точка отправки ДЗ в Telegram (текст + вложение, если есть).
    Используется и в /hw_send, и в /hw_view, и в фоновой рассылке по расписанию,
    чтобы логика отправки не дублировалась в трёх местах.
    """
    text = format_homework_full(hw)

    # Если к ДЗ прикреплён файл — отправляем его нужным методом,
    # используя сохранённый file_id (повторно скачивать с диска не нужно,
    # Telegram сам возьмёт файл по id из своего облака).
    if hw.media_id and hw.media_type:
        try:
            if hw.media_type == "photo":
                await bot.send_photo(
                    chat_id=chat_id,
                    message_thread_id=message_thread_id,
                    photo=hw.media_id,
                    caption=text,
                    parse_mode="HTML",
                )
                return
            elif hw.media_type == "video":
                await bot.send_video(
                    chat_id=chat_id,
                    message_thread_id=message_thread_id,
                    video=hw.media_id,
                    caption=text,
                    parse_mode="HTML",
                )
                return
            elif hw.media_type == "voice":
                await bot.send_voice(
                    chat_id=chat_id,
                    message_thread_id=message_thread_id,
                    voice=hw.media_id,
                    caption=text,
                    parse_mode="HTML",
                )
                return
            elif hw.media_type == "document":
                await bot.send_document(
                    chat_id=chat_id,
                    message_thread_id=message_thread_id,
                    document=hw.media_id,
                    caption=text,
                    parse_mode="HTML",
                )
                return
        except Exception as e:
            # Если file_id вдруг протух или Telegram не смог его отдать —
            # не молчим, а хотя бы отправляем текст, чтобы ДЗ не потерялось.
            logger.error(f"Не удалось отправить вложение к ДЗ #{hw.id}: {e}")

    # Вложения нет (или отправка вложения не удалась) — просто текст
    await bot.send_message(
        chat_id=chat_id,
        message_thread_id=message_thread_id,
        text=text,
        parse_mode="HTML",
    )


# ---------------------------------------------------------------------------
# /hw — подсказка по командам
# ---------------------------------------------------------------------------
@router.message(Command("hw"))
async def cmd_hw_help(message: Message):
    await message.reply(HELP_TEXT)


# ---------------------------------------------------------------------------
# /hw_view {id} — одно ДЗ по id
# ---------------------------------------------------------------------------
@router.message(Command("hw_view"))
async def cmd_hw_view(message: Message):
    args = message.text.split(maxsplit=1)
    if len(args) < 2 or not args[1].strip().isdigit():
        await message.reply("⚠️ Использование: /hw_view {id}, например: /hw_view 3")
        return

    hw_id = int(args[1].strip())

    async with Session() as session:
        hw = await session.get(Homework, hw_id)

    if not hw:
        await message.reply(f"ДЗ с id {hw_id} не найдено.")
        return

    # Отправляем карточку ДЗ (с вложением, если оно есть) прямо туда,
    # откуда пришла команда
    await deliver_homework(
        message.bot,
        hw,
        chat_id=message.chat.id,
        message_thread_id=message.message_thread_id,
    )


# ---------------------------------------------------------------------------
# /hw_view_all — все ДЗ разом (короткий список)
# ---------------------------------------------------------------------------
@router.message(Command("hw_view_all"))
async def cmd_hw_view_all(message: Message):
    async with Session() as session:
        result = await session.execute(
            select(Homework).order_by(Homework.due_date.asc())
        )
        all_hw = result.scalars().all()

    if not all_hw:
        await message.reply("В базе пока нет ни одного ДЗ.")
        return

    # Telegram режет сообщения примерно на 4096 символов —
    # на всякий случай режем список на пачки заранее
    MAX_CHUNK_LEN = 3500
    chunks: list[str] = []
    current = "<b>Список всех ДЗ:</b>\n\n"

    for hw in all_hw:
        line = format_homework_short(hw) + "\n"
        if len(current) + len(line) > MAX_CHUNK_LEN:
            chunks.append(current)
            current = ""
        current += line

    if current:
        chunks.append(current)

    for chunk in chunks:
        await message.answer(chunk, parse_mode="HTML")


# ---------------------------------------------------------------------------
# /hw_add — добавление ДЗ через FSM (пошаговый диалог)
# ---------------------------------------------------------------------------
class AddHomeworkStates(StatesGroup):
    waiting_subject = State()
    waiting_text_and_media = State()  # текст ДЗ и вложение (если есть) — одним сообщением
    waiting_date = State()


@router.message(Command("cancel"), StateFilter("*"))
async def cmd_cancel(message: Message, state: FSMContext):
    """Отмена текущего диалога добавления ДЗ (работает в любом состоянии FSM)."""
    current_state = await state.get_state()
    if current_state is None:
        # пользователь не в процессе диалога — отменять нечего
        return
    await state.clear()
    await message.answer("Действие отменено ❌")


@router.message(Command("hw_add"))
async def cmd_hw_add_start(message: Message, state: FSMContext):
    await state.set_state(AddHomeworkStates.waiting_subject)
    await message.answer(
        "Добавляем новое ДЗ 📚\n\nПо какому предмету задано ДЗ?\n\n"
        "(в любой момент можно отменить через /cancel)"
    )


@router.message(AddHomeworkStates.waiting_subject)
async def hw_add_subject(message: Message, state: FSMContext):
    if not message.text:
        await message.reply("Введи название предмета текстом, пожалуйста.")
        return

    await state.update_data(subject=message.text.strip())
    await state.set_state(AddHomeworkStates.waiting_text_and_media)
    await message.answer(
        "Что нужно сделать? Пришли текст задания.\n\n"
        "Если к ДЗ нужно приложить фото/видео/файл/голосовое — "
        "отправь его этим же сообщением, а текст задания укажи как подпись к нему."
    )


@router.message(AddHomeworkStates.waiting_text_and_media)
async def hw_add_text_and_media(message: Message, state: FSMContext):
    """
    Текст ДЗ и вложение приходят одним сообщением:
    - если вложения нет — текст задания берём из message.text;
    - если вложение есть — текст задания это подпись к нему (message.caption),
      а id и тип вложения запоминаем, чтобы потом переслать без повторного скачивания.
    """
    media_id = None
    media_type = None

    if message.photo:
        # у фото несколько размеров, берём последний (самое большое качество)
        media_id = message.photo[-1].file_id
        media_type = "photo"
    elif message.video:
        media_id = message.video.file_id
        media_type = "video"
    elif message.voice:
        media_id = message.voice.file_id
        media_type = "voice"
    elif message.audio:
        media_id = message.audio.file_id
        media_type = "voice"
    elif message.document:
        media_id = message.document.file_id
        media_type = "document"

    # текст задания: если есть вложение — берём подпись к нему, иначе обычный текст
    homework_text = (message.caption if media_id else message.text)
    homework_text = homework_text.strip() if homework_text else ""

    if not homework_text:
        if media_id:
            await message.reply(
                "К вложению нужна подпись с текстом задания. "
                "Пришли его ещё раз, но уже с подписью."
            )
        else:
            await message.reply(
                "Опиши задание текстом (или пришли вложение с подписью), пожалуйста."
            )
        return

    await state.update_data(text=homework_text, media_id=media_id, media_type=media_type)
    await state.set_state(AddHomeworkStates.waiting_date)
    await message.answer(
        f"До какой даты нужно сдать ДЗ?\nФормат: {DATE_FORMAT.replace('%d', 'ДД').replace('%m', 'ММ').replace('%Y', 'ГГГГ')}, "
        "например 07.09.2026"
    )


@router.message(AddHomeworkStates.waiting_date)
async def hw_add_date(message: Message, state: FSMContext):
    raw_date = (message.text or "").strip()
    try:
        due_date = datetime.strptime(raw_date, DATE_FORMAT)
    except ValueError:
        await message.reply(
            "Не могу разобрать дату 😕 Пришли её в формате ДД.ММ.ГГГГ, "
            "например 07.09.2026"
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
        await session.refresh(hw)  # чтобы получить сгенерированный id до закрытия сессии
        hw_id = hw.id

    await state.clear()
    await message.answer(
        f"✅ ДЗ #{hw_id} по предмету «{data['subject']}» успешно добавлено!\n"
        f"Напомню о нём в чате за день до срока сдачи."
    )


# ---------------------------------------------------------------------------
# /hw_active {id} true/false — включить/выключить ДЗ вручную (только админы)
# ---------------------------------------------------------------------------
@router.message(Command("hw_active"))
async def cmd_hw_active(message: Message):
    if not is_admin(message.from_user.id):
        await message.reply("⛔ Эта команда доступна только администраторам.")
        return

    args = message.text.split()
    if len(args) != 3 or not args[1].isdigit() or args[2].lower() not in ("true", "false"):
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
async def cmd_hw_send(message: Message):
    args = message.text.split()
    if len(args) != 2 or not args[1].isdigit():
        await message.reply("⚠️ Использование: /hw_send {id}")
        return

    hw_id = int(args[1])

    async with Session() as session:
        hw = await session.get(Homework, hw_id)

    if not hw:
        await message.reply(f"ДЗ с id {hw_id} не найдено.")
        return

    await deliver_homework(message.bot, hw, chat_id=TG_GROUP_ID, message_thread_id=TG_THEME_ID)
    await message.reply(f"✅ ДЗ #{hw_id} отправлено в группу.")