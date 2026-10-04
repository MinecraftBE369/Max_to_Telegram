import asyncio
import logging
from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo

from apscheduler.schedulers.asyncio import AsyncIOScheduler
from apscheduler.triggers.cron import CronTrigger
from sqlalchemy import select

from config import TG_GROUP_ID, TG_THEME_ID, TIMEZONE
from database import Homework, Session
from handlers.homework import deliver_homework

logger = logging.getLogger(__name__)

# Пауза между сообщениями рассылки (в секундах), чтобы бот не выстрелил
# в чат сразу пачкой из нескольких ДЗ, если их назначено на один день
SEND_DELAY_SECONDS = 5


def _today() -> date:
    """Сегодняшняя дата по часовому поясу TIMEZONE (а не сервера)."""
    return datetime.now(ZoneInfo(TIMEZONE)).date()


def _day_bounds(day: date) -> tuple[datetime, datetime]:
    """
    Полуинтервал [начало дня, начало следующего дня) для сравнения
    DateTime-поля due_date по дню. Верхняя граница не включается.
    """
    start = datetime.combine(day, time.min)
    return start, start + timedelta(days=1)


async def _select_active_for_day(session, day: date) -> list[Homework]:
    """Активные ДЗ со сроком сдачи в указанный день."""
    start, end = _day_bounds(day)
    result = await session.execute(
        select(Homework)
        .where(Homework.is_active.is_(True))
        .where(Homework.due_date >= start)
        .where(Homework.due_date < end)
    )
    return list(result.scalars().all())


async def notify_upcoming_homework(bot) -> None:
    """
    Запускается в 11:00 по МСК каждый день.
    Ищет все активные ДЗ, срок сдачи которых — завтра, и рассылает
    напоминания о них в тему группы (с вложением, если оно прикреплено).
    """
    tomorrow = _today() + timedelta(days=1)

    async with Session() as session:
        homeworks = await _select_active_for_day(session, tomorrow)

    if not homeworks:
        logger.info("Рассылка ДЗ: на завтра ничего не назначено.")
        return

    logger.info("Рассылка ДЗ: найдено %d заданий на завтра.", len(homeworks))

    for index, hw in enumerate(homeworks):
        try:
            await deliver_homework(
                bot, hw, chat_id=TG_GROUP_ID, message_thread_id=TG_THEME_ID
            )
            logger.info("Напоминание о ДЗ #%s отправлено.", hw.id)
        except Exception as e:
            logger.error("Не удалось разослать ДЗ #%s: %s", hw.id, e)

        # пауза нужна только между сообщениями, после последнего — нет
        if index < len(homeworks) - 1:
            await asyncio.sleep(SEND_DELAY_SECONDS)


async def deactivate_due_homework() -> None:
    """
    Запускается в 20:00 по МСК каждый день.
    Все ДЗ, у которых срок сдачи — сегодня, автоматически переводятся
    в архив (is_active = False), чтобы больше не попадать в рассылку.
    """
    async with Session() as session:
        homeworks = await _select_active_for_day(session, _today())

        for hw in homeworks:
            hw.is_active = False

        await session.commit()

    logger.info(
        "Авто-архивация ДЗ: в архив переведено %d заданий (срок — сегодня).",
        len(homeworks),
    )


def setup_scheduler(bot) -> AsyncIOScheduler:
    """
    Создаёт и запускает планировщик задач.
    Вызывать один раз, когда уже есть запущенный event loop
    (например, внутри start_tg() в main.py) и объект бота.
    """
    scheduler = AsyncIOScheduler(timezone=TIMEZONE)

    scheduler.add_job(
        notify_upcoming_homework,
        trigger=CronTrigger(hour=16, minute=42, timezone=TIMEZONE),
        kwargs={"bot": bot},
        id="hw_notify_upcoming",
        replace_existing=True,
        coalesce=True,
        # если бот в этот момент лежал — догонит задачу в течение часа
        misfire_grace_time=3600,
    )

    scheduler.add_job(
        deactivate_due_homework,
        trigger=CronTrigger(hour=20, minute=0, timezone=TIMEZONE),
        id="hw_deactivate_due",
        replace_existing=True,
        coalesce=True,
        misfire_grace_time=3600,
    )

    scheduler.start()
    logger.info("Планировщик задач ДЗ запущен (11:00 и 20:00 МСК).")
    return scheduler