import asyncio
import logging
from datetime import datetime, timedelta

from apscheduler.schedulers.asyncio import AsyncIOScheduler
from apscheduler.triggers.cron import CronTrigger
from sqlalchemy import select

from config import TG_GROUP_ID, TG_THEME_ID
from database import Homework, Session
from handlers.homework import deliver_homework

logger = logging.getLogger(__name__)

MOSCOW_TZ = "Europe/Moscow"

# Пауза между сообщениями рассылки (в секундах), чтобы бот не выстрелил
# в чат сразу пачкой из нескольких ДЗ, если их назначено на один день
SEND_DELAY_SECONDS = 5


def _day_bounds(day) -> tuple[datetime, datetime]:
    """Начало и конец суток для переданной даты — чтобы сравнивать DateTime-поле due_date по дню."""
    start = datetime(day.year, day.month, day.day, 0, 0, 0)
    end = datetime(day.year, day.month, day.day, 23, 59, 59)
    return start, end


async def notify_upcoming_homework(bot) -> None:
    """
    Запускается в 11:00 по МСК каждый день.
    Ищет все активные ДЗ, срок сдачи которых — завтра, и рассылает
    напоминания о них в тему группы (с вложением, если оно прикреплено).
    """
    tomorrow = (datetime.now() + timedelta(days=1)).date()
    start, end = _day_bounds(tomorrow)

    async with Session() as session:
        result = await session.execute(
            select(Homework)
            .where(Homework.is_active == True)  # noqa: E712 — сравнение с True тут осознанное, так принято в SQLAlchemy
            .where(Homework.due_date >= start)
            .where(Homework.due_date <= end)
        )
        homeworks = result.scalars().all()

    if not homeworks:
        logger.info("Рассылка напоминаний о ДЗ: на завтра ничего не назначено.")
        return

    logger.info(f"Рассылка напоминаний о ДЗ: найдено {len(homeworks)} заданий на завтра.")

    for hw in homeworks:
        try:
            await deliver_homework(bot, hw, chat_id=TG_GROUP_ID, message_thread_id=TG_THEME_ID)
            logger.info(f"Напоминание о ДЗ #{hw.id} отправлено.")
        except Exception as e:
            logger.error(f"Не удалось разослать напоминание о ДЗ #{hw.id}: {e}")

        # небольшая пауза между сообщениями, чтобы не заспамить чат разом
        await asyncio.sleep(SEND_DELAY_SECONDS)


async def deactivate_due_homework() -> None:
    """
    Запускается в 20:00 по МСК каждый день.
    Все ДЗ, у которых срок сдачи — сегодня, автоматически переводятся
    в архив (is_active = False), чтобы больше не попадать в рассылку.
    """
    today = datetime.now().date()
    start, end = _day_bounds(today)

    async with Session() as session:
        result = await session.execute(
            select(Homework)
            .where(Homework.is_active == True)  # noqa: E712
            .where(Homework.due_date >= start)
            .where(Homework.due_date <= end)
        )
        homeworks = result.scalars().all()

        for hw in homeworks:
            hw.is_active = False

        await session.commit()

    logger.info(f"Авто-архивация ДЗ: в архив переведено {len(homeworks)} заданий (срок — сегодня).")


def setup_scheduler(bot) -> AsyncIOScheduler:
    """
    Создаёт и запускает планировщик задач.
    Вызывать один раз, когда уже есть запущенный event loop
    (например, внутри start_tg() в main.py) и объект бота.
    """
    scheduler = AsyncIOScheduler(timezone=MOSCOW_TZ)

    scheduler.add_job(
        notify_upcoming_homework,
        trigger=CronTrigger(hour=11, minute=0, timezone=MOSCOW_TZ),
        kwargs={"bot": bot},
        id="hw_notify_upcoming",
        replace_existing=True,
        misfire_grace_time=3600,  # если бот в этот момент лежал — всё равно догонит задачу в течение часа
    )

    scheduler.add_job(
        deactivate_due_homework,
        trigger=CronTrigger(hour=20, minute=0, timezone=MOSCOW_TZ),
        id="hw_deactivate_due",
        replace_existing=True,
        misfire_grace_time=3600,
    )

    scheduler.start()
    logger.info("Планировщик задач ДЗ запущен (11:00 и 20:00 МСК).")
    return scheduler