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


def test_appending_one_candle_without_new_break_advances_recency_by_one():
    """Regression: checking only the SINGLE latest swing for a break meant
    that once a newer, still-unbroken swing got confirmed near the tail
    (which happens on virtually every new candle as price wiggles), the
    old BOS reference was silently discarded and recency jumped straight
    to "no event found" even though nothing about the market had actually
    changed. Appending one candle that doesn't cause any new BOS/CHoCH
    must advance `event_index`'s implied recency by exactly 1 each time."""
    base = [
        100, 101, 102, 103, 104,
        103, 102, 101, 100, 99,
        100, 101, 102, 103, 104, 105, 106, 107, 108,
        107, 106, 105, 104, 103,
        104, 105, 106, 107, 108, 109, 110, 111, 112, 120,
    ]
    tail = [119.8, 119.6, 119.9, 119.7, 119.5, 119.8, 119.6, 119.9, 119.7]

    base_comp = _structure_components(_df(base))
    assert base_comp["bias"] == "bullish"
    assert base_comp["event"] == "BOS"
    base_event_index = base_comp["event_index"]
    assert base_event_index is not None

    for i in range(1, len(tail) + 1):
        data = base + tail[:i]
        comp = _structure_components(_df(data))
        # No new break occurred anywhere in `tail` (it just wiggles inside
        # the established range) -> the event_index must stay anchored to
        # the original BOS, so recency = (n-1) - event_index grows by
        # exactly `i` relative to the base case, never resetting.
        assert comp["event_index"] == base_event_index
        n = len(data)
        recency = (n - 1) - comp["event_index"]
        assert recency == (len(base) - 1 - base_event_index) + i
