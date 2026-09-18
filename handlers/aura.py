import logging
import re
import time
from datetime import date as date_type, datetime
from zoneinfo import ZoneInfo

from aiogram import Router, F
from aiogram.types import Message
from sqlalchemy import select, update

from config import ADMINS
from database import AuraDailyLimit, Session, User

logger = logging.getLogger(__name__)

# Роутер для "развлекательных" команд (в main.py подключается через tg_dp.include_router(...))
router = Router()

MOSCOW_TZ = ZoneInfo("Europe/Moscow")

# Слово-команда на английском и на русском — бот реагирует на оба варианта
AURA_ALIASES = ("aura", "аура")

# Сколько ауры добавлять/убавлять по умолчанию, если число не указано явно
DEFAULT_AURA_CHANGE = 10

# Лимиты по ТЗ:
# — максимум ауры за ОДНУ команду (+aura / -aura)
MAX_PER_ACTION = 10
# — максимум ауры за ДЕНЬ, отдельно на "выдал другим" и отдельно на "снял у других"
MAX_DAILY_TOTAL = 1000
# — минимальная пауза между +aura/-aura командами одного и того же человека
COOLDOWN_SECONDS = 5

# Простой антиспам-кулдаун прямо в памяти процесса: {user_id: время последней команды}.
# Сбрасывается при перезапуске бота — это ок, нам не нужна персистентность,
# только защита от быстрого спама командами.
_last_action_at: dict[int, float] = {}


def _today_moscow() -> date_type:
    """Текущая дата по московскому времени — суточные лимиты считаем по ней же, что и рассылку ДЗ."""
    return datetime.now(MOSCOW_TZ).date()


def _check_cooldown(user_id: int) -> float:
    """
    Возвращает 0, если кулдаун прошёл и можно выполнять команду.
    Иначе — сколько секунд ещё осталось ждать.
    """
    last = _last_action_at.get(user_id)
    if last is None:
        return 0.0

    elapsed = time.monotonic() - last
    remaining = COOLDOWN_SECONDS - elapsed
    return max(0.0, remaining)


def _touch_cooldown(user_id: int) -> None:
    """Отмечаем момент успешной команды — от него будет отсчитываться следующий кулдаун."""
    _last_action_at[user_id] = time.monotonic()


def is_admin(user_id: int) -> bool:
    """Проверка, что пользователь есть в списке администраторов из config.py"""
    return user_id in ADMINS


# Первая последовательность цифр в тексте команды — само число ауры
_AMOUNT_RE = re.compile(r"(\d+)")


def _parse_amount(text: str) -> int | None:
    """
    Достаёт число из текста — работает и с пробелом перед числом, и слитно.
    Просто ищет первую последовательность цифр. Возвращает None, если цифр нет.
    """
    match = _AMOUNT_RE.search(text)
    return int(match.group(1)) if match else None


def _parse_aura_command(text: str) -> tuple[bool, int] | None:
    """
    Разбирает текст сообщения и определяет, что это команда ауры.
    Возвращает (is_plus, count), либо None, если сообщение вообще не похоже
    на команду ауры.

    Поддерживаемые форматы:
      - повтор знака: "+", "++", "+++", ... до MAX_PER_ACTION штук —
        количество ауры = сколько раз повторён знак (+ = 1, ++ = 2, ...)
      - слово: "+aura", "+аура", с числом или без ("+aura 30", "+аура30")
      - число рядом со знаком: "+ 30" (с пробелом) или "+30" (слитно,
        не длиннее 3 цифр — чтобы не путать с номерами телефонов)
    """
    stripped = text.strip()
    if not stripped:
        return None

    sign = stripped[0]
    if sign not in ("+", "-"):
        return None
    is_plus = sign == "+"

    # "+", "++", "+++"... — все символы строки одинаковые и это сам знак
    if len(stripped) <= MAX_PER_ACTION and all(ch == sign for ch in stripped):
        return is_plus, len(stripped)

    rest = stripped[1:]
    rest_lower = rest.lower()

    # "+aura", "+аура" — с числом после или без
    for word in AURA_ALIASES:
        if rest_lower.startswith(word):
            amount = _parse_amount(rest_lower[len(word):])
            return is_plus, (amount if amount is not None else DEFAULT_AURA_CHANGE)

    # "+ 30" — знак, пробел, число
    if rest.startswith(" "):
        amount = _parse_amount(rest)
        if amount is not None:
            return is_plus, amount
        return None  # после пробела нет числа — не похоже на нашу команду

    # "+30" — знак и короткое число слитно (до 3 цифр, иначе это похоже на номер телефона)
    if rest.isdigit() and len(rest) <= 3:
        return is_plus, int(rest)

    return None


def _aura_plus_filter(message: Message) -> bool:
    if not message.text:
        return False
    parsed = _parse_aura_command(message.text)
    return parsed is not None and parsed[0] is True


def _aura_minus_filter(message: Message) -> bool:
    if not message.text:
        return False
    parsed = _parse_aura_command(message.text)
    return parsed is not None and parsed[0] is False



async def get_or_create_user(session, tg_user) -> User:
    """
    Достаёт пользователя из БД по его Telegram user_id.
    Если такого пользователя ещё нет — создаёт новую запись с count_aura = 0.

    tg_user — это aiogram-овский объект User (message.from_user ИЛИ
    message.reply_to_message.from_user), не сама Message. Так функция одинаково
    подходит и для "своей" ауры, и для ауры того, кому отвечают.
    """
    result = await session.execute(
        select(User).where(User.user_id == tg_user.id)
    )
    user = result.scalar_one_or_none()

    if user is None:
        user = User(
            user_id=tg_user.id,
            user_name=tg_user.username,
            first_name=tg_user.first_name,
            count_aura=0,
        )
        session.add(user)
        await session.flush()  # чтобы объект user сразу был доступен для чтения/изменения

    return user


async def get_or_create_daily_limit(session, user_id: int) -> AuraDailyLimit:
    """
    Достаёт (или создаёт) строку суточного лимита конкретного пользователя
    на сегодняшний день (по МСК). В ней хранится, сколько он уже выдал (given)
    и сколько снял (taken) ауры за сегодня.
    """
    today = _today_moscow()
    result = await session.execute(
        select(AuraDailyLimit).where(
            AuraDailyLimit.user_id == user_id,
            AuraDailyLimit.date == today,
        )
    )
    limit_row = result.scalar_one_or_none()

    if limit_row is None:
        limit_row = AuraDailyLimit(user_id=user_id, date=today, given=0, taken=0)
        session.add(limit_row)
        await session.flush()

    return limit_row


async def _apply_aura_change(message: Message, is_plus: bool, count: int) -> None:
    """
    Общая логика для +aura/-aura (и для "+++"/"---"): проверяет, что команда
    отправлена ответом на чужое сообщение, что это не попытка выдать/снять
    ауру самому себе, что кулдаун прошёл и суточный лимит не исчерпан —
    и только потом меняет count_aura у целевого пользователя на count.

    is_plus=True  — выдаём ауру (+aura)
    is_plus=False — снимаем ауру (-aura)
    count         — на сколько именно изменить ауру (уже разобранное число,
                    парсинг текста сообщения сюда не входит)
    """
    sender_id = message.from_user.id
    action_word = "выдать" if is_plus else "снять"
    example = "+++ (или +aura 10)" if is_plus else "--- (или -aura 10)"

    if not message.reply_to_message or not message.reply_to_message.from_user:
        await message.reply(
            f"⚠️ Ауру можно {action_word} только ответом на сообщение того, кому её {action_word}.\n"
            f"Ответь на чьё-нибудь сообщение и напиши {example}."
        )
        return

    target_user = message.reply_to_message.from_user

    if target_user.id == sender_id:
        verb = "начислять" if is_plus else "снижать"
        await message.reply(f"⚠️ Самому себе ауру {verb} нельзя 🙅")
        return

    remaining_cooldown = _check_cooldown(sender_id)
    if remaining_cooldown > 0:
        await message.reply(f"⏳ Подожди ещё {remaining_cooldown:.0f} сек. перед следующей командой.")
        return

    if count > MAX_PER_ACTION:
        await message.reply(f"⚠️ За одну команду можно {action_word} максимум {MAX_PER_ACTION} ауры.")
        return

    async with Session() as session:
        limit_row = await get_or_create_daily_limit(session, sender_id)
        used_today = limit_row.given if is_plus else limit_row.taken

        if used_today + count > MAX_DAILY_TOTAL:
            left = max(MAX_DAILY_TOTAL - used_today, 0)
            limit_word = "выдачи" if is_plus else "снятия"
            await message.reply(
                f"⚠️ Дневной лимит {limit_word} ауры исчерпан: {used_today}/{MAX_DAILY_TOTAL}.\n"
                f"Осталось на сегодня: {left}."
            )
            return

        target_user_row = await get_or_create_user(session, target_user)
        if is_plus:
            target_user_row.count_aura += count
            limit_row.given += count
        else:
            target_user_row.count_aura -= count
            limit_row.taken += count

        await session.commit()

    _touch_cooldown(sender_id)

    if is_plus:
        await message.reply(f"✨ {target_user.first_name} получает +{count} ауры!")
    else:
        await message.reply(f"💀 {target_user.first_name} теряет -{count} ауры...")


@router.message(F.text.lower().in_([f"{word} reset" for word in AURA_ALIASES]))
async def cmd_aura_reset(message: Message):
    """
    aura reset — обнуляет ауру АБСОЛЮТНО ВСЕМ пользователям в БД.
    Доступно только администраторам из config.ADMINS. Суточные лимиты
    (given/taken) этой командой не трогаются — они и так сами сгорают
    на следующий день.
    """
    if not is_admin(message.from_user.id):
        await message.reply("⛔ Эта команда доступна только администраторам.")
        return

    async with Session() as session:
        # Одним UPDATE-запросом обнуляем count_aura у всех строк таблицы users —
        # быстрее и проще, чем вычитывать всех пользователей в Python и менять по одному
        await session.execute(update(User).values(count_aura=0))
        await session.commit()

    await message.reply("✅ Аура всех пользователей сброшена на 0.")


@router.message(F.text.lower().in_(AURA_ALIASES))
async def cmd_aura_show(message: Message):
    """
    aura — показывает уровень ауры (может быть отрицательным).
    Если команда отправлена ОТВЕТОМ на чьё-то сообщение — покажет ауру того,
    кому отвечали. Иначе — покажет ауру самого отправителя.
    """
    if message.reply_to_message and message.reply_to_message.from_user:
        target_user = message.reply_to_message.from_user

        async with Session() as session:
            user = await get_or_create_user(session, target_user)
            await session.commit()
            aura = user.count_aura

        display_name = target_user.username or target_user.first_name
        await message.reply(f"Количество ауры {display_name}: {aura}")
        return

    async with Session() as session:
        user = await get_or_create_user(session, message.from_user)
        await session.commit()
        aura = user.count_aura

    await message.reply(f"✨ Твоя аура: {aura}")


@router.message(_aura_plus_filter)
async def cmd_aura_plus(message: Message):
    """+aura {count} / +аура {count} / "+", "++", "+++"... — выдаёт ауру тому, на чьё сообщение ответили."""
    _, count = _parse_aura_command(message.text)
    await _apply_aura_change(message, is_plus=True, count=count)


@router.message(_aura_minus_filter)
async def cmd_aura_minus(message: Message):
    """-aura {count} / -аура {count} / "-", "--", "---"... — снимает ауру у того, на чьё сообщение ответили."""
    _, count = _parse_aura_command(message.text)
    await _apply_aura_change(message, is_plus=False, count=count)