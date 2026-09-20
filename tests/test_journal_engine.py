"""Tests for the journal statistics metrics (Stage 6).

All tests use the in-memory ``db_session`` fixture and a hand-prepared set of
trades — they never touch the real trading_ai.db or the AI.
"""

from datetime import datetime, timedelta, timezone

from sqlalchemy import text

from app.journal_engine import (
    compute_trade_stats,
    get_avg_rr_by_strategy,
    get_max_drawdown_by_balance,
    get_win_rate_by_opened_time,
    get_win_rate_by_strategy,
)
from app.models import BalanceTransaction, Trade


def _utc_now():
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _add_trade(db, *, direction="BUY", entry_price=100.0, exit_price=110.0,
               result_pct=10.0, result_amount=100.0, is_profit=True,
               strategy_tag=None, opened_at=None, closed_at=None, status="CLOSED"):
    if result_amount == 100.0 and result_pct is not None and result_pct < 0:
        result_amount = -100.0
    trade = Trade(
        asset="XAUUSD",
        direction=direction,
        entry_price=entry_price,
        exit_price=exit_price,
        result_pct=result_pct,
        result_amount=result_amount,
        is_profit=is_profit,
        strategy_tag=strategy_tag,
        opened_at=opened_at or _utc_now(),
        closed_at=closed_at or _utc_now(),
        status=status,
    )
    db.add(trade)
    db.commit()
    return trade


# ---------------------------------------------------------------------------
# Win-rate by strategy_tag
# ---------------------------------------------------------------------------


def test_win_rate_by_strategy_groups_and_sorts(db_session):
    # "scalp": 2 wins / 1 loss -> 66.67%
    _add_trade(db_session, result_pct=5.0, strategy_tag="scalp")
    _add_trade(db_session, result_pct=3.0, strategy_tag="scalp")
    _add_trade(db_session, result_pct=-2.0, is_profit=False, strategy_tag="scalp")
    # "breakout": 1 win / 1 loss -> 50%
    _add_trade(db_session, result_pct=8.0, strategy_tag="breakout")
    _add_trade(db_session, result_pct=-4.0, is_profit=False, strategy_tag="breakout")
    # No tag -> excluded
    _add_trade(db_session, result_pct=1.0)

    rows = get_win_rate_by_strategy(db_session)
    # Sorted by trade count desc: scalp (3) before breakout (2).
    assert [r["strategy_tag"] for r in rows] == ["scalp", "breakout"]
    scalp = rows[0]
    assert scalp["trades"] == 3
    assert scalp["wins"] == 2
    assert scalp["losses"] == 1
    assert scalp["win_rate_pct"] == 66.67
    breakout = rows[1]
    assert breakout["win_rate_pct"] == 50.0


def test_win_rate_by_strategy_infers_from_result_pct(db_session):
    # is_profit is not recorded -> falls back to result_pct > 0
    _add_trade(db_session, result_pct=6.0, is_profit=None, strategy_tag="swing")
    _add_trade(db_session, result_pct=-3.0, is_profit=None, strategy_tag="swing")
    rows = get_win_rate_by_strategy(db_session)
    assert len(rows) == 1
    assert rows[0]["win_rate_pct"] == 50.0


def test_win_rate_by_strategy_excludes_open_trades(db_session):
    _add_trade(db_session, result_pct=5.0, strategy_tag="scalp")
    _add_trade(db_session, result_pct=0.0, is_profit=None, strategy_tag="scalp",
               status="OPEN", closed_at=None)
    rows = get_win_rate_by_strategy(db_session)
    assert len(rows) == 1
    assert rows[0]["trades"] == 1


def test_win_rate_by_strategy_empty(db_session):
    assert get_win_rate_by_strategy(db_session) == []


# ---------------------------------------------------------------------------
# Average realized R:R by strategy_tag
# ---------------------------------------------------------------------------


def test_avg_rr_by_strategy_computes_ratio(db_session):
    # profits 100 and 200 (avg 150), losses -50 (abs 50) -> R:R = 3.0
    _add_trade(db_session, result_pct=5.0, result_amount=100.0, strategy_tag="scalp")
    _add_trade(db_session, result_pct=8.0, result_amount=200.0, strategy_tag="scalp")
    _add_trade(db_session, result_pct=-4.0, result_amount=-50.0, is_profit=False,
               strategy_tag="scalp")

    rows = get_avg_rr_by_strategy(db_session)
    assert len(rows) == 1
    row = rows[0]
    assert row["strategy_tag"] == "scalp"
    assert row["trades"] == 3
    assert row["avg_profit"] == 150.0
    assert row["avg_loss"] == 50.0
    assert row["avg_rr"] == 3.0


def test_avg_rr_by_strategy_none_without_losses(db_session):
    _add_trade(db_session, result_amount=100.0, strategy_tag="scalp")
    _add_trade(db_session, result_amount=200.0, strategy_tag="scalp")
    rows = get_avg_rr_by_strategy(db_session)
    assert len(rows) == 1
    assert rows[0]["avg_profit"] == 150.0
    assert rows[0]["avg_loss"] is None
    assert rows[0]["avg_rr"] is None


def test_avg_rr_by_strategy_skips_missing_amounts(db_session):
    # Trade without result_amount is ignored entirely.
    _add_trade(db_session, result_amount=None, strategy_tag="scalp")
    assert get_avg_rr_by_strategy(db_session) == []


# ---------------------------------------------------------------------------
# Max drawdown on the balance
# ---------------------------------------------------------------------------


def test_max_drawdown_peak_to_trough(db_session):
    # base capital: +1000 deposit, -200 withdrawal -> 800
    db_session.add(BalanceTransaction(asset="XAUUSD", type="DEPOSIT", amount=1000.0, created_at=_utc_now() - timedelta(days=30)))
    db_session.add(BalanceTransaction(asset="XAUUSD", type="WITHDRAWAL", amount=200.0, created_at=_utc_now() - timedelta(days=29)))
    db_session.commit()

    now = _utc_now()
    _add_trade(db_session, result_amount=100.0,
               closed_at=now - timedelta(days=2))
    _add_trade(db_session, result_amount=-300.0, is_profit=False,
               closed_at=now - timedelta(days=1))
    _add_trade(db_session, result_amount=50.0, closed_at=now)

    # Curve: 800 -> 900 (peak) -> 600 (drawdown 300) -> 650.
    dd = get_max_drawdown_by_balance(db_session)
    assert dd["start_balance"] == 800.0
    assert dd["end_balance"] == 650.0
    assert dd["peak_balance"] == 900.0
    assert dd["max_drawdown_amount"] == 300.0
    assert dd["max_drawdown_pct"] == 33.33  # 300 / 900
    assert dd["trades"] == 3


def test_max_drawdown_trades_without_amount_contribute_zero(db_session):
    db_session.add(BalanceTransaction(asset="XAUUSD", type="DEPOSIT", amount=1000.0, created_at=_utc_now() - timedelta(days=30)))
    db_session.commit()
    now = _utc_now()
    _add_trade(db_session, result_amount=None,
               closed_at=now - timedelta(days=1))
    _add_trade(db_session, result_amount=None, closed_at=now)

    dd = get_max_drawdown_by_balance(db_session)
    assert dd["start_balance"] == 1000.0
    assert dd["end_balance"] == 1000.0
    assert dd["max_drawdown_amount"] == 0.0
    assert dd["max_drawdown_pct"] is None  # missing cash results are not zero P&L
    assert dd["trades"] == 2


def test_max_drawdown_days_window_filters_old_trades(db_session):
    db_session.add(BalanceTransaction(asset="XAUUSD", type="DEPOSIT", amount=1000.0, created_at=_utc_now() - timedelta(days=30)))
    db_session.commit()
    now = _utc_now()
    _add_trade(db_session, result_amount=-100.0, is_profit=False,
               closed_at=now - timedelta(days=10))
    _add_trade(db_session, result_amount=50.0, closed_at=now - timedelta(days=1))

    # days=5 -> the 10-day-old trade is outside the window.
    dd = get_max_drawdown_by_balance(db_session, days=5)
    assert dd["trades"] == 1
    assert dd["start_balance"] == 900.0
    assert dd["end_balance"] == 950.0
    assert dd["max_drawdown_amount"] == 0.0

    # days=None -> whole history, drawdown 100 on the base of 1000.
    dd_all = get_max_drawdown_by_balance(db_session)
    assert dd_all["trades"] == 2
    assert dd_all["max_drawdown_amount"] == 100.0


# ---------------------------------------------------------------------------
# Win-rate by opened_at (day of week + hour)
# ---------------------------------------------------------------------------


def test_win_rate_by_opened_time_weekday_and_hour(db_session):
    # 2026-07-27 is a Monday. Trades spread over Mon/Tue/Wed/Thu at known hours.
    mon = datetime(2026, 7, 27, 8, 0)
    _add_trade(db_session, result_pct=5.0, opened_at=mon)
    _add_trade(db_session, result_pct=-3.0, is_profit=False,
               opened_at=datetime(2026, 7, 27, 12, 0))
    _add_trade(db_session, result_pct=4.0, opened_at=datetime(2026, 7, 28, 8, 0))
    _add_trade(db_session, result_pct=-2.0, is_profit=False,
               opened_at=datetime(2026, 7, 29, 20, 0))

    data = get_win_rate_by_opened_time(db_session)

    # Monday (0): 2 trades, 1 win -> 50%
    monday = data["by_weekday"][0]
    assert monday["weekday"] == 0
    assert monday["label"] == "Пн"
    assert monday["trades"] == 2
    assert monday["win_rate_pct"] == 50.0
    # Sorted ascending: Пн, Вт, Ср
    assert [r["label"] for r in data["by_weekday"]] == ["Пн", "Вт", "Ср"]

    # Hours 08:00 (Mon win + Tue win -> 2 trades, 100%), 12:00 (loss),
    # 20:00 (loss)
    assert [r["hour"] for r in data["by_hour"]] == [8, 12, 20]
    assert data["by_hour"][0]["trades"] == 2
    assert data["by_hour"][0]["win_rate_pct"] == 100.0
    assert data["by_hour"][1]["win_rate_pct"] == 0.0
    assert data["by_hour"][2]["win_rate_pct"] == 0.0


def test_win_rate_by_opened_time_skips_missing_opened_at(db_session):
    # The Trade model defaults opened_at to now on ORM insert, so a NULL value
    # can only exist via raw SQL — insert one to exercise the guard.
    db_session.execute(
        text(
            "INSERT INTO trades "
            "(asset, direction, entry_price, exit_price, result_pct, "
            " result_amount, is_profit, status, opened_at, closed_at) "
            "VALUES (:asset, 'BUY', 100.0, 110.0, 5.0, 100.0, 1, "
            "'CLOSED', NULL, :closed_at)"
        ),
        {"asset": "XAUUSD", "closed_at": _utc_now()},
    )
    db_session.commit()

    data = get_win_rate_by_opened_time(db_session)
    assert data["by_weekday"] == []
    assert data["by_hour"] == []


# ---------------------------------------------------------------------------
# compute_trade_stats still behaves (sanity guard for the refactor)
# ---------------------------------------------------------------------------


def test_compute_trade_stats_smoke(db_session):
    _add_trade(db_session, result_pct=10.0, result_amount=100.0)
    _add_trade(db_session, result_pct=-5.0, result_amount=-50.0, is_profit=False)
    stats = compute_trade_stats(db_session)
    assert stats["total_trades"] == 2
    assert stats["wins"] == 1
    assert stats["losses"] == 1
    assert stats["win_rate_pct"] == 50.0
