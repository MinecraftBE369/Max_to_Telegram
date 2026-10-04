import os

from dotenv import load_dotenv

# Загружаем переменные из .env
load_dotenv()

BOT_TOKEN = os.getenv("BOT_TOKEN")
MAX_PHONE_NUMBER = os.getenv("MAX_PHONE_NUMBER")

# Падаем сразу и понятно, а не где-то глубоко внутри aiogram/pymax
if not BOT_TOKEN:
    raise RuntimeError("BOT_TOKEN не задан: добавьте его в файл .env")
if not MAX_PHONE_NUMBER:
    raise RuntimeError("MAX_PHONE_NUMBER не задан: добавьте его в файл .env")

# Локальный прокси, через который aiogram стучится в Telegram Bot API.
# Можно переопределить через .env; пустое значение отключает прокси.
PROXY_URL = os.getenv("PROXY_URL", "http://127.0.0.1:10809") or None

# Часовой пояс, по которому считаются «сегодня/завтра» для ДЗ и работает
# планировщик (чтобы не зависеть от часового пояса сервера).
TIMEZONE = "Europe/Moscow"

# id чатов MAX, сообщения из которых бот пересылает в Telegram
# (см. handlers/max_to_tg.py). Сообщения из других чатов игнорируются.
TARGET_CHATS = [
    -78278280799710,
    -78433640043983,
    180208253,
]

# id Telegram-группы, куда пересылаются сообщения из MAX и рассылаются ДЗ
TG_GROUP_ID = -1004321854656
# id темы (топика) внутри этой группы, если в ней включены темы/форум
TG_THEME_ID = 1070

# user_id телеграм-пользователей, которым разрешены админские команды ДЗ
# (/hw_add, /hw_active, /hw_send). Узнать свой user_id можно командой
# /user_info или у бота @userinfobot
ADMINS = [
    1172550236,
    5146964016,
]