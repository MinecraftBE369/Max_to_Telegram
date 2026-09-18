from aiogram import Bot
from aiogram.client.session.aiohttp import AiohttpSession
from aiogram import Dispatcher
from dotenv import load_dotenv
import os

from pymax import Client

from config import BOT_TOKEN, PROXY_URL

load_dotenv()

# Считываем номер из .env
MAX_PHONE_NUMBER = os.getenv("MAX_PHONE_NUMBER")

# Инициализация бота Telegram вынесена в отдельный модуль,
# чтобы объекты tg_bot/tg_dp/max_client были едиными на весь проект
# и их можно было импортировать в любом хэндлере без риска создать дубликаты.

# AiohttpSession с прокси — все запросы aiogram к Telegram Bot API
# пойдут через локальный прокси PROXY_URL (например, если Telegram
# заблокирован напрямую в сети, где крутится бот).
tg_session = AiohttpSession(proxy=PROXY_URL)

# Сам объект бота Telegram: токен берём из .env через config.py
tg_bot = Bot(token=BOT_TOKEN, session=tg_session)

# Диспетчер aiogram — сюда в main.py подключаются роутеры (utils, homework и т.д.)
tg_dp = Dispatcher()

# инициализация юзер-бота MAX (библиотека pymax работает через обычный
# аккаунт, а не через Bot API, поэтому здесь номер телефона, а не токен)
max_client = Client(
    phone=MAX_PHONE_NUMBER, # номер аккаунта MAX, от имени которого работает бот
    work_dir="max_cache",   # папка для служебных файлов/кэша сессии pymax
    session_name="main_max.db"  # файл с сохранённой сессией авторизации
)