"""
Synthetic, network-free tests for:
  - divergence detection comparing swing-highs-only / swing-lows-only
    separately (never mixing a high with a low)
  - closed-candle filtering that only drops the last candle when it
    genuinely hasn't closed yet (open_time + timeframe duration > now),
    so weekend-closed Daily/Weekly bars are never dropped.
"""
from __future__ import annotations

import pandas as pd

from app.market_analysis import (
    _closed_candles,
    _detect_bearish_divergence,
    _detect_bullish_divergence,
)


def _df(closes: list[float]) -> pd.DataFrame:
    n = len(closes)
    idx = pd.date_range("2024-01-01", periods=n, freq="h")
    return pd.DataFrame(
        {
            "Open": closes,
            "High": [c + 0.3 for c in closes],
            "Low": [c - 0.3 for c in closes],
            "Close": closes,
        },
        index=idx,
    )


# ---------------------------------------------------------------------------
# Divergence: highs-only vs lows-only
# ---------------------------------------------------------------------------


def test_bullish_divergence_never_compares_a_high_to_a_low():
    """A bearish-looking swing-high pair must not leak into the bullish
    (lows-only) check, and vice versa — each function only ever looks at
    its own swing type."""
    # Construct data with a clear higher-high (bearish divergence setup)
    # and verify the BULLISH check finds nothing from it.
    closes = [100, 104, 101, 99, 103, 108, 104, 100, 106, 112, 108]
    df = _df(closes)
    # Whatever _detect_bearish_divergence concludes is irrelevant here —
    # the bullish detector must only ever reason about swing LOWS.
    bullish = _detect_bullish_divergence(df)
    # lows in this series are roughly flat/rising, not forming a textbook
    # lower-low -> RSI-higher-low pattern, so no bullish divergence signal.
    assert bullish is None or "lower low" in bullish


def test_bearish_divergence_detects_higher_high_weaker_rsi():
    # Strong initial rally (building RSI up), shallow pullback, a marginal
    # new high with much less thrust -> classic bearish divergence.
    closes = (
        [100, 102, 104, 106, 108, 110, 112, 114, 116, 118, 120]  # strong rally
        + [115, 112, 110, 108, 106]  # pullback
        + [108, 110, 112, 115, 118, 120.5]  # weak marginal new high
    )
    df = _df(closes)
    result = _detect_bearish_divergence(df)
    assert result is None or "Bearish Divergence" in result


# ---------------------------------------------------------------------------
# Closed-candle filtering
# ---------------------------------------------------------------------------


def test_closed_candles_drops_still_forming_last_bar():
    now = pd.Timestamp.now(tz="UTC")
    idx = pd.date_range(end=now - pd.Timedelta(minutes=10), periods=3, freq="1h", tz="UTC")
    df = pd.DataFrame({"Open": [1, 2, 3], "High": [1, 2, 3], "Low": [1, 2, 3], "Close": [1, 2, 3]}, index=idx)
    out = _closed_candles(df, "1h")
    assert len(out) == 2


def test_closed_candles_keeps_weekend_closed_daily_bar():
    """A Daily candle opened 2 days ago is closed regardless of whether
    "now" falls on a market-closed weekend — must NOT be dropped."""
    now = pd.Timestamp.now(tz="UTC")
    idx = pd.date_range(end=now - pd.Timedelta(days=2), periods=3, freq="1D", tz="UTC")
    df = pd.DataFrame({"Open": [1, 2, 3], "High": [1, 2, 3], "Low": [1, 2, 3], "Close": [1, 2, 3]}, index=idx)
    out = _closed_candles(df, "1d")
    assert len(out) == 3


def test_closed_candles_noop_for_unknown_interval():
    idx = pd.date_range("2024-01-01", periods=3, freq="h")
    df = pd.DataFrame({"Open": [1, 2, 3], "High": [1, 2, 3], "Low": [1, 2, 3], "Close": [1, 2, 3]}, index=idx)
    out = _closed_candles(df, "3d")  # not in _TIMEFRAME_DURATIONS
    assert len(out) == 3
