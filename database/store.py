from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

from sqlalchemy import JSON, Boolean, ForeignKey, String, UniqueConstraint, event
from sqlalchemy.engine import URL
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


def now():
    return datetime.now(UTC).isoformat(timespec="milliseconds")


class Base(DeclarativeBase):
    pass


class Conversation(Base):
    __tablename__ = "conversations"
    __table_args__ = (UniqueConstraint("channel", "user_id"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    channel: Mapped[str]
    user_id: Mapped[str]
    session_id: Mapped[str] = mapped_column(default=lambda: uuid4().hex)
    stage: Mapped[str] = mapped_column(default="chat")
    brief: Mapped[str] = mapped_column(default="")
    consent_at: Mapped[str | None]


class Message(Base):
    __tablename__ = "messages"
    id: Mapped[int] = mapped_column(primary_key=True)
    channel: Mapped[str]
    user_id: Mapped[str]
    session_id: Mapped[str] = mapped_column(index=True)
    role: Mapped[str]
    text: Mapped[str]
    at: Mapped[str] = mapped_column(default=now)
    for_model: Mapped[bool] = mapped_column(Boolean)
    presentation: Mapped[dict | None] = mapped_column(JSON)


class Receipt(Base):
    __tablename__ = "receipts"
    channel: Mapped[str] = mapped_column(primary_key=True)
    user_id: Mapped[str] = mapped_column(primary_key=True)
    event_id: Mapped[str] = mapped_column(String(100), primary_key=True)
    reply: Mapped[dict] = mapped_column(JSON)


class Lead(Base):
    __tablename__ = "leads"
    id: Mapped[int] = mapped_column(primary_key=True)
    conversation_id: Mapped[int] = mapped_column(ForeignKey("conversations.id"))
    session_id: Mapped[str]
    channel: Mapped[str]
    task: Mapped[str]
    contact: Mapped[str]
    consent_at: Mapped[str]
    created_at: Mapped[str] = mapped_column(default=now)
    status: Mapped[str] = mapped_column(default="pending")


class Store:
    def __init__(self, path: Path):
        path.parent.mkdir(parents=True, exist_ok=True)
        self.engine = create_async_engine(
            URL.create("sqlite+aiosqlite", database=str(path)),
            connect_args={"timeout": 15},
        )

        @event.listens_for(self.engine.sync_engine, "connect")
        def configure(conn, record):
            conn.execute("PRAGMA foreign_keys=ON")

        self.session = async_sessionmaker(self.engine, expire_on_commit=False)

    async def start(self):
        async with self.engine.begin() as conn:
            await conn.exec_driver_sql("PRAGMA journal_mode=WAL")
            await conn.run_sync(Base.metadata.create_all)
