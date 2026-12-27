"""
REST-роутер локального сайта JARVIS.

Все эндпоинты — тонкие обёртки: вызывают app.api.service, который дёргает
существующие функции движков. Никакой новой бизнес-логики.

Все изменения требуют локальный X-API-Key. Для сетевого доступа весь сайт,
включая финансовые GET-запросы, должен защищать reverse proxy.
"""
from __future__ import annotations

import json
import logging
import uuid
from pathlib import Path
from typing import Annotated, Literal

from fastapi import Request, APIRouter, Depends, File, Form, HTTPException, Query, UploadFile
from fastapi.responses import FileResponse, StreamingResponse
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.api import service as api_service
from app.api.schemas import (
    AssetReportResponse,
    BrokerStatusResponse,
    CalendarResponse,
    NewsPeriodResponse,
    OpenTradesResponse,
    PnlCalendarResponse,
    PortfolioResponse,
    ScreenshotAnalyzeResponse,
    ScreenshotListResponse,
    SentimentResponse,
    SimilarSituationsResponse,
    TradeCloseRequest,
    TradeCloseResponse,
    TradeCreateRequest,
    TradeCreateResponse,
    TradeHistoryResponse,
    TradeScreenshotResponse,
    TradeStatsResponse,
    VoiceResponse,
)
from app.models import get_db
from app import cot_service
from app.api.schemas import COTHistoryResponse, COTLatestResponse, COTReportResponse
from app.voice_assistant import handle_voice_audio, stream_voice_text

logger = logging.getLogger(__name__)

from app.api.auth import require_write_key

# Every mutation, including expensive upload/voice requests, requires a key.
router = APIRouter(tags=["jarvis"], dependencies=[Depends(require_write_key)])

Db = Annotated[Session, Depends(get_db)]


@router.get("/cot/history", response_model=COTHistoryResponse)
def cot_history(db: Db, weeks: int = Query(52, ge=1, le=cot_service.MAX_WEEKS)):
    return {"reports": cot_service.get_cot_history(db, weeks)}


@router.get("/cot/latest", response_model=COTLatestResponse | None)
def cot_latest(db: Db, lookback: int = Query(26)):
    if lookback not in cot_service.COT_INDEX_PERIODS:
        raise HTTPException(status_code=422, detail="Период COT Index: 26 или 156 недель")
    reports = cot_service.get_cot_history(db, lookback)
    if not reports:
        return None
    return {
        **COTReportResponse.model_validate(reports[-1]).model_dump(),
        **cot_service.get_cot_index(reports, lookback),
    }


def _not_found_ticker(exc: api_service.AssetNotFoundError) -> HTTPException:
    return HTTPException(status_code=404, detail=f"Неизвестный тикер: {exc}")


# ---------------------------------------------------------------------------
# Валидация загружаемого изображения (все screenshot-эндпоинты)
# ---------------------------------------------------------------------------

async def _read_bounded_upload(upload: UploadFile, limit: int) -> bytes:
    # Read at most limit+1, even when called outside the ASGI middleware.
    data = await upload.read(limit + 1)
    if len(data) > limit:
        raise HTTPException(422, "Файл слишком большой")
    if not data:
        raise HTTPException(422, "Файл пустой")
    return data


def _decode_image(data: bytes) -> str:
    from io import BytesIO
    import warnings
    from PIL import Image, UnidentifiedImageError
    # Decode pixels as well as verifying the container; MIME and magic can lie.
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("error", Image.DecompressionBombWarning)
            with Image.open(BytesIO(data)) as image:
                if image.width * image.height > 20_000_000:
                    raise ValueError("Image exceeds pixel limit")
                mime = {"PNG": "image/png", "JPEG": "image/jpeg", "GIF": "image/gif", "WEBP": "image/webp"}.get(image.format)
                if mime is None:
                    raise ValueError("Unsupported image format")
                image.verify()
            with Image.open(BytesIO(data)) as image:
                image.load()
        return mime
    except (ValueError, OSError, UnidentifiedImageError, Image.DecompressionBombError, Image.DecompressionBombWarning) as exc:
        raise HTTPException(422, "Файл не является допустимым изображением") from exc


async def _read_screenshot_upload(image: UploadFile) -> tuple[bytes, str]:
    from starlette.concurrency import run_in_threadpool
    data = await _read_bounded_upload(image, api_service.MAX_SCREENSHOT_BYTES)
    return data, await run_in_threadpool(_decode_image, data)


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


@router.get("/news/period", response_model=NewsPeriodResponse, description="Gold-only news analysis. Other assets return 422.")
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
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except Exception as exc:
        # Непредвиденная ошибка пайплайна: не оставляем клиенту глухой
        # «Internal Server Error» — логируем traceback и отдаём понятный detail.
        # Ошибки валидации response_model этим try не ловятся (они возникают в
        # слое сериализации FastAPI) — для них отдельный handler в web_server.py.
        logger.exception(
            "GET /api/news/period failed (asset=%s, hours=%s): %s", asset, hours, exc
        )
        raise HTTPException(
            status_code=500,
            detail=(
                "Не удалось сформировать новостной отчёт за период. "
                "Попробуйте позже; подробности в логах сервера."
            ),
        ) from exc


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
def create_trade(payload: TradeCreateRequest, request: Request, db: Db = None):
    """Открытие сделки. Только с confirmed=true; иначе — предпросмотр без записи."""
    try:
        from app.idempotency import execute
        return execute(db, request.headers.get("Idempotency-Key"), request.state.principal, "create-trade", payload.model_dump(),
                       lambda commit: api_service.prepare_or_create_trade(db, payload.model_dump(), commit=commit))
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
    db: Db = None,
):
    """Экономический календарь на сегодня по таймзоне пользователя."""
    try:
        return await api_service.get_calendar_service(db, min_importance)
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


@router.delete("/trades/{trade_id}", status_code=204)
def trades_delete(trade_id: int, db: Db = None):
    """Удалить сделку безвозвратно. 204 при успехе, 404 — сделки нет.

    Привязанные скриншоты (ScreenshotAnalysis) отвязываются автоматически:
    внешний ключ trade_id имеет ondelete="SET NULL", ORM сбрасывает его на
    None при удалении Trade. Сами записи скриншотов и файлы остаются — мёртвых
    ссылок не остаётся.
    """
    try:
        api_service.delete_trade_service(db, trade_id)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc))


@router.post("/trades/{trade_id}/screenshot", response_model=TradeScreenshotResponse)
async def trade_screenshot(trade_id: int, image: UploadFile = File(...), db: Db = None):
    """Прикрепить скриншот к уже созданной сделке (после POST /api/trades).

    Анализирует и сохраняет ScreenshotAnalysis с trade_id (source=trade_journal).
    Вызывается после успешного создания сделки, поэтому при неудаче анализа
    сделка НЕ откатывается.
    """
    image_bytes, mime = await _read_screenshot_upload(image)
    try:
        return await api_service.attach_trade_screenshot_service(
            db, trade_id, image_bytes, mime
        )
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc))


# ---------------------------------------------------------------------------
# POST /api/portfolio/balance  (пополнение/снятие через существующий движок)
# ---------------------------------------------------------------------------


class BalanceTxRequest(BaseModel):
    asset: str = "XAUUSD"
    tx_type: Literal["DEPOSIT", "WITHDRAWAL"]
    amount: float = Field(gt=0, le=1e15, allow_inf_nan=False)


class BalanceTxResponse(BaseModel):
    status: Literal["ok"]
    current_balance: float


@router.post("/portfolio/balance", response_model=BalanceTxResponse)
def portfolio_balance(payload: BalanceTxRequest, request: Request, db: Db = None):
    """Пополнить/снять баланс — тонкая обёртка portfolio_engine."""
    try:
        from app.idempotency import execute
        return execute(db, request.headers.get("Idempotency-Key"), request.state.principal, "balance", payload.model_dump(),
                       lambda commit: api_service.record_balance_tx_service(db, payload.asset, payload.tx_type, payload.amount, commit=commit))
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


@router.get("/trades/pnl-calendar", response_model=PnlCalendarResponse)
def trades_pnl_calendar(
    asset: str = Query("XAUUSD"),
    month: str = Query("", pattern=r"^\d{4}-\d{2}$"),
    db: Db = None,
):
    """Дневной P&L по закрытым сделкам за месяц — календарь на дашборде.

    month в формате YYYY-MM (например 2026-08). Простая агрегация по
    Trade.closed_at::date — без новых моделей.
    """
    try:
        return api_service.get_pnl_calendar_service(db, asset, month)
    except api_service.AssetNotFoundError as exc:
        raise _not_found_ticker(exc)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc))


@router.get("/trades/{trade_id}/page")
def trade_history_page(trade_id: int, limit: int = Query(5, ge=1, le=100), db: Db = None):
    try:
        return api_service.get_trade_page_service(db, trade_id, limit)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc))


# ---------------------------------------------------------------------------
# GET /api/market-analysis  (полный технический анализ + график)
# ---------------------------------------------------------------------------


@router.get("/market-analysis")
async def market_analysis(asset: str = Query("XAUUSD"), db: Db = None):
    """Полный Market Analysis как в Telegram-боте + PNG-график (base64)."""
    try:
        return await api_service.get_market_analysis_service(db, asset)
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
        result = await api_service.get_similar_situations_service(db, asset, description)
    except api_service.AssetNotFoundError as exc:
        raise _not_found_ticker(exc)
    # "_screenshot_path" — приватный ключ голосового конвейера (читает файл и
    # отдаёт base64 отдельным списком similar_situations_images). В HTTP-ответ
    # серверный путь не уходит — вырезаем перед сериализацией.
    for situation in result.get("situations") or []:
        situation.pop("_screenshot_path", None)
    return result


@router.post("/similar-situations", response_model=SimilarSituationsResponse)
async def similar_situations_with_image(
    asset: str = Form("XAUUSD", max_length=50),
    description: str | None = Form(None, max_length=10000),
    image: Annotated[UploadFile | None, File()] = None,
    db: Db = None,
):
    """Поиск похожих ситуаций по скриншоту и/или текстовому описанию.

    multipart: image (опционально) + description (опционально). Хотя бы одно
    из них должно быть, иначе сервис вернёт need_description. Та же логика,
    что handle_market_history_query: analyze_chart_screenshot → signature →
    rank_similar_market_situations.
    """
    image_bytes = None
    if image is not None and image.filename:
        image_bytes, _ = await _read_screenshot_upload(image)
    try:
        result = await api_service.get_similar_situations_service(
            db, asset, description or "", image_bytes
        )
    except api_service.AssetNotFoundError as exc:
        raise _not_found_ticker(exc)
    for situation in result.get("situations") or []:
        situation.pop("_screenshot_path", None)
    return result


# ---------------------------------------------------------------------------
# Screenshots: анализ / галерея / картинка
# ---------------------------------------------------------------------------


@router.post("/screenshots/analyze", response_model=ScreenshotAnalyzeResponse)
async def screenshot_analyze(image: UploadFile = File(...), db: Db = None):
    """Анализ скриншота графика (SMC): trend/structure/liquidity/FVG и т.д.

    Сохраняет запись ScreenshotAnalysis (память для Market History) —
    аналог handle_screenshot_message из Telegram-бота.
    """
    image_bytes, mime = await _read_screenshot_upload(image)
    return await api_service.analyze_screenshot_service(db, image_bytes, mime)


@router.get("/screenshots", response_model=ScreenshotListResponse)
def screenshot_list(limit: int = Query(20, ge=1, le=100), db: Db = None):
    """Галерея последних ScreenshotAnalysis. Путь к файлу наружу НЕ отдаётся."""
    return api_service.list_screenshots_service(db, limit)


@router.get("/screenshots/{screenshot_id}/image")
def screenshot_image(screenshot_id: int, db: Db = None) -> FileResponse:
    """Сам файл скриншота. Только если путь записи лежит внутри SCREENSHOTS_DIR
    (защита от path traversal) и файл существует."""
    path = api_service.get_screenshot_image_file(db, screenshot_id)
    if path is None:
        raise HTTPException(status_code=404, detail="Скриншот не найден.")
    media_type = {".png": "image/png", ".gif": "image/gif", ".webp": "image/webp"}.get(path.suffix.lower(), "image/jpeg")
    return FileResponse(path, media_type=media_type)


@router.delete("/screenshots/{screenshot_id}", status_code=204)
def screenshot_delete(screenshot_id: int, db: Db = None):
    """Удалить скриншот безвозвратно: файл + запись ScreenshotAnalysis.

    204 при успехе, 404 — скриншота нет. Связанная сделка (trade_id) не
    затрагивается — удаляем только сам скриншот.
    """
    try:
        api_service.delete_screenshot_service(db, screenshot_id)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc))


# ---------------------------------------------------------------------------
# GET /api/broker/status
# ---------------------------------------------------------------------------


@router.get("/broker/status", response_model=BrokerStatusResponse)
def broker_status(db: Db = None):
    """Статус подключения к MetaTrader 5 (только для MT5-сделок)."""
    from app.broker_sync import get_broker_status as _get_status
    return _get_status(db)


# ---------------------------------------------------------------------------
# POST /api/voice
# ---------------------------------------------------------------------------

_VOICE_HELP = "Передайте audio (multipart) либо text — транскрипция голоса или готовая фраза."


@router.post("/voice", response_model=VoiceResponse)
async def voice(
    request: Request,
    audio: Annotated[UploadFile | None, File(description="Запись с микрофона")] = None,
    text: Annotated[str | None, Form(description="Готовая текстовая реплика (без STT)", max_length=10000)] = None,
    transcript: Annotated[str | None, Form(description="Алиас для text", max_length=10000)] = None,
    tts: Annotated[bool | None, Form(description="Нужна ли голосовая озвучка (по умолчанию true)")] = None,
    session_id: Annotated[str | None, Form(max_length=128)] = None,
    db: Db = None,
):
    """Голосовая или текстовая реплика: STT (при наличии audio) → LLM function-calling → ответ на русском → опционально TTS.

    Либо audio, либо text/transcript (для веб-чата, тестов и подтверждения без микрофона).
    """
    raw_text = (text or transcript or "").strip()
    if raw_text:
        user_transcript = raw_text
        audio_bytes = None
    elif audio is not None and audio.filename:
        audio_bytes = await _read_bounded_upload(audio, 16 * 1024 * 1024)
        user_transcript = None
    else:
        raise HTTPException(status_code=422, detail=_VOICE_HELP)

    from app.voice_assistant import _get_session
    # Bind the conversation to the credential, not the caller-supplied ID alone.
    owned_id = request.state.principal + ":" + (session_id or __import__("uuid").uuid4().hex)
    _, session = _get_session(owned_id)
    session["principal"] = request.state.principal
    include_tts = True if tts is None else bool(tts)
    result = await handle_voice_audio(
        db,
        audio_bytes,
        user_transcript,
        owned_id,
        include_tts=include_tts,
    )
    resolved_session_id = session_id or owned_id.split(":", 1)[1]
    result.setdefault("transcript", user_transcript or "")
    result.setdefault("answer", result.get("error") or "")
    result.setdefault("tool_calls", [])
    result.setdefault("tools_used", list(result.get("tool_calls") or []))
    result["session_id"] = resolved_session_id
    return result


@router.post("/voice/stream")
async def voice_stream(
    request: Request,
    db: Db = None,
):
    """SSE-стриминг шагов инструментов, рассуждений и финального ответа для веб-чата."""
    content_type = (request.headers.get("content-type") or "").lower()
    raw_text = ""
    session_id: str | None = None

    if "application/json" in content_type:
        try:
            body = await request.json()
        except Exception as exc:
            raise HTTPException(status_code=422, detail=f"Некорректный JSON: {exc}")
        if isinstance(body, dict):
            raw_text = str(body.get("text") or body.get("transcript") or "").strip()
            sid_val = body.get("session_id")
            session_id = str(sid_val).strip() if sid_val else None
    else:
        form = await request.form()
        raw_text = str(form.get("text") or form.get("transcript") or "").strip()
        sid_val = form.get("session_id")
        session_id = str(sid_val).strip() if sid_val else None

    if not raw_text:
        raise HTTPException(status_code=422, detail=_VOICE_HELP)
    if len(raw_text) > 10000:
        raise HTTPException(status_code=422, detail="Реплика слишком длинная (максимум 10000 символов).")
    if session_id and len(session_id) > 128:
        raise HTTPException(status_code=422, detail="Слишком длинный session_id.")

    from app.voice_assistant import _get_session

    public_sid = session_id or uuid.uuid4().hex
    owned_id = request.state.principal + ":" + public_sid
    _, session = _get_session(owned_id)
    session["principal"] = request.state.principal

    async def _sse_events():
        async for event in stream_voice_text(
            db,
            raw_text,
            owned_id,
            public_session_id=public_sid,
        ):
            yield f"data: {json.dumps(event, ensure_ascii=False, default=str)}\n\n"

    return StreamingResponse(
        _sse_events(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "X-Accel-Buffering": "no",
        },
    )


class ProposalConsent(BaseModel):
    consent: Literal[True]


class ProposalConfirmation(BaseModel):
    token: str


@router.post("/voice/proposals/{proposal_id}/authorize")
def authorize_proposal(proposal_id: str, payload: ProposalConsent, request: Request, db: Db):
    from app.trade_proposals import authorize
    # A new explicit user action mints a token; no tool exposes this operation.
    return {"token": authorize(db, proposal_id, request.state.principal)}


@router.post("/voice/proposals/{proposal_id}/confirm", response_model=TradeCreateResponse)
def confirm_proposal(proposal_id: str, payload: ProposalConfirmation, request: Request, db: Db):
    from app.trade_proposals import confirm
    return confirm(db, proposal_id, payload.token, request.state.principal)
