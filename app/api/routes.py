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
from typing import Annotated

from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, UploadFile
from sqlalchemy.orm import Session

from app.api import service as api_service
from app.api.schemas import (
    AssetReportResponse,
    NewsPeriodResponse,
    PortfolioResponse,
    SentimentResponse,
    TradeCreateRequest,
    TradeCreateResponse,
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
