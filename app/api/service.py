"""
Тонкий сервисный слой REST API.

Единственная ответственность — дёрнуть существующую функцию движка и
вернуть её dict. Никакой новой бизнес-логики: правила живут в движках
(portfolio_engine / journal_engine / ai_analyzer / sentiment_engine) и в
async-хелперах (async_helpers.py). Эти же функции вызывает голосовой
ассистент (app/voice_assistant.py) — единый источник правды, без дублей.

Входные тикеры проходят через app.assets.normalize_ticker + get_asset
(та же валидация, что у эндпоинтов бота).
"""
from __future__ import annotations

import json
import logging
import time
from datetime import datetime, timezone
from pathlib import Path

from sqlalchemy import and_, case, func, or_
from sqlalchemy.orm import Session

from app.async_helpers import (
    async_generate_asset_report,
    async_generate_news_period_report,
    async_portfolio_summary,
    build_market_analysis_async,
    run_blocking,
    database_unit,
)
from app.ai_analyzer import (
    _normalize_pattern_tags,
    analyze_chart_screenshot,
    extract_pattern_signature,
    rank_similar_market_situations,
)
from app.assets import get_asset, normalize_ticker
from app.calendar_engine import (
    enrich_today_events_from_archive,
    explain_gold_impact,
    get_today_events,
)
from app.config import settings
from app.result_formatting import _similarity_outcome_label
from app.file_storage import delete_screenshot_file, normalize_stored_path, save_screenshot_file
from app.journal_engine import (
    close_trade,
    compute_trade_stats,
    get_avg_rr_by_strategy,
    get_max_drawdown_by_balance,
    get_open_trades,
    get_win_rate_by_strategy,
    log_trade,
)
from app.market_history_engine import (
    MIN_SIMILAR_SITUATIONS,
    build_history_candidates,
    count_completed_situations,
    insufficient_history_message,
    merge_ranked_candidates,
    score_tag_overlap,
    similarity_percent,
    cached_screenshot_analysis,
    compute_image_hash,
    save_screenshot_analysis,
)
from app.market_analysis import finish_timings, generate_market_analysis_chart
from app.market_overview import generate_overview_chart
from app.models import ScreenshotAnalysis, Trade
from app.trade_result import result_kind_expression
from app.sentiment_engine import get_sentiment_summary
from app.portfolio_engine import (
    get_balance_stats,
    record_balance_transaction,
)

logger = logging.getLogger(__name__)


class AssetNotFoundError(Exception):
    """Тикер не распознан реестром активов."""


def require_asset(raw: str) -> str:
    """Нормализовать тикер через реестр; бросить AssetNotFoundError если нет."""
    ticker = normalize_ticker(raw)
    if not get_asset(ticker):
        raise AssetNotFoundError(raw)
    return ticker


def _utc_now() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


# ---------------------------------------------------------------------------
# GET /api/portfolio
# ---------------------------------------------------------------------------


async def get_portfolio_service(
    db: Session, asset: str = "XAUUSD", days: int = 30
) -> dict:
    """Portfolio metrics for the requested asset and actual requested period."""
    ticker = require_asset(asset) if asset else None
    return await async_portfolio_summary(db, ticker, days)


# ---------------------------------------------------------------------------
# GET /api/trades/stats
# ---------------------------------------------------------------------------


def get_trade_stats_service(db: Session, asset: str | None = None) -> dict:
    ticker = require_asset(asset) if asset else None
    return {
        "overall": compute_trade_stats(db, ticker),
        "by_strategy": {
            "win_rate": get_win_rate_by_strategy(db, ticker),
            "avg_rr": get_avg_rr_by_strategy(db, ticker),
        },
        "drawdown": get_max_drawdown_by_balance(db, ticker),
    }


# ---------------------------------------------------------------------------
# GET /api/news/period
# ---------------------------------------------------------------------------


async def get_news_period_service(
    db: Session, asset: str = "XAUUSD", hours: int = 24
) -> dict:
    # The classifier and macro context are gold-specific; reject misleading reports.
    if require_asset(asset) != "XAUUSD":
        raise ValueError("Period news analysis supports only XAUUSD (gold).")
    key = ("gold-period", id(db.get_bind()) if isinstance(db, Session) else None, hours)
    return await cached_report(key, _cache_ttl_seconds(), lambda: async_generate_news_period_report(db, hours))


# ---------------------------------------------------------------------------
# GET /api/asset/{ticker}/report
# ---------------------------------------------------------------------------


from app.report_cache import VALUES as _ASSET_REPORT_CACHE, cached_report


def _cache_ttl_seconds() -> int:
    return settings.ASSET_REPORT_CACHE_TTL_SECONDS


async def get_asset_report_service(db: Session, asset: str, news_window: int = 50) -> dict:
    ticker = require_asset(asset)
    # Window and data source affect the result just as much as the ticker.
    key = ("asset", id(db.get_bind()) if isinstance(db, Session) else None, ticker, news_window)
    async def generate():
        result = await async_generate_asset_report(db, ticker, news_window)
        return result if result is not None else {"empty": True, "message": "No news available for this asset."}
    return await cached_report(key, _cache_ttl_seconds(), generate)


# ---------------------------------------------------------------------------
# GET /api/sentiment/{ticker}
# ---------------------------------------------------------------------------


def get_sentiment_service(db: Session, asset: str, hours: int = 24) -> dict:
    ticker = require_asset(asset)
    return get_sentiment_summary(db, ticker, hours)


# ---------------------------------------------------------------------------
# POST /api/trades  (запись — только с явным подтверждением)
# ---------------------------------------------------------------------------


def _trade_preview_dict(payload: dict) -> dict:
    """Собрать в памяти то, что создаст log_trade, не трогая БД."""
    status = payload.get("status") or "OPEN"
    closed_at = _utc_now() if status == "CLOSED" else None
    result_pct = None

    entry_price = float(payload["entry_price"])
    exit_price = payload.get("exit_price")
    direction = payload["direction"]

    if status == "CLOSED" and exit_price is not None:
        if direction == "SELL":
            result_pct = round((entry_price - exit_price) / entry_price * 100.0, 4)
        else:
            result_pct = round((exit_price - entry_price) / entry_price * 100.0, 4)
        closed_at = _utc_now()

    return {
        "asset": payload["asset"],
        "direction": direction,
        "entry_price": entry_price,
        "exit_price": exit_price,
        "stop_loss": payload.get("stop_loss"),
        "take_profit": payload.get("take_profit"),
        "lot_size": payload.get("lot_size"),
        "strategy_tag": payload.get("strategy_tag"),
        "notes": payload.get("notes"),
        "reason": payload.get("reason"),
        "status": status,
        "opened_at": _utc_now(),
        "closed_at": closed_at,
        "result_pct": result_pct,
    }


def _serialize_trade(trade) -> dict:
    return {
        "id": trade.id,
        "result_kind": trade.result_kind,
        "asset": trade.asset,
        "direction": trade.direction,
        "entry_price": trade.entry_price,
        "exit_price": trade.exit_price,
        "stop_loss": trade.stop_loss,
        "take_profit": trade.take_profit,
        "opened_at": trade.opened_at,
        "closed_at": trade.closed_at,
        "result_pct": trade.result_pct,
        "result_amount": trade.result_amount,
        "is_profit": trade.is_profit,
        "lot_size": trade.lot_size,
        "strategy_tag": trade.strategy_tag,
        "notes": trade.notes,
        "reason": trade.reason,
        "status": trade.status,
    }


def prepare_or_create_trade(db: Session, payload: dict, *, commit: bool = True) -> dict:
    """Запись сделки с обязательным подтверждением.

    confirmed=False -> {"status": "preview", "preview": {...}} (БД не трогается).
    confirmed=True  -> создаёт через journal_engine.log_trade и возвращает
    {"status": "created", "trade": {...}}.
    """
    from app.api.schemas import TradeCreateRequest
    # Voice and direct service callers must obey the same contract as HTTP.
    payload = TradeCreateRequest.model_validate(payload).model_dump()
    ticker = require_asset(payload["asset"])
    payload = {**payload, "asset": ticker}

    if not payload.get("confirmed"):
        return {
            "status": "preview",
            "message": "Сделка не создана — требуется подтверждение (confirmed=true).",
            "preview": _trade_preview_dict(payload),
        }

    trade = log_trade(
        db,
        asset=ticker,
        direction=payload["direction"],
        entry_price=payload["entry_price"],
        exit_price=payload.get("exit_price"),
        stop_loss=payload.get("stop_loss"),
        take_profit=payload.get("take_profit"),
        strategy_tag=payload.get("strategy_tag"),
        notes=payload.get("notes"),
        reason=payload.get("reason"),
        # User-entered P&L amount is authoritative. result_pct is calculated
        # separately and must never overwrite or round result_amount.
        result_amount=payload.get("result_amount"),
        is_profit=payload.get("is_profit"),
        status=payload.get("status") or "OPEN",
        lot_size=payload.get("lot_size"),
        commit=commit,
    )
    return {
        "status": "created",
        "message": "Сделка создана.",
        "trade": _serialize_trade(trade),
    }


# ---------------------------------------------------------------------------
# GET price chart (tool get_price_chart)
# ---------------------------------------------------------------------------


def get_price_chart_service(
    asset: str, timeframe: str = "1h", candles: int = 100
) -> bytes:
    """Свечной график актива — та же функция, что у Market Analysis в боте.

    generate_overview_chart строит чистый 5M-график через mplfinance и
    возвращает байты PNG. Реальный охватываемый период зависит от источника
    данных (Twelve Data отдаёт последние N баров по `count=`, а не ровно
    5 календарных дней — заголовок графика показывает фактический период,
    считанный по данным, см. market_overview._span_label). Сам график
    строит существующая функция — код построения не дублируем.

    ИЗВЕСТНОЕ ОГРАНИЧЕНИЕ: параметры timeframe/candles принимаются для
    совместимости со схемой, но не влияют на результат — график всегда 5M,
    пока generate_overview_chart не поддерживает произвольный timeframe.
    «Покажи график за час» вернёт тот же 5M-график; это ожидаемое
    поведение, а не баг.
    """
    ticker = require_asset(asset)
    return generate_overview_chart(ticker)


# ---------------------------------------------------------------------------
# GET similar situations (tool get_similar_situations)
# ---------------------------------------------------------------------------


def _latest_analysis_signature(db: Session, ticker: str) -> dict | None:
    """Сигнатура из последнего сохранённого анализа актива (ScreenshotAnalysis).

    Используется, когда пользователь не описал ситуацию словами — берём
    последнюю сохранённую «память» по активу (analyze_screenshot / журнал).
    """
    latest = (
        db.query(ScreenshotAnalysis)
        .filter(ScreenshotAnalysis.asset == ticker)
        .order_by(ScreenshotAnalysis.created_at.desc())
        .first()
    )
    if latest is None:
        return None
    try:
        tags = json.loads(latest.pattern_tags or "[]")
    except json.JSONDecodeError:
        tags = []
    if not isinstance(tags, list):
        tags = []
    summary = (latest.pattern_summary or "").strip()
    if not summary and not tags:
        return None
    return {"tags": _normalize_pattern_tags(tags), "summary": summary}


def _similar_situation_dict(item: dict, screenshot_path: str | None, raw_analysis: dict | None = None) -> dict:
    """LLM-вид одной найденной ситуации: только текст, без байтов картинок.

    raw_analysis — сохранённый SMC-анализ скриншота этой сделки (dict).
    Прокидывается на фронтенд, чтобы модалка со скриншотом могла показать
    рядом с картинкой тот же «Полный AI-анализ», что и в галерее скриншотов,
    а не только само изображение.
    """
    ctx = item.get("trade_context") or {}
    return {
        "date": ctx.get("date"),
        "direction": ctx.get("direction"),
        "outcome": _similarity_outcome_label(ctx),
        "result_pct": ctx.get("result_pct"),
        "is_profit": ctx.get("is_profit"),
        "was_correct": ctx.get("was_correct"),
        "notes": ctx.get("notes"),
        "summary": item.get("summary"),
        "similarity_reason": item.get("similarity_reason", ""),
        "matched_tags": item.get("matched_tags", []),
        "similarity_pct": item.get("similarity_pct", 0),
        "mismatched_tags": item.get("mismatched_tags", []),
        "has_screenshot": screenshot_path is not None,
        "screenshot_id": item.get("screenshot_id"),
        "raw_analysis": raw_analysis or {},
        # Приватный ключ: нужен только voice_assistant (читает файл и отдаёт
        # base64 отдельным списком) — он убирает путь до отправки в LLM/фронтенд.
        # HTTP-роут (app/api/routes.py) вырезает "_screenshot_path" перед
        # сериализацией, чтобы серверный путь не утёк в браузер.
        "_screenshot_path": screenshot_path,
    }


@database_unit
async def get_similar_situations_service(
    db: Session,
    asset: str = "XAUUSD",
    description: str = "",
    image_bytes: bytes | None = None,
) -> dict:
    """Поиск похожих прошлых ситуаций — та же логика, что в Telegram-боте.

    Паттерн-сигнатура строится из скриншота (analyze_chart_screenshot →
    extract_pattern_signature) и/или текстового описания пользователя; если
    нет ни того, ни другого — из последнего сохранённого анализа актива.
    Guard на минимальное число завершённых ситуаций использует
    count_completed_situations/insufficient_history_message напрямую (без
    дублирования порога MIN_SIMILAR_SITUATIONS). Ранжирование —
    rank_similar_market_situations через run_blocking (AI-вызов).
    """
    ticker = require_asset(asset)

    desc = (description or "").strip()
    if image_bytes is not None:
        cached = cached_screenshot_analysis(db, image_bytes)
        screenshot_analysis = cached[0] if cached else await run_blocking(analyze_chart_screenshot, image_bytes)
        if screenshot_analysis is None:
            return {
                "status": "ai_error",
                "message": (
                    "AI-сервис сейчас недоступен: не удалось проанализировать "
                    "скриншот. Попробуйте позже."
                ),
            }
        signature_input: dict = {"screenshot_analysis": screenshot_analysis}
        if desc:
            signature_input["user_text"] = desc
        signature = cached[1] if cached and not desc else await run_blocking(extract_pattern_signature, signature_input)
        if cached and not desc:
            row = cached[2]
            trade = row.trade
            item = {
                "summary": row.pattern_summary,
                "similarity_reason": "Идентичный скриншот: совпадение SHA-256.",
                "similarity_pct": 100,
                "matched_tags": signature.get("tags", []) if signature else [],
                "screenshot_id": row.id,
                "trade_context": {
                    "date": row.created_at.strftime("%Y-%m-%d") if row.created_at else None,
                    "direction": trade.direction if trade else row.pattern_direction,
                    "result_pct": trade.result_pct if trade else None,
                    "is_profit": trade.is_profit if trade else None,
                },
            }
            return {"status": "ok", "count": 1, "min_required": MIN_SIMILAR_SITUATIONS,
                    "situations": [_similar_situation_dict(item, row.image_path, cached[0])]}
    elif desc:
        signature = await run_blocking(
            extract_pattern_signature, {"user_text": desc}
        )
    else:
        signature = _latest_analysis_signature(db, ticker)

    if signature is None or not signature.get("summary"):
        # Пользователь дал описание/скриншот, но AI не смог его разобрать
        # (402/429 — баланс OpenRouter, сеть, квота; _call_completion
        # возвращает None). Это НЕ "пустое описание": показываем внятную
        # ошибку, а не просьбу описать заново, которая выглядит как
        # «результат: ничего не найдено».
        if image_bytes is not None or desc:
            return {
                "status": "ai_error",
                "message": (
                    "AI-сервис сейчас недоступен: не удалось разобрать ситуацию. "
                    "Проверьте баланс OpenRouter и попробуйте ещё раз."
                ),
            }
        return {
            "status": "need_description",
            "message": (
                "Опишите словами текущую ситуацию на рынке — и я найду похожие "
                "моменты в вашей истории."
            ),
        }

    total = count_completed_situations(db, asset=ticker)
    if insufficient_history_message(total) is not None:
        # Не хватает истории — возвращаем структурированный статус, не идём
        # в LLM-ранжирование (как в Telegram-версии).
        return {
            "status": "insufficient_history",
            "count": total,
            "min_required": MIN_SIMILAR_SITUATIONS,
            "message": (
                f"Пока недостаточно данных в истории: нужно минимум "
                f"{MIN_SIMILAR_SITUATIONS} завершённых ситуаций, сейчас {total}."
            ),
        }

    signature["tags"] = _normalize_pattern_tags(signature.get("tags", []))
    candidates = build_history_candidates(db, limit=20, asset=ticker)
    ranked = await run_blocking(
        rank_similar_market_situations,
        signature["summary"],
        signature["tags"],
        candidates,
    )

    # Если LLM-ранкер не нашёл совпадений — пробуем fallback по тегам:
    # некоторые кандидаты могут иметь пересекающиеся паттерн-теги, которые
    # ранкер пропустил из-за строгой инструкции "return empty if none similar".
    # Fallback сортирует кандидатов по числу совпадающих тегов.
    # Важно: ranked is None (AI недоступен, _call_completion вернул None) —
    # это не то же самое, что ranked == [] (AI честно не нашёл похожих).
    ai_rank_failed = ranked is None
    if not ranked:
        query_tags = set(signature.get("tags", []) or [])
        if query_tags:
            scored = []
            for c in candidates:
                c_tags = set(c.get("tags", []) or [])
                overlap, matched = score_tag_overlap(list(query_tags), list(c_tags))
                if overlap > 0:
                    scored.append((overlap, c))
        else:
            scored = []
        if not scored:
            if ai_rank_failed:
                return {
                    "status": "ai_error",
                    "message": (
                        "AI-сервис сейчас недоступен: не удалось сравнить "
                        "текущую ситуацию с историей. Попробуйте позже."
                    ),
                }
            return {
                "status": "no_results",
                "count": 0,
                "message": "Похожих ситуаций в истории не найдено.",
            }
        scored.sort(key=lambda x: -x[0])
        merged = [
            {
                **c,
                "similarity_reason": (
                    f"Похоже по паттерну: {', '.join(score_tag_overlap(list(query_tags), c.get('tags', []))[1])}"
                ),
            }
            for _, c in scored[:5]
        ]
    else:
        merged = merge_ranked_candidates(ranked, candidates)

    for candidate in merged:
        _, matched = score_tag_overlap(signature["tags"], candidate.get("tags", []))
        candidate["matched_tags"] = matched
        candidate["similarity_pct"] = similarity_percent(
            signature["tags"], candidate.get("tags", []),
            signature.get("direction"), (candidate.get("trade_context") or {}).get("direction"),
        )
        candidate["mismatched_tags"] = sorted(
            set(signature["tags"]) - {"other"} - set(matched)
        )

    # Для trade-ситуаций (id > 0) достаём сохранённый скриншот, если он есть.
    trade_ids = [m["id"] for m in merged if m.get("kind") == "trade"]
    screenshot_paths: dict[int, str] = {}
    screenshot_raw_analysis: dict[int, dict] = {}
    if trade_ids:
        for analysis in (
            db.query(ScreenshotAnalysis)
            .filter(ScreenshotAnalysis.trade_id.in_(trade_ids))
            .all()
        ):
            screenshot_paths[analysis.trade_id] = analysis.image_path
            try:
                screenshot_raw_analysis[analysis.trade_id] = json.loads(
                    analysis.raw_analysis_json or "{}"
                )
            except json.JSONDecodeError:
                screenshot_raw_analysis[analysis.trade_id] = {}
            for candidate in merged:
                if candidate.get("id") == analysis.trade_id:
                    candidate["screenshot_id"] = analysis.id

    situations = [
        _similar_situation_dict(
            m, screenshot_paths.get(m["id"]), screenshot_raw_analysis.get(m["id"])
        )
        for m in merged
    ]
    return {
        "status": "ok",
        "count": len(situations),
        "min_required": MIN_SIMILAR_SITUATIONS,
        "situations": situations,
    }


# ---------------------------------------------------------------------------
# GET /api/calendar/today
# ---------------------------------------------------------------------------


async def get_calendar_service(db: Session, min_importance: str = "medium") -> dict:
    """Экономический календарь на сегодня — та же логика, что в Telegram.

    get_today_events блокирующий (сеть: ForexFactory) — оборачиваем через
    run_blocking, как остальные сетевые сервисы. К каждому событию добавляем
    краткое влияние на золото (explain_gold_impact) и подпись таймзоны.
    """
    offset_hours = settings.USER_TIMEZONE_OFFSET_HOURS
    events = await run_blocking(
        get_today_events,
        min_importance=min_importance,
        offset_hours=offset_hours,
        db=db,
    )
    decorated = []
    for event in events:
        decorated.append(
            {
                "time": event["time"],
                "currency": event["currency"],
                "event": event["event"],
                "importance": event["importance"],
                "actual": event.get("actual", ""),
                "forecast": event.get("forecast", ""),
                "previous": event.get("previous", ""),
                "impact": explain_gold_impact(event["event"], event["currency"]),
            }
        )
    return {
        "tz_label": f"GMT{offset_hours:+d}",
        "events": decorated,
    }


# ---------------------------------------------------------------------------
# GET /api/trades/open  +  POST /api/trades/{trade_id}/close
# ---------------------------------------------------------------------------


def get_open_trades_service(db: Session, asset: str = "XAUUSD") -> dict:
    """Открытые сделки — get_open_trades + та же сериализация, что у журнала."""
    ticker = require_asset(asset)
    trades = get_open_trades(db, ticker)
    return {
        "count": len(trades),
        "trades": [_serialize_trade(t) for t in trades],
    }


def close_trade_service(
    db: Session,
    trade_id: int,
    exit_price: float,
    notes: str | None = None,
    result_amount: float | None = None,
    is_profit: bool | None = None,
) -> dict:
    """Закрыть сделку. None из движка -> ValueError (роут мапит в 404)."""
    trade = close_trade(
        db,
        trade_id=trade_id,
        exit_price=exit_price,
        notes=notes,
        result_amount=result_amount,
        is_profit=is_profit,
    )
    if trade is None:
        raise ValueError("Сделка не найдена или уже закрыта")
    return {"status": "closed", "trade": _serialize_trade(trade)}


def delete_trade_service(db: Session, trade_id: int) -> None:
    """Удалить сделку безвозвратно. ValueError, если сделки нет (роут -> 404).

    Привязанные скриншоты (ScreenshotAnalysis.trade_id, FK ondelete="SET NULL")
    отвязываются автоматически: SQLAlchemy сбросит trade_id на None, а БД —
    страховочный SET NULL. Файлы и сами записи скриншотов остаются как есть,
    мёртвых ссылок на удалённую сделку не возникает.
    """
    trade = db.query(Trade).filter(Trade.id == trade_id).first()
    if trade is None:
        raise ValueError("Сделка не найдена")
    db.delete(trade)
    db.commit()


# ---------------------------------------------------------------------------
# POST /api/portfolio/balance  (пополнение/снятие — тонкая обёртка движка)
# ---------------------------------------------------------------------------


def record_balance_tx_service(
    db: Session,
    asset: str,
    tx_type: str,
    amount: float,
    *, commit: bool = True,
) -> dict:
    """Пополнить/снять баланс. Та же функция, что у Portfolio в Telegram-боте
    (portfolio_engine.record_balance_transaction). Никакой новой бизнес-логики."""
    ticker = require_asset(asset)
    record_balance_transaction(db, ticker, tx_type, float(amount), commit=commit)
    balance = get_balance_stats(db, ticker)
    return {"status": "ok", "current_balance": balance["current_balance"]}


# ---------------------------------------------------------------------------
# GET /api/trades  (история сделок — тонкая обёртка)
# ---------------------------------------------------------------------------


# Размер страницы Trade History — зеркалирует TRADE_HISTORY_PAGE_SIZE = 5
# из Telegram-бота (app/bot/bot.py).
TRADE_HISTORY_PAGE_SIZE = 5


def get_trades_history_service(
    db: Session, asset: str = "XAUUSD", page: int = 0, limit: int = TRADE_HISTORY_PAGE_SIZE
) -> dict:
    """Пагинированная история сделок — та же логика, что show_trade_history_handler.

    page — 0-based номер страницы; limit = TRADE_HISTORY_PAGE_SIZE (=5, как в боте).
    """
    ticker = require_asset(asset)
    base_query = (
        db.query(Trade)
        .filter(Trade.asset == ticker)
        .order_by(Trade.opened_at.desc(), Trade.id.desc())
    )
    total = base_query.count()
    trades = (
        base_query
        .offset(page * limit)
        .limit(limit)
        .all()
    )
    total_pages = max(1, -(-total // limit)) if limit > 0 else 1
    return {
        "count": total,
        "page": page,
        "limit": limit,
        "total_pages": total_pages,
        "has_prev": page > 0,
        "has_next": (page + 1) * limit < total,
        "trades": [_serialize_trade(t) for t in trades],
    }


def get_trade_page_service(db: Session, trade_id: int, limit: int = TRADE_HISTORY_PAGE_SIZE) -> dict:
    limit = max(1, min(int(limit), 100))
    trade = db.query(Trade).filter(Trade.id == trade_id).first()
    if trade is None:
        raise ValueError("Trade not found")
    position = (db.query(Trade).filter(
        Trade.asset == trade.asset,
        or_(Trade.opened_at > trade.opened_at,
            and_(Trade.opened_at == trade.opened_at, Trade.id > trade.id))
    ).count())
    total = db.query(Trade).filter(Trade.asset == trade.asset).count()
    return {"trade_id": trade.id, "asset": trade.asset,
            "page": position // limit, "limit": limit, "position": position,
            "total": total, "total_pages": max(1, -(-total // limit))}


def _next_month(month_start: datetime) -> datetime:
    """Первый день следующего месяца (для range-фильтра по closed_at)."""
    if month_start.month == 12:
        return month_start.replace(year=month_start.year + 1, month=1)
    return month_start.replace(month=month_start.month + 1)


def get_pnl_calendar_service(db: Session, asset: str = "XAUUSD", month: str = "") -> dict:
    """Дневной P&L за календарный месяц — для календаря на дашборде.

    Группируем CLOSED-сделки по дате закрытия (Trade.closed_at, UTC) внутри
    месяца ``YYYY-MM``. На каждый день с ≥1 закрытой сделкой — сумма
    result_amount, число сделок и win-rate. Простая SQL-агрегация, без новых
    моделей. Пустой месяц → пустой список дней.
    """
    ticker = require_asset(asset)
    try:
        month_start = datetime.strptime(month, "%Y-%m")
    except (ValueError, TypeError):
        raise ValueError(f"Некорректный месяц: {month!r} (ожидается YYYY-MM)")
    next_start = _next_month(month_start)

    rows = (
        db.query(
            func.date(Trade.closed_at).label("d"),
            func.count(Trade.id).label("cnt"),
            func.sum(Trade.result_amount).label("pnl"),
            func.sum(case((result_kind_expression(Trade) == "win", 1), else_=0)).label("wins"),
        )
        .filter(
            Trade.asset == ticker,
            Trade.status == "CLOSED",
            Trade.closed_at >= month_start,
            Trade.closed_at < next_start,
        )
        .group_by(func.date(Trade.closed_at))
        .order_by(func.date(Trade.closed_at))
        .all()
    )

    days = []
    for row in rows:
        cnt = int(row.cnt or 0)
        wins = int(row.wins or 0)
        days.append(
            {
                "date": str(row.d),
                "pnl_amount": row.pnl,
                "trades_count": cnt,
                "win_rate_pct": round(wins / cnt * 100, 1) if cnt else None,
            }
        )
    return {"asset": ticker, "month": month, "days": days}


# ---------------------------------------------------------------------------
# GET /api/market-analysis  (полный технический анализ + график)
# ---------------------------------------------------------------------------


async def get_market_analysis_service(db: Session, asset: str = "XAUUSD") -> dict:
    """Полный Market Analysis как в Telegram-боте + два PNG-графика (4H/1H и D1).

    Тонкая обёртка над build_market_analysis_async() (технический движок +
    календарь/сентимент/COT, см. app/async_helpers.py) + generate_market_analysis_chart().
    Графики строятся на том же OHLC, что уже посчитал технический движок —
    без повторных сетевых запросов. Внутренний ключ "_charts_data"
    (сырые DataFrame) должен обязательно вырезаться здесь — иначе
    JSON-сериализация ответа упадёт.
    """
    ticker = require_asset(asset)
    if ticker != "XAUUSD":
        raise ValueError("Deep market analysis supports only XAUUSD (gold).")
    analysis = await build_market_analysis_async(db)
    charts_started = time.monotonic()
    chart_4h_bytes, chart_d1_bytes = await run_blocking(generate_market_analysis_chart, analysis)
    finish_timings(analysis, charts=time.monotonic() - charts_started)
    analysis.pop("_charts_data", None)
    # Internal per-zone event list (used by _merge_overlapping_zones to
    # re-dedup touches) holds pd.Timestamp/set values — must not leak into
    # the JSON response (same reasoning as "_charts_data" above).
    for _zone in analysis.get("zones", []):
        _zone.pop("_events", None)

    import base64
    chart_4h_b64 = base64.b64encode(chart_4h_bytes).decode("ascii") if chart_4h_bytes else ""
    chart_d1_b64 = base64.b64encode(chart_d1_bytes).decode("ascii") if chart_d1_bytes else ""
    return {
        "analysis": analysis,
        "chart_b64": chart_4h_b64,  # kept for backward compatibility (== 4H chart)
        "chart_4h_b64": chart_4h_b64,
        "chart_d1_b64": chart_d1_b64,
        "ticker": ticker,
    }


# ---------------------------------------------------------------------------
# Screenshots: анализ / галерея / привязка к сделке
# ---------------------------------------------------------------------------


# Лимит размера загружаемого скриншота (клиент дублирует это же значение).
MAX_SCREENSHOT_BYTES = 8 * 1024 * 1024  # 8 MB


@database_unit
async def analyze_screenshot_service(
    db: Session, image_bytes: bytes, mime_type: str = "image/jpeg"
) -> dict:
    """Анализ скриншота графика — та же логика, что handle_screenshot_message.

    analyze_chart_screenshot → extract_pattern_signature (tags/summary) →
    save_screenshot_file + save_screenshot_analysis (память для Market History).
    Никакой новой бизнес-логики: только те же функции движка.
    """
    cached = cached_screenshot_analysis(db, image_bytes)
    data = cached[0] if cached else await run_blocking(analyze_chart_screenshot, image_bytes, mime_type)
    if cached and cached[1]:
        return {"status": "ok", "analysis": data}
    if data is None:
        return {
            "status": "ai_error",
            "message": (
                "Не удалось проанализировать скриншот: AI-сервис недоступен "
                "или изображение не распознано. Попробуйте позже."
            ),
        }

    signature = cached[1] if cached and cached[1] else await run_blocking(
        extract_pattern_signature, {"screenshot_analysis": data}
    )
    pattern_tags = signature["tags"] if signature else None
    pattern_summary = signature["summary"] if signature else None

    image_path = save_screenshot_file(image_bytes, mime_type)
    try:
        save_screenshot_analysis(
            db,
            image_path=image_path,
            raw_analysis=data,
            image_hash=compute_image_hash(image_bytes),
            pattern_direction=signature.get("direction") if signature else None,
            source="analyze_screenshot",
            pattern_tags=pattern_tags,
            pattern_summary=pattern_summary,
        )
    except Exception:
        logger.exception("Failed to save screenshot analysis record")

    return {"status": "ok", "analysis": data}


def list_screenshots_service(db: Session, limit: int = 20) -> dict:
    """Последние ScreenshotAnalysis для галереи (без пути к файлу на диске).

    raw_analysis отдаём как dict (парсим JSON), pattern_summary — строкой.
    image_path намеренно НЕ сериализуется наружу (см. замечание про утечку
    пути) — файл отдаётся только через GET /api/screenshots/{id}/image.
    """
    limit = max(1, min(int(limit), 100))
    records = (
        db.query(ScreenshotAnalysis)
        .filter(ScreenshotAnalysis.source == "trade_journal")
        .order_by(ScreenshotAnalysis.created_at.desc())
        .limit(limit)
        .all()
    )
    items = []
    for r in records:
        try:
            raw = json.loads(r.raw_analysis_json or "{}")
        except json.JSONDecodeError:
            raw = {}
        if not isinstance(raw, dict):
            raw = {}
        items.append(
            {
                "id": r.id,
                "created_at": r.created_at,
                "source": r.source or "analyze_screenshot",
                "trade_id": r.trade_id,
                "raw_analysis": raw,
                "pattern_summary": r.pattern_summary,
            }
        )
    return {"count": len(items), "items": items}


# Корень проекта. service.py лежит в app/api/, поэтому поднимаемся на 3 уровня.
# (Один уровень ниже, чем у app/file_storage.py — тот пишет по тому же корню.)
_PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent


def _screenshots_root() -> Path:
    """Абсолютный путь к директории скриншотов (разрешённый, без ..)."""
    screenshots_dir = Path(settings.SCREENSHOTS_DIR)
    if not screenshots_dir.is_absolute():
        screenshots_dir = _PROJECT_ROOT / screenshots_dir
    return screenshots_dir.resolve()


def get_screenshot_image_file(db: Session, screenshot_id: int) -> Path | None:
    """Разрешить image_path записи в файл строго внутри директории скриншотов.

    Защита от path traversal: путь из БД не отдаётся как есть — только если
    его резолв (с учётом .. и симлинков) лежит внутри SCREENSHOTS_DIR.
    Возвращает None, если запись отсутствует, путь вне директории или файл
    не существует.
    """
    record = (
        db.query(ScreenshotAnalysis)
        .filter(ScreenshotAnalysis.id == screenshot_id)
        .first()
    )
    if record is None or not record.image_path:
        return None

    root = _screenshots_root()
    candidate = normalize_stored_path(record.image_path)
    if not candidate.is_absolute():
        candidate = _PROJECT_ROOT / candidate
    candidate = candidate.resolve()

    if candidate == root or root in candidate.parents:
        if candidate.is_file():
            return candidate
    return None


def delete_screenshot_service(db: Session, screenshot_id: int) -> None:
    """Удалить запись ScreenshotAnalysis и её файл безвозвратно.

    ValueError, если записи нет (роут -> 404). Связанная сделка НЕ трогается:
    удаляем только сам скриншот, trade_id не меняется (trade_id здесь — ссылка
    на принадлежность, а не на удаляемый объект). Файл на диске удаляем через
    delete_screenshot_file — если файл уже отсутствует, это не ошибка.
    """
    record = (
        db.query(ScreenshotAnalysis)
        .filter(ScreenshotAnalysis.id == screenshot_id)
        .first()
    )
    if record is None:
        raise ValueError("Скриншот не найден")

    if record.image_path:
        delete_screenshot_file(record.image_path)
    db.delete(record)
    db.commit()


@database_unit
async def attach_trade_screenshot_service(
    db: Session,
    trade_id: int,
    image_bytes: bytes,
    mime_type: str = "image/jpeg",
) -> dict:
    """Проанализировать и привязать скриншот к уже созданной сделке.

    Аналог _handle_log_trade_photo: анализ → signature → ScreenshotAnalysis с
    trade_id (source="trade_journal"). Вызывается ПОСЛЕ успешного создания
    сделки, поэтому ошибка анализа НЕ откатывает сделку.
    """
    trade = db.query(Trade).filter(Trade.id == trade_id).first()
    if trade is None:
        raise ValueError("Сделка не найдена")

    cached = cached_screenshot_analysis(db, image_bytes)
    if cached and cached[1] and cached[2].trade_id == trade_id:
        return {"status": "ok", "trade_id": trade_id, "screenshot_id": cached[2].id}
    data = cached[0] if cached else await run_blocking(analyze_chart_screenshot, image_bytes, mime_type)
    if data is None:
        return {
            "status": "ai_error",
            "message": (
                "Не удалось проанализировать скриншот: AI-сервис недоступен "
                "или изображение не распознано."
            ),
        }

    signature = cached[1] if cached and cached[1] else await run_blocking(
        extract_pattern_signature, {"screenshot_analysis": data}
    )
    pattern_tags = signature["tags"] if signature else None
    pattern_summary = signature["summary"] if signature else None

    image_path = save_screenshot_file(image_bytes, mime_type)
    screenshot = save_screenshot_analysis(
        db,
        image_path=image_path,
        raw_analysis=data,
        image_hash=compute_image_hash(image_bytes),
        pattern_direction=signature.get("direction") if signature else None,
        asset=trade.asset,
        source="trade_journal",
        trade_id=trade_id,
        pattern_tags=pattern_tags,
        pattern_summary=pattern_summary,
    )
    return {
        "status": "ok",
        "trade_id": trade_id,
        "screenshot_id": screenshot.id,
    }
