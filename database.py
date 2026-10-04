from datetime import datetime, timezone
from pathlib import Path

from sqlalchemy import (
    BigInteger,
    Boolean,
    Column,
    Date,
    DateTime,
    Integer,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.orm import declarative_base

Base = declarative_base()


def _utcnow() -> datetime:
    """
    Текущее UTC-время без tzinfo (SQLite не хранит часовые пояса).
    Замена устаревшему datetime.utcnow().
    """
    return datetime.now(timezone.utc).replace(tzinfo=None)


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
    # True — актуальное ДЗ, False — сделано / архивировано
    is_active = Column(Boolean, default=True)

    # Хранение медиафайлов (для повторной отправки в Telegram)
    media_id = Column(String, nullable=True)    # Telegram file_id
    # 'photo', 'video', 'document', 'voice', 'audio'
    media_type = Column(String, nullable=True)

    # Дата и время создания записи (UTC)
    created_at = Column(DateTime, default=_utcnow)


class AuraDailyLimit(Base):
    """
    Учёт суточных лимитов ауры: сколько конкретный пользователь СЕГОДНЯ
    уже выдал (+aura) и сколько снял у других (-aura). Нужна отдельная
    строка на каждого пользователя на каждый день.
    """
    __tablename__ = "aura_daily_limit"
    __table_args__ = (
        # у одного пользователя только одна запись на конкретную дату
        UniqueConstraint(
            "user_id", "date", name="uq_aura_daily_limit_user_date"
        ),
    )

    id = Column(Integer, primary_key=True, autoincrement=True)
    # тот, кто выдаёт/снимает ауру
    user_id = Column(BigInteger, nullable=False)
    # день (по МСК), за который считается лимит
    date = Column(Date, nullable=False)

    given = Column(Integer, default=0)  # выдано (+aura) сегодня
    taken = Column(Integer, default=0)  # снято (-aura) сегодня


class MessageMap(Base):
    """
    Связь сообщения MAX с сообщениями, которые бот отправил в Telegram.
    Нужна, чтобы при редактировании сообщения в MAX отредактировать его
    копию в TG.
    """
    __tablename__ = "message_map"
    __table_args__ = (
        UniqueConstraint(
            "max_chat_id", "max_message_id", name="uq_message_map_max"
        ),
    )

    id = Column(Integer, primary_key=True, autoincrement=True)
    max_chat_id = Column(String, nullable=False)
    max_message_id = Column(String, nullable=False)

    # id TG-сообщения с обычным текстом (если текст ушёл отдельно)
    tg_text_msg_id = Column(Integer, nullable=True)
    # id TG-сообщения (медиа), у которого текст в подписи
    tg_caption_msg_id = Column(Integer, nullable=True)

    # Данные для пересборки текста при редактировании
    chat_title = Column(String, nullable=True)
    sender_name = Column(String, nullable=True)
    # готовый HTML-блок "Переслано от ..."
    forward_block = Column(Text, nullable=True)


# Путь к БД считаем от расположения этого файла, а не от текущей папки
# запуска — иначе при старте из другого каталога создастся новая пустая БД.
DB_PATH = Path(__file__).resolve().parent / "database.db"

# Асинхронный движок SQLAlchemy. Драйвер "aiosqlite" — асинхронная обёртка
# над sqlite3. timeout увеличен, т.к. TG- и MAX-части могут работать
# отдельными процессами и писать в один файл (иначе "database is locked").
engine = create_async_engine(
    f"sqlite+aiosqlite:///{DB_PATH}",
    connect_args={"timeout": 30},
)

# expire_on_commit=False — чтобы после commit() можно было читать
# атрибуты объекта (например hw.id), не обращаясь снова к БД.
Session = async_sessionmaker(bind=engine, expire_on_commit=False)


async def init_db() -> None:
    """Создаёт таблицы в БД. Вызывать с await."""
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)