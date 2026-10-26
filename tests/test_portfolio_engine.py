"""Tests for portfolio_engine balance functions."""
from datetime import datetime, timezone, timedelta
from zoneinfo import ZoneInfo

import pytest
from sqlalchemy.orm import Session

from app.config import settings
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
    """
    class _FixedDatetime(datetime):
        @classmethod
        def now(cls, tz=None):
            return fixed

    import app.portfolio_engine as portfolio_engine_module
    monkeypatch.setattr(portfolio_engine_module, "datetime", _FixedDatetime)
    return fixed.replace(tzinfo=None)


def _local_boundaries(fixed_utc: datetime, tz_name: str | None = None) -> tuple[datetime, datetime]:
    """
    Mirror get_balance_stats' OWN boundary math exactly (local midnight /
    local Monday 00:00, converted back to naive UTC) — so tests build
    fixtures from the real rule instead of a parallel, possibly-diverging
    assumption like "today_start = UTC midnight".
    """
    tz = ZoneInfo(tz_name or settings.PORTFOLIO_TIMEZONE)
    now_local = fixed_utc.astimezone(tz)
    today_start_local = now_local.replace(hour=0, minute=0, second=0, microsecond=0)
    today_start = today_start_local.astimezone(timezone.utc).replace(tzinfo=None)
    days_since_monday = now_local.weekday()
    week_start_local = (now_local - timedelta(days=days_since_monday)).replace(
        hour=0, minute=0, second=0, microsecond=0
    )
    week_start = week_start_local.astimezone(timezone.utc).replace(tzinfo=None)
    return today_start, week_start


# Monday / Wednesday / Sunday — the two edge days of the week (the first
# day, where week_start == today_start, and the last day) plus a safely
# "mid-week" control day. Tests that hardcode "closed yesterday" / "closed
# +1 day" offsets around the REAL wall-clock `datetime.now()` are
# date-dependent bugs waiting to happen: on the week's first local day,
# "yesterday" falls into the PREVIOUS week, and "week_start + 1 day" is
# TOMORROW (not today) — exactly what broke the original, unparametrized
# version of these tests when run on a real Monday.
_WEEKDAY_CASES = [
    pytest.param(datetime(2026, 6, 15, 15, 0, 0, tzinfo=timezone.utc), id="monday"),
    pytest.param(datetime(2026, 6, 17, 15, 0, 0, tzinfo=timezone.utc), id="wednesday"),
    pytest.param(datetime(2026, 6, 21, 15, 0, 0, tzinfo=timezone.utc), id="sunday"),
]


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

    @pytest.mark.parametrize("fixed_utc", _WEEKDAY_CASES)
    def test_today_pnl(self, db_session: Session, monkeypatch, fixed_utc):
        _freeze_now(monkeypatch, fixed_utc)
        today_start, week_start = _local_boundaries(fixed_utc)

        # Trade closed today — always counted in both today_pnl and week_pnl.
        trade_today = Trade(
            asset="XAUUSD",
            direction="BUY",
            entry_price=4000.0,
            exit_price=4100.0,
            result_amount=300.0,
            result_pct=3.0,
            is_profit=True,
            status="CLOSED",
            opened_at=today_start + timedelta(hours=1),
            closed_at=today_start + timedelta(hours=2),
        )
        # Trade closed right before "today" started. On every day EXCEPT the
        # week's first local day this still falls inside the current week
        # (week_pnl includes it, today_pnl doesn't). On the week's first
        # local day, week_start == today_start, so this same offset falls
        # into the PREVIOUS week instead — the exact edge that broke the
        # original, non-parametrized version of this test when run on a
        # real Monday. The expectation below is derived from the real rule
        # rather than hardcoded, so it's correct for all three cases.
        before_today = today_start - timedelta(hours=1)
        trade_before_today = Trade(
            asset="XAUUSD",
            direction="SELL",
            entry_price=4100.0,
            exit_price=4050.0,
            result_amount=-100.0,
            result_pct=-1.0,
            is_profit=False,
            status="CLOSED",
            opened_at=before_today - timedelta(hours=1),
            closed_at=before_today,
        )
        db_session.add_all([trade_today, trade_before_today])
        db_session.commit()

        stats = get_balance_stats(db_session, "XAUUSD")
        assert stats["today_pnl"] == 300.0
        expected_week = 300.0 + (-100.0 if before_today >= week_start else 0.0)
        assert stats["week_pnl"] == expected_week

    @pytest.mark.parametrize("fixed_utc", _WEEKDAY_CASES)
    def test_week_pnl_from_monday(self, db_session: Session, monkeypatch, fixed_utc):
        _freeze_now(monkeypatch, fixed_utc)
        today_start, week_start = _local_boundaries(fixed_utc)

        # Trade closed just after this week's (local) Monday 00:00 start —
        # must always count toward week_pnl, on every weekday.
        trade_closed_at = week_start + timedelta(hours=1)
        trade_this_week = Trade(
            asset="XAUUSD",
            direction="BUY",
            entry_price=4000.0,
            exit_price=4100.0,
            result_amount=200.0,
            result_pct=2.0,
            is_profit=True,
            status="CLOSED",
            opened_at=trade_closed_at,
            closed_at=trade_closed_at,
        )
        # Trade closed exactly 7 days before week_start (previous week's
        # Monday 00:00) — strictly before the boundary, must NEVER count.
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

        # today_pnl depends on the weekday: on the week's first local day
        # (week_start == today_start), "week_start + 1h" IS today, so it
        # must show up in today_pnl too; on any later weekday it's a past
        # day within the same week and must NOT show up in today_pnl.
        expected_today = 200.0 if trade_closed_at >= today_start else 0.0
        assert stats["today_pnl"] == expected_today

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


# ---------------------------------------------------------------------------
# PORTFOLIO_TIMEZONE day-boundary (Asia/Qyzylorda, UTC+5, no DST)
# ---------------------------------------------------------------------------
#
# Local midnight = UTC previous-day 19:00. A trade closed at LOCAL 03:00
# lands at UTC previous-day 22:00 — BEFORE naive UTC midnight. Under the
# old UTC-midnight boundary that trade would be wrongly excluded from
# "today" even though it's already past local midnight. A trade at LOCAL
# 06:00 (UTC 01:00, same UTC calendar day) is included either way — a
# control case confirming the fix doesn't disturb the "safe" side of the
# boundary.

class TestPortfolioTimezoneBoundary:
    def _freeze_local(self, monkeypatch, local_dt: datetime) -> datetime:
        """local_dt must be tz-aware in settings.PORTFOLIO_TIMEZONE. Returns
        local midnight of that same day (tz-aware), for building fixtures."""
        monkeypatch.setattr(settings, "PORTFOLIO_TIMEZONE", "Asia/Qyzylorda")
        _freeze_now(monkeypatch, local_dt.astimezone(timezone.utc))
        return local_dt.replace(hour=0, minute=0, second=0, microsecond=0)

    def test_trade_at_local_0300_counts_as_today(self, db_session: Session, monkeypatch):
        tz = ZoneInfo("Asia/Qyzylorda")
        local_midnight = self._freeze_local(monkeypatch, datetime(2026, 6, 17, 10, 0, 0, tzinfo=tz))

        trade = Trade(
            asset="XAUUSD",
            direction="BUY",
            entry_price=4000.0,
            exit_price=4050.0,
            result_amount=50.0,
            result_pct=1.25,
            is_profit=True,
            status="CLOSED",
            opened_at=(local_midnight + timedelta(hours=2)).astimezone(timezone.utc).replace(tzinfo=None),
            closed_at=(local_midnight + timedelta(hours=3)).astimezone(timezone.utc).replace(tzinfo=None),
        )
        db_session.add(trade)
        db_session.commit()

        stats = get_balance_stats(db_session, "XAUUSD")
        assert stats["today_pnl"] == 50.0

    def test_trade_at_local_0600_counts_as_today(self, db_session: Session, monkeypatch):
        tz = ZoneInfo("Asia/Qyzylorda")
        local_midnight = self._freeze_local(monkeypatch, datetime(2026, 6, 17, 10, 0, 0, tzinfo=tz))

        trade = Trade(
            asset="XAUUSD",
            direction="BUY",
            entry_price=4000.0,
            exit_price=4080.0,
            result_amount=80.0,
            result_pct=2.0,
            is_profit=True,
            status="CLOSED",
            opened_at=(local_midnight + timedelta(hours=5)).astimezone(timezone.utc).replace(tzinfo=None),
            closed_at=(local_midnight + timedelta(hours=6)).astimezone(timezone.utc).replace(tzinfo=None),
        )
        db_session.add(trade)
        db_session.commit()

        stats = get_balance_stats(db_session, "XAUUSD")
        assert stats["today_pnl"] == 80.0

    def test_local_0300_trade_would_be_excluded_by_naive_utc_midnight(self):
        """Sanity-checks the premise above: the same 03:00-local timestamp
        really does fall before naive UTC midnight — i.e. this is the exact
        case the timezone-aware boundary fixes, not a hypothetical one."""
        tz = ZoneInfo("Asia/Qyzylorda")
        fixed_local = datetime(2026, 6, 17, 10, 0, 0, tzinfo=tz)
        fixed_utc = fixed_local.astimezone(timezone.utc)
        local_midnight = fixed_local.replace(hour=0, minute=0, second=0, microsecond=0)

        closed_at_utc = (local_midnight + timedelta(hours=3)).astimezone(timezone.utc).replace(tzinfo=None)
        naive_utc_today_start = fixed_utc.replace(tzinfo=None).replace(hour=0, minute=0, second=0, microsecond=0)

        assert closed_at_utc < naive_utc_today_start

    def test_trade_before_local_midnight_excluded_from_today(self, db_session: Session, monkeypatch):
        """Control case: a trade closed just BEFORE local midnight (i.e.
        yesterday, local time) must NOT count as today, even though in UTC
        terms it's still the same UTC calendar day (UTC 18:59, before local
        midnight at UTC 19:00)."""
        tz = ZoneInfo("Asia/Qyzylorda")
        local_midnight = self._freeze_local(monkeypatch, datetime(2026, 6, 17, 10, 0, 0, tzinfo=tz))

        trade = Trade(
            asset="XAUUSD",
            direction="BUY",
            entry_price=4000.0,
            exit_price=4010.0,
            result_amount=10.0,
            result_pct=0.25,
            is_profit=True,
            status="CLOSED",
            opened_at=(local_midnight - timedelta(hours=2)).astimezone(timezone.utc).replace(tzinfo=None),
            closed_at=(local_midnight - timedelta(minutes=1)).astimezone(timezone.utc).replace(tzinfo=None),
        )
        db_session.add(trade)
        db_session.commit()

        stats = get_balance_stats(db_session, "XAUUSD")
        assert stats["today_pnl"] == 0.0