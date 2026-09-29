from datetime import datetime

from sqlalchemy import BigInteger, Boolean, Column, Date, DateTime, Integer, String, Text, UniqueConstraint
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.orm import declarative_base

Base = declarative_base()


class User(Base):
    __tablename__ = "users"

    id = Column(Integer, primary_key=True, autoincrement=True)
    user_id = Column(BigInteger, unique=True, nullable=False)
    user_name = Column(String, nullable=True)
    first_name = Column(String, nullable=True)
    count_aura = Column(Integer, default=0)


class Homework(Base):
    __tablename__ = "homework"

    id = Column(Integer, primary_key=True, autoincrement=True)
    subject = Column(String, nullable=False)
    text = Column(Text, nullable=True)
    due_date = Column(DateTime, nullable=True)
    is_active = Column(Boolean, default=True)  # True — актуальное ДЗ, False — сделано / архивировано

    # Хранение медиафайлов (для пересылки/повторной отправки в Telegram)
    media_id = Column(String, nullable=True)    # Telegram file_id
    media_type = Column(String, nullable=True)  # 'photo', 'video', 'document', 'voice'

    # Дата и время создания записи (автоматически ставит текущий UTC timestamp)
    created_at = Column(DateTime, default=datetime.utcnow)


class AuraDailyLimit(Base):
    """
    Учёт суточных лимитов ауры: сколько конкретный пользователь СЕГОДНЯ
    уже выдал (+aura) и сколько снял у других (-aura). Нужна отдельная
    строка на каждого пользователя на каждый день.
    """
    __tablename__ = "aura_daily_limit"
    __table_args__ = (
        # у одного пользователя может быть только одна запись на конкретную дату
        UniqueConstraint("user_id", "date", name="uq_aura_daily_limit_user_date"),
    )

    id = Column(Integer, primary_key=True, autoincrement=True)
    user_id = Column(BigInteger, nullable=False)  # тот, кто выдаёт/снимает ауру
    date = Column(Date, nullable=False)            # день (по МСК), за который считается лимит

    given = Column(Integer, default=0)  # сколько ауры уже выдано (+aura) сегодня
    taken = Column(Integer, default=0)  # сколько ауры уже снято (-aura) сегодня

class MessageMap(Base):
    """
    Связь сообщения MAX с сообщениями, которые бот отправил в Telegram.
    Нужна, чтобы при редактировании сообщения в MAX отредактировать его копию в TG.
    """
    __tablename__ = "message_map"
    __table_args__ = (
        UniqueConstraint("max_chat_id", "max_message_id", name="uq_message_map_max"),
    )

    id = Column(Integer, primary_key=True, autoincrement=True)
    max_chat_id = Column(String, nullable=False)
    max_message_id = Column(String, nullable=False)

    tg_text_msg_id = Column(Integer, nullable=True)     # id TG-сообщения с обычным текстом (если текст ушёл отдельно)
    tg_caption_msg_id = Column(Integer, nullable=True)  # id TG-сообщения (медиа), у которого текст в подписи

    # Данные для пересборки текста при редактировании
    chat_title = Column(String, nullable=True)
    sender_name = Column(String, nullable=True)
    forward_block = Column(Text, nullable=True)         # готовый HTML-блок "Переслано от ..."


# Асинхронный движок SQLAlchemy. Драйвер "aiosqlite" — асинхронная обёртка
# над sqlite3, без него create_async_engine с sqlite не заработает.
# Установить: pip install aiosqlite
engine = create_async_engine("sqlite+aiosqlite:///database.db")

# async_sessionmaker вместо обычного sessionmaker — фабрика асинхронных сессий.
# expire_on_commit=False — чтобы после commit() можно было спокойно читать
# атрибуты объекта (например hw.id), не обращаясь снова к БД.
Session = async_sessionmaker(bind=engine, expire_on_commit=False)


async def init_db():
    """Создаёт таблицы в БД. Полноценная async-функция, вызывать с await."""
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)