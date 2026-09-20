"""
Journal engine — pure database operations for logging and managing trades.

No AI/API calls, no telegram logic — only SQLAlchemy CRUD.
"""
from datetime import datetime, timedelta, timezone
from typing import Optional

from sqlalchemy.orm import Session

from app.models import BalanceTransaction, Trade
from app.trade_result import result_kind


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
    *, commit: bool = True,
) -> Trade:
    """Create a new trade and persist it.
    
    Status is explicit. CLOSED accepts an exit quote or a cash result and always
    records closed_at; OPEN does not infer closure from other fields.
    """
    from app.trade_validation import TradeInput
    values = TradeInput(asset=asset, direction=direction, entry_price=entry_price,
        exit_price=exit_price, stop_loss=stop_loss, take_profit=take_profit,
        strategy_tag=strategy_tag, notes=notes, reason=reason, result_amount=result_amount,
        is_profit=is_profit, status=status, lot_size=lot_size).model_dump()
    trade = Trade(**values, opened_at=_utc_now())
    entry_price, exit_price = trade.entry_price, trade.exit_price

    # Cash-only closes still belong to a reporting date even without an exit quote.
    if status == "CLOSED":
        trade.closed_at = _utc_now()
    # Price return is optional and must not gate the close timestamp.
    if status == "CLOSED" and exit_price is not None:
        if direction == "SELL":
            raw_pct = (entry_price - exit_price) / entry_price * 100.0
        else:
            raw_pct = (exit_price - entry_price) / entry_price * 100.0
        trade.result_pct = round(raw_pct, 4)
        trade.closed_at = _utc_now()
    
    db.add(trade)
    db.commit() if commit else db.flush()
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
    from app.trade_validation import finite_number
    exit_price = finite_number(exit_price, positive=True)
    if result_amount is not None:
        result_amount = finite_number(result_amount)
    trade: Optional[Trade] = db.query(Trade).filter(Trade.id == trade_id).first()
    if trade is None or trade.status == "CLOSED":
        return None

    if trade.direction == "SELL":
        raw_pct = (trade.entry_price - exit_price) / trade.entry_price * 100.0
    else:
        raw_pct = (exit_price - trade.entry_price) / trade.entry_price * 100.0
    values = {"exit_price": exit_price, "closed_at": _utc_now(), "status": "CLOSED", "result_pct": round(raw_pct, 4)}
    for name, value in (("notes", notes), ("result_amount", result_amount), ("is_profit", is_profit)):
        if value is not None:
            values[name] = value
    # Only one closer can transition OPEN -> CLOSED, even after a stale read.
    changed = db.query(Trade).filter(Trade.id == trade_id, Trade.status == "OPEN",
                                   Trade.entry_price == trade.entry_price,
                                   Trade.direction == trade.direction).update(values, synchronize_session=False)
    if changed != 1:
        db.rollback()
        return None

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


def _closed_trades(db: Session, asset: Optional[str] = None) -> list[Trade]:
    """All CLOSED trades for an asset, newest first (by closed_at)."""
    q = db.query(Trade).filter(Trade.status == "CLOSED")
    if asset is not None:
        q = q.filter(Trade.asset == asset)
    return q.order_by(Trade.closed_at.desc()).all()


def compute_trade_stats(db: Session, asset: Optional[str] = None) -> dict:
    """Compute journal statistics from existing trade history (no separate DB).

    Wins/losses use the shared cash-first result classification.
    Percentage metrics describe instrument price returns, which can be missing. Average RR is computed only from trades
    that recorded both stop_loss and take_profit (planned reward/risk).
    """
    closed = _closed_trades(db, asset)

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
        # Missing price returns must not become fabricated zero-return trades.
        pct = t.result_pct
        if pct is not None:
            pct_values.append(pct)
            total_profit_pct += max(pct, 0)
            total_loss_pct += min(pct, 0)
        kind = result_kind(t)
        wins += kind == "win"
        losses += kind == "loss"

        if t.stop_loss is not None and t.take_profit is not None:
            risk = abs(t.entry_price - t.stop_loss)
            reward = abs(t.take_profit - t.entry_price)
            if risk > 0:
                rr_values.append(reward / risk)

    win_rate_pct = round((wins / total_trades) * 100.0, 2)
    net_profit_pct = round(total_profit_pct + total_loss_pct, 2)
    avg_trade_pct = round(sum(pct_values) / len(pct_values), 2) if pct_values else None
    best_trade_pct = round(max(pct_values), 2) if pct_values else None
    worst_trade_pct = round(min(pct_values), 2) if pct_values else None
    avg_rr = round(sum(rr_values) / len(rr_values), 2) if rr_values else None

    # Current streak: consecutive wins/losses starting from the most recent
    # CLOSED trade (list is already newest-first).
    streak_count = 0
    streak_is_win: Optional[bool] = None
    for t in closed:
        if result_kind(t) not in {"win", "loss"}:
            break
        pct = t.result_pct if t.result_pct is not None else 0.0
        is_win = result_kind(t) == "win"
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


def _is_win(t: Trade) -> bool:
    return result_kind(t) == "win"


def get_win_rate_by_strategy(db: Session, asset: Optional[str] = None) -> list[dict]:
    """Win-rate and trade counts grouped by strategy_tag for CLOSED trades.

    Trades without a strategy_tag are excluded. Rows are sorted by trade count
    descending (ties by tag name). Each row:
    {strategy_tag, trades, wins, losses, win_rate_pct}
    """
    groups: dict[str, list[str]] = {}
    for t in _closed_trades(db, asset):
        if not t.strategy_tag:
            continue
        groups.setdefault(t.strategy_tag, []).append(result_kind(t))

    rows = []
    for tag, flags in groups.items():
        wins = flags.count("win")
        total = len(flags)
        rows.append({
            "strategy_tag": tag,
            "trades": total,
            "wins": wins,
            "losses": flags.count("loss"),
            "win_rate_pct": round(wins / total * 100.0, 2),
        })
    rows.sort(key=lambda r: (-r["trades"], r["strategy_tag"]))
    return rows


def get_avg_rr_by_strategy(db: Session, asset: Optional[str] = None) -> list[dict]:
    """Average realized reward/risk per strategy_tag.

    Reward = mean of result_amount over winning trades that recorded an amount;
    Risk   = mean of the absolute result_amount over losing trades that recorded
    an amount. avg_rr = reward / risk. Groups where neither side recorded any
    amount are omitted; avg_rr is None when there are no losing amounts to
    divide by. Each row:
    {strategy_tag, trades, avg_profit, avg_loss, avg_rr}
    """
    groups: dict[str, dict[str, list[float]]] = {}
    for t in _closed_trades(db, asset):
        if not t.strategy_tag or t.result_amount is None:
            continue
        bucket = groups.setdefault(t.strategy_tag, {"profits": [], "losses": []})
        if _is_win(t):
            bucket["profits"].append(t.result_amount)
        elif result_kind(t) == "loss":
            bucket["losses"].append(abs(t.result_amount))

    rows = []
    for tag, bucket in groups.items():
        avg_profit = sum(bucket["profits"]) / len(bucket["profits"]) if bucket["profits"] else None
        avg_loss = sum(bucket["losses"]) / len(bucket["losses"]) if bucket["losses"] else None
        avg_rr = None
        if avg_profit is not None and avg_loss is not None and avg_loss > 0:
            avg_rr = round(avg_profit / avg_loss, 2)
        rows.append({
            "strategy_tag": tag,
            "trades": len(bucket["profits"]) + len(bucket["losses"]),
            "avg_profit": round(avg_profit, 2) if avg_profit is not None else None,
            "avg_loss": round(avg_loss, 2) if avg_loss is not None else None,
            "avg_rr": avg_rr,
        })
    rows.sort(key=lambda r: (-r["trades"], r["strategy_tag"]))
    return rows


def get_win_rate_by_opened_time(db: Session, asset: Optional[str] = None) -> dict:
    """Win-rate of CLOSED trades broken down by day-of-week and by the UTC hour
    of opened_at.

    Returns {"by_weekday": [...], "by_hour": [...]}. Weekday rows carry a
    "weekday" index (0 = Monday) and a short "label"; both lists are sorted
    ascending and only contain buckets with at least one trade. Trades without
    opened_at are ignored.
    """
    weekday_buckets: dict[int, list[bool]] = {}
    hour_buckets: dict[int, list[bool]] = {}
    for t in _closed_trades(db, asset):
        if t.opened_at is None:
            continue
        is_win = result_kind(t)
        weekday_buckets.setdefault(t.opened_at.weekday(), []).append(is_win)
        hour_buckets.setdefault(t.opened_at.hour, []).append(is_win)

    def _bucket_row(flags: list[bool]) -> dict:
        wins = flags.count("win")
        total = len(flags)
        return {
            "trades": total,
            "wins": wins,
            "losses": flags.count("loss"),
            "win_rate_pct": round(wins / total * 100.0, 2),
        }

    weekday_labels = ["Пн", "Вт", "Ср", "Чт", "Пт", "Сб", "Вс"]
    by_weekday = [
        {"weekday": key, "label": weekday_labels[key], **_bucket_row(weekday_buckets[key])}
        for key in sorted(weekday_buckets)
    ]
    by_hour = [
        {"hour": key, **_bucket_row(hour_buckets[key])}
        for key in sorted(hour_buckets)
    ]
    return {"by_weekday": by_weekday, "by_hour": by_hour}


def get_max_drawdown_by_balance(
    db: Session,
    asset: Optional[str] = None,
    days: Optional[int] = None,
) -> dict:
    """Cash-flow-adjusted realised equity; unknown cash P&L is explicitly incomplete."""
    from app.equity import balance_drawdown
    return balance_drawdown(db, asset, days)
