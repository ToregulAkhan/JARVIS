"""
Journal engine — pure database operations for logging and managing trades.

No AI/API calls, no telegram logic — only SQLAlchemy CRUD.
"""
from datetime import datetime, timezone
from typing import Optional

from sqlalchemy.orm import Session

from app.models import Trade


def _utc_now() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def log_trade(
    db: Session,
    asset: str,
    direction: str,
    entry_price: float,
    stop_loss: Optional[float] = None,
    take_profit: Optional[float] = None,
    strategy_tag: Optional[str] = None,
    notes: Optional[str] = None,
) -> Trade:
    """Create a new OPEN trade and persist it."""
    trade = Trade(
        asset=asset,
        direction=direction,
        entry_price=entry_price,
        stop_loss=stop_loss,
        take_profit=take_profit,
        opened_at=_utc_now(),
        strategy_tag=strategy_tag,
        notes=notes,
        status="OPEN",
    )
    db.add(trade)
    db.commit()
    db.refresh(trade)
    return trade


def close_trade(
    db: Session,
    trade_id: int,
    exit_price: float,
    notes: Optional[str] = None,
) -> Optional[Trade]:
    """
    Close an OPEN trade.

    - Sets exit_price, closed_at, status="CLOSED"
    - Computes result_pct as (exit_price - entry_price) / entry_price * 100,
      sign-adjusted for SELL direction.
    - Returns None if trade_id not found or already closed.
    """
    trade: Optional[Trade] = db.query(Trade).filter(Trade.id == trade_id).first()
    if trade is None or trade.status == "CLOSED":
        return None

    trade.exit_price = exit_price
    trade.closed_at = _utc_now()
    trade.status = "CLOSED"

    if trade.direction == "SELL":
        raw_pct = (trade.entry_price - exit_price) / trade.entry_price * 100.0
    else:
        raw_pct = (exit_price - trade.entry_price) / trade.entry_price * 100.0
    trade.result_pct = round(raw_pct, 4)

    if notes is not None:
        trade.notes = notes

    db.commit()
    db.refresh(trade)
    return trade


def get_open_trades(db: Session, asset: Optional[str] = None) -> list[Trade]:
    """Return all OPEN trades, optionally filtered by asset."""
    q = db.query(Trade).filter(Trade.status == "OPEN")
    if asset is not None:
        q = q.filter(Trade.asset == asset)
    return q.order_by(Trade.opened_at.desc()).all()


def get_recent_trades(
    db: Session,
    asset: Optional[str] = None,
    limit: int = 20,
) -> list[Trade]:
    """Return the most recent trades (both OPEN and CLOSED), optionally filtered by asset."""
    q = db.query(Trade)
    if asset is not None:
        q = q.filter(Trade.asset == asset)
    return q.order_by(Trade.opened_at.desc()).limit(limit).all()