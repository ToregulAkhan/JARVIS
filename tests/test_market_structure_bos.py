"""
Synthetic, network-free tests for the swing-based structure classifier
(_structure_components) in app/market_overview.py: HH/HL -> bullish,
LH/LL -> bearish, mixed -> Range, and BOS (continuation) vs CHoCH
(reversal) detection by candle CLOSE.
"""
from __future__ import annotations

import pandas as pd

from app.market_overview import _structure_components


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


def test_bullish_bias_with_bos_continuation():
    """Two rising swing highs + two rising swing lows (HH/HL) = bullish
    bias; a close above the last swing high is a BOS (continuation)."""
    prices = [100, 102, 101, 99, 103, 102, 100, 106, 105, 103, 112]
    df = _df(prices)
    comp = _structure_components(df, left=1, right=1)
    assert comp["bias"] == "bullish"
    assert comp["event"] == "BOS"
    assert comp["event_index"] == len(prices) - 1


def test_bearish_bias_with_bos_continuation():
    """Mirror of the bullish case: LH/LL = bearish bias; a close below the
    last swing low is a BOS (continuation)."""
    prices = [100, 98, 99, 101, 97, 98, 100, 94, 95, 97, 88]
    df = _df(prices)
    comp = _structure_components(df, left=1, right=1)
    assert comp["bias"] == "bearish"
    assert comp["event"] == "BOS"
    assert comp["event_index"] == len(prices) - 1


def test_choch_reversal_from_established_bearish_bias():
    """An established LH/LL (bearish) sequence, then a close that breaks
    ABOVE the last swing high — a reversal signal, must be CHoCH not BOS."""
    prices = [100, 98, 99, 101, 97, 98, 100, 94, 95, 97, 112]
    df = _df(prices)
    comp = _structure_components(df, left=1, right=1)
    assert comp["bias"] == "bearish"
    assert comp["event"] == "CHoCH"


def test_range_when_swings_are_mixed():
    """Higher high but lower low (or vice versa) is neither HH/HL nor
    LH/LL -> Range."""
    prices = [100, 105, 102, 95, 101, 108, 104, 90, 99, 100]
    df = _df(prices)
    comp = _structure_components(df, left=1, right=1)
    assert comp["bias"] == "range"
    assert comp["label"] == "Range"


def test_range_with_insufficient_history_returns_range_not_crash():
    df = _df([100, 101, 99, 100])
    comp = _structure_components(df)
    assert comp["label"] == "Range"
    assert comp["event"] is None
    assert comp["event_index"] is None
