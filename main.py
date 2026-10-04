import asyncio
import logging
import sys
from logging.handlers import RotatingFileHandler

from database import init_db
from handlers.aura import router as ar
from handlers.homework import router as hwr
from handlers.max_to_tg import max_router as mr
from handlers.utils import router as ur
from loader import max_client, tg_bot, tg_dp
from scheduler import setup_scheduler

# =========================================================
# Настройка логирования по отдельным файлам
# =========================================================

LOG_FORMAT = "%(asctime)s [%(levelname)s] %(name)s: %(message)s"
DATE_FORMAT = "%H:%M:%S %d.%m.%Y"
formatter = logging.Formatter(LOG_FORMAT, datefmt=DATE_FORMAT)


def create_file_handler(filename: str) -> RotatingFileHandler:
    """Создаёт ротируемый обработчик файлов (макс. 5 МБ, 2 архива)."""
    handler = RotatingFileHandler(
        filename,
        maxBytes=5 * 1024 * 1024,
        backupCount=2,
        encoding="utf-8",
    )
    handler.setFormatter(formatter)
    return handler


# 1. Глобальный лог приложения (bot.log)
root_logger = logging.getLogger()
root_logger.setLevel(logging.INFO)
root_logger.addHandler(create_file_handler("bot.log"))

# Дублирование главного лога в консоль
console_handler = logging.StreamHandler(sys.stdout)
console_handler.setFormatter(formatter)
root_logger.addHandler(console_handler)

# 2-5. Отдельные логи библиотек. propagate=False — чтобы не дублировать
# их записи в root_logger.
for _name, _file in (
    ("aiogram", "aiogram.log"),
    ("pymax", "pymax.log"),
    ("sqlalchemy.engine", "sqlalchemy.log"),
    ("apscheduler", "scheduler.log"),
):
    _lib_logger = logging.getLogger(_name)
    _lib_logger.setLevel(logging.INFO)
    _lib_logger.addHandler(create_file_handler(_file))
    _lib_logger.propagate = False

logger = logging.getLogger(__name__)


# =========================================================
# Функции запуска сервисов
# =========================================================
async def start_tg() -> None:
    """Запуск Telegram бота (aiogram) вместе с планировщиком."""
    logger.info("Запуск Telegram бота (aiogram)...")

    # Сбрасываем накопившиеся за время офлайна апдейты
    await tg_bot.delete_webhook(drop_pending_updates=True)

    # Планировщик нужно запускать внутри работающего event loop.
    # Ссылку держим у себя, чтобы корректно остановить при выходе.
    scheduler = setup_scheduler(tg_bot)
    try:
        await tg_dp.start_polling(tg_bot)
    finally:
        scheduler.shutdown(wait=False)


async def start_max() -> None:
    """Запуск UserBot MAX (pymax)."""
    logger.info("Запуск UserBot MAX (pymax)...")
    await max_client.start()


async def run(mode: str) -> None:
    """
    Запуск в нужном режиме:
    tg  — только Telegram-бот,
    max — только UserBot MAX,
    all — оба параллельно в одном процессе.
    """
    await init_db()

    if mode in ("tg", "all"):
        tg_dp.include_router(ur)
        tg_dp.include_router(hwr)
        tg_dp.include_router(ar)
    if mode in ("max", "all"):
        max_client.include_router(mr)

    try:
        if mode == "tg":
            await start_tg()
        elif mode == "max":
            await start_max()
        else:
            logger.info("--- ЗАПУСК СИСТЕМЫ (TG + MAX) ---")
            results = await asyncio.gather(
                start_tg(), start_max(), return_exceptions=True
            )
            # Проверка на падения внутри сервисов
            for result in results:
                if isinstance(result, Exception):
                    logger.error(
                        "Критическое исключение в работе сервиса:",
                        exc_info=result,
                    )
    finally:
        # Закрываем сессию aiohttp в том же event loop, где она создавалась
        # (закрытие в новом loop, как было раньше, работать не может).
        await tg_bot.session.close()


if __name__ == "__main__":
    run_mode = sys.argv[1].lower() if len(sys.argv) > 1 else "all"
    if run_mode not in ("tg", "max"):
        run_mode = "all"

    try:
        asyncio.run(run(run_mode))
    except (KeyboardInterrupt, SystemExit):
        logger.info("Остановка всех процессов пользователем...")