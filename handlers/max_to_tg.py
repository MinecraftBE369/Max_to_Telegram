import os
import logging

import aiohttp

from config import TARGET_CHATS, TG_GROUP_ID, TG_THEME_ID
from loader import tg_bot

from pymax import ClientRouter, Client, Message
from pymax.types.domain import (
    FileAttachment,
    PhotoAttachment,
    VideoAttachment,
    AudioAttachment,
)
from aiogram.types import BufferedInputFile

logger = logging.getLogger(__name__)

# Роутер pymax — сюда вешаются обработчики входящих сообщений из MAX
# (в main.py подключается через max_client.include_router(max_router))
max_router = ClientRouter()

# Множество для хранения ID уже обработанных сообщений MAX (защита от дублей)
PROCESSED_MSG_IDS: set[tuple[int, int | str]] = set()

def filter_chats(message: Message) -> bool:
    """
    Фильтр для @max_router.on_message: пропускаем в обработку только те
    сообщения MAX, чат которых указан в config.TARGET_CHATS. Остальные чаты
    (не входящие в список) полностью игнорируются.
    """
    return message.chat_id in TARGET_CHATS


async def _download_bytes(url: str) -> bytes | None:
    """
    Скачивает файл по временной ссылке, которую отдаёт MAX.
    Возвращает содержимое файла как bytes, либо None, если ссылки нет
    или скачивание не удалось (например, ссылка уже протухла).
    """
    if not url:
        return None
    try:
        async with aiohttp.ClientSession() as session:
            async with session.get(url) as resp:
                resp.raise_for_status()  # выбросит исключение, если сервер ответил ошибкой (4xx/5xx)
                return await resp.read()
    except Exception as e:
        logger.error(f"Не удалось скачать файл по URL {url}: {e}")
        return None


@max_router.on_message(filter_chats)
async def main(message: Message, client: Client):
    """
    Главный обработчик: срабатывает на каждое новое сообщение в чатах MAX
    из TARGET_CHATS и пересылает его (текст + вложения) в тему Telegram-группы,
    указанную в config (TG_GROUP_ID / TG_THEME_ID).
    """
    # --- ДЕДУПЛИКАЦИЯ ---
    msg_key = (message.chat_id, message.id)
    if msg_key in PROCESSED_MSG_IDS:
        logger.info(f"Дубликат события MAX для сообщения {msg_key}, пропущен.")
        return
    PROCESSED_MSG_IDS.add(msg_key)

    # Очищаем сет при разрастании, чтобы не забивать ОЗУ при долгой работе 24/7
    if len(PROCESSED_MSG_IDS) > 2000:
        PROCESSED_MSG_IDS.clear()

    # Инфо о чате MAX нужно для заголовка пересылаемого сообщения (chat_info.title)
    chat_info = await client.get_chat(message.chat_id)

    # --- Определяем имя отправителя сообщения в MAX ---
    sender_name = "Без имени"
    if message.sender:
        try:
            sender_info = await client.get_user(message.sender)

            # Вариант 1: у пользователя есть поле names — берём первое имя/фамилию оттуда
            if sender_info and getattr(sender_info, "names", None):
                name_obj = sender_info.names[0]
                first_name = getattr(name_obj, "first_name", "") or ""
                last_name = getattr(name_obj, "last_name", "") or ""
                sender_name = f"{first_name} {last_name}".strip()

            # Вариант 2: имени в names нет, но есть контактные данные (contact)
            elif sender_info and getattr(sender_info, "contact", None):
                first_name = sender_info.contact.first_name or ""
                last_name = sender_info.contact.last_name or ""
                sender_name = f"{first_name} {last_name}".strip()

            # Если и там пусто — пробуем username, а на самый крайний случай — просто ID
            if not sender_name or sender_name == "Без имени":
                sender_name = getattr(sender_info, "username", None) or f"ID: {message.sender}"

        except Exception as e:
            # Не удалось получить данные пользователя — не критично, просто останется "Без имени"
            logger.error(f"Не удалось получить имя отправителя: {e}")

    # Текст-заголовок, который будет либо подписью к вложению, либо отдельным сообщением
    base_text = (
        "<blockquote>Новое сообщение из MAX:</blockquote>\n\n"
        f"Чат: {chat_info.title}\n"
        f"Сообщение: {message.text}\n"
        f"Отправитель: {sender_name}"
    )

    caption_used = False  # чтобы не отправлять текст дважды (один раз как подпись, потом отдельно)

    # --- Обработка вложений, если они есть в сообщении ---
    if message.attaches:
        logger.info(f"Найдено вложений: {len(message.attaches)}")
        for attach in message.attaches:
            try:
                tg_file = None
                send_kind = None  # "photo" | "video" | "voice" | "document" — каким методом слать в TG

                # --- Фото: у MAX фото раздаётся по прямой base_url ---
                if isinstance(attach, PhotoAttachment):
                    file_bytes = await _download_bytes(attach.base_url)
                    if file_bytes:
                        tg_file = BufferedInputFile(file_bytes, filename=f"photo_{attach.photo_id}.jpg")
                        send_kind = "photo"

                # --- Видео: сначала нужно отдельным запросом получить временную ссылку на файл ---
                elif isinstance(attach, VideoAttachment):
                    video_info = await client.get_video_by_id(
                        message.chat_id, message.id, attach.video_id
                    )
                    url = getattr(video_info, "url", None) if video_info else None
                    file_bytes = await _download_bytes(url)
                    if file_bytes:
                        tg_file = BufferedInputFile(file_bytes, filename=f"video_{attach.video_id}.mp4")
                        send_kind = "video"

                # --- Голосовое/аудио: ссылка уже есть прямо в самом вложении ---
                elif isinstance(attach, AudioAttachment):
                    file_bytes = await _download_bytes(attach.url)
                    if file_bytes:
                        tg_file = BufferedInputFile(file_bytes, filename=f"voice_{attach.audio_id}.ogg")
                        send_kind = "voice"

                # --- Произвольный файл: получаем ссылку отдельным запросом,
                # а тип отправки в Telegram (фото/видео/голос/документ) определяем
                # по расширению имени файла, чтобы TG красиво отобразил превью ---
                elif isinstance(attach, FileAttachment):
                    file_info = await client.get_file_by_id(
                        chat_id=message.chat_id,
                        message_id=message.id,
                        file_id=attach.file_id,
                    )
                    url = getattr(file_info, "url", None) if file_info else None
                    file_bytes = await _download_bytes(url)
                    if file_bytes:
                        tg_file = BufferedInputFile(file_bytes, filename=attach.name)
                        file_ext = os.path.splitext(attach.name.lower())[1]
                        PHOTO_EXTENSIONS = [".jpg", ".jpeg", ".png", ".webp", ".tiff"]
                        VIDEO_EXTENSIONS = [".mp4", ".mov", ".avi", ".mkv", ".webm"]
                        VOICE_EXTENSIONS = [".ogg", ".mp3", ".wav", ".m4a"]
                        if file_ext in PHOTO_EXTENSIONS:
                            send_kind = "photo"
                        elif file_ext in VIDEO_EXTENSIONS:
                            send_kind = "video"
                        elif file_ext in VOICE_EXTENSIONS:
                            send_kind = "voice"
                        else:
                            send_kind = "document"
                else:
                    # Неизвестный/неподдерживаемый тип вложения — просто пропускаем его
                    logger.info(f"Пропущен неизвестный тип вложения: {type(attach)}")
                    continue

                if not tg_file:
                    # Скачивание не удалось (например, протухшая ссылка) — переходим к следующему вложению
                    logger.error("Не удалось скачать вложение, пропускаем.")
                    continue

                # Подпись к вложению ставим только один раз — на самое первое успешно отправленное вложение,
                # остальные (если их несколько) уходят без подписи, чтобы текст не дублировался
                caption = base_text if not caption_used else None

                if send_kind == "photo":
                    await tg_bot.send_photo(
                        chat_id=TG_GROUP_ID,
                        message_thread_id=TG_THEME_ID,
                        photo=tg_file,
                        caption=caption,
                        parse_mode="HTML",
                    )
                elif send_kind == "video":
                    await tg_bot.send_video(
                        chat_id=TG_GROUP_ID,
                        message_thread_id=TG_THEME_ID,
                        video=tg_file,
                        caption=caption,
                        parse_mode="HTML",
                    )
                elif send_kind == "voice":
                    await tg_bot.send_voice(
                        chat_id=TG_GROUP_ID,
                        message_thread_id=TG_THEME_ID,
                        voice=tg_file,
                        caption=caption,
                        parse_mode="HTML",
                    )
                else:
                    await tg_bot.send_document(
                        chat_id=TG_GROUP_ID,
                        message_thread_id=TG_THEME_ID,
                        document=tg_file,
                        caption=caption,
                        parse_mode="HTML",
                    )

                caption_used = True
                logger.info(f"Вложение ({send_kind}) успешно отправлено!")

            except Exception as file_err:
                # Ошибка на одном вложении не должна ронять обработку остальных —
                # логируем и переходим к следующему вложению в цикле
                logger.error(f"Ошибка внутри обработки вложения: {file_err}", exc_info=True)

    # Если вложений не было вообще, либо ни одно не отправилось с подписью
    # (например, все скачивания упали) — отправляем текст отдельным сообщением,
    # чтобы информация о сообщении из MAX в любом случае не потерялась
    if not caption_used:
        try:
            await tg_bot.send_message(
                chat_id=TG_GROUP_ID,
                message_thread_id=TG_THEME_ID,
                text=base_text,
                parse_mode="HTML",
            )
        except Exception as e:
            logger.error(f"Ошибка при отправке текста: {e}")