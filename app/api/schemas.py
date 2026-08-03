"""
Pydantic-схемы REST API.

Поля 1-в-1 повторяют стабильные ключи dict, которые возвращают движки —
это тонкая обёртка, а не новая модель данных. AI-части отчётов
переиспользуют готовые схемы из app/ai_schemas.py (AssetReport,
PeriodReport), чтобы не дублировать валидацию.

Ответы — чистые данные без поля "user": JWT-авторизация (app/auth/,
Этап 2) добавится как Depends на роутер, а не вложением в схему.
"""
from __future__ import annotations

from datetime import datetime
from typing import Literal, Optional

from pydantic import BaseModel, ConfigDict, Field

from app.ai_schemas import AssetReport, PeriodReport

# ---------------------------------------------------------------------------
# GET /api/portfolio
# ---------------------------------------------------------------------------


class PortfolioStats(BaseModel):
    """Return of portfolio_engine.get_portfolio_stats."""

    model_config = ConfigDict(extra="ignore")

    total_trades: int
    win_count: int
    loss_count: int
    win_rate_pct: float
    avg_result_pct: Optional[float] = None
    best_trade_pct: Optional[float] = None
    worst_trade_pct: Optional[float] = None
    max_drawdown_pct: Optional[float] = None
    best_strategy_tag: Optional[str] = None
    best_hour_utc: Optional[int] = None
    note: Optional[str] = None


class BalanceStats(BaseModel):
    """Return of portfolio_engine.get_balance_stats."""

    model_config = ConfigDict(extra="ignore")

    current_balance: float
    today_pnl: float
    week_pnl: float


class MentorCheck(BaseModel):
    """Return of mentor_engine.get_discipline_check."""

    model_config = ConfigDict(extra="ignore")

    flags: dict
    trades_today: int
    message: Optional[str] = None


class PortfolioResponse(BaseModel):
    """Состав тот же, что у async_portfolio_summary (show_portfolio_handler)."""

    portfolio: PortfolioStats
    balance: BalanceStats
    mentor: MentorCheck


# ---------------------------------------------------------------------------
# GET /api/trades/stats
# ---------------------------------------------------------------------------


class OverallStats(BaseModel):
    """Return of journal_engine.compute_trade_stats."""

    model_config = ConfigDict(extra="ignore")

    total_trades: int
    wins: int
    losses: int
    win_rate_pct: Optional[float] = None
    total_profit_pct: float
    total_loss_pct: float
    net_profit_pct: float
    avg_rr: Optional[float] = None
    avg_trade_pct: Optional[float] = None
    best_trade_pct: Optional[float] = None
    worst_trade_pct: Optional[float] = None
    current_streak: Optional[str] = None


class StrategyWinRateRow(BaseModel):
    """Row of journal_engine.get_win_rate_by_strategy."""

    model_config = ConfigDict(extra="ignore")

    strategy_tag: str
    trades: int
    wins: int
    losses: int
    win_rate_pct: float


class StrategyAvgRRRow(BaseModel):
    """Row of journal_engine.get_avg_rr_by_strategy."""

    model_config = ConfigDict(extra="ignore")

    strategy_tag: str
    trades: int
    avg_profit: Optional[float] = None
    avg_loss: Optional[float] = None
    avg_rr: Optional[float] = None


class DrawdownStats(BaseModel):
    """Return of journal_engine.get_max_drawdown_by_balance."""

    model_config = ConfigDict(extra="ignore")

    start_balance: float
    end_balance: float
    peak_balance: float
    max_drawdown_amount: float
    max_drawdown_pct: Optional[float] = None
    trades: int


class TradeStatsResponse(BaseModel):
    overall: OverallStats
    by_strategy: dict[str, list]
    drawdown: DrawdownStats


# ---------------------------------------------------------------------------
# GET /api/news/period
# ---------------------------------------------------------------------------


class SelectedNewsItem(BaseModel):
    """Один отобранный новостной заголовок внутри period-отчёта."""

    model_config = ConfigDict(extra="ignore")

    title: Optional[str] = None
    translated_title: Optional[str] = None
    source: Optional[str] = None
    link: Optional[str] = None
    severity: Optional[str] = None
    published_at: Optional[datetime] = None


class NewsPeriodResponse(BaseModel):
    empty: bool
    report: Optional[PeriodReport] = None
    selected_count: int = 0
    selected_news: list[SelectedNewsItem] = []
    message: Optional[str] = None


# ---------------------------------------------------------------------------
# GET /api/asset/{ticker}/report
# ---------------------------------------------------------------------------


class AssetReportResponse(BaseModel):
    """Консолидированный отчёт async_generate_asset_report (_finalize_report).

    `report` — AI-часть (AssetReport), плюс метаданные сводки.
    """

    ticker: str
    direction: Literal["UP", "DOWN", "NEUTRAL"]
    confidence: float
    news_summary: list[str]
    reasoning: str
    recommendation: Literal["BUY", "SELL", "HOLD"]
    risk_level: Literal["LOW", "MEDIUM", "HIGH"]
    technical: Optional[dict] = None
    news_count: int
    generated_at: datetime
    ai_synthesized: bool
    report: Optional[AssetReport] = None


# ---------------------------------------------------------------------------
# GET /api/sentiment/{ticker}
# ---------------------------------------------------------------------------


class SentimentResponse(BaseModel):
    """Return of sentiment_engine.get_sentiment_summary."""

    model_config = ConfigDict(extra="ignore")

    sentiment: str
    bullish_pct: float
    bearish_pct: float
    neutral_pct: float
    based_on_signals: int


# ---------------------------------------------------------------------------
# POST /api/trades
# ---------------------------------------------------------------------------


class TradeCreateRequest(BaseModel):
    """Тело запроса на открытие сделки.

    `confirmed: bool` — обязательное подтверждение на уровне API. Без
    `confirmed=true` сделка НЕ создаётся: возвращается только предпросмотр.
    """

    asset: str = Field(min_length=1)
    direction: Literal["BUY", "SELL"]
    entry_price: float
    exit_price: Optional[float] = None
    stop_loss: Optional[float] = None
    take_profit: Optional[float] = None
    strategy_tag: Optional[str] = None
    notes: Optional[str] = None
    reason: Optional[str] = None
    result_amount: Optional[float] = None
    is_profit: Optional[bool] = None
    status: Literal["OPEN", "CLOSED"] = "OPEN"
    lot_size: Optional[float] = None
    confirmed: bool = False


class TradeOut(BaseModel):
    """Сериализация записи Trade (как в журнале)."""

    id: int
    asset: str
    direction: str
    entry_price: float
    exit_price: Optional[float] = None
    stop_loss: Optional[float] = None
    take_profit: Optional[float] = None
    opened_at: datetime
    closed_at: Optional[datetime] = None
    result_pct: Optional[float] = None
    result_amount: Optional[float] = None
    is_profit: Optional[bool] = None
    lot_size: Optional[float] = None
    strategy_tag: Optional[str] = None
    notes: Optional[str] = None
    reason: Optional[str] = None
    status: str


class TradePreview(BaseModel):
    """Предпросмотр сделки — ровно то, что создаст log_trade, без записи в БД."""

    asset: str
    direction: str
    entry_price: float
    exit_price: Optional[float] = None
    stop_loss: Optional[float] = None
    take_profit: Optional[float] = None
    lot_size: Optional[float] = None
    strategy_tag: Optional[str] = None
    notes: Optional[str] = None
    reason: Optional[str] = None
    status: str
    opened_at: datetime
    closed_at: Optional[datetime] = None
    result_pct: Optional[float] = None


class TradeCreateResponse(BaseModel):
    status: Literal["preview", "created"]
    message: str
    trade: Optional[TradeOut] = None
    preview: Optional[TradePreview] = None


# ---------------------------------------------------------------------------
# POST /api/voice
# ---------------------------------------------------------------------------


class SimilarSituationImage(BaseModel):
    """Base64-скриншот прошлой ситуации — показываем на странице напрямую,
    в LLM (tool result) картинки не передаются."""

    date: Optional[str] = None
    index: Optional[int] = None
    image_b64: str


class VoiceResponse(BaseModel):
    session_id: str
    transcript: str
    answer: str
    speech: Optional[str] = None
    detail: Optional[str] = None
    audio_b64: Optional[str] = None
    audio_format: Optional[str] = None
    tool_calls: list[str] = []
    tool_results: list[dict] = []
    similar_situations_images: list[SimilarSituationImage] = []
    chart_b64: Optional[str] = None
    pending_confirmation: bool = False
    error: Optional[str] = None
