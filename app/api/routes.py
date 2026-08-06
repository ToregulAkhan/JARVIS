"""
REST-роутер локального сайта JARVIS.

6 эндпоинтов поверх движков + POST /api/voice (голосовой ассистент).
Все — тонкие обёртки: вызывают app.api.service, который дёргает
существующие функции движков. Никакой новой бизнес-логики.

Авторизация: пока отсутствует (localhost). Структура готова под JWT —
достаточно навесить Depends(require_user) из app/auth/ на этот роутер.
"""
from __future__ import annotations

import logging
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, UploadFile
from pydantic import BaseModel
from sqlalchemy.orm import Session

from app.api import service as api_service
from app.api.schemas import (
    AssetReportResponse,
    CalendarResponse,
    NewsPeriodResponse,
    OpenTradesResponse,
    PortfolioResponse,
    SentimentResponse,
    SimilarSituationsResponse,
    TradeCloseRequest,
    TradeCloseResponse,
    TradeCreateRequest,
    TradeCreateResponse,
    TradeHistoryResponse,
    TradeStatsResponse,
    VoiceResponse,
)
from app.models import get_db
from app.voice_assistant import handle_voice_audio

logger = logging.getLogger(__name__)

router = APIRouter(tags=["jarvis"])

Db = Annotated[Session, Depends(get_db)]


def _not_found_ticker(exc: api_service.AssetNotFoundError) -> HTTPException:
    return HTTPException(status_code=404, detail=f"Неизвестный тикер: {exc}")


# ---------------------------------------------------------------------------
# GET /api/portfolio
# ---------------------------------------------------------------------------


@router.get("/portfolio", response_model=PortfolioResponse)
async def portfolio(
    asset: str = Query("XAUUSD"),
    days: int = Query(30, ge=1, le=3650),
    db: Db = None,
):
    """Портфель: закрытые сделки, баланс, дисциплина (как show_portfolio_handler)."""
    try:
        return await api_service.get_portfolio_service(db, asset, days)
    except api_service.AssetNotFoundError as exc:
        raise _not_found_ticker(exc)


# ---------------------------------------------------------------------------
# GET /api/trades/stats
# ---------------------------------------------------------------------------


@router.get("/trades/stats", response_model=TradeStatsResponse)
def trades_stats(asset: str | None = Query(None), db: Db = None):
    """Статистика журнала сделок: общая, по стратегиям, просадка."""
    try:
        return api_service.get_trade_stats_service(db, asset)
    except api_service.AssetNotFoundError as exc:
        raise _not_found_ticker(exc)


# ---------------------------------------------------------------------------
# GET /api/news/period
# ---------------------------------------------------------------------------


@router.get("/news/period", response_model=NewsPeriodResponse)
async def news_period(
    asset: str = Query("XAUUSD"),
    hours: int = Query(24, ge=1, le=720),
    db: Db = None,
):
    """AI-анализ новостей за период (Gold-фича бота, см. service)."""
    try:
        return await api_service.get_news_period_service(db, asset, hours)
    except api_service.AssetNotFoundError as exc:
        raise _not_found_ticker(exc)


# ---------------------------------------------------------------------------
# GET /api/asset/{ticker}/report
# ---------------------------------------------------------------------------


@router.get("/asset/{ticker}/report", response_model=AssetReportResponse)
async def asset_report(
    ticker: str,
    news_window: int = Query(50, ge=1, le=200),
    db: Db = None,
):
    """Консолидированный AI-отчёт по активу (новости + технический анализ)."""
    try:
        return await api_service.get_asset_report_service(db, ticker, news_window)
    except api_service.AssetNotFoundError as exc:
        raise _not_found_ticker(exc)


# ---------------------------------------------------------------------------
# GET /api/sentiment/{ticker}
# ---------------------------------------------------------------------------


@router.get("/sentiment/{ticker}", response_model=SentimentResponse)
def sentiment(ticker: str, hours: int = Query(24, ge=1, le=720), db: Db = None):
    """Толпа-сентимент по сигналам за период."""
    try:
        return api_service.get_sentiment_service(db, ticker, hours)
    except api_service.AssetNotFoundError as exc:
        raise _not_found_ticker(exc)


# ---------------------------------------------------------------------------
# POST /api/trades
# ---------------------------------------------------------------------------


@router.post("/trades", response_model=TradeCreateResponse)
def create_trade(payload: TradeCreateRequest, db: Db = None):
    """Открытие сделки. Только с confirmed=true; иначе — предпросмотр без записи."""
    try:
        return api_service.prepare_or_create_trade(db, payload.model_dump())
    except api_service.AssetNotFoundError as exc:
        raise _not_found_ticker(exc)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc))


# ---------------------------------------------------------------------------
# GET /api/calendar/today
# ---------------------------------------------------------------------------


@router.get("/calendar/today", response_model=CalendarResponse)
async def calendar_today(
    min_importance: str = Query("medium", pattern="^(medium|high)$"),
):
    """Экономический календарь на сегодня по таймзоне пользователя."""
    try:
        return await api_service.get_calendar_service(min_importance)
    except api_service.AssetNotFoundError as exc:
        raise _not_found_ticker(exc)


# ---------------------------------------------------------------------------
# GET /api/trades/open  +  POST /api/trades/{trade_id}/close
# ---------------------------------------------------------------------------


@router.get("/trades/open", response_model=OpenTradesResponse)
def trades_open(asset: str = Query("XAUUSD"), db: Db = None):
    """Открытые сделки по активу."""
    try:
        return api_service.get_open_trades_service(db, asset)
    except api_service.AssetNotFoundError as exc:
        raise _not_found_ticker(exc)


@router.post("/trades/{trade_id}/close", response_model=TradeCloseResponse)
def trades_close(trade_id: int, payload: TradeCloseRequest, db: Db = None):
    """Закрыть открытую сделку. 404 — сделка не найдена или уже закрыта."""
    try:
        data = payload.model_dump()
        return api_service.close_trade_service(
            db,
            trade_id,
            data["exit_price"],
            data.get("notes"),
            data.get("result_amount"),
            data.get("is_profit"),
        )
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc))


# ---------------------------------------------------------------------------
# POST /api/portfolio/balance  (пополнение/снятие через существующий движок)
# ---------------------------------------------------------------------------


class BalanceTxRequest(BaseModel):
    asset: str = "XAUUSD"
    tx_type: Literal["DEPOSIT", "WITHDRAWAL"]
    amount: float


class BalanceTxResponse(BaseModel):
    status: Literal["ok"]
    current_balance: float


@router.post("/portfolio/balance", response_model=BalanceTxResponse)
def portfolio_balance(payload: BalanceTxRequest, db: Db = None):
    """Пополнить/снять баланс — тонкая обёртка portfolio_engine."""
    try:
        return api_service.record_balance_tx_service(
            db, payload.asset, payload.tx_type, payload.amount
        )
    except api_service.AssetNotFoundError as exc:
        raise _not_found_ticker(exc)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc))


# ---------------------------------------------------------------------------
# GET /api/trades  (история сделок — тонкая обёртка)
# ---------------------------------------------------------------------------


@router.get("/trades", response_model=TradeHistoryResponse)
def trades_history(
    asset: str = Query("XAUUSD"),
    page: int = Query(0, ge=0),
    limit: int = Query(5, ge=1, le=100),
    db: Db = None,
):
    """Пагинированная история сделок — Trade History (page/limit)."""
    try:
        return api_service.get_trades_history_service(db, asset, page, limit)
    except api_service.AssetNotFoundError as exc:
        raise _not_found_ticker(exc)


# ---------------------------------------------------------------------------
# GET /api/market-analysis  (полный технический анализ + график)
# ---------------------------------------------------------------------------


@router.get("/market-analysis")
def market_analysis(asset: str = Query("XAUUSD")):
    """Полный Market Analysis как в Telegram-боте + PNG-график (base64)."""
    try:
        return api_service.get_market_analysis_service(asset)
    except api_service.AssetNotFoundError as exc:
        raise _not_found_ticker(exc)


# ---------------------------------------------------------------------------
# GET /api/similar-situations
# ---------------------------------------------------------------------------


@router.get("/similar-situations", response_model=SimilarSituationsResponse)
async def similar_situations(
    asset: str = Query("XAUUSD"),
    description: str = Query(""),
    db: Db = None,
):
    """Поиск похожих ситуаций в истории (Market History по тексту)."""
    try:
        return await api_service.get_similar_situations_service(db, asset, description)
    except api_service.AssetNotFoundError as exc:
        raise _not_found_ticker(exc)


# ---------------------------------------------------------------------------
# POST /api/voice
# ---------------------------------------------------------------------------

_VOICE_HELP = "Передайте audio (multipart) либо text — транскрипция голоса или готовая фраза."


@router.post("/voice", response_model=VoiceResponse)
async def voice(
    audio: Annotated[UploadFile | None, File(description="Запись с микрофона")] = None,
    text: Annotated[str | None, Form(description="Готовая текстовая реплика (без STT)")] = None,
    session_id: Annotated[str | None, Form()] = None,
    db: Db = None,
):
    """Голосовая реплика: STT → LLM function-calling → ответ на русском → TTS.

    Либо audio, либо text (для тестов и кнопки подтверждения без микрофона).
    """
    if text and text.strip():
        transcript = text.strip()
        audio_bytes = None
    elif audio is not None and audio.filename:
        audio_bytes = await audio.read()
        transcript = None
    else:
        raise HTTPException(status_code=422, detail=_VOICE_HELP)

    return await handle_voice_audio(db, audio_bytes, transcript, session_id)
