"""
Synthetic, network-free tests for app/market_analysis.py chart rendering:
generate_market_analysis_chart() must reuse the OHLC already stored under
analysis["_charts_data"] (never download), produce valid PNGs, survive
missing zones/OB/FVG/scenarios, and fall back from 4H to 1H / handle a
missing Daily frame gracefully.
"""
from __future__ import annotations

import numpy as np
import pandas as pd
import pytest

from app.market_analysis import (
    _cap_boxes_near_price,
    generate_market_analysis_chart,
)

_PNG_MAGIC = b"\x89PNG\r\n\x1a\n"


def _zigzag_ohlc(start: float, step: float, n: int, freq: str) -> pd.DataFrame:
    closes = [start]
    for i in range(1, n):
        if i % 8 < 5:
            closes.append(closes[-1] + step)
        else:
            closes.append(closes[-1] - step * 0.35)
    closes = np.array(closes)
    idx = pd.date_range("2024-01-01", periods=n, freq=freq, tz="UTC")
    rng = np.random.default_rng(3)
    highs = closes + np.abs(rng.normal(0.5, 0.2, n))
    lows = closes - np.abs(rng.normal(0.5, 0.2, n))
    opens = closes - rng.normal(0, 0.3, n)
    return pd.DataFrame({"Open": opens, "High": highs, "Low": lows, "Close": closes}, index=idx)


def _zone(low, high, tf="Daily", ztype="resistance", strength="средняя", touches=2):
    return {
        "low": low, "high": high, "mid": (low + high) / 2,
        "timeframe": tf, "type": ztype, "strength": strength,
        "touches": touches, "reason": "test",
    }


def _base_analysis(h4_df=None, daily_df=None, h4_label="4H"):
    price = float(h4_df["Close"].iloc[-1]) if h4_df is not None and not h4_df.empty else 2500.0
    return {
        "price": price,
        "data_source": "twelvedata",
        "zones": [],
        "vulnerable_zones": [],
        "reversal_zones": [],
        "scenarios": [],
        "_charts_data": {"4h_df": h4_df, "4h_label": h4_label, "daily_df": daily_df},
    }


def test_generate_chart_returns_valid_png_for_both_timeframes():
    h4 = _zigzag_ohlc(2470, 2.0, 130, "4h")
    daily = _zigzag_ohlc(2380, 4.0, 160, "1D")
    analysis = _base_analysis(h4, daily)
    analysis["zones"] = [_zone(2560, 2575, "Daily", "resistance", "сильная", 4)]
    analysis["vulnerable_zones"] = []
    analysis["reversal_zones"] = [analysis["zones"][0]]
    analysis["scenarios"] = [
        {"name": "Бычий", "target1": 2575, "target2": 2605, "invalidation": 2487, "probability": 60, "bias": "bullish"},
        {"name": "Медвежий", "target1": 2487, "target2": 2450, "invalidation": 2575, "probability": 40, "bias": "bearish"},
    ]

    chart_4h, chart_d1 = generate_market_analysis_chart(analysis)

    assert chart_4h.startswith(_PNG_MAGIC)
    assert chart_d1.startswith(_PNG_MAGIC)
    assert len(chart_4h) > 1000
    assert len(chart_d1) > 1000


def test_generate_chart_handles_no_zones_ob_fvg_scenarios():
    """Must not crash when there's nothing to overlay — just plain candles."""
    h4 = _zigzag_ohlc(2470, 1.0, 40, "4h")
    daily = _zigzag_ohlc(2380, 2.0, 40, "1D")
    analysis = _base_analysis(h4, daily)

    chart_4h, chart_d1 = generate_market_analysis_chart(analysis)

    assert chart_4h.startswith(_PNG_MAGIC)
    assert chart_d1.startswith(_PNG_MAGIC)


def test_generate_chart_falls_back_to_1h_label_when_4h_empty():
    """build_market_analysis() already resolves this via 4h_label; the
    chart function must just use whatever label/df it's given."""
    h1 = _zigzag_ohlc(2470, 0.5, 100, "1h")
    daily = _zigzag_ohlc(2380, 2.0, 60, "1D")
    analysis = _base_analysis(h1, daily, h4_label="1H")

    chart_4h, chart_d1 = generate_market_analysis_chart(analysis)

    assert chart_4h.startswith(_PNG_MAGIC)
    assert chart_d1.startswith(_PNG_MAGIC)


def test_generate_chart_empty_4h_and_daily_returns_empty_bytes():
    analysis = _base_analysis(h4_df=pd.DataFrame(), daily_df=pd.DataFrame())
    chart_4h, chart_d1 = generate_market_analysis_chart(analysis)
    assert chart_4h == b""
    assert chart_d1 == b""


def test_generate_chart_missing_charts_data_key_returns_empty_bytes():
    analysis = {"price": 2500.0, "data_source": "twelvedata", "zones": [], "scenarios": []}
    chart_4h, chart_d1 = generate_market_analysis_chart(analysis)
    assert chart_4h == b""
    assert chart_d1 == b""


def test_generate_chart_only_daily_present():
    daily = _zigzag_ohlc(2380, 2.0, 60, "1D")
    analysis = _base_analysis(h4_df=None, daily_df=daily)
    chart_4h, chart_d1 = generate_market_analysis_chart(analysis)
    assert chart_4h == b""
    assert chart_d1.startswith(_PNG_MAGIC)


# ---------------------------------------------------------------------------
# _cap_boxes_near_price
# ---------------------------------------------------------------------------


def test_cap_boxes_near_price_keeps_nearest_per_kind():
    boxes = [
        {"low": 2400, "high": 2410, "idx": 1, "kind": "bullish"},   # far
        {"low": 2490, "high": 2495, "idx": 2, "kind": "bullish"},   # near
        {"low": 2550, "high": 2555, "idx": 3, "kind": "bullish"},   # mid
        {"low": 2600, "high": 2610, "idx": 4, "kind": "bearish"},   # near
        {"low": 2700, "high": 2710, "idx": 5, "kind": "bearish"},   # far
    ]
    current_price = 2500.0
    capped = _cap_boxes_near_price(boxes, current_price, max_per_kind=2)

    bullish = [b for b in capped if b["kind"] == "bullish"]
    bearish = [b for b in capped if b["kind"] == "bearish"]
    assert len(bullish) == 2
    assert len(bearish) == 2
    # the far bullish box (2400-2410) must be dropped — only 2 nearest kept
    assert not any(b["low"] == 2400 for b in bullish)


def test_cap_boxes_near_price_empty_input():
    assert _cap_boxes_near_price([], 2500.0) == []
