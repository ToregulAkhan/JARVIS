"""
Synthetic, network-free tests for the SMC-style order block detector
(_find_order_blocks) in app/market_overview.py:
  - bullish OB = last BEARISH candle before a structure-breaking up-impulse
  - bearish OB = last BULLISH candle before a structure-breaking down-impulse
  - mitigated OBs (price already traded back through the zone) are excluded
"""
from __future__ import annotations

import pandas as pd

from app.market_overview import _find_order_blocks


def _ohlc_df(rows: list[tuple[float, float, float, float]]) -> pd.DataFrame:
    idx = pd.date_range("2024-01-01", periods=len(rows), freq="h")
    opens, highs, lows, closes = zip(*rows)
    return pd.DataFrame(
        {"Open": opens, "High": highs, "Low": lows, "Close": closes}, index=idx
    )


def test_bullish_ob_is_last_bearish_candle_before_bos_up():
    rows = [
        (100, 101, 99, 100),   # 0
        (100, 105, 99, 104),   # 1 swing high (High=105)
        (104, 103, 101, 102),  # 2 pullback, confirms idx1 as swing high
        (102, 103, 95, 96),    # 3 bearish candle -> bullish OB candidate (low=95, high=103)
        (96, 110, 96, 108),    # 4 impulse: close 108 > 105 -> BOS up
        (108, 109, 107, 108),  # 5 holds above, not mitigated
        (108, 111, 108, 110),  # 6 holds above, not mitigated
    ]
    df = _ohlc_df(rows)
    bull_ob, bear_ob = _find_order_blocks(df, left=1, right=1, impulse_window=5)
    assert bull_ob == "95.00-103.00"


def test_bullish_ob_excluded_once_mitigated():
    rows = [
        (100, 101, 99, 100),   # 0
        (100, 105, 99, 104),   # 1 swing high
        (104, 103, 101, 102),  # 2 pullback confirms swing high
        (102, 103, 95, 96),    # 3 bearish candle -> OB candidate (95-103)
        (96, 110, 96, 108),    # 4 impulse breaks above 105 -> BOS
        (108, 109, 107, 108),  # 5
        (108, 111, 108, 110),  # 6
        (99, 101, 99, 100),    # 7 BULLISH candle (not an OB candidate itself) whose Low=99
                               #   trades back INTO the OB zone [95,103] -> mitigates it
        (100, 115, 100, 114),  # 8 recovers back above price
    ]
    df = _ohlc_df(rows)
    bull_ob, bear_ob = _find_order_blocks(df, left=1, right=1, impulse_window=5)
    assert bull_ob is None


def test_bearish_ob_is_last_bullish_candle_before_bos_down():
    rows = [
        (100, 101, 99, 100),    # 0
        (100, 101, 95, 96),     # 1 swing low (Low=95)
        (96, 99, 97, 98),       # 2 pullback up, confirms idx1 as swing low
        (98, 105, 97, 104),     # 3 bullish candle -> bearish OB candidate (low=97, high=105)
        (104, 104, 90, 92),     # 4 impulse: close 92 < 95 -> BOS down
        (92, 93, 91, 92),       # 5 holds below
        (92, 91, 89, 90),       # 6 holds below
    ]
    df = _ohlc_df(rows)
    bull_ob, bear_ob = _find_order_blocks(df, left=1, right=1, impulse_window=5)
    assert bear_ob == "97.00-105.00"


def test_order_blocks_insufficient_history_returns_none():
    df = _ohlc_df([(100, 101, 99, 100)])
    bull_ob, bear_ob = _find_order_blocks(df)
    assert bull_ob is None and bear_ob is None
