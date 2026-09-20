"""Live-only MetaTrader 5 trade synchronisation.

The synchroniser deliberately has no backfill path: a position is imported only
when it is observed open during a successful poll of the connected terminal.
"""
from __future__ import annotations

import logging
from datetime import datetime, timezone, timedelta
from types import ModuleType
from typing import Any

from app.assets import normalize_ticker
from app.config import settings
from app.journal_engine import close_trade, log_trade
from app.models import BrokerConnectionStatus, Trade, db_session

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
    _publish_status()


def _set_connected() -> None:
    if _state["status"] != "connected":
        logger.info("MT5 connected")
    _state["status"] = "connected"
    _state["last_error"] = None
    _publish_status()


def _publish_status() -> None:
    try:
        with db_session() as db:
            row = db.get(BrokerConnectionStatus, 1)
            if row is None:
                row = BrokerConnectionStatus(id=1)
                db.add(row)
            row.connected = _state["status"] == "connected"
            if _state["last_sync_at"] is not None:
                row.last_sync_at = _state["last_sync_at"]
            row.status_updated_at = _now()
            row.last_error = _state["last_error"]
            db.commit()
    except Exception:
        logger.exception("Could not persist MT5 status")


def get_broker_status(db=None) -> dict[str, Any]:
    if db is None:
        with db_session() as session:
            return get_broker_status(session)
    row = db.get(BrokerConnectionStatus, 1)
    # Allow two polling intervals plus a minute for scheduling/network delay.
    max_age = max(60, settings.MT5_SYNC_INTERVAL_MINUTES * 120 + 60)
    stale = row is None or (_now() - row.status_updated_at).total_seconds() > max_age
    return {
        "connected": bool(row and row.connected and not stale),
        "last_sync_at": row.last_sync_at if row else None,
        "status_updated_at": row.status_updated_at if row else None,
        "stale": stale,
        "last_error": ("MT5 status is stale" if stale and row else
                       row.last_error if row else None),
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
            positions = mt5.positions_get()
            if positions is None:
                raise RuntimeError("positions_get failed")
            heartbeat = db.get(BrokerConnectionStatus, 1)
            # Durable cursor survives restarts; overlap avoids boundary timestamp loss.
            history_from = heartbeat.last_sync_at if heartbeat and heartbeat.last_sync_at else cycle_at
            deals = mt5.history_deals_get(history_from - timedelta(seconds=1), cycle_at)
            if deals is None:
                raise RuntimeError("history_deals_get failed")
            current_tickets = {int(_value(p, "identifier", _value(p, "ticket"))) for p in positions}
            known_trades = db.query(Trade).filter(Trade.source == "mt5_auto", Trade.status == "OPEN").all()
            closing = []
            for trade in known_trades:
                if trade.broker_ticket_id in current_tickets:
                    continue
                # Query the full known position: partial exits and entry commissions
                # may precede the cursor, including closes during application downtime.
                history = mt5.history_deals_get(position=trade.broker_ticket_id)
                if history is None:
                    raise RuntimeError("position history unavailable")
                history = [d for d in history if int(_value(d, "position_id", 0)) == trade.broker_ticket_id]
                exits = [d for d in history if _value(d, "entry") in (1, 3)]
                if exits:
                    closing.append((trade, history, exits))
            from app.trade_validation import TradeInput, finite_number
            # No commit until all API reads succeed: ticket and journal entry are atomic.
            for position in positions:
                ticket = int(_value(position, "identifier", _value(position, "ticket")))
                if db.query(Trade).filter(Trade.broker_ticket_id == ticket).first():
                    continue
                # Broker payloads must obey the same finite numeric boundaries as HTTP.
                values = TradeInput(asset=_asset(str(_value(position, "symbol", ""))),
                    direction=_direction(_value(position, "type")),
                    entry_price=_value(position, "price_open"),
                    lot_size=_value(position, "volume"), status="OPEN").model_dump()
                db.add(Trade(**values, broker_ticket_id=ticket, source="mt5_auto",
                    opened_at=_as_datetime(_value(position, "time", cycle_at))))
            for trade, history, exits in closing:
                last = max(exits, key=lambda d: _value(d, "time", 0))
                amount = sum(float(_value(d, field, 0.0) or 0.0)
                             for d in history for field in ("profit", "commission", "swap", "fee"))
                volumes = [float(_value(d, "volume", 0.0) or 0.0) for d in exits]
                price = (sum(float(_value(d, "price")) * vol for d, vol in zip(exits, volumes)) / sum(volumes)
                         if sum(volumes) else float(_value(last, "price")))
                price = finite_number(price, positive=True)
                amount = finite_number(amount)
                # Do not overwrite a concurrent close made after the initial read.
                db.query(Trade).filter(Trade.id == trade.id, Trade.status == "OPEN").update({
                    "exit_price": price, "closed_at": _as_datetime(_value(last, "time", cycle_at)),
                    "status": "CLOSED", "result_amount": amount,
                    "is_profit": amount > 0 if amount else None,
                    "result_pct": round((price - trade.entry_price) / trade.entry_price *
                                        (-100 if trade.direction == "SELL" else 100), 4),
                }, synchronize_session=False)
            if heartbeat is None:
                heartbeat = BrokerConnectionStatus(id=1)
                db.add(heartbeat)
            heartbeat.connected = True
            heartbeat.last_sync_at = cycle_at
            heartbeat.status_updated_at = cycle_at
            heartbeat.last_error = None
            db.commit()
            _state.update(status="connected", open_tickets=current_tickets,
                          history_from=cycle_at, last_sync_at=cycle_at, last_error=None)
    except Exception:
        _set_disconnected("sync cycle failed; see server log")
        logger.exception("MT5 trade sync cycle failed")


def disconnect_mt5() -> None:
    if mt5 is not None:
        try:
            mt5.shutdown()
        except Exception:
            logger.exception("MT5 shutdown failed")
    _set_disconnected("MT5 synchronisation stopped")
