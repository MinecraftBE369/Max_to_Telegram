import os
from dotenv import load_dotenv

# Загружаем переменные из .env
load_dotenv()

# Получаем токен
BOT_TOKEN = os.getenv("BOT_TOKEN")

PROXY_URL = "http://127.0.0.1:10809"  # локальный прокси, через который aiogram стучится в Telegram Bot API

# id чатов MAX, сообщения из которых бот пересылает в Telegram (см. handlers/max_to_tg.py).
# Сообщения из любых других чатов MAX полностью игнорируются.
TARGET_CHATS = [
    -78278280799710,
    -78433640043983,
    180208253,
    0
]

TG_GROUP_ID = -1004321854656  # id Telegram-группы, куда пересылаются сообщения из MAX и рассылаются ДЗ
TG_THEME_ID = 1070             # id темы (топика) внутри этой группы, если в ней включены темы/форум

# user_id телеграм-пользователей, которым разрешены админские команды ДЗ
# (/hw_add, /hw_active, /hw_send). Узнать свой user_id можно, например,
# у бота @userinfobot
ADMINS = [
    1172550236,
    5146964016
]