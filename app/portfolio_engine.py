"""
Portfolio engine — aggregate statistics over closed trades.

No AI/API calls, no telegram logic — only SQLAlchemy queries.
"""
from datetime import datetime, timezone, timedelta
from typing import Optional

from sqlalchemy import func
from sqlalchemy.orm import Session

from app.models import BalanceTransaction, Trade


def get_portfolio_stats(
    db: Session,
    asset: str = None,
    days: int = 30,
) -> dict:
    """Calculate aggregate performance metrics from CLOSED trades.

    Parameters
    ----------
    db : Session
        SQLAlchemy database session.
    asset : str, optional
        Filter by asset symbol (e.g. "XAUUSD").
    days : int, default 30
        Look-back window from now.

    Returns
    -------
    dict
        Portfolio statistics dictionary.
    """
    cutoff = datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(days=days)

    q = db.query(Trade).filter(
        Trade.status == "CLOSED",
        Trade.closed_at >= cutoff,
    )
    if asset is not None:
        q = q.filter(Trade.asset == asset)

    trades = q.order_by(Trade.closed_at.asc()).all()

    if not trades:
        return {
            "total_trades": 0,
            "win_count": 0,
            "loss_count": 0,
            "win_rate_pct": 0,
            "avg_result_pct": None,
            "best_trade_pct": None,
            "worst_trade_pct": None,
            "max_drawdown_pct": None,
            "best_strategy_tag": None,
            "best_hour_utc": None,
            "note": "insufficient_data",
        }

    total_trades = len(trades)
    result_pcts = [t.result_pct for t in trades if t.result_pct is not None]

    if not result_pcts:
        return {
            "total_trades": total_trades,
            "win_count": 0,
            "loss_count": 0,
            "win_rate_pct": 0,
            "avg_result_pct": None,
            "best_trade_pct": None,
            "worst_trade_pct": None,
            "max_drawdown_pct": None,
            "best_strategy_tag": None,
            "best_hour_utc": None,
            "note": "insufficient_data",
        }

    win_count = sum(1 for p in result_pcts if p > 0)
    loss_count = sum(1 for p in result_pcts if p < 0)
    win_rate_pct = round(win_count / total_trades * 100, 2)
    avg_result_pct = round(sum(result_pcts) / len(result_pcts), 4)
    best_trade_pct = max(result_pcts)
    worst_trade_pct = min(result_pcts)

    # --- max drawdown (peak-to-trough) ---
    cumulative = 0.0
    running_max = 0.0
    max_dd = 0.0
    for p in result_pcts:
        cumulative += p
        if cumulative > running_max:
            running_max = cumulative
        dd = running_max - cumulative
        if dd > max_dd:
            max_dd = dd
    max_drawdown_pct = round(max_dd, 4)

    # --- best_strategy_tag (min 3 trades) ---
    strategy_groups: dict[str, list[float]] = {}
    for t in trades:
        if t.strategy_tag and t.result_pct is not None:
            strategy_groups.setdefault(t.strategy_tag, []).append(t.result_pct)

    best_strategy_tag: Optional[str] = None
    best_strategy_avg = -float("inf")
    for tag, pcts in strategy_groups.items():
        if len(pcts) >= 3:
            avg = sum(pcts) / len(pcts)
            if avg > best_strategy_avg:
                best_strategy_avg = avg
                best_strategy_tag = tag

    # --- best_hour_utc (min 3 trades, grouped by opened_at hour UTC) ---
    hour_groups: dict[int, list[float]] = {}
    for t in trades:
        if t.opened_at and t.result_pct is not None:
            hour = t.opened_at.hour
            hour_groups.setdefault(hour, []).append(t.result_pct)

    best_hour_utc: Optional[int] = None
    best_hour_avg = -float("inf")
    for hour, pcts in hour_groups.items():
        if len(pcts) >= 3:
            avg = sum(pcts) / len(pcts)
            if avg > best_hour_avg:
                best_hour_avg = avg
                best_hour_utc = hour

    return {
        "total_trades": total_trades,
        "win_count": win_count,
        "loss_count": loss_count,
        "win_rate_pct": win_rate_pct,
        "avg_result_pct": avg_result_pct,
        "best_trade_pct": best_trade_pct,
        "worst_trade_pct": worst_trade_pct,
        "max_drawdown_pct": max_drawdown_pct,
        "best_strategy_tag": best_strategy_tag,
        "best_hour_utc": best_hour_utc,
    }


# ---------------------------------------------------------------------------
# Balance / deposit helpers
# ---------------------------------------------------------------------------


def record_balance_transaction(
    db: Session,
    asset: str,
    tx_type: str,
    amount: float,
    note: str | None = None,
) -> BalanceTransaction:
    """Create a manual deposit or withdrawal record.

    Parameters
    ----------
    db : Session
    asset : str
        Asset ticker this transaction belongs to (e.g. "XAUUSD").
    tx_type : str
        Either "DEPOSIT" or "WITHDRAWAL".
    amount : float
        Positive amount. Sign is derived from ``tx_type``.
    note : str, optional
        Optional free-text note.

    Returns
    -------
    BalanceTransaction
        The newly created transaction row (already committed).
    """
    if tx_type not in ("DEPOSIT", "WITHDRAWAL"):
        raise ValueError(f"Invalid transaction type: {tx_type!r}. Use 'DEPOSIT' or 'WITHDRAWAL'.")
    if amount <= 0:
        raise ValueError(f"Amount must be positive, got {amount}")

    tx = BalanceTransaction(
        asset=asset,
        type=tx_type,
        amount=float(amount),
        note=note,
    )
    db.add(tx)
    db.commit()
    db.refresh(tx)
    return tx


def get_balance_stats(db: Session, asset: str = "XAUUSD") -> dict:
    """Return current balance + daily/weekly P&L for the given asset.

    ``current_balance`` = sum(DEPOSIT) - sum(WITHDRAWAL) + cumulative
    ``result_amount`` over ALL closed trades for this asset.

    ``today_pnl`` / ``week_pnl`` = sum of ``result_amount`` for closed trades
    whose ``closed_at`` falls into the current day / current week (Mon 00:00 UTC).

    Missing data is treated as ``0.0`` rather than ``None`` because these are
    real-money figures.
    """
    now = datetime.now(timezone.utc).replace(tzinfo=None)

    # --- balance transactions ---
    deposit_sum = float(
        db.query(func.sum(BalanceTransaction.amount))
        .filter(
            BalanceTransaction.asset == asset,
            BalanceTransaction.type == "DEPOSIT",
        )
        .scalar() or 0.0
    )

    withdrawal_sum = float(
        db.query(func.sum(BalanceTransaction.amount))
        .filter(
            BalanceTransaction.asset == asset,
            BalanceTransaction.type == "WITHDRAWAL",
        )
        .scalar() or 0.0
    )

    # --- cumulative trade P&L (all closed trades, no window) ---
    trade_pnl_sum = float(
        db.query(func.sum(Trade.result_amount))
        .filter(
            Trade.asset == asset,
            Trade.status == "CLOSED",
            Trade.result_amount.is_not(None),
        )
        .scalar() or 0.0
    )

    current_balance = deposit_sum - withdrawal_sum + trade_pnl_sum

    # --- today P&L ---
    today_start = now.replace(hour=0, minute=0, second=0, microsecond=0)
    today_pnl_sum = float(
        db.query(func.sum(Trade.result_amount))
        .filter(
            Trade.asset == asset,
            Trade.status == "CLOSED",
            Trade.closed_at >= today_start,
            Trade.result_amount.is_not(None),
        )
        .scalar() or 0.0
    )

    # --- week P&L (Monday 00:00 UTC) ---
    days_since_monday = now.weekday()  # 0 = Monday
    week_start = (now - timedelta(days=days_since_monday)).replace(
        hour=0, minute=0, second=0, microsecond=0
    )
    week_pnl_sum = float(
        db.query(func.sum(Trade.result_amount))
        .filter(
            Trade.asset == asset,
            Trade.status == "CLOSED",
            Trade.closed_at >= week_start,
            Trade.result_amount.is_not(None),
        )
        .scalar() or 0.0
    )

    return {
        "current_balance": current_balance,
        "today_pnl": today_pnl_sum,
        "week_pnl": week_pnl_sum,
    }
