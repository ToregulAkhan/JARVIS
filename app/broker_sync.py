"""Live-only MetaTrader 5 trade synchronisation.

The synchroniser deliberately has no backfill path: a position is imported only
when it is observed open during a successful poll of the connected terminal.
"""
from __future__ import annotations

import logging
from datetime import datetime, timezone
from types import ModuleType
from typing import Any

from app.assets import normalize_ticker
from app.config import settings
from app.journal_engine import close_trade, log_trade
from app.models import Trade, db_session

logger = logging.getLogger(__name__)

try:  # Optional dependency: the rest of the app must work without MT5.
    import MetaTrader5 as mt5  # type: ignore
    _MT5_IMPORT_ERROR: str | None = None
except ImportError as exc:  # pragma: no cover - platform dependent
    mt5 = None  # type: ignore
    _MT5_IMPORT_ERROR = str(exc)

_state: dict[str, Any] = {
    "status": "disconnected",
    "last_sync_at": None,
    "last_error": None,
    "open_tickets": set(),
    "history_from": None,
}


def _now() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _set_disconnected(reason: str) -> None:
    if _state["status"] != "disconnected":
        logger.warning("MT5 disconnected: %s", reason)
    _state["status"] = "disconnected"
    _state["last_error"] = reason


def _set_connected() -> None:
    if _state["status"] != "connected":
        logger.info("MT5 connected")
    _state["status"] = "connected"
    _state["last_error"] = None


def get_broker_status() -> dict[str, Any]:
    return {
        "connected": _state["status"] == "connected",
        "last_sync_at": _state["last_sync_at"],
        "last_error": _state["last_error"],
    }


def _value(obj: Any, name: str, default: Any = None) -> Any:
    return getattr(obj, name, default)


def _as_datetime(value: Any) -> datetime:
    if isinstance(value, datetime):
        return value.astimezone(timezone.utc).replace(tzinfo=None) if value.tzinfo else value
    return datetime.fromtimestamp(float(value), tz=timezone.utc).replace(tzinfo=None)


def _asset(symbol: str) -> str:
    aliases = getattr(settings, "MT5_SYMBOL_ALIASES", {}) or {}
    return normalize_ticker(aliases.get(symbol, symbol))


def _direction(value: Any) -> str:
    if value in (0, "0", "BUY", "buy"):
        return "BUY"
    return "SELL"


def _connect() -> bool:
    if mt5 is None:
        _set_disconnected("MetaTrader5 package is not installed")
        return False
    try:
        if not mt5.initialize():
            detail = _value(mt5, "last_error", lambda: "unknown error")
            detail = detail() if callable(detail) else detail
            _set_disconnected(f"initialize() failed: {detail}")
            return False
        if not mt5.login(settings.MT5_LOGIN, password=settings.MT5_PASSWORD, server=settings.MT5_SERVER):
            detail = _value(mt5, "last_error", lambda: "unknown error")
            detail = detail() if callable(detail) else detail
            _set_disconnected(f"login() failed: {detail}")
            return False
        return True
    except Exception as exc:
        _set_disconnected(f"connection error: {exc}")
        return False


def sync_trades_from_broker() -> None:
    if not _connect():
        return
    cycle_at = _now()
    try:
        with db_session() as db:
            positions = mt5.positions_get() or []
            current_tickets: set[int] = set()
            for position in positions:
                ticket = int(_value(position, "ticket"))
                current_tickets.add(ticket)
                known = db.query(Trade).filter(Trade.broker_ticket_id == ticket).first()
                if known is not None:
                    continue
                trade = log_trade(
                    db,
                    asset=_asset(str(_value(position, "symbol", ""))),
                    direction=_direction(_value(position, "type")),
                    entry_price=float(_value(position, "price_open")),
                    status="OPEN",
                    lot_size=float(_value(position, "volume")),
                )
                trade.broker_ticket_id = ticket
                trade.source = "mt5_auto"
                trade.opened_at = _as_datetime(_value(position, "time", cycle_at))
                db.commit()

            history_from = _state["history_from"] or cycle_at
            deals = mt5.history_deals_get(history_from, cycle_at) or []
            for deal in deals:
                ticket = int(_value(deal, "ticket"))
                trade = (
                    db.query(Trade)
                    .filter(
                        Trade.broker_ticket_id == ticket,
                        Trade.status == "OPEN",
                        Trade.source == "mt5_auto",
                    )
                    .first()
                )
                if trade is None:
                    continue
                result_amount = float(_value(deal, "profit", 0.0))
                closed = close_trade(
                    db,
                    trade.id,
                    float(_value(deal, "price")),
                    result_amount=result_amount,
                    is_profit=result_amount > 0,
                )
                if closed is not None:
                    closed.closed_at = _as_datetime(_value(deal, "time", cycle_at))
                    db.commit()

            _state["open_tickets"] = current_tickets
            _state["history_from"] = cycle_at
            _state["last_sync_at"] = cycle_at
            _set_connected()
    except Exception:
        _set_disconnected("sync cycle failed; see server log")
        logger.exception("MT5 trade sync cycle failed")


def disconnect_mt5() -> None:
    if mt5 is not None:
        try:
            mt5.shutdown()
        except Exception:
            logger.exception("MT5 shutdown failed")
    _state["status"] = "disconnected"
