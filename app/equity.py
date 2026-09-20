"""Realised account equity; external cash flows do not constitute trading loss."""
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from app.models import BalanceTransaction, Trade


def balance_drawdown(db, asset=None, days=None):
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    cutoff = now - timedelta(days=days) if days else None
    tq = db.query(Trade).filter(Trade.status == "CLOSED", Trade.closed_at.is_not(None))
    cq = db.query(BalanceTransaction)
    if asset is not None:
        tq, cq = tq.filter(Trade.asset == asset), cq.filter(BalanceTransaction.asset == asset)
    trades = tq.order_by(Trade.closed_at, Trade.id).all()
    cash = cq.all()
    events = [(t.closed_at, 1, t.id, Decimal(str(t.result_amount or 0)), t.result_amount is not None) for t in trades]
    events += [(t.created_at, 0, t.id, Decimal(str(t.amount)) * (1 if t.type == "DEPOSIT" else -1), True) for t in cash]
    events.sort(key=lambda row: row[:3])
    # All-time reporting starts at the first trade, with earlier funding as capital.
    start = cutoff or (trades[0].closed_at if trades else datetime.min)
    balance = sum((value for when, _, _, value, _ in events if when < start), Decimal(0))
    initial = balance
    peak = balance
    max_amount, max_pct = Decimal(0), Decimal(0)
    positive_capital = peak > 0
    complete = all(known for when, kind, _, _, known in events if kind == 1 and when < start)
    count, curve = 0, []
    nav = nav_peak = Decimal(1)
    return_known = True
    for when, kind, _, value, known in events:
        if when < start:
            continue
        before = balance
        balance += value
        if kind == 0:
            # Adjust the high-water mark by deposits/withdrawals, preserving loss.
            peak += value
        else:
            count += 1
            complete = complete and known
        peak = max(peak, balance)
        positive_capital = positive_capital or peak > 0
        if kind == 1:
            drawdown = peak - balance
            max_amount = max(max_amount, drawdown)
            # Time-weighted capital return: external flows never move unit NAV.
            if before > 0 and known:
                nav *= balance / before
                nav_peak = max(nav_peak, nav)
                max_pct = max(max_pct, (nav_peak - nav) / nav_peak * 100)
            elif value != 0:
                return_known = False
        curve.append({"timestamp": when.isoformat(), "balance": float(balance),
                      "cash_flow": float(value) if kind == 0 else 0.0,
                      "pnl": float(value) if kind == 1 and known else None})
    return {"start_balance": float(round(initial, 2)), "end_balance": float(round(balance, 2)),
            "peak_balance": float(round(peak, 2)), "max_drawdown_amount": float(round(max_amount, 2)),
            "max_drawdown_pct": float(round(max_pct, 2)) if positive_capital and complete and return_known else None,
            "return_pct": float(round((nav - 1) * 100, 2)) if positive_capital and complete and return_known else None,
            "trades": count, "data_complete": complete, "equity_curve": curve}
