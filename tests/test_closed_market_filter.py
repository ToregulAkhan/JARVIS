"""
Tests for the closed-market (weekend) candle filter in app/market_analysis.py:
  - _is_closed_market_time: Friday 17:00 -- Sunday 17:00 America/New_York,
    DST-aware via zoneinfo (not a fixed UTC offset).
  - _drop_closed_market_candles: drops every candle whose OPEN time falls
    in that window; never touches candles outside it, flat or not.
  - _market_closed_banner: the "⚠️ Рынок закрыт (выходные)..." header line,
    shown only while "now" itself is inside the window.

Network-free: no Twelve Data / yfinance calls anywhere in this file.
"""
from __future__ import annotations

import pandas as pd
import pytest

from app.market_analysis import (
    _detect_structure_with_recency,
    _drop_closed_market_candles,
    _is_closed_market_time,
    _market_closed_banner,
)


# ---------------------------------------------------------------------------
# _is_closed_market_time
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("utc_str,expected_closed", [
    ("2026-10-26T12:00:00Z", False),  # Monday
    ("2026-10-28T12:00:00Z", False),  # Wednesday
    # Friday 30 Oct 2026 -- still EDT (UTC-4): 17:00 EDT = 21:00 UTC.
    ("2026-10-30T20:59:00Z", False),  # Friday 16:59 EDT -- still open
    ("2026-10-30T21:00:00Z", True),   # Friday 17:00 EDT -- closes
    ("2026-10-31T12:00:00Z", True),   # Saturday -- always closed
    # Sunday 1 Nov 2026 is the DST-transition day itself (US "falls back"
    # at 2am local). After the transition NY is EST (UTC-5): 17:00 EST = 22:00 UTC.
    ("2026-11-01T15:00:00Z", True),   # Sunday 10:00 EST -- still closed
    ("2026-11-01T21:59:00Z", True),   # Sunday 16:59 EST -- still closed
    ("2026-11-01T22:00:00Z", False),  # Sunday 17:00 EST -- reopens
    # Friday 6 Nov 2026 -- now EST (UTC-5): 17:00 EST = 22:00 UTC, ONE
    # HOUR LATER than the pre-DST Friday boundary above -- proves the
    # window is computed via zoneinfo, not a fixed UTC offset.
    ("2026-11-06T21:59:00Z", False),  # Friday 16:59 EST -- still open
    ("2026-11-06T22:00:00Z", True),   # Friday 17:00 EST -- closes
])
def test_is_closed_market_time_weekly_boundaries_and_dst(utc_str, expected_closed):
    ts = pd.Timestamp(utc_str)
    assert _is_closed_market_time(ts) is expected_closed


def test_is_closed_market_time_naive_timestamp_treated_as_utc():
    """Matches _closed_candles' own convention: a naive timestamp is
    treated as already-UTC, not localized to the system timezone."""
    naive_saturday = pd.Timestamp("2026-10-31T12:00:00")
    assert naive_saturday.tzinfo is None
    assert _is_closed_market_time(naive_saturday) is True


# ---------------------------------------------------------------------------
# _drop_closed_market_candles
# ---------------------------------------------------------------------------


def _hourly_frame(start: str, periods: int) -> pd.DataFrame:
    idx = pd.date_range(start, periods=periods, freq="1h", tz="UTC")
    return pd.DataFrame(
        {"Open": 100.0, "High": 101.0, "Low": 99.0, "Close": 100.0}, index=idx,
    )


def test_drop_closed_market_candles_removes_only_the_weekend_window():
    """48 hourly candles spanning Thursday 00:00 UTC through Saturday
    00:00 UTC the following week (8 full days) -- exactly one full
    Friday17:00-Sunday17:00 (NY) window must be removed, everything else
    kept."""
    df = _hourly_frame("2026-10-29T00:00:00Z", periods=24 * 8)  # Thu 29 Oct .. Fri 6 Nov
    out = _drop_closed_market_candles(df)
    assert len(out) < len(df)
    for ts in out.index:
        assert _is_closed_market_time(ts) is False
    # every dropped timestamp really was inside the window
    dropped = df.index.difference(out.index)
    assert len(dropped) > 0
    for ts in dropped:
        assert _is_closed_market_time(ts) is True


def test_drop_closed_market_candles_keeps_flat_candle_on_a_weekday():
    """A flat (O==H==L==C) candle on an ordinary trading day is real
    low-volatility price action, not filler -- must be KEPT. Flatness by
    itself is never a reason to drop a candle outside the closed window."""
    idx = pd.date_range("2026-10-28T10:00:00Z", periods=3, freq="1h", tz="UTC")  # Wednesday
    df = pd.DataFrame({"Open": 100.0, "High": 100.0, "Low": 100.0, "Close": 100.0}, index=idx)
    out = _drop_closed_market_candles(df)
    assert len(out) == 3


def test_drop_closed_market_candles_drops_flat_candle_inside_the_window():
    """A flat filler candle whose open time IS inside the closed window
    must be dropped, same as any other candle there -- flatness is not
    what disqualifies it, being inside the window is."""
    idx = pd.date_range("2026-10-31T10:00:00Z", periods=3, freq="1h", tz="UTC")  # Saturday
    df = pd.DataFrame({"Open": 100.0, "High": 100.0, "Low": 100.0, "Close": 100.0}, index=idx)
    out = _drop_closed_market_candles(df)
    assert len(out) == 0


def test_drop_closed_market_candles_noop_without_a_datetime_index():
    """Synthetic frames with a plain positional index (common in other
    tests, e.g. test_premium_discount.py) have no timestamp to classify
    -- must pass through unchanged, never raise."""
    df = pd.DataFrame({"Open": [100.0] * 5, "High": [101.0] * 5, "Low": [99.0] * 5, "Close": [100.0] * 5})
    out = _drop_closed_market_candles(df)
    assert len(out) == 5


def test_drop_closed_market_candles_handles_empty_and_none():
    assert _drop_closed_market_candles(None) is None
    empty = pd.DataFrame({"Open": [], "High": [], "Low": [], "Close": []})
    assert len(_drop_closed_market_candles(empty)) == 0


def test_drop_closed_market_candles_stops_recency_counter_from_growing_over_the_weekend():
    """Live bug: the "N свечей назад" counter kept growing across the
    weekend because every new (flat/filler) 15M bar a feed emitted was
    counted like a real candle. Two snapshots that differ ONLY by extra
    trailing weekend filler rows must produce the IDENTICAL recency count
    once filtered -- proving the filler rows never reach the detector."""
    base = _hourly_frame("2026-10-26T00:00:00Z", periods=24 * 5)  # Mon 26 Oct .. Sat 31 Oct 00:00
    # Simulate the feed emitting extra Saturday "08:00, 08:15..." filler
    # bars on top of the same base data.
    filler_idx = pd.date_range("2026-10-31T08:00:00Z", periods=4, freq="1h", tz="UTC")
    filler = pd.DataFrame({"Open": 100.0, "High": 101.0, "Low": 99.0, "Close": 100.0}, index=filler_idx)
    with_filler = pd.concat([base, filler])

    label_base, ago_base = _detect_structure_with_recency(_drop_closed_market_candles(base))
    label_filled, ago_filled = _detect_structure_with_recency(_drop_closed_market_candles(with_filler))

    assert ago_filled == ago_base
    assert label_filled == label_base


# ---------------------------------------------------------------------------
# _market_closed_banner
# ---------------------------------------------------------------------------


def test_market_closed_banner_none_when_market_open():
    now = pd.Timestamp("2026-10-28T12:00:00Z")  # Wednesday
    price_time = pd.Timestamp("2026-10-28T11:45:00Z")
    assert _market_closed_banner(now, 3875.35, price_time, 5) is None


def test_market_closed_banner_shown_when_market_closed():
    now = pd.Timestamp("2026-10-31T08:15:00Z")  # Saturday -- the live bug's own timestamp
    price_time = pd.Timestamp("2026-10-30T18:45:00Z")  # Friday 23:45 GMT+5
    banner = _market_closed_banner(now, 3875.35, price_time, 5)
    assert banner is not None
    assert "Рынок закрыт" in banner
    assert "3875.35" in banner
    assert "пятниц" in banner  # "пятницы"/"пятница" (genitive + nominative)
    assert "23:45" in banner
    assert "GMT+5" in banner


def test_market_closed_banner_handles_missing_price_time():
    now = pd.Timestamp("2026-10-31T08:15:00Z")  # Saturday
    banner = _market_closed_banner(now, 3875.35, None, 5)
    assert banner is not None
    assert "3875.35" in banner


def test_market_closed_banner_localizes_naive_timestamps_as_utc():
    now = pd.Timestamp("2026-10-31T08:15:00")  # naive, Saturday
    price_time = pd.Timestamp("2026-10-30T18:45:00")  # naive
    banner = _market_closed_banner(now, 3875.35, price_time, 5)
    assert banner is not None
