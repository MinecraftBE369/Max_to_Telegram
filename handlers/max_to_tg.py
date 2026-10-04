import html
import logging
import os

import aiohttp
from aiogram.exceptions import TelegramBadRequest
from aiogram.types import BufferedInputFile, InputMediaPhoto, InputMediaVideo
from pymax import Client, ClientRouter, Message
from pymax.types.domain import (
    AudioAttachment,
    FileAttachment,
    PhotoAttachment,
    VideoAttachment,
)
from sqlalchemy import select

from config import TARGET_CHATS, TG_GROUP_ID, TG_THEME_ID
from database import MessageMap, Session
from loader import tg_bot

logger = logging.getLogger(__name__)

max_router = ClientRouter()

CAPTION_LIMIT = 1024        # лимит Telegram на подпись к медиа
TEXT_LIMIT = 4096           # лимит Telegram на обычное сообщение
ALBUM_LIMIT = 10            # максимум элементов в одном альбоме
FORWARD_TEXT_LIMIT = 500    # обрезка текста пересланного сообщения
DOWNLOAD_TIMEOUT = aiohttp.ClientTimeout(total=120)

# Куда всё отправляется в Telegram
TG_TARGET = {"chat_id": TG_GROUP_ID, "message_thread_id": TG_THEME_ID}

# .tiff убран: Telegram не принимает его как фото. .wav убран из голосовых:
# send_voice принимает только ogg(opus)/mp3/m4a, wav уйдёт документом.
PHOTO_EXTENSIONS = {".jpg", ".jpeg", ".png", ".webp"}
VIDEO_EXTENSIONS = {".mp4", ".mov", ".avi", ".mkv", ".webm"}
VOICE_EXTENSIONS = {".ogg", ".mp3", ".m4a"}


def filter_chats(message: Message) -> bool:
    return message.chat_id in TARGET_CHATS


# =========================================================
# Вспомогательные функции
# =========================================================
async def _download_bytes(url: str) -> bytes | None:
    if not url:
        return None
    try:
        async with aiohttp.ClientSession(timeout=DOWNLOAD_TIMEOUT) as session:
            async with session.get(url) as resp:
                resp.raise_for_status()
                return await resp.read()
    except Exception as e:
        logger.error("Не удалось скачать файл по URL %s: %s", url, e)
        return None


async def _get_user_name(client: Client, user_id) -> str:
    """Имя пользователя MAX (names -> contact -> username -> ID)."""
    if not user_id:
        return "Без имени"
    try:
        info = await client.get_user(user_id)
        name = ""
        if info and getattr(info, "names", None):
            n = info.names[0]
            first = getattr(n, "first_name", "") or ""
            last = getattr(n, "last_name", "") or ""
            name = f"{first} {last}".strip()
        elif info and getattr(info, "contact", None):
            c = info.contact
            name = f"{c.first_name or ''} {c.last_name or ''}".strip()
        if not name:
            name = getattr(info, "username", None) or f"ID: {user_id}"
        return name
    except Exception as e:
        logger.error("Не удалось получить имя пользователя %s: %s",
                     user_id, e)
        return f"ID: {user_id}"


async def _get_chat_title(client: Client, chat_id) -> str:
    try:
        chat = await client.get_chat(chat_id)
        return chat.title or str(chat_id)
    except Exception as e:
        logger.error("Не удалось получить чат %s: %s", chat_id, e)
        return str(chat_id)


def _get_forward_link(message: Message):
    """Возвращает link, если сообщение ПЕРЕСЛАННОЕ (не ответ), иначе None."""
    link = getattr(message, "link", None)
    if not link or not getattr(link, "message", None):
        return None
    if "FORWARD" in str(getattr(link, "type", "")).upper():
        return link
    return None


async def _build_forward_block(client: Client, link) -> str:
    """HTML-блок с содержимым пересланного сообщения."""
    fwd_msg = link.message
    fwd_sender = await _get_user_name(client, getattr(fwd_msg, "sender", None))
    fwd_text = getattr(fwd_msg, "text", None) or ""

    # Блок не обрезается в _build_text, поэтому ограничиваем его здесь —
    # иначе длинная пересылка не влезет в лимит и отправка упадёт.
    if len(fwd_text) > FORWARD_TEXT_LIMIT:
        fwd_text = fwd_text[:FORWARD_TEXT_LIMIT] + "…"

    block = f"↪️ <b>Переслано от:</b> {html.escape(fwd_sender)}"
    if fwd_text:
        block += f"\n<blockquote>{html.escape(fwd_text)}</blockquote>"
    return block


def _build_text(chat_title: str, sender_name: str, text: str | None,
                forward_block: str = "", edited: bool = False,
                limit: int = TEXT_LIMIT) -> str:
    """
    Собирает итоговый HTML-текст. Если он не влезает в limit — обрезаем
    ТОЛЬКО пользовательский текст (до экранирования), чтобы не сломать теги.
    """
    raw = text or ""

    def assemble(t: str) -> str:
        parts = [
            "<blockquote>Новое сообщение из MAX:</blockquote>",
            f"Чат: {html.escape(chat_title or '')}",
            f"Отправитель: {html.escape(sender_name or '')}",
        ]
        if t:
            parts.append(f"\nСообщение: {html.escape(t)}")
        if forward_block:
            parts.append(f"\n{forward_block}")
        if edited:
            parts.append("\n<i>(изменено)</i>")
        return "\n".join(parts)

    result = assemble(raw)
    while len(result) > limit and raw:
        overflow = len(result) - limit
        raw = raw[: max(0, len(raw) - overflow - 1)]
        result = assemble(raw + "…")
    return result


async def _get_record(chat_id, message_id) -> MessageMap | None:
    """Запись о соответствии MAX-сообщения и его копии в TG (если есть)."""
    async with Session() as session:
        result = await session.execute(
            select(MessageMap).where(
                MessageMap.max_chat_id == str(chat_id),
                MessageMap.max_message_id == str(message_id),
            )
        )
        return result.scalar_one_or_none()


async def _download_by_ids(client: Client, getter, id_candidates: list,
                           **kwargs) -> bytes | None:
    """
    Пробует получить ссылку на файл/видео по списку (chat_id, message_id)
    и скачать её. Для пересланных сообщений сначала идут исходные id.
    """
    for chat_id, msg_id in id_candidates:
        try:
            info = await getter(chat_id=chat_id, message_id=msg_id, **kwargs)
        except Exception:
            continue
        url = getattr(info, "url", None) if info else None
        file_bytes = await _download_bytes(url)
        if file_bytes:
            return file_bytes
    return None


async def _collect_media(client: Client, attaches,
                         id_candidates: list) -> list[dict]:
    """
    Скачивает вложения и возвращает список
    {"kind": ..., "file": BufferedInputFile}.
    id_candidates — список (chat_id, message_id), по которым пробуем
    получать ссылки на видео/файлы.
    """
    items = []
    for attach in attaches or []:
        try:
            kind, file_bytes, filename = None, None, None

            if isinstance(attach, PhotoAttachment):
                file_bytes = await _download_bytes(attach.base_url)
                kind, filename = "photo", f"photo_{attach.photo_id}.jpg"

            elif isinstance(attach, VideoAttachment):
                file_bytes = await _download_by_ids(
                    client, client.get_video_by_id, id_candidates,
                    video_id=attach.video_id,
                )
                kind, filename = "video", f"video_{attach.video_id}.mp4"

            elif isinstance(attach, AudioAttachment):
                file_bytes = await _download_bytes(attach.url)
                kind, filename = "voice", f"voice_{attach.audio_id}.ogg"

            elif isinstance(attach, FileAttachment):
                file_bytes = await _download_by_ids(
                    client, client.get_file_by_id, id_candidates,
                    file_id=attach.file_id,
                )
                filename = attach.name or f"file_{attach.file_id}"
                ext = os.path.splitext(filename.lower())[1]
                if ext in PHOTO_EXTENSIONS:
                    kind = "photo"
                elif ext in VIDEO_EXTENSIONS:
                    kind = "video"
                elif ext in VOICE_EXTENSIONS:
                    kind = "voice"
                else:
                    kind = "document"
            else:
                logger.info("Пропущен неизвестный тип вложения: %s",
                            type(attach))
                continue

            if not file_bytes:
                logger.error("Не удалось скачать вложение, пропускаем.")
                continue

            items.append({
                "kind": kind,
                "file": BufferedInputFile(file_bytes, filename=filename),
            })

        except Exception as e:
            logger.error("Ошибка обработки вложения: %s", e, exc_info=True)
    return items


async def _send_single(item: dict, caption: str | None):
    """
    Отправка одного вложения нужным методом. Возвращает Message.
    Если Telegram не принял файл как фото/видео/голос (например, слишком
    большие размеры фото), повторяем отправку документом — файл не теряется.
    """
    kind, file = item["kind"], item["file"]
    senders = {
        "photo": (tg_bot.send_photo, "photo"),
        "video": (tg_bot.send_video, "video"),
        "voice": (tg_bot.send_voice, "voice"),
        "document": (tg_bot.send_document, "document"),
    }
    method, arg_name = senders.get(kind, senders["document"])
    try:
        return await method(**{arg_name: file}, caption=caption, **TG_TARGET)
    except TelegramBadRequest as e:
        if kind == "document":
            raise
        logger.warning("Не удалось отправить как %s (%s), шлём документом",
                       kind, e)
        return await tg_bot.send_document(
            document=file, caption=caption, **TG_TARGET
        )


async def _send_chunk(chunk: list[dict], caption: str | None) -> int | None:
    """
    Отправляет до 10 фото/видео. Возвращает id сообщения, в котором оказалась
    подпись (или None, если подписи нет / её не удалось прикрепить).
    """
    # Альбом должен содержать минимум 2 элемента
    if len(chunk) >= 2:
        media = []
        for j, it in enumerate(chunk):
            cls = InputMediaPhoto if it["kind"] == "photo" else InputMediaVideo
            media.append(cls(
                media=it["file"], caption=caption if j == 0 else None
            ))
        try:
            sent = await tg_bot.send_media_group(media=media, **TG_TARGET)
            return sent[0].message_id if caption else None
        except Exception as e:
            # Один плохой файл ломает весь альбом — шлём по одному
            logger.warning("Альбом не отправился (%s), шлём по одному", e)

    pending_caption = caption
    caption_msg_id = None
    for it in chunk:
        try:
            m = await _send_single(it, pending_caption)
        except Exception as e:
            logger.error("Не удалось отправить вложение: %s", e)
            continue
        if pending_caption:
            caption_msg_id = m.message_id
            pending_caption = None
    return caption_msg_id


async def _send_album(items: list[dict], caption: str | None) -> int | None:
    """
    Отправляет фото/видео альбомами по 10 штук. Подпись — только у самого
    первого элемента. Возвращает id сообщения с подписью (или None).
    """
    caption_msg_id = None
    for i in range(0, len(items), ALBUM_LIMIT):
        chunk = items[i:i + ALBUM_LIMIT]
        msg_id = await _send_chunk(chunk, caption if i == 0 else None)
        if i == 0:
            caption_msg_id = msg_id
    return caption_msg_id


# =========================================================
# Новое сообщение MAX -> Telegram
# =========================================================
@max_router.on_message(filter_chats)
async def on_new_message(message: Message, client: Client):
    # Защита от повторной доставки одного и того же события (например, при
    # переподключении к MAX) — иначе в TG появятся дубли.
    if await _get_record(message.chat_id, message.id):
        logger.info("Сообщение MAX %s уже переслано, пропускаем", message.id)
        return

    chat_title = await _get_chat_title(client, message.chat_id)
    sender_name = await _get_user_name(client, message.sender)

    # --- Пересланное сообщение: достаём текст и вложения оригинала ---
    fwd_link = _get_forward_link(message)
    forward_block = (
        await _build_forward_block(client, fwd_link) if fwd_link else ""
    )

    # --- Собираем вложения (свои + пересланные) ---
    media = await _collect_media(
        client, message.attaches, [(message.chat_id, message.id)]
    )
    if fwd_link:
        origin_chat = getattr(fwd_link, "chat_id", None) or message.chat_id
        media += await _collect_media(
            client,
            getattr(fwd_link.message, "attaches", None),
            [(origin_chat, fwd_link.message.id),
             (message.chat_id, message.id)],
        )

    logger.info("Вложений скачано: %d, переслано: %s",
                len(media), bool(fwd_link))

    # Фото и видео объединяем в альбом, остальное (голос, документы) — отдельно
    album_items = [m for m in media if m["kind"] in ("photo", "video")]
    other_items = [m for m in media if m["kind"] not in ("photo", "video")]

    # Если текст целиком влезает в подпись (1024), он уходит подписью к
    # медиа, иначе — отдельным сообщением.
    full_text = _build_text(chat_title, sender_name, message.text,
                            forward_block)
    caption = full_text if len(full_text) <= CAPTION_LIMIT else None

    tg_text_id = None
    tg_caption_id = None

    try:
        if album_items:
            tg_caption_id = await _send_album(album_items, caption)

        for it in other_items:
            # подпись получает первое успешно отправленное вложение
            cap = caption if (caption and tg_caption_id is None) else None
            try:
                m = await _send_single(it, cap)
            except Exception as e:
                logger.error("Не удалось отправить вложение: %s", e)
                continue
            if cap:
                tg_caption_id = m.message_id

        # Подпись не получилась (нет вложений, текст длинный или все
        # вложения не отправились) — отправляем текст отдельным сообщением
        if tg_caption_id is None:
            m = await tg_bot.send_message(text=full_text, **TG_TARGET)
            tg_text_id = m.message_id

    except Exception as e:
        logger.error("Ошибка при отправке в Telegram: %s", e, exc_info=True)

    # --- Запоминаем соответствие для будущих правок ---
    if tg_text_id or tg_caption_id:
        try:
            async with Session() as session:
                session.add(MessageMap(
                    max_chat_id=str(message.chat_id),
                    max_message_id=str(message.id),
                    tg_text_msg_id=tg_text_id,
                    tg_caption_msg_id=tg_caption_id,
                    chat_title=chat_title,
                    sender_name=sender_name,
                    forward_block=forward_block,
                ))
                await session.commit()
        except Exception as e:
            logger.error("Не удалось сохранить связь сообщений: %s", e,
                         exc_info=True)


# =========================================================
# Редактирование сообщения в MAX -> редактирование в Telegram
# =========================================================
@max_router.on_message_edit(filter_chats)
async def on_edited_message(message: Message, client: Client):
    rec = await _get_record(message.chat_id, message.id)

    if not rec:
        logger.info("Правка сообщения %s: копии в TG нет, пропускаем",
                    message.id)
        return

    # Блок пересылки берём сохранённый при первой отправке
    forward_block = rec.forward_block or ""

    try:
        if rec.tg_text_msg_id:
            # Копия — обычное текстовое сообщение
            new_text = _build_text(
                rec.chat_title, rec.sender_name, message.text,
                forward_block, edited=True,
            )
            await tg_bot.edit_message_text(
                chat_id=TG_GROUP_ID, message_id=rec.tg_text_msg_id,
                text=new_text,
            )
        elif rec.tg_caption_msg_id:
            # Копия — медиа с подписью (у альбома подпись на первом фото)
            new_caption = _build_text(
                rec.chat_title, rec.sender_name, message.text,
                forward_block, edited=True, limit=CAPTION_LIMIT,
            )
            await tg_bot.edit_message_caption(
                chat_id=TG_GROUP_ID, message_id=rec.tg_caption_msg_id,
                caption=new_caption,
            )
        logger.info("Сообщение MAX %s отредактировано в TG", message.id)
    except TelegramBadRequest as e:
        # "message is not modified" — текст не изменился, это не ошибка
        if "not modified" in str(e).lower():
            return
        logger.error("Не удалось отредактировать сообщение в TG: %s", e)
    except Exception as e:
        logger.error("Ошибка при редактировании сообщения в TG: %s", e,
                     exc_info=True)