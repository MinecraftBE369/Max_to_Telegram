from aiogram import Bot, Dispatcher
from aiogram.client.default import DefaultBotProperties
from aiogram.client.session.aiohttp import AiohttpSession
from pymax import Client

from config import BOT_TOKEN, MAX_PHONE_NUMBER, PROXY_URL

# Инициализация ботов вынесена в отдельный модуль, чтобы объекты
# tg_bot/tg_dp/max_client были едиными на весь проект и их можно было
# импортировать в любом хэндлере без риска создать дубликаты.

# AiohttpSession с прокси — все запросы aiogram к Telegram Bot API
# пойдут через локальный прокси PROXY_URL (если он задан).
tg_session = AiohttpSession(proxy=PROXY_URL)

# Бот Telegram. parse_mode="HTML" задан здесь один раз для всех методов
# (send_message, send_photo, edit_message_text, InputMedia* и т.д.), поэтому
# в отдельных вызовах parse_mode указывать не нужно.
# ВАЖНО: любой пользовательский текст перед отправкой нужно экранировать
# через html.escape(), иначе символы < > & сломают разметку.
tg_bot = Bot(
    token=BOT_TOKEN,
    session=tg_session,
    default=DefaultBotProperties(parse_mode="HTML"),
)

# Диспетчер aiogram — сюда в main.py подключаются роутеры
tg_dp = Dispatcher()

# Юзер-бот MAX (pymax работает через обычный аккаунт, а не через Bot API,
# поэтому здесь номер телефона, а не токен)
max_client = Client(
    phone=MAX_PHONE_NUMBER,      # номер аккаунта MAX
    work_dir="max_cache",        # папка для служебных файлов/кэша сессии
    session_name="main_max.db",  # файл с сохранённой сессией авторизации
)