"""
Модели базы данных.

Таблицы:
- News: сырые новости, собранные из RSS
- Signal: результат AI-анализа новости (актив, направление, уверенность)
- Outcome: что реально произошло с ценой актива после сигнала (для проверки точности)
"""
from datetime import datetime, timezone

from sqlalchemy import (
    create_engine, Column, Integer, String, Text, DateTime, Float, Boolean, ForeignKey
)
from sqlalchemy.orm import declarative_base, relationship, sessionmaker
from sqlalchemy import event, inspect, text
from app.config import settings

Base = declarative_base()


def _utc_now() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


class News(Base):
    __tablename__ = "news"

    id = Column(Integer, primary_key=True, index=True)
    source = Column(String(255))
    title = Column(Text)
    link = Column(String(1000), unique=True)
    published_at = Column(DateTime, default=_utc_now)
    fetched_at = Column(DateTime, default=_utc_now)
    normalized_title_hash = Column(String(64), nullable=True, index=True)

    signals = relationship("Signal", back_populates="news")
    asset_processing = relationship("NewsAssetProcessing", back_populates="news")


class NewsAssetProcessing(Base):
    """Tracks per-asset AI processing status for each news item."""
    __tablename__ = "news_asset_processing"

    news_id = Column(Integer, ForeignKey("news.id"), primary_key=True)
    asset = Column(String(50), primary_key=True)
    processed_at = Column(DateTime, default=_utc_now)

    news = relationship("News", back_populates="asset_processing")


class Signal(Base):
    __tablename__ = "signals"

    id = Column(Integer, primary_key=True, index=True)
    news_id = Column(Integer, ForeignKey("news.id"))

    asset = Column(String(50), index=True)      # например XAUUSD, BTCUSD, NASDAQ
    direction = Column(String(10))               # UP / DOWN / NEUTRAL
    confidence = Column(Float)                    # 0-100, уверенность AI
    reasoning = Column(Text)                       # объяснение от AI
    signal_strength = Column(Float)                # итоговый балл с учётом кол-ва похожих новостей

    created_at = Column(DateTime, default=_utc_now)
    sent_to_telegram = Column(Boolean, default=False)

    news = relationship("News", back_populates="signals")
    outcomes = relationship("Outcome", back_populates="signal")


class Outcome(Base):
    """
    Запись о том, что случилось с ценой актива через N часов после сигнала.
    Нужна для того, чтобы со временем посчитать реальную точность системы.
    """
    __tablename__ = "outcomes"

    id = Column(Integer, primary_key=True, index=True)
    signal_id = Column(Integer, ForeignKey("signals.id"))

    price_at_signal = Column(Float, nullable=True)
    price_after_1h = Column(Float, nullable=True)
    price_after_4h = Column(Float, nullable=True)
    price_after_24h = Column(Float, nullable=True)

    was_correct = Column(Boolean, nullable=True)  # заполняется после проверки
    checked_at = Column(DateTime, nullable=True)

    signal = relationship("Signal", back_populates="outcomes")


class Trade(Base):
    """A journal entry for a trade — opened and eventually closed."""
    __tablename__ = "trades"

    id = Column(Integer, primary_key=True, index=True)
    asset = Column(String(50), index=True)
    direction = Column(String(10))                   # "BUY" or "SELL"
    entry_price = Column(Float)
    exit_price = Column(Float, nullable=True)
    stop_loss = Column(Float, nullable=True)
    take_profit = Column(Float, nullable=True)
    opened_at = Column(DateTime, default=_utc_now)
    closed_at = Column(DateTime, nullable=True)
    result_pips = Column(Float, nullable=True)
    result_pct = Column(Float, nullable=True)
    strategy_tag = Column(String(100), nullable=True)
    notes = Column(Text, nullable=True)
    status = Column(String(10), default="OPEN")       # "OPEN" or "CLOSED"


# --- Engine и сессия ---
engine = create_engine(
    settings.DATABASE_URL,
    connect_args={"check_same_thread": False} if "sqlite" in settings.DATABASE_URL else {}
)

if "sqlite" in settings.DATABASE_URL:
    @event.listens_for(engine, "connect")
    def _set_sqlite_pragma(dbapi_connection, connection_record):
        cursor = dbapi_connection.cursor()
        for pragma in settings.SQLITE_PRAGMAS:
            try:
                cursor.execute(pragma)
            except Exception:
                pass
        cursor.close()

SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)


def init_db():
    """Создаёт все таблицы, если их ещё нет."""
    Base.metadata.create_all(bind=engine)

    with engine.begin() as conn:
        inspector = inspect(conn)
        news_columns = {c["name"] for c in inspector.get_columns("news")}
        if "normalized_title_hash" not in news_columns:
            conn.execute(
                text("ALTER TABLE news ADD COLUMN normalized_title_hash VARCHAR(64)")
            )


def get_db():
    """Генератор сессии для FastAPI Depends()."""
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()