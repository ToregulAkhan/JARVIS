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

import logging
from datetime import datetime, timezone

from sqlalchemy.orm import Session

from app.async_helpers import (
    async_generate_asset_report,
    async_generate_news_period_report,
    async_portfolio_summary,
)
from app.assets import get_asset, normalize_ticker
from app.journal_engine import (
    compute_trade_stats,
    get_avg_rr_by_strategy,
    get_max_drawdown_by_balance,
    get_win_rate_by_strategy,
    log_trade,
)
from app.sentiment_engine import get_sentiment_summary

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
    """То же, что собирает show_portfolio_handler через async_portfolio_summary.

    days пробрасывается в get_portfolio_stats (async_portfolio_summary
    хардкодит 30), поэтому композиция повторена здесь в три строки — движки
    те же, ничего нового.
    """
    ticker = require_asset(asset) if asset else None
    return await async_portfolio_summary(db, ticker)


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
    # Реализация period-отчёта в боте завязана на Gold (классификатор
    # classify_gold_news_item + календарь) — это фича «Gold News» из
    # app/async_helpers.async_generate_news_period_report. Тонко оборачиваем её
    # как есть; asset валидируем для консистентности API, но пайплайн один.
    require_asset(asset)
    return await async_generate_news_period_report(db, hours)


# ---------------------------------------------------------------------------
# GET /api/asset/{ticker}/report
# ---------------------------------------------------------------------------


async def get_asset_report_service(
    db: Session, asset: str, news_window: int = 50
) -> dict:
    ticker = require_asset(asset)
    result = await async_generate_asset_report(db, ticker, news_window)
    if result is None:
        return {"empty": True, "message": "Нет новостей для анализа по этому активу."}
    return result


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
    closed_at = None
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


def prepare_or_create_trade(db: Session, payload: dict) -> dict:
    """Запись сделки с обязательным подтверждением.

    confirmed=False -> {"status": "preview", "preview": {...}} (БД не трогается).
    confirmed=True  -> создаёт через journal_engine.log_trade и возвращает
    {"status": "created", "trade": {...}}.
    """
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
        result_amount=payload.get("result_amount"),
        is_profit=payload.get("is_profit"),
        status=payload.get("status") or "OPEN",
        lot_size=payload.get("lot_size"),
    )
    return {
        "status": "created",
        "message": "Сделка создана.",
        "trade": _serialize_trade(trade),
    }
