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
    exit_price: Optional[float] = None,
    stop_loss: Optional[float] = None,
    take_profit: Optional[float] = None,
    strategy_tag: Optional[str] = None,
    notes: Optional[str] = None,
    reason: Optional[str] = None,
    result_amount: Optional[float] = None,
    is_profit: Optional[bool] = None,
    status: str = "OPEN",
    lot_size: Optional[float] = None,
) -> Trade:
    """Create a new trade and persist it.
    
    If exit_price and result_amount/is_profit are provided, the trade will be
    created with status="CLOSED" and all result fields populated.
    """
    trade = Trade(
        asset=asset,
        direction=direction,
        entry_price=entry_price,
        exit_price=exit_price,
        stop_loss=stop_loss,
        take_profit=take_profit,
        opened_at=_utc_now(),
        strategy_tag=strategy_tag,
        notes=notes,
        reason=reason,
        result_amount=result_amount,
        is_profit=is_profit,
        status=status,
        lot_size=lot_size,
    )
    
    # If closing the trade immediately, compute result_pct
    if status == "CLOSED" and exit_price is not None:
        if direction == "SELL":
            raw_pct = (entry_price - exit_price) / entry_price * 100.0
        else:
            raw_pct = (exit_price - entry_price) / entry_price * 100.0
        trade.result_pct = round(raw_pct, 4)
        trade.closed_at = _utc_now()
    
    db.add(trade)
    db.commit()
    db.refresh(trade)
    return trade


def close_trade(
    db: Session,
    trade_id: int,
    exit_price: float,
    notes: Optional[str] = None,
    result_amount: Optional[float] = None,
    is_profit: Optional[bool] = None,
) -> Optional[Trade]:
    """
    Close an OPEN trade.

    - Sets exit_price, closed_at, status="CLOSED"
    - Computes result_pct as (exit_price - entry_price) / entry_price * 100,
      sign-adjusted for SELL direction.
    - Stores user-provided result_amount and is_profit if provided.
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
    if result_amount is not None:
        trade.result_amount = result_amount
    if is_profit is not None:
        trade.is_profit = is_profit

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


def get_trades_count(db: Session, asset: Optional[str] = None) -> int:
    """Total number of trades (both OPEN and CLOSED), optionally filtered by asset."""
    q = db.query(Trade)
    if asset is not None:
        q = q.filter(Trade.asset == asset)
    return q.count()


def get_trades_page(
    db: Session,
    asset: Optional[str] = None,
    offset: int = 0,
    limit: int = 5,
) -> list[Trade]:
    """Return one page of trades (newest first), for Trade History pagination."""
    q = db.query(Trade)
    if asset is not None:
        q = q.filter(Trade.asset == asset)
    return q.order_by(Trade.opened_at.desc()).offset(offset).limit(limit).all()


def compute_trade_stats(db: Session, asset: Optional[str] = None) -> dict:
    """Compute journal statistics from existing trade history (no separate DB).

    All profit/loss figures are expressed in result_pct (%) since it is the
    one field guaranteed to be populated for every CLOSED trade regardless
    of which logging flow was used. Average RR is computed only from trades
    that recorded both stop_loss and take_profit (planned reward/risk).
    """
    q = db.query(Trade).filter(Trade.status == "CLOSED")
    if asset is not None:
        q = q.filter(Trade.asset == asset)
    closed = q.order_by(Trade.closed_at.desc()).all()

    total_trades = len(closed)
    if total_trades == 0:
        return {
            "total_trades": 0,
            "wins": 0,
            "losses": 0,
            "win_rate_pct": None,
            "total_profit_pct": 0.0,
            "total_loss_pct": 0.0,
            "net_profit_pct": 0.0,
            "avg_rr": None,
            "avg_trade_pct": None,
            "best_trade_pct": None,
            "worst_trade_pct": None,
            "current_streak": "—",
        }

    wins = 0
    losses = 0
    total_profit_pct = 0.0
    total_loss_pct = 0.0
    pct_values = []
    rr_values = []

    for t in closed:
        pct = t.result_pct if t.result_pct is not None else 0.0
        pct_values.append(pct)
        is_win = t.is_profit if t.is_profit is not None else (pct > 0)
        if is_win:
            wins += 1
            total_profit_pct += pct
        else:
            losses += 1
            total_loss_pct += pct  # negative or zero

        if t.stop_loss is not None and t.take_profit is not None:
            risk = abs(t.entry_price - t.stop_loss)
            reward = abs(t.take_profit - t.entry_price)
            if risk > 0:
                rr_values.append(reward / risk)

    win_rate_pct = round((wins / total_trades) * 100.0, 2)
    net_profit_pct = round(total_profit_pct + total_loss_pct, 2)
    avg_trade_pct = round(sum(pct_values) / total_trades, 2)
    best_trade_pct = round(max(pct_values), 2)
    worst_trade_pct = round(min(pct_values), 2)
    avg_rr = round(sum(rr_values) / len(rr_values), 2) if rr_values else None

    # Current streak: consecutive wins/losses starting from the most recent
    # CLOSED trade (list is already newest-first).
    streak_count = 0
    streak_is_win: Optional[bool] = None
    for t in closed:
        pct = t.result_pct if t.result_pct is not None else 0.0
        is_win = t.is_profit if t.is_profit is not None else (pct > 0)
        if streak_is_win is None:
            streak_is_win = is_win
            streak_count = 1
        elif is_win == streak_is_win:
            streak_count += 1
        else:
            break
    current_streak = f"{streak_count}{'W' if streak_is_win else 'L'}" if streak_is_win is not None else "—"

    return {
        "total_trades": total_trades,
        "wins": wins,
        "losses": losses,
        "win_rate_pct": win_rate_pct,
        "total_profit_pct": round(total_profit_pct, 2),
        "total_loss_pct": round(total_loss_pct, 2),
        "net_profit_pct": net_profit_pct,
        "avg_rr": avg_rr,
        "avg_trade_pct": avg_trade_pct,
        "best_trade_pct": best_trade_pct,
        "worst_trade_pct": worst_trade_pct,
        "current_streak": current_streak,
    }