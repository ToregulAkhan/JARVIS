"""Bug 4: outcomes of weekend signals stayed insufficient_data forever and
were re-downloaded from yfinance every 30 minutes.

A horizon that falls into a closed market is priced at the OPEN of the first
bar after trading resumes (not Friday's close)."""
from datetime import datetime, timedelta
from unittest.mock import Mock

import numpy as np
import pandas as pd
import pytest
import yfinance

from app import outcomes
from app.models import Outcome, Signal


def _hourly(start, end):
    idx = pd.date_range(start, end, freq="h", inclusive="left")  # bar START labels, like Yahoo
    close = 2000 + np.arange(len(idx), dtype=float)
    return pd.DataFrame({"Open": close - 0.25, "Close": close}, index=idx)


# Gold trades Mon..Fri, last Friday bar 20:00-21:00 UTC, reopens Sun 23:00 UTC.
BARS = pd.concat([
    _hourly("2026-11-02 00:00", "2026-11-06 21:00"),
    _hourly("2026-11-08 23:00", "2026-11-12 00:00"),
])
SUNDAY_OPEN = pd.Timestamp("2026-11-08 23:00")


def _slice(frame, start, end):
    s = pd.Timestamp(start).tz_localize(None) if pd.Timestamp(start).tzinfo else pd.Timestamp(start)
    e = pd.Timestamp(end).tz_localize(None) if pd.Timestamp(end).tzinfo else pd.Timestamp(end)
    return frame.loc[(frame.index >= s) & (frame.index < e)]


@pytest.fixture
def yf_download(monkeypatch):
    mock = Mock(side_effect=lambda ticker, start=None, end=None, **kw: _slice(BARS, start, end))
    monkeypatch.setattr(yfinance, "download", mock)
    return mock


def _signal(db, created_at):
    signal = Signal(asset="XAUUSD", direction="UP", created_at=created_at)
    db.add(signal)
    db.flush()
    row = outcomes.create_outcome_for_signal(db, signal)
    db.commit()
    return row


def _close_at(ts):
    """Close of the bar that ENDS at `ts`."""
    return float(BARS.loc[pd.Timestamp(ts) - pd.Timedelta(hours=1), "Close"])


def _open_of(ts):
    """Open of the bar that STARTS at `ts`."""
    return float(BARS.loc[pd.Timestamp(ts), "Open"])


def test_friday_evening_signal_24h_priced_after_reopen(db_session, monkeypatch, yf_download):
    start = datetime(2026, 11, 6, 20)  # Fri 20:00 UTC
    monkeypatch.setattr(outcomes, "_utc_now", lambda: datetime(2026, 11, 9, 6))  # Mon morning
    row = _signal(db_session, start)

    outcomes.update_outcome_prices(db_session)

    assert row.price_at_signal == _close_at("2026-11-06 20:00")
    assert row.price_after_1h == _close_at("2026-11-06 21:00")
    assert row.price_after_4h == _open_of(SUNDAY_OPEN)   # Sat 00:00 -> first bar after reopen
    assert row.price_after_24h == _open_of(SUNDAY_OPEN)  # Sat 20:00 -> same, NOT Friday's close
    assert row.price_after_24h != _close_at("2026-11-06 21:00")
    assert row.evaluation_status == "evaluated"
    assert row.checked_at is not None


def test_friday_signal_waits_until_market_reopens(db_session, monkeypatch, yf_download):
    start = datetime(2026, 11, 6, 20)
    monkeypatch.setattr(outcomes, "_utc_now", lambda: start + timedelta(hours=25))  # Sat 21:00, still closed
    row = _signal(db_session, start)

    outcomes.update_outcome_prices(db_session)

    assert row.price_after_24h is None
    assert row.evaluation_status == "insufficient_data"
    assert row.checked_at is None  # retried after the reopen


def test_weekend_signal_price_at_signal_from_first_bar_after_open(db_session, monkeypatch, yf_download):
    start = datetime(2026, 11, 8, 12)  # Sun 12:00 UTC, market closed
    monkeypatch.setattr(outcomes, "_utc_now", lambda: start + timedelta(hours=25))
    row = _signal(db_session, start)

    outcomes.update_outcome_prices(db_session)

    assert row.price_at_signal == _open_of(SUNDAY_OPEN)
    assert row.price_after_24h == _close_at("2026-11-09 12:00")
    assert row.evaluation_status == "evaluated"


def test_midweek_signal_unchanged(db_session, monkeypatch, yf_download):
    start = datetime(2026, 11, 4, 12)  # Wed, market open
    monkeypatch.setattr(outcomes, "_utc_now", lambda: start + timedelta(hours=25))
    row = _signal(db_session, start)

    outcomes.update_outcome_prices(db_session)

    assert (row.price_at_signal, row.price_after_1h, row.price_after_4h, row.price_after_24h) == (
        _close_at("2026-11-04 12:00"), _close_at("2026-11-04 13:00"),
        _close_at("2026-11-04 16:00"), _close_at("2026-11-05 12:00"))
    assert row.evaluation_status == "evaluated"


def test_midweek_data_hole_is_not_filled(db_session, monkeypatch):
    start = datetime(2026, 11, 4, 12)  # Wed, market open
    holed = BARS.drop(BARS.loc["2026-11-04 08:00":"2026-11-04 13:00"].index)
    monkeypatch.setattr(yfinance, "download", lambda t, start=None, end=None, **k: _slice(holed, start, end))
    monkeypatch.setattr(outcomes, "_utc_now", lambda: start + timedelta(hours=25))
    row = _signal(db_session, start)

    outcomes.update_outcome_prices(db_session)

    assert row.price_at_signal is None
    assert row.evaluation_status == "insufficient_data"
    assert row.checked_at is None


def test_old_signal_without_data_expires_without_download(db_session, monkeypatch):
    start = datetime(2026, 11, 8, 12)  # Sun
    monkeypatch.setattr(outcomes, "_utc_now", lambda: start + timedelta(days=8))
    download = Mock(side_effect=AssertionError("expired signals must not hit yfinance"))
    monkeypatch.setattr(yfinance, "download", download)
    row = _signal(db_session, start)

    outcomes.update_outcome_prices(db_session)

    download.assert_not_called()
    assert row.evaluation_status == "expired"
    assert row.checked_at is not None
    assert row.was_correct is None
    assert db_session.query(Outcome).filter(Outcome.checked_at.is_(None)).count() == 0
