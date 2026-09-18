import asyncio
import logging
from logging.handlers import RotatingFileHandler
import sys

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
        encoding="utf-8"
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

# 2. Логгер для aiogram (aiogram.log)
aiogram_logger = logging.getLogger("aiogram")
aiogram_logger.setLevel(logging.INFO)
aiogram_logger.addHandler(create_file_handler("aiogram.log"))
aiogram_logger.propagate = False  # Не дублировать в root_logger

# 3. Логгер для PyMax (pymax.log)
pymax_logger = logging.getLogger("pymax")
pymax_logger.setLevel(logging.INFO)
pymax_logger.addHandler(create_file_handler("pymax.log"))
pymax_logger.propagate = False

# 4. Логгер для SQLAlchemy (sqlalchemy.log)
sqlalchemy_logger = logging.getLogger("sqlalchemy.engine")
sqlalchemy_logger.setLevel(logging.INFO)
sqlalchemy_logger.addHandler(create_file_handler("sqlalchemy.log"))
sqlalchemy_logger.propagate = False

# 5. Логгер для APScheduler (scheduler.log)
scheduler_logger = logging.getLogger("apscheduler")
scheduler_logger.setLevel(logging.INFO)
scheduler_logger.addHandler(create_file_handler("scheduler.log"))
scheduler_logger.propagate = False


# =========================================================
# Функция запуска Telegram бота (aiogram)
# =========================================================
async def start_tg():
    logging.info("Запуск Telegram бота (aiogram)...")
    
    # Сбрасываем нераспределенные апдейты за время офлайна
    await tg_bot.delete_webhook(drop_pending_updates=True)

    # Запускаем планировщик задач внутри активного event loop
    setup_scheduler(tg_bot)

    # Старт поллинга
    await tg_dp.start_polling(tg_bot)


# =========================================================
# Функция запуска MAX UserBot (pymax)
# =========================================================
async def start_max():
    logging.info("Запуск UserBot MAX (pymax)...")
    await max_client.start()


# =========================================================
# Функции запуска в раздельных режимах (tg / max / all)
# =========================================================
async def run_tg_only():
    """Запуск только Telegram-бота: init_db + подключение TG-роутеров."""
    await init_db()
    tg_dp.include_router(ur)
    tg_dp.include_router(hwr)
    tg_dp.include_router(ar)
    await start_tg()


async def run_max_only():
    """Запуск только UserBot MAX: init_db + подключение MAX-роутера."""
    await init_db()
    max_client.include_router(mr)
    await start_max()


# =========================================================
# Главная функция асинхронного запуска (оба бота вместе)
# =========================================================
async def main():
    # 1. Инициализируем таблицы БД
    await init_db()

    # 2. Подключаем роутеры Telegram
    tg_dp.include_router(ur)
    tg_dp.include_router(hwr)
    tg_dp.include_router(ar)

    # 3. Подключаем роутер MAX
    max_client.include_router(mr)

    logging.info("--- ЗАПУСК СИСТЕМЫ (TG + MAX) ---")

    # 4. Запускаем обоих ботов параллельно в одном процессе
    results = await asyncio.gather(
        start_tg(),
        start_max(),
        return_exceptions=True
    )

    # Проверка на падения внутри сервисов
    for result in results:
        if isinstance(result, Exception):
            logging.error("Критическое исключение в работе сервиса:", exc_info=result)


if __name__ == "__main__":
    try:
        mode = sys.argv[1].lower() if len(sys.argv) > 1 else "all"

        if mode == "tg":
            asyncio.run(run_tg_only())
        elif mode == "max":
            asyncio.run(run_max_only())
        else:
            asyncio.run(main())
    except (KeyboardInterrupt, SystemExit):
        logging.info("Остановка всех процессов пользователем...")
    finally:
        # Безопасное закрытие сессии aiohttp при остановке
        try:
            loop = asyncio.new_event_loop()
            loop.run_until_complete(tg_bot.session.close())
            loop.close()
        except Exception:
            pass