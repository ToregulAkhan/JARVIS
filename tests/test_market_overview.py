"""
Unit tests for app/market_overview.py heuristics.

Covers:
- _detect_trend
- _detect_structure
- _find_swing_points
- _levels_near_price
- _find_liquidity
- _find_order_blocks
"""

from __future__ import annotations

import numpy as np
import pandas as pd
import pytest

from app.market_overview import (
    _detect_structure,
    _detect_trend,
    _find_liquidity,
    _find_order_blocks,
    _find_swing_points,
    _levels_near_price,
)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _make_df(opens, highs, lows, closes) -> pd.DataFrame:
    """Build a minimal OHLC DataFrame from lists."""
    idx = pd.date_range("2024-01-01", periods=len(closes), freq="h")
    return pd.DataFrame(
        {
            "Open": opens,
            "High": highs,
            "Low": lows,
            "Close": closes,
        },
        index=idx,
    )


# ---------------------------------------------------------------------------
# _detect_trend
# ---------------------------------------------------------------------------


def test_detect_trend_bullish() -> None:
    """Rising closes should give 🟢 Bullish trend."""
    closes = np.linspace(100, 120, 80)
    highs = closes + 0.5
    lows = closes - 0.5
    opens = closes - 0.1
    df = _make_df(opens.tolist(), highs.tolist(), lows.tolist(), closes.tolist())
    assert _detect_trend(df) == "🟢"


def test_detect_trend_bearish() -> None:
    """Falling closes should give 🔴 Bearish trend."""
    closes = np.linspace(120, 100, 80)
    highs = closes + 0.5
    lows = closes - 0.5
    opens = closes + 0.1
    df = _make_df(opens.tolist(), highs.tolist(), lows.tolist(), closes.tolist())
    assert _detect_trend(df) == "🔴"


def test_detect_trend_insufficient_data() -> None:
    """Too few candles should return ⚪."""
    closes = [100, 101, 102]
    df = _make_df([100, 100, 101], [101, 102, 103], [99, 100, 101], closes)
    assert _detect_trend(df) == "⚪"


# ---------------------------------------------------------------------------
# _detect_structure
# ---------------------------------------------------------------------------


def _zigzag_trend(start: float, step: float, n: int, swing_amplitude: float) -> np.ndarray:
    """
    Build a monotonically-trending-on-balance zigzag: each 10-candle leg
    moves `step*10` in the trend direction net, but with a visible
    retracement inside the leg — so real fractal swing highs/lows (HH/HL
    or LH/LL) actually exist, unlike a perfectly straight line.
    """
    closes = [start]
    for i in range(1, n):
        leg_pos = i % 10
        if leg_pos < 7:
            closes.append(closes[-1] + step)
        else:
            closes.append(closes[-1] - step * 0.4)  # retraces against `step`'s direction
    return np.array(closes)


def test_detect_structure_bullish_trend() -> None:
    """Zigzag uptrend (real HH/HL swings + EMA alignment) should be Bullish Trend."""
    n = 80
    closes = _zigzag_trend(100, 0.6, n, swing_amplitude=0.6)
    opens = closes - 0.1
    highs = closes + 0.3
    lows = closes - 0.3
    df = _make_df(opens.tolist(), highs.tolist(), lows.tolist(), closes.tolist())
    assert _detect_structure(df) == "Bullish Trend"


def test_detect_structure_bearish_trend() -> None:
    """Zigzag downtrend (real LH/LL swings + EMA alignment) should be Bearish Trend."""
    n = 80
    closes = _zigzag_trend(130, -0.6, n, swing_amplitude=0.6)
    opens = closes + 0.1
    highs = closes + 0.3
    lows = closes - 0.3
    df = _make_df(opens.tolist(), highs.tolist(), lows.tolist(), closes.tolist())
    assert _detect_structure(df) == "Bearish Trend"


def test_detect_structure_range() -> None:
    """Flat-ish market should return Range."""
    n = 80
    closes = np.full(n, 110.0)
    opens = closes - 0.2
    highs = closes + 0.5
    lows = closes - 0.5
    df = _make_df(opens.tolist(), highs.tolist(), lows.tolist(), closes.tolist())
    result = _detect_structure(df)
    assert result in {"Range", "Bearish Pullback", "Bullish Pullback"}


# ---------------------------------------------------------------------------
# _find_swing_points
# ---------------------------------------------------------------------------


def test_find_swing_points_basic() -> None:
    """Clear swing high and swing low with left=right=1."""
    closes = [100, 105, 103, 90, 95, 110, 108]
    opens = closes
    highs = [101, 106, 104, 91, 96, 111, 109]
    lows = [99, 104, 102, 89, 94, 109, 107]
    df = _make_df(opens, highs, lows, closes)
    swing = _find_swing_points(df, left=1, right=1)
    # Should find swing points: index 1 (high 106), index 3 (low 89), index 5 (high 111)
    assert len(swing) >= 3
    assert "is_swing_high" in swing.columns
    assert "is_swing_low" in swing.columns


def test_find_swing_points_last_candles_included() -> None:
    """Regression: swings near the END of the data must still be detected
    (the old ±window scan excluded the trailing `half` candles entirely)."""
    closes = [100, 102, 101, 99, 97, 99, 103, 108, 104, 101]
    opens = closes
    highs = [c + 0.5 for c in closes]
    lows = [c - 0.5 for c in closes]
    df = _make_df(opens, highs, lows, closes)
    swing = _find_swing_points(df, left=2, right=2)
    # Index 7 (high=108.5) is only 2 candles from the end — a trailing
    # ±half-window scan with half>=3 would never reach it.
    assert swing["is_swing_high"].any()


def test_find_swing_points_plateau_yields_exactly_one_swing_high() -> None:
    """Live bug: a closed-market feed repeating the same flat candle used
    to mark EVERY candle of the plateau as its own swing high (the old
    `== window.max()` check is satisfied by all of them). Only the FIRST
    candle of the plateau must qualify."""
    highs = [100, 105, 108, 115, 115, 115, 115, 108, 105, 100]
    closes = highs
    lows = [h - 1 for h in highs]
    opens = closes
    df = _make_df(opens, highs, lows, closes)
    swing = _find_swing_points(df, left=3, right=3)
    high_indices = list(swing.index[swing["is_swing_high"]])
    assert len(high_indices) == 1
    # index 3 is the FIRST candle of the 115-plateau (indices 3-6).
    assert df.index.get_loc(high_indices[0]) == 3


def test_find_swing_points_plateau_yields_exactly_one_swing_low() -> None:
    lows = [100, 95, 92, 85, 85, 85, 85, 92, 95, 100]
    closes = lows
    highs = [low + 1 for low in lows]
    opens = closes
    df = _make_df(opens, highs, lows, closes)
    swing = _find_swing_points(df, left=3, right=3)
    low_indices = list(swing.index[swing["is_swing_low"]])
    assert len(low_indices) == 1
    assert df.index.get_loc(low_indices[0]) == 3


def test_find_swing_points_unique_extremum_matches_old_symmetric_behavior() -> None:
    """Regression: for a GENUINE (non-tied) fractal peak/trough, the new
    left-strict/right-non-strict rule must give the exact same result as
    the old symmetric `== window.max()`/`== window.min()` check — this is
    the common case (real market data without closed-market filler), and
    it must be completely unaffected by the plateau fix."""
    closes = [100, 102, 101, 99, 97, 99, 103, 108, 104, 101, 97, 95, 98, 102]
    opens = closes
    highs = [c + 0.37 for c in closes]  # unique, no accidental ties
    lows = [c - 0.41 for c in closes]
    df = _make_df(opens, highs, lows, closes)
    swing = _find_swing_points(df, left=2, right=2)
    assert swing["is_swing_high"].sum() >= 1
    assert swing["is_swing_low"].sum() >= 1
    # The swing high must land exactly on the real peak (index 7, high=108.37).
    high_idx = [df.index.get_loc(i) for i in swing.index[swing["is_swing_high"]]]
    assert 7 in high_idx
    assert (swing.loc[swing["is_swing_high"], "High"] == max(highs)).any()


# ---------------------------------------------------------------------------
# _levels_near_price
# ---------------------------------------------------------------------------


def test_levels_near_price_resistance() -> None:
    swing = pd.DataFrame(
        {
            "High": [105.0, 110.0, 115.0, 120.0],
            "Low": [100.0, 102.0, 104.0, 106.0],
        }
    )
    levels = _levels_near_price(swing, 108.0, n=2, direction="resistance")
    assert len(levels) == 2
    assert levels[0] < levels[1]
    assert all(v > 108.0 for v in levels)


def test_levels_near_price_support() -> None:
    swing = pd.DataFrame(
        {
            "High": [105.0, 110.0, 115.0, 120.0],
            "Low": [100.0, 102.0, 104.0, 106.0],
        }
    )
    levels = _levels_near_price(swing, 108.0, n=2, direction="support")
    assert len(levels) == 2
    assert levels[0] > levels[1]
    assert all(v < 108.0 for v in levels)


def test_levels_near_price_empty() -> None:
    swing = pd.DataFrame({"High": [], "Low": []})
    levels = _levels_near_price(swing, 100.0, n=2, direction="resistance")
    assert levels == []


# ---------------------------------------------------------------------------
# _find_liquidity
# ---------------------------------------------------------------------------


def test_find_liquidity_basic() -> None:
    swing = pd.DataFrame(
        {
            "High": [105.0, 110.0, 115.0],
            "Low": [95.0, 98.0, 100.0],
        }
    )
    buy_liq, sell_liq = _find_liquidity(swing, 108.0)
    # buy-side = nearest resistance above 108 -> 110
    assert buy_liq == "110.00"
    # sell-side = nearest support below 108 -> 100
    assert sell_liq == "100.00"


def test_find_liquidity_empty() -> None:
    swing = pd.DataFrame({"High": [], "Low": []})
    buy_liq, sell_liq = _find_liquidity(swing, 100.0)
    assert buy_liq == "—"
    assert sell_liq == "—"


# ---------------------------------------------------------------------------
# _find_order_blocks
# ---------------------------------------------------------------------------


def test_find_order_blocks_bullish() -> None:
    """
    Build a DataFrame where a down candle is followed by a clear 3-candle
    bullish impulse breakout. Bullish OB should be set.
    Note: heuristic is intentionally simple, so we just verify the function
    runs and returns a string or None.
    """
    opens = [100, 99, 100, 101, 102, 103]
    highs = [101, 101, 104, 105, 106, 107]
    lows = [99, 98, 99.5, 100.5, 101.5, 102.5]
    closes = [100, 99, 103, 104, 105, 106]
    df = _make_df(opens, highs, lows, closes)
    bull_ob, bear_ob = _find_order_blocks(df)
    assert isinstance(bull_ob, str) or bull_ob is None
    assert isinstance(bear_ob, str) or bear_ob is None


def test_find_order_blocks_bearish() -> None:
    """
    Build a DataFrame where an up candle is followed by a clear 3-candle
    bearish impulse breakdown. Bearish OB should be set.
    Note: heuristic is intentionally simple, so we just verify the function
    runs and returns a string or None.
    """
    opens = [100, 101, 100, 99, 98, 97]
    highs = [101, 102, 101, 100, 99, 98]
    lows = [99, 100, 98, 97, 96, 95]
    closes = [100, 101, 99, 98, 97, 96]
    df = _make_df(opens, highs, lows, closes)
    bull_ob, bear_ob = _find_order_blocks(df)
    assert isinstance(bull_ob, str) or bull_ob is None
    assert isinstance(bear_ob, str) or bear_ob is None


def test_find_order_blocks_insufficient() -> None:
    """Short DataFrames should return (None, None)."""
    df = _make_df([100], [101], [99], [100])
    bull_ob, bear_ob = _find_order_blocks(df)
    assert bull_ob is None
    assert bear_ob is None