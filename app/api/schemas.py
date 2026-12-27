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

from datetime import date, datetime
from typing import Any, Literal, Optional

from pydantic import BaseModel, ConfigDict, Field

from app.trade_validation import TradeInput, Price, Cash, Volume
from app.ai_schemas import AssetReport, PeriodReport, PeriodFactor


class COTReportResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    report_date: date
    non_commercial_long: int
    non_commercial_short: int
    non_commercial_spreading: int
    commercial_long: int
    commercial_short: int
    net_position_non_commercial: int
    net_position_commercial: int
    change_net_position: int | None
    open_interest: int
    created_at: datetime


class COTHistoryResponse(BaseModel):
    reports: list[COTReportResponse]


class COTLatestResponse(COTReportResponse):
    cot_index_non_commercial: float | None = Field(ge=0, le=100)
    cot_index_commercial: float | None = Field(ge=0, le=100)
    cot_index_non_commercial_available: float = Field(ge=0, le=100)
    cot_index_commercial_available: float = Field(ge=0, le=100)
    actual_weeks_used: int = Field(ge=1, le=156)
    requested_weeks: Literal[26, 156]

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
    return_pct: float | None = None
    equity_curve: list[dict] = Field(default_factory=list)
    data_complete: bool = True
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
# GET /api/trades/pnl-calendar
# ---------------------------------------------------------------------------


class PnlCalendarDay(BaseModel):
    """Один день месяца с ≥1 закрытой сделкой."""

    date: str
    pnl_amount: Optional[float] = None
    trades_count: int = 0
    win_rate_pct: Optional[float] = None


class PnlCalendarResponse(BaseModel):
    asset: str
    month: str
    days: list[PnlCalendarDay] = []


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
    news_id: Optional[int] = None
    expected_direction: Optional[Literal["UP", "DOWN", "NEUTRAL"]] = None
    source_tier: Optional[str] = None
    market_reaction: Optional[dict[str, Any]] = None


class NewsDataQuality(BaseModel):
    model_config = ConfigDict(extra="forbid")

    full_article: int = Field(ge=0)
    rss_summary: int = Field(ge=0)
    headline_only: int = Field(ge=0)


class ScoredNewsFactor(PeriodFactor):
    score: Optional[float] = None
    reaction_points: Optional[int] = None
    breadth: Optional[int] = None
    breadth_scope: Optional[str] = None
    horizon_from_ai: Optional[bool] = None


class NewsPeriodReport(PeriodReport):
    """AI report plus source metadata calculated by the server."""

    data_quality: Optional[NewsDataQuality] = None
    factors: list[ScoredNewsFactor] = Field(default_factory=list)
    cross_asset: Optional[dict[str, Any]] = None
    technical_period: Optional[dict[str, Any]] = None
    numeric_validation: Optional[str] = None


class NewsPeriodResponse(BaseModel):
    empty: bool
    report: Optional[NewsPeriodReport] = None
    selected_count: int = 0
    selected_news: list[SelectedNewsItem] = []
    message: Optional[str] = None


# ---------------------------------------------------------------------------
# GET /api/asset/{ticker}/report
# ---------------------------------------------------------------------------


class AssetReportResponse(BaseModel):
    """Консолидированный отчёт async_generate_asset_report (_finalize_report).

    `report` — AI-часть (AssetReport), плюс метаданные сводки.

    `empty`/`message` — случай «нет новостей для анализа»: сервис тогда
    возвращает только эти два поля (см. get_asset_report_service), поэтому
    остальные поля имеют дефолты, чтобы ответ сериализовался без 500.
    """

    model_config = ConfigDict(extra="ignore")

    cached: bool = False
    cache_age_seconds: int = 0
    empty: bool = False
    message: Optional[str] = None
    ticker: str = ""
    direction: Literal["UP", "DOWN", "NEUTRAL"] = "NEUTRAL"
    confidence: float = 0.0
    news_summary: list[str] = []
    reasoning: str = ""
    recommendation: Literal["BUY", "SELL", "HOLD"] = "HOLD"
    risk_level: Literal["LOW", "MEDIUM", "HIGH"] = "MEDIUM"
    technical: Optional[dict] = None
    news_count: int = 0
    generated_at: datetime = Field(default_factory=datetime.now)
    ai_synthesized: bool = False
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
# GET /api/calendar/today
# ---------------------------------------------------------------------------


class CalendarEvent(BaseModel):
    """One row of calendar_engine.get_today_events + gold impact."""

    model_config = ConfigDict(extra="ignore")

    time: str
    currency: str
    event: str
    importance: str
    actual: Optional[str] = None
    forecast: Optional[str] = None
    previous: Optional[str] = None
    impact: Optional[str] = None


class CalendarResponse(BaseModel):
    """Return of api_service.get_calendar_service."""

    tz_label: str
    events: list[CalendarEvent]


# ---------------------------------------------------------------------------
# GET /api/trades/open  +  POST /api/trades/{trade_id}/close
# ---------------------------------------------------------------------------


class OpenTradesResponse(BaseModel):
    """Return of api_service.get_open_trades_service."""

    count: int
    trades: list[TradeOut]


class TradeHistoryResponse(BaseModel):
    """Return of api_service.get_trades_history_service (пагинированная история).

    Зеркалирует логику show_trade_history_handler из Telegram-бота:
    TRADE_HISTORY_PAGE_SIZE = 5, page * limit offset, has_prev/has_next.
    """

    count: int                       # total trades
    page: int = 0                    # 0-based current page
    limit: int = 5                   # page size (TRADE_HISTORY_PAGE_SIZE)
    total_pages: int = 1
    has_prev: bool = False
    has_next: bool = False
    trades: list[TradeOut]


class TradeCloseRequest(BaseModel):
    """Тело запроса на закрытие сделки.

    exit_price обязан быть строго положительным: 0 и отрицательные цены —
    это валидационная ошибка (422), а не попытка закрыть сделку по мусорной
    цене (иначе result_pct посчитается от бессмысленного значения).
    """

    exit_price: Price
    notes: Optional[str] = None
    result_amount: Cash | None = None
    is_profit: Optional[bool] = None


class TradeCloseResponse(BaseModel):
    """Return of api_service.close_trade_service."""

    status: Literal["closed"]
    trade: TradeOut


# ---------------------------------------------------------------------------
# GET /api/similar-situations
# ---------------------------------------------------------------------------


class SimilarSituationResponse(BaseModel):
    """One history result, including optional overlap details."""

    model_config = ConfigDict(extra="allow")
    similarity_reason: str = ""
    similarity_pct: int = 0
    matched_tags: list[str] = Field(default_factory=list)
    mismatched_tags: list[str] = Field(default_factory=list)


class SimilarSituationsResponse(BaseModel):
    """Return of api_service.get_similar_situations_service (5 статусов).

    `ai_error` — OpenRouter/LLM недоступен (402/429/сеть): это не «ничего не
    найдено», а временная недоступность сервиса.
    """

    model_config = ConfigDict(extra="ignore")

    status: Literal["need_description", "insufficient_history", "no_results", "ai_error", "ok"]
    message: Optional[str] = None
    count: Optional[int] = None
    min_required: Optional[int] = None
    situations: Optional[list[SimilarSituationResponse]] = None


# ---------------------------------------------------------------------------
# POST /api/trades
# ---------------------------------------------------------------------------


class TradeCreateRequest(TradeInput):
    # The same domain schema is used by non-HTTP callers before persistence.
    confirmed: bool = False


class TradeOut(BaseModel):
    result_kind: Literal["open", "win", "loss", "breakeven", "unknown"] = "unknown"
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
    result_amount: Cash | None = None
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
# POST /api/screenshots/analyze  +  GET /api/screenshots  +  trade screenshot
# ---------------------------------------------------------------------------


class ScreenshotAnalyzeResponse(BaseModel):
    """Return of analyze_screenshot_service.

    status="ok" — анализ прошёл (data сохранена в ScreenshotAnalysis).
    status="ai_error" — vision-модель недоступна или не распознала картинку.
    """

    model_config = ConfigDict(extra="ignore")

    status: Literal["ok", "ai_error"]
    message: Optional[str] = None
    analysis: Optional[dict] = None


class ScreenshotListItem(BaseModel):
    """Одна запись ScreenshotAnalysis в галерее (без пути к файлу на диске)."""

    model_config = ConfigDict(extra="ignore")

    id: int
    created_at: Optional[datetime] = None
    source: str = "analyze_screenshot"
    trade_id: Optional[int] = None
    raw_analysis: dict = Field(default_factory=dict)
    pattern_summary: Optional[str] = None


class ScreenshotListResponse(BaseModel):
    count: int
    items: list[ScreenshotListItem] = []


class TradeScreenshotResponse(BaseModel):
    """Return of attach_trade_screenshot_service (скриншот к существующей сделке)."""

    model_config = ConfigDict(extra="ignore")

    status: Literal["ok", "ai_error"]
    message: Optional[str] = None
    trade_id: int
    screenshot_id: Optional[int] = None


# ---------------------------------------------------------------------------
# POST /api/voice
# ---------------------------------------------------------------------------


class SimilarSituationImage(BaseModel):
    """Base64-скриншот прошлой ситуации — показываем на странице напрямую,
    в LLM (tool result) картинки не передаются."""

    date: Optional[str] = None
    index: Optional[int] = None
    image_b64: str


# ---------------------------------------------------------------------------
# GET /api/broker/status
# ---------------------------------------------------------------------------


class BrokerStatusResponse(BaseModel):
    """Return of broker_sync.get_broker_status."""

    connected: bool
    last_sync_at: Optional[datetime] = None
    status_updated_at: Optional[datetime] = None
    stale: bool = True
    last_error: Optional[str] = None


class VoiceResponse(BaseModel):
    pending_proposal_id: str | None = None
    session_id: str
    transcript: str
    answer: str
    speech: Optional[str] = None
    detail: Optional[str] = None
    audio_b64: Optional[str] = None
    audio_format: Optional[str] = None
    tool_calls: list[str] = []
    tools_used: list[str] = []
    tool_results: list[dict] = []
    similar_situations_images: list[SimilarSituationImage] = []
    chart_b64: Optional[str] = None
    pending_confirmation: bool = False
    error: Optional[str] = None
