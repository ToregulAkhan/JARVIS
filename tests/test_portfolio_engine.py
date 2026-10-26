"""Tests for portfolio_engine balance functions."""
from datetime import datetime, timezone, timedelta

import pytest
from sqlalchemy.orm import Session

from app.models import BalanceTransaction, Trade
from app.portfolio_engine import get_balance_stats, record_balance_transaction


def _freeze_now(monkeypatch, fixed: datetime) -> datetime:
    """
    Freeze the `now` that get_balance_stats() sees (it calls
    datetime.now(timezone.utc) internally, not injectable otherwise).

    `fixed` must be timezone-aware UTC. Returns the naive-UTC equivalent
    (what get_balance_stats itself works with after its own
    `.replace(tzinfo=None)`), so tests can build trade timestamps from the
    exact same value.

    Tests that hardcode "closed yesterday" / "closed +1 day" offsets around
    the REAL wall-clock `datetime.now()` are date-dependent bugs waiting to
    happen: get_balance_stats's week boundary is Monday 00:00 UTC, so
    "yesterday" only stays within the current week when "today" isn't a
    Monday, and "week_start + 1 day" only stays in the PAST/today when
    "today" isn't a Monday either (on a Monday, week_start == today, so
    +1 day lands tomorrow — which get_balance_stats's open-ended
    `closed_at >= today_start` filter then wrongly counts as "today").
    Freezing `now` to a fixed non-Monday weekday removes that dependency
    entirely, regardless of which real calendar day the suite runs on.
    """
    class _FixedDatetime(datetime):
        @classmethod
        def now(cls, tz=None):
            return fixed

    import app.portfolio_engine as portfolio_engine_module
    monkeypatch.setattr(portfolio_engine_module, "datetime", _FixedDatetime)
    return fixed.replace(tzinfo=None)


# Wednesday — picked so "yesterday" (Tuesday) and "+1 day" from this week's
# Monday both land safely inside the SAME ISO week as "today", on every run.
_FIXED_NOW_UTC = datetime(2026, 6, 17, 15, 0, 0, tzinfo=timezone.utc)


# ---------------------------------------------------------------------------
# Tests for record_balance_transaction
# ---------------------------------------------------------------------------

class TestRecordBalanceTransaction:
    def test_create_deposit(self, db_session: Session):
        tx = record_balance_transaction(db_session, "XAUUSD", "DEPOSIT", 1000.0, note="initial")
        assert tx.id is not None
        assert tx.asset == "XAUUSD"
        assert tx.type == "DEPOSIT"
        assert tx.amount == 1000.0
        assert tx.note == "initial"

    def test_create_withdrawal(self, db_session: Session):
        tx = record_balance_transaction(db_session, "XAUUSD", "WITHDRAWAL", 500.0)
        assert tx.type == "WITHDRAWAL"
        assert tx.amount == 500.0

    def test_invalid_type_raises(self, db_session: Session):
        with pytest.raises(ValueError, match="Invalid transaction type"):
            record_balance_transaction(db_session, "XAUUSD", "UNKNOWN", 100.0)

    def test_zero_amount_raises(self, db_session: Session):
        with pytest.raises(ValueError, match="Amount must be positive"):
            record_balance_transaction(db_session, "XAUUSD", "DEPOSIT", 0.0)

    def test_negative_amount_raises(self, db_session: Session):
        with pytest.raises(ValueError, match="Amount must be positive"):
            record_balance_transaction(db_session, "XAUUSD", "DEPOSIT", -100.0)


# ---------------------------------------------------------------------------
# Tests for get_balance_stats
# ---------------------------------------------------------------------------

class TestGetBalanceStats:
    def test_empty_db_returns_zeros(self, db_session: Session):
        stats = get_balance_stats(db_session, "XAUUSD")
        assert stats["current_balance"] == 0.0
        assert stats["today_pnl"] == 0.0
        assert stats["week_pnl"] == 0.0

    def test_balance_with_deposits_and_withdrawals(self, db_session: Session):
        record_balance_transaction(db_session, "XAUUSD", "DEPOSIT", 5000.0)
        record_balance_transaction(db_session, "XAUUSD", "DEPOSIT", 2000.0)
        record_balance_transaction(db_session, "XAUUSD", "WITHDRAWAL", 1000.0)

        stats = get_balance_stats(db_session, "XAUUSD")
        # 5000 + 2000 - 1000 = 6000
        assert stats["current_balance"] == 6000.0
        assert stats["today_pnl"] == 0.0
        assert stats["week_pnl"] == 0.0

    def test_balance_includes_trade_pnl(self, db_session: Session):
        record_balance_transaction(db_session, "XAUUSD", "DEPOSIT", 5000.0)

        # Add a closed trade with profit
        trade = Trade(
            asset="XAUUSD",
            direction="BUY",
            entry_price=4000.0,
            exit_price=4100.0,
            result_amount=500.0,
            result_pct=5.0,
            is_profit=True,
            status="CLOSED",
            opened_at=datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(days=1),
            closed_at=datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(days=1),
        )
        db_session.add(trade)
        db_session.commit()

        stats = get_balance_stats(db_session, "XAUUSD")
        # 5000 (deposit) + 500 (trade P&L) = 5500
        assert stats["current_balance"] == 5500.0

    def test_today_pnl(self, db_session: Session, monkeypatch):
        now = _freeze_now(monkeypatch, _FIXED_NOW_UTC)
        today_start = now.replace(hour=0, minute=0, second=0, microsecond=0)

        # Trade closed today
        trade_today = Trade(
            asset="XAUUSD",
            direction="BUY",
            entry_price=4000.0,
            exit_price=4100.0,
            result_amount=300.0,
            result_pct=3.0,
            is_profit=True,
            status="CLOSED",
            opened_at=today_start - timedelta(hours=1),
            closed_at=today_start + timedelta(hours=1),
        )
        # Trade closed yesterday
        trade_yesterday = Trade(
            asset="XAUUSD",
            direction="SELL",
            entry_price=4100.0,
            exit_price=4050.0,
            result_amount=-100.0,
            result_pct=-1.0,
            is_profit=False,
            status="CLOSED",
            opened_at=now - timedelta(days=2),
            closed_at=now - timedelta(days=1),
        )
        db_session.add_all([trade_today, trade_yesterday])
        db_session.commit()

        stats = get_balance_stats(db_session, "XAUUSD")
        assert stats["today_pnl"] == 300.0
        assert stats["week_pnl"] == 200.0  # 300 + (-100)

    def test_week_pnl_from_monday(self, db_session: Session, monkeypatch):
        now = _freeze_now(monkeypatch, _FIXED_NOW_UTC)
        days_since_monday = now.weekday()
        week_start = (now - timedelta(days=days_since_monday)).replace(
            hour=0, minute=0, second=0, microsecond=0
        )

        # Trade closed this week (Tuesday)
        trade_this_week = Trade(
            asset="XAUUSD",
            direction="BUY",
            entry_price=4000.0,
            exit_price=4100.0,
            result_amount=200.0,
            result_pct=2.0,
            is_profit=True,
            status="CLOSED",
            opened_at=week_start + timedelta(days=1),
            closed_at=week_start + timedelta(days=1),
        )
        # Trade closed last week
        trade_last_week = Trade(
            asset="XAUUSD",
            direction="SELL",
            entry_price=4100.0,
            exit_price=4050.0,
            result_amount=-50.0,
            result_pct=-0.5,
            is_profit=False,
            status="CLOSED",
            opened_at=week_start - timedelta(days=7),
            closed_at=week_start - timedelta(days=7),
        )
        db_session.add_all([trade_this_week, trade_last_week])
        db_session.commit()

        stats = get_balance_stats(db_session, "XAUUSD")
        assert stats["week_pnl"] == 200.0
        assert stats["today_pnl"] == 0.0  # neither trade is from today

    def test_multiple_assets_isolated(self, db_session: Session):
        record_balance_transaction(db_session, "XAUUSD", "DEPOSIT", 5000.0)
        record_balance_transaction(db_session, "BTCUSD", "DEPOSIT", 1000.0)

        trade_xau = Trade(
            asset="XAUUSD",
            direction="BUY",
            entry_price=4000.0,
            exit_price=4100.0,
            result_amount=500.0,
            result_pct=5.0,
            is_profit=True,
            status="CLOSED",
            opened_at=datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(days=1),
            closed_at=datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(days=1),
        )
        trade_btc = Trade(
            asset="BTCUSD",
            direction="SELL",
            entry_price=50000.0,
            exit_price=49000.0,
            result_amount=-200.0,
            result_pct=-2.0,
            is_profit=False,
            status="CLOSED",
            opened_at=datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(days=1),
            closed_at=datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(days=1),
        )
        db_session.add_all([trade_xau, trade_btc])
        db_session.commit()

        stats_xau = get_balance_stats(db_session, "XAUUSD")
        stats_btc = get_balance_stats(db_session, "BTCUSD")

        assert stats_xau["current_balance"] == 5500.0
        assert stats_btc["current_balance"] == 800.0

    def test_open_trades_not_counted(self, db_session: Session):
        record_balance_transaction(db_session, "XAUUSD", "DEPOSIT", 5000.0)

        open_trade = Trade(
            asset="XAUUSD",
            direction="BUY",
            entry_price=4000.0,
            status="OPEN",
            opened_at=datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(hours=1),
        )
        db_session.add(open_trade)
        db_session.commit()

        stats = get_balance_stats(db_session, "XAUUSD")
        # OPEN trades should not affect balance
        assert stats["current_balance"] == 5000.0

    def test_trades_with_none_result_not_counted(self, db_session: Session):
        record_balance_transaction(db_session, "XAUUSD", "DEPOSIT", 5000.0)

        trade_no_result = Trade(
            asset="XAUUSD",
            direction="BUY",
            entry_price=4000.0,
            result_amount=None,
            status="CLOSED",
            opened_at=datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(days=1),
            closed_at=datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(days=1),
        )
        db_session.add(trade_no_result)
        db_session.commit()

        stats = get_balance_stats(db_session, "XAUUSD")
        assert stats["current_balance"] == 5000.0