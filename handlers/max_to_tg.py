import html
import logging
import os

import aiohttp
from aiogram.exceptions import TelegramBadRequest
from aiogram.types import BufferedInputFile, InputMediaPhoto, InputMediaVideo
from pymax import ClientRouter, Client, Message
from pymax.types.domain import (
    FileAttachment,
    PhotoAttachment,
    VideoAttachment,
    AudioAttachment,
)
from sqlalchemy import select

from config import TARGET_CHATS, TG_GROUP_ID, TG_THEME_ID
from database import Session, MessageMap
from loader import tg_bot

logger = logging.getLogger(__name__)

max_router = ClientRouter()

CAPTION_LIMIT = 1024   # лимит Telegram на подпись к медиа
TEXT_LIMIT = 4096      # лимит Telegram на обычное сообщение

PHOTO_EXTENSIONS = {".jpg", ".jpeg", ".png", ".webp", ".tiff"}
VIDEO_EXTENSIONS = {".mp4", ".mov", ".avi", ".mkv", ".webm"}
VOICE_EXTENSIONS = {".ogg", ".mp3", ".wav", ".m4a"}


def filter_chats(message: Message) -> bool:
    return message.chat_id in TARGET_CHATS


# =========================================================
# Вспомогательные функции
# =========================================================
async def _download_bytes(url: str) -> bytes | None:
    if not url:
        return None
    try:
        async with aiohttp.ClientSession() as session:
            async with session.get(url) as resp:
                resp.raise_for_status()
                return await resp.read()
    except Exception as e:
        logger.error(f"Не удалось скачать файл по URL {url}: {e}")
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
            name = f"{getattr(n, 'first_name', '') or ''} {getattr(n, 'last_name', '') or ''}".strip()
        elif info and getattr(info, "contact", None):
            c = info.contact
            name = f"{c.first_name or ''} {c.last_name or ''}".strip()
        if not name:
            name = getattr(info, "username", None) or f"ID: {user_id}"
        return name
    except Exception as e:
        logger.error(f"Не удалось получить имя пользователя {user_id}: {e}")
        return f"ID: {user_id}"


async def _get_chat_title(client: Client, chat_id) -> str:
    try:
        chat = await client.get_chat(chat_id)
        return chat.title or str(chat_id)
    except Exception as e:
        logger.error(f"Не удалось получить чат {chat_id}: {e}")
        return str(chat_id)


def _get_forward_link(message: Message):
    """Возвращает link, если сообщение является ПЕРЕСЛАННЫМ (не ответом), иначе None."""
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
            "<blockquote>Новое сообщение из MAX:</blockquote>\n",
            f"Чат: {html.escape(chat_title)}",
            f"Отправитель: {html.escape(sender_name)}",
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


async def _collect_media(client: Client, attaches, id_candidates: list) -> list[dict]:
    """
    Скачивает вложения и возвращает список {"kind": ..., "file": BufferedInputFile}.
    id_candidates — список (chat_id, message_id), по которым пробуем получать ссылки
    на видео/файлы (для пересланных сообщений сначала пробуем исходные id).
    """
    items = []
    for attach in attaches or []:
        try:
            kind, file_bytes, filename = None, None, None

            if isinstance(attach, PhotoAttachment):
                file_bytes = await _download_bytes(attach.base_url)
                kind, filename = "photo", f"photo_{attach.photo_id}.jpg"

            elif isinstance(attach, VideoAttachment):
                for chat_id, msg_id in id_candidates:
                    try:
                        info = await client.get_video_by_id(chat_id, msg_id, attach.video_id)
                    except Exception:
                        continue
                    url = getattr(info, "url", None) if info else None
                    file_bytes = await _download_bytes(url)
                    if file_bytes:
                        break
                kind, filename = "video", f"video_{attach.video_id}.mp4"

            elif isinstance(attach, AudioAttachment):
                file_bytes = await _download_bytes(attach.url)
                kind, filename = "voice", f"voice_{attach.audio_id}.ogg"

            elif isinstance(attach, FileAttachment):
                for chat_id, msg_id in id_candidates:
                    try:
                        info = await client.get_file_by_id(
                            chat_id=chat_id, message_id=msg_id, file_id=attach.file_id
                        )
                    except Exception:
                        continue
                    url = getattr(info, "url", None) if info else None
                    file_bytes = await _download_bytes(url)
                    if file_bytes:
                        break
                filename = attach.name
                ext = os.path.splitext(attach.name.lower())[1]
                if ext in PHOTO_EXTENSIONS:
                    kind = "photo"
                elif ext in VIDEO_EXTENSIONS:
                    kind = "video"
                elif ext in VOICE_EXTENSIONS:
                    kind = "voice"
                else:
                    kind = "document"
            else:
                logger.info(f"Пропущен неизвестный тип вложения: {type(attach)}")
                continue

            if not file_bytes:
                logger.error("Не удалось скачать вложение, пропускаем.")
                continue

            items.append({"kind": kind, "file": BufferedInputFile(file_bytes, filename=filename)})

        except Exception as e:
            logger.error(f"Ошибка обработки вложения: {e}", exc_info=True)
    return items


async def _send_single(item: dict, caption: str | None):
    """Отправка одного вложения нужным методом. Возвращает Message."""
    common = dict(chat_id=TG_GROUP_ID, message_thread_id=TG_THEME_ID,
                  caption=caption, parse_mode="HTML")
    kind, f = item["kind"], item["file"]
    if kind == "photo":
        return await tg_bot.send_photo(photo=f, **common)
    if kind == "video":
        return await tg_bot.send_video(video=f, **common)
    if kind == "voice":
        return await tg_bot.send_voice(voice=f, **common)
    return await tg_bot.send_document(document=f, **common)


async def _send_album(items: list[dict], caption: str | None) -> list:
    """
    Отправляет фото/видео альбомом (до 10 штук в одном альбоме).
    Подпись — только у самого первого элемента. Возвращает список Message.
    """
    sent = []
    for i in range(0, len(items), 10):
        chunk = items[i:i + 10]

        # Альбом должен содержать минимум 2 элемента — одиночку шлём обычным способом
        if len(chunk) == 1:
            sent.append(await _send_single(chunk[0], caption if i == 0 else None))
            continue

        media = []
        for j, it in enumerate(chunk):
            cap = caption if (i == 0 and j == 0) else None
            cls = InputMediaPhoto if it["kind"] == "photo" else InputMediaVideo
            media.append(cls(media=it["file"], caption=cap, parse_mode="HTML"))

        sent.extend(await tg_bot.send_media_group(
            chat_id=TG_GROUP_ID, message_thread_id=TG_THEME_ID, media=media
        ))
    return sent


# =========================================================
# Новое сообщение MAX -> Telegram
# =========================================================
@max_router.on_message(filter_chats)
async def on_new_message(message: Message, client: Client):
    chat_title = await _get_chat_title(client, message.chat_id)
    sender_name = await _get_user_name(client, message.sender)

    # --- Пересланное сообщение: достаём текст и вложения оригинала ---
    fwd_link = _get_forward_link(message)
    forward_block = await _build_forward_block(client, fwd_link) if fwd_link else ""

    # --- Собираем вложения (свои + пересланные) ---
    media = await _collect_media(
        client, message.attaches, [(message.chat_id, message.id)]
    )
    if fwd_link:
        origin_chat = getattr(fwd_link, "chat_id", None) or message.chat_id
        media += await _collect_media(
            client,
            getattr(fwd_link.message, "attaches", None),
            [(origin_chat, fwd_link.message.id), (message.chat_id, message.id)],
        )

    logger.info(f"Вложений скачано: {len(media)}, переслано: {bool(fwd_link)}")

    # Фото и видео можно объединять в альбом, остальное (голос, документы) — отдельно
    album_items = [m for m in media if m["kind"] in ("photo", "video")]
    other_items = [m for m in media if m["kind"] not in ("photo", "video")]

    full_text = _build_text(chat_title, sender_name, message.text, forward_block)
    caption_text = _build_text(chat_title, sender_name, message.text, forward_block,
                               limit=CAPTION_LIMIT)

    tg_text_id = None
    tg_caption_id = None

    try:
        if media:
            # Текст влезает в подпись, если не пришлось ничего обрезать
            caption_fits = len(full_text) <= CAPTION_LIMIT
            caption = caption_text if caption_fits else None
            first_sent = False

            if album_items:
                sent = await _send_album(album_items, caption)
                if caption_fits:
                    tg_caption_id = sent[0].message_id
                first_sent = True

            for it in other_items:
                cap = caption if (caption_fits and not first_sent) else None
                m = await _send_single(it, cap)
                if cap:
                    tg_caption_id = m.message_id
                first_sent = True

            # Текст не влез в подпись — отправляем отдельным сообщением
            if not caption_fits:
                m = await tg_bot.send_message(
                    chat_id=TG_GROUP_ID, message_thread_id=TG_THEME_ID,
                    text=full_text, parse_mode="HTML",
                )
                tg_text_id = m.message_id
        else:
            # Вложений нет (или все скачивания упали) — отправляем только текст
            m = await tg_bot.send_message(
                chat_id=TG_GROUP_ID, message_thread_id=TG_THEME_ID,
                text=full_text, parse_mode="HTML",
            )
            tg_text_id = m.message_id

    except Exception as e:
        logger.error(f"Ошибка при отправке в Telegram: {e}", exc_info=True)
        # Фолбэк: чтобы информация не потерялась, пробуем отправить хотя бы текст
        if tg_text_id is None and tg_caption_id is None:
            try:
                m = await tg_bot.send_message(
                    chat_id=TG_GROUP_ID, message_thread_id=TG_THEME_ID,
                    text=full_text, parse_mode="HTML",
                )
                tg_text_id = m.message_id
            except Exception as e2:
                logger.error(f"Ошибка при отправке текста: {e2}")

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
            logger.error(f"Не удалось сохранить связь сообщений: {e}", exc_info=True)


# =========================================================
# Редактирование сообщения в MAX -> редактирование в Telegram
# =========================================================
@max_router.on_message_edit(filter_chats)
async def on_edited_message(message: Message, client: Client):
    async with Session() as session:
        rec = (await session.execute(
            select(MessageMap).where(
                MessageMap.max_chat_id == str(message.chat_id),
                MessageMap.max_message_id == str(message.id),
            )
        )).scalar_one_or_none()

    if not rec:
        logger.info(f"Правка сообщения {message.id}: копии в TG нет, пропускаем")
        return

    # Если у изменённого сообщения нет блока пересылки — используем сохранённый
    forward_block = rec.forward_block or ""

    try:
        if rec.tg_text_msg_id:
            # Копия — обычное текстовое сообщение
            new_text = _build_text(rec.chat_title, rec.sender_name, message.text,
                                   forward_block, edited=True)
            await tg_bot.edit_message_text(
                chat_id=TG_GROUP_ID, message_id=rec.tg_text_msg_id,
                text=new_text, parse_mode="HTML",
            )
        elif rec.tg_caption_msg_id:
            # Копия — медиа с подписью (у альбома подпись на первом фото)
            new_caption = _build_text(rec.chat_title, rec.sender_name, message.text,
                                      forward_block, edited=True, limit=CAPTION_LIMIT)
            await tg_bot.edit_message_caption(
                chat_id=TG_GROUP_ID, message_id=rec.tg_caption_msg_id,
                caption=new_caption, parse_mode="HTML",
            )
        logger.info(f"Сообщение MAX {message.id} отредактировано в TG")
    except TelegramBadRequest as e:
        # "message is not modified" — текст не изменился, это не ошибка
        if "not modified" in str(e).lower():
            return
        logger.error(f"Не удалось отредактировать сообщение в TG: {e}")
    except Exception as e:
        logger.error(f"Ошибка при редактировании сообщения в TG: {e}", exc_info=True)