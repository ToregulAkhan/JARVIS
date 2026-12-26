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
    create_engine, Column, Integer, String, Text, Date, DateTime, Float, Boolean, ForeignKey,
    UniqueConstraint,
)
from sqlalchemy.orm import declarative_base, relationship, sessionmaker, Session
from sqlalchemy.ext.hybrid import hybrid_property
from sqlalchemy import event, inspect, text
from app.config import settings

Base = declarative_base()


def _utc_now() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


class IdempotentOperation(Base):
    # Claim and response are committed together with the financial mutation.
    __tablename__ = "idempotent_operations"
    id = Column(String(64), primary_key=True)
    request_hash = Column(String(64), nullable=False)
    response_json = Column(Text, nullable=True)
    created_at = Column(DateTime, default=_utc_now, nullable=False)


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

    # Retain the small context row while expiring raw article text.
    archived_at = Column(DateTime, nullable=True)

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
    expected_direction = Column(String(7), nullable=True)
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
    # The free ForexFactory feed never populates "actual" (confirmed
    # 2026-10-29) — when it's filled in from an RSS headline instead (see
    # app/calendar_actuals.py), these record how, for display + auditing.
    # None means "actual" (if any) came straight from the feed.
    actual_source = Column(String(20), nullable=True)  # "news_regex" | "news_ai" | "manual"
    actual_source_title = Column(Text, nullable=True)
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
    evaluation_status = Column(String(32), default="pending", nullable=True)
    price_observations = Column(Text, nullable=True)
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

    @property
    def result_kind(self):
        from app.trade_result import result_kind
        return result_kind(self)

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


class VoiceProposal(Base):
    """Durable, single-use confirmation outside the model's tool interface."""
    __tablename__ = "voice_proposals"
    id = Column(String(64), primary_key=True)
    principal = Column(String(128), nullable=False)
    payload = Column(Text, nullable=False)
    expires_at = Column(DateTime, nullable=False)
    token_hash = Column(String(64), nullable=True)
    consumed = Column(Boolean, default=False, nullable=False)


class BrokerConnectionStatus(Base):
    """Single shared MT5 heartbeat, written by the synchronising process."""
    __tablename__ = "broker_connection_status"

    id = Column(Integer, primary_key=True)
    connected = Column(Boolean, nullable=False, default=False)
    last_sync_at = Column(DateTime, nullable=True)
    status_updated_at = Column(DateTime, nullable=False)
    last_error = Column(Text, nullable=True)


class ProviderUsage(Base):
    """Shared request counter for rate-limited external data providers
    (currently Twelve Data), persisted so the bot (main:8000) and web
    server (web_server:8010) processes check the SAME quota instead of
    each guessing from its own in-memory state — see app/twelvedata_data.py.

    `date` holds either a day bucket ("YYYY-MM-DD", for the 800/day quota)
    or a minute bucket ("YYYY-MM-DD HH:MM", for the 8/min quota); `provider`
    distinguishes which ("twelvedata" vs "twelvedata_minute").
    """
    __tablename__ = "provider_usage"

    id = Column(Integer, primary_key=True)
    date = Column(String(16), nullable=False)
    provider = Column(String(32), nullable=False)
    count = Column(Integer, nullable=False, default=0)

    __table_args__ = (
        UniqueConstraint("date", "provider", name="uq_provider_usage_date_provider"),
    )


class ZoneSignal(Base):
    """Deterministic XAUUSD Zone-to-Zone Trend signal emitted by app/zone_signal_engine.py.

    Unique constraint on (asset, mode, trigger_mode, bar_timestamp) prevents
    duplicate Telegram notifications across worker restarts. Also stores zone
    geometry and links to Trade when the user taps «Вошёл в сделку».
    """
    __tablename__ = "zone_signals"

    id = Column(Integer, primary_key=True, index=True)
    asset = Column(String(32), nullable=False, default="XAUUSD", index=True)
    mode = Column(String(16), nullable=False)              # "intraday" | "swing"
    trigger_mode = Column(String(16), nullable=False)      # "candlestick" | "choch"
    trigger_type = Column(String(16), nullable=False)      # "pinbar" | "engulfing" | "choch"
    bar_timestamp = Column(DateTime, nullable=False, index=True)  # UTC naive candle open

    direction = Column(String(8), nullable=False)          # "BUY" | "SELL"
    entry_price = Column(Float, nullable=False)
    stop_loss = Column(Float, nullable=False)
    take_profit = Column(Float, nullable=False)
    rr = Column(Float, nullable=False)
    atr = Column(Float, nullable=True)
    lot_size = Column(Float, nullable=True)
    risk_usd = Column(Float, nullable=True)

    entry_zone_low = Column(Float, nullable=True)
    entry_zone_high = Column(Float, nullable=True)
    target_zone_low = Column(Float, nullable=True)
    target_zone_high = Column(Float, nullable=True)
    zone_touch_number = Column(Integer, nullable=True)
    htf_bias = Column(String(16), nullable=True)
    premium_discount_pct = Column(Float, nullable=True)

    reason = Column(Text, nullable=True)
    news_status = Column(Text, nullable=True)
    status = Column(String(16), nullable=False, default="OPEN")  # OPEN | TP | SL | BE | EXPIRED
    sent_to_telegram = Column(Boolean, nullable=False, default=False)
    trade_id = Column(Integer, ForeignKey("trades.id", ondelete="SET NULL"), nullable=True)

    # Stage 3: Shadow outcome tracking + Post-Mortem + strategy version
    exit_price = Column(Float, nullable=True)
    closed_at = Column(DateTime, nullable=True)
    r_multiple = Column(Float, nullable=True)
    mfe_r = Column(Float, nullable=True)
    mae_r = Column(Float, nullable=True)
    post_mortem_tag = Column(String(32), nullable=True)      # MARKET_STOP | ANALYSIS_ERROR
    post_mortem_note = Column(Text, nullable=True)
    strategy_version = Column(String(32), nullable=False, server_default="v1", default="v1")
    context_snapshot_json = Column(Text, nullable=True)

    created_at = Column(DateTime, default=_utc_now, nullable=False)

    trade = relationship("Trade")

    __table_args__ = (
        UniqueConstraint(
            "asset", "mode", "trigger_mode", "bar_timestamp",
            name="uq_zone_signals_dedup",
        ),
    )


class ZoneLesson(Base):
    """Long-term error memory (Hermes pattern) for ANALYSIS_ERROR post-mortems."""
    __tablename__ = "zone_lessons"

    id = Column(Integer, primary_key=True, index=True)
    zone_signal_id = Column(Integer, ForeignKey("zone_signals.id", ondelete="SET NULL"), nullable=True, index=True)
    strategy_version = Column(String(32), nullable=False, default="v1")
    error_code = Column(String(64), nullable=False, index=True)
    lesson_text = Column(Text, nullable=False)
    context_json = Column(Text, nullable=True)
    created_at = Column(DateTime, default=_utc_now, nullable=False)

    zone_signal = relationship("ZoneSignal")


class ZoneStrategyVersion(Base):
    """Version registry for Champion/Challenger strategies with rollback archive."""
    __tablename__ = "zone_strategy_versions"

    id = Column(Integer, primary_key=True, index=True)
    version_name = Column(String(32), nullable=False, unique=True, index=True)
    status = Column(String(16), nullable=False, default="CANDIDATE")  # ACTIVE | CANDIDATE | ARCHIVED | REJECTED
    params_json = Column(Text, nullable=False)
    oos_profit_factor = Column(Float, nullable=True)
    oos_max_drawdown_pct = Column(Float, nullable=True)
    oos_expectancy_r = Column(Float, nullable=True)
    oos_trades = Column(Integer, nullable=True)
    notes = Column(Text, nullable=True)
    created_at = Column(DateTime, default=_utc_now, nullable=False)
    activated_at = Column(DateTime, nullable=True)


class ZoneRejectedHypothesis(Base):
    """Blacklist of failed or user-rejected strategy parameter hypotheses."""
    __tablename__ = "zone_rejected_hypotheses"

    id = Column(Integer, primary_key=True, index=True)
    hypothesis_key = Column(String(64), nullable=False, unique=True, index=True)
    version_name = Column(String(32), nullable=True)
    params_json = Column(Text, nullable=False)
    rejection_reason = Column(String(64), nullable=False)
    metrics_json = Column(Text, nullable=True)
    created_at = Column(DateTime, default=_utc_now, nullable=False)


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
    """Check the versioned schema; upgrades are an explicit deployment step."""
    from app.migrate import check_database
    check_database(engine)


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
