"""
Portfolio engine — aggregate statistics over closed trades.

No AI/API calls, no telegram logic — only SQLAlchemy queries.
"""
from datetime import datetime, timezone, timedelta
from typing import Optional

from sqlalchemy.orm import Session

from app.models import Trade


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