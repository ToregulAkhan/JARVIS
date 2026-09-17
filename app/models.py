"""
Модели базы данных.

Таблицы:
- News: сырые новости, собранные из RSS
- Signal: результат AI-анализа новости (актив, направление, уверенность)
- Outcome: что реально произошло с ценой актива после сигнала (для проверки точности)
- GoldNewsCache: кэш AI-результатов (релевантность + перевод) для Gold News
"""
from contextlib import contextmanager
from datetime import datetime, timezone
from typing import Generator

from sqlalchemy import (
    create_engine, Column, Integer, String, Text, Date, DateTime, Float, Boolean, ForeignKey
)
from sqlalchemy.orm import declarative_base, relationship, sessionmaker, Session
from sqlalchemy.ext.hybrid import hybrid_property
from sqlalchemy import event, inspect, text
from app.config import settings

Base = declarative_base()


def _utc_now() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


class COTReport(Base):
    """COMEX Gold, Legacy futures only. report_date is the Tuesday as-of date."""
    __tablename__ = "cot_reports"

    id = Column(Integer, primary_key=True)
    report_date = Column(Date, nullable=False, unique=True, index=True)
    non_commercial_long = Column(Integer, nullable=False)
    non_commercial_short = Column(Integer, nullable=False)
    non_commercial_spreading = Column(Integer, nullable=False)
    commercial_long = Column(Integer, nullable=False)
    commercial_short = Column(Integer, nullable=False)
    open_interest = Column(Integer, nullable=False)
    # None means the preceding week's report was unavailable, not zero change.
    change_net_position = Column(Integer, nullable=True)
    created_at = Column(DateTime, nullable=False, default=_utc_now)

    @hybrid_property
    def net_position_non_commercial(self):
        return self.non_commercial_long - self.non_commercial_short

    @hybrid_property
    def net_position_commercial(self):
        return self.commercial_long - self.commercial_short


class News(Base):
    __tablename__ = "news"

    id = Column(Integer, primary_key=True, index=True)
    source = Column(String(255))
    title = Column(Text)
    link = Column(String(1000), unique=True)
    published_at = Column(DateTime, default=_utc_now)
    fetched_at = Column(DateTime, default=_utc_now)
    normalized_title_hash = Column(String(64), nullable=True, index=True)

    # Короткое описание из RSS (<description>/<summary>/<content>). Раньше
    # выбрасывалось при парсинге - из-за этого у AI не было ничего, кроме
    # заголовка. nullable: у всех старых строк остаётся NULL, код это терпит.
    summary = Column(Text, nullable=True)
    # Полный текст статьи, вытянутый по link (app/article_fetcher.py).
    # Кэшируется, чтобы не ходить на сайт повторно при каждом отчёте.
    full_text = Column(Text, nullable=True)
    full_text_fetched_at = Column(DateTime, nullable=True)
    # True = попытка была и провалилась (paywall/JS/403) - больше не долбим
    # этот адрес на каждом отчёте.
    full_text_failed = Column(Boolean, nullable=True, default=False)

    signals = relationship("Signal", back_populates="news")
    asset_processing = relationship("NewsAssetProcessing", back_populates="news")


class NewsAssetProcessing(Base):
    """Tracks per-asset AI processing status for each news item."""
    __tablename__ = "news_asset_processing"

    news_id = Column(Integer, ForeignKey("news.id", ondelete="CASCADE"), primary_key=True)
    asset = Column(String(50), primary_key=True)
    processed_at = Column(DateTime, default=_utc_now)

    news = relationship("News", back_populates="asset_processing")


class GoldNewsCache(Base):
    """
    Caches AI results (relevance + translation + severity) for Gold News display.
    
    Follows the same pattern as NewsAssetProcessing — once a news item
    has been processed for Gold, it is never sent to the AI again.
    """
    __tablename__ = "gold_news_cache"

    news_id = Column(Integer, ForeignKey("news.id", ondelete="CASCADE"), primary_key=True)
    relevant_to_gold = Column(Boolean, nullable=False)
    severity = Column(String(10), nullable=True)
    translated_title = Column(Text, nullable=True)
    processed_at = Column(DateTime, default=_utc_now)

    news = relationship("News")


class EconomicEvent(Base):
    """Archived economic-calendar events (ForexFactory), accumulated over time
    because the free feed only exposes ~this week + last week — long lookback
    periods (15d/30d) rely on what this bot has stored itself."""
    __tablename__ = "economic_events"

    id = Column(Integer, primary_key=True, index=True)
    event_date = Column(DateTime, index=True)  # UTC instant of the event
    currency = Column(String(10), index=True)
    country_ru = Column(String(100))
    title = Column(Text)
    importance = Column(String(20))  # "High" / "Medium"
    forecast = Column(String(100), nullable=True)
    previous = Column(String(100), nullable=True)
    actual = Column(String(100), nullable=True)
    fetched_at = Column(DateTime, default=_utc_now)
    dedup_key = Column(String(255), unique=True, index=True)


class Signal(Base):
    __tablename__ = "signals"

    id = Column(Integer, primary_key=True, index=True)
    news_id = Column(Integer, ForeignKey("news.id", ondelete="CASCADE"))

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
    signal_id = Column(Integer, ForeignKey("signals.id", ondelete="CASCADE"))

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
    result_amount = Column(Float, nullable=True)     # absolute PnL amount (positive = profit, negative = loss)
    is_profit = Column(Boolean, nullable=True)        # True = profit, False = loss, None = undefined/unknown
    lot_size = Column(Float, nullable=True)
    strategy_tag = Column(String(100), nullable=True)
    notes = Column(Text, nullable=True)
    reason = Column(Text, nullable=True)              # reason for entering the trade
    status = Column(String(10), default="OPEN")       # "OPEN" or "CLOSED"
    broker_ticket_id = Column(Integer, nullable=True, unique=True, index=True)
    source = Column(String(20), server_default="'manual'", default="manual", nullable=False)

    screenshot_analysis = relationship(
        "ScreenshotAnalysis", back_populates="trade", uselist=False
    )


class ScreenshotAnalysis(Base):
    """Скриншот графика + структурированный AI-анализ (SMC) + логическая сигнатура
    для поиска в Market History. Это и есть "память" трейдера — каждая запись
    результат либо Analyze Screenshot, либо приложения скриншота к Trade Journal."""
    __tablename__ = "screenshot_analyses"

    id = Column(Integer, primary_key=True, index=True)
    asset = Column(String(50), index=True, nullable=True)
    image_path = Column(String(500), nullable=False)
    image_hash = Column(String(64), index=True, nullable=True)
    pattern_direction = Column(String(4), nullable=True)
    raw_analysis_json = Column(Text, nullable=False)
    pattern_tags = Column(Text, nullable=True)
    pattern_summary = Column(Text, nullable=True)
    source = Column(String(20), default="analyze_screenshot")
    trade_id = Column(Integer, ForeignKey("trades.id", ondelete="SET NULL"), nullable=True)
    created_at = Column(DateTime, default=_utc_now)

    trade = relationship("Trade", back_populates="screenshot_analysis", uselist=False)


class BalanceTransaction(Base):
    """Ручное пополнение или снятие средств с торгового счёта."""
    __tablename__ = "balance_transactions"

    id = Column(Integer, primary_key=True, index=True)
    asset = Column(String(50), index=True, nullable=True)  # "XAUUSD" — счёт привязан к активу, как и Trade
    type = Column(String(10))          # "DEPOSIT" или "WITHDRAWAL"
    amount = Column(Float)             # всегда положительное число, знак определяется полем type
    note = Column(Text, nullable=True)
    created_at = Column(DateTime, default=_utc_now)


class BrokerConnectionStatus(Base):
    """Single shared MT5 heartbeat, written by the synchronising process."""
    __tablename__ = "broker_connection_status"

    id = Column(Integer, primary_key=True)
    connected = Column(Boolean, nullable=False, default=False)
    last_sync_at = Column(DateTime, nullable=True)
    status_updated_at = Column(DateTime, nullable=False)
    last_error = Column(Text, nullable=True)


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
        screenshot_columns = {c["name"] for c in inspector.get_columns("screenshot_analyses")}
        if "image_hash" not in screenshot_columns:
            conn.execute(text("ALTER TABLE screenshot_analyses ADD COLUMN image_hash VARCHAR(64)"))
        if "pattern_direction" not in screenshot_columns:
            conn.execute(text("ALTER TABLE screenshot_analyses ADD COLUMN pattern_direction VARCHAR(4)"))
        conn.execute(text("CREATE INDEX IF NOT EXISTS ix_screenshot_analyses_image_hash ON screenshot_analyses (image_hash)"))
        news_columns = {c["name"] for c in inspector.get_columns("news")}
        if "normalized_title_hash" not in news_columns:
            conn.execute(
                text("ALTER TABLE news ADD COLUMN normalized_title_hash VARCHAR(64)")
            )

        # summary / full_text появились позже. Alembic в проекте нет, а
        # Base.metadata.create_all() НЕ добавляет колонки в существующую
        # таблицу - без этого ALTER старая trading_ai.db упала бы на INSERT.
        for column_name, column_ddl in (
            ("summary", "ALTER TABLE news ADD COLUMN summary TEXT"),
            ("full_text", "ALTER TABLE news ADD COLUMN full_text TEXT"),
            (
                "full_text_fetched_at",
                "ALTER TABLE news ADD COLUMN full_text_fetched_at DATETIME",
            ),
            (
                "full_text_failed",
                "ALTER TABLE news ADD COLUMN full_text_failed BOOLEAN",
            ),
        ):
            if column_name not in news_columns:
                conn.execute(text(column_ddl))

        gold_news_cache_columns = {c["name"] for c in inspector.get_columns("gold_news_cache")}
        if "severity" not in gold_news_cache_columns:
            conn.execute(
                text("ALTER TABLE gold_news_cache ADD COLUMN severity VARCHAR(10)")
            )

        trades_columns = {c["name"] for c in inspector.get_columns("trades")}
        if "result_amount" not in trades_columns:
            conn.execute(
                text("ALTER TABLE trades ADD COLUMN result_amount FLOAT")
            )
        if "is_profit" not in trades_columns:
            conn.execute(
                text("ALTER TABLE trades ADD COLUMN is_profit BOOLEAN")
            )
        if "reason" not in trades_columns:
            conn.execute(
                text("ALTER TABLE trades ADD COLUMN reason TEXT")
            )
        if "lot_size" not in trades_columns:
            conn.execute(
                text("ALTER TABLE trades ADD COLUMN lot_size FLOAT")
            )
        if "broker_ticket_id" not in trades_columns:
            conn.execute(
                text("ALTER TABLE trades ADD COLUMN broker_ticket_id INTEGER")
            )
        if "source" not in trades_columns:
            conn.execute(
                text("ALTER TABLE trades ADD COLUMN source VARCHAR(20) DEFAULT 'manual'")
            )
        conn.execute(text(
            "CREATE UNIQUE INDEX IF NOT EXISTS ix_trades_broker_ticket_id "
            "ON trades (broker_ticket_id)"
        ))

        # One-time cleanup of poisoned cache rows from earlier AI failures:
        # rows with translated_title IS NULL were created by technical failures
        # and should be removed so those news items can be retried.
        result = conn.execute(
            text("DELETE FROM gold_news_cache WHERE translated_title IS NULL")
        )
        deleted = result.rowcount
        if deleted:
            import logging
            logging.getLogger(__name__).info(
                f"Cleaned up {deleted} poisoned gold_news_cache row(s) (translated_title IS NULL)"
            )


def get_db():
    """Генератор сессии для FastAPI Depends()."""
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


@contextmanager
def db_session() -> Generator[Session, None, None]:
    """Context manager wrapping get_db() for use in non-FastAPI code.

    Replaces the repeated try/finally pattern:

        db_gen = get_db()
        db = next(db_gen)
        try:
            ...
        finally:
            db.close()
            db_gen.close()

    with:

        with db_session() as db:
            ...
    """
    db_gen = get_db()
    db = next(db_gen)
    try:
        yield db
    finally:
        db.close()
        db_gen.close()
