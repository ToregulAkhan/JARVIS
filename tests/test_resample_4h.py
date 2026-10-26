"""
Synthetic, network-free tests for the 1h -> 4h resample used by
_download_ohlc's yfinance fallback (yfinance has no interval="4h").
"""
from __future__ import annotations

import pandas as pd

import app.market_overview as mo
from app.market_overview import _resample_ohlc


def test_resample_1h_to_4h_ohlcv_aggregation():
    idx = pd.date_range("2024-01-01", periods=8, freq="1h", tz="UTC")
    df = pd.DataFrame(
        {
            "Open": [10, 11, 12, 13, 20, 21, 22, 23],
            "High": [15, 14, 16, 17, 25, 24, 26, 27],
            "Low": [9, 10, 11, 12, 19, 20, 21, 22],
            "Close": [11, 12, 13, 14, 21, 22, 23, 24],
            "Volume": [100, 100, 100, 100, 200, 200, 200, 200],
        },
        index=idx,
    )
    out = _resample_ohlc(df, "4h")
    assert len(out) == 2

    first, second = out.iloc[0], out.iloc[1]
    assert first["Open"] == 10 and first["High"] == 17 and first["Low"] == 9 and first["Close"] == 14
    assert first["Volume"] == 400
    assert second["Open"] == 20 and second["High"] == 27 and second["Low"] == 19 and second["Close"] == 24
    assert second["Volume"] == 800


def test_download_ohlc_4h_fallback_resamples_1h_not_invalid_interval(monkeypatch):
    """yfinance does not support interval="4h" — the fallback must request
    "1h" from yfinance and resample locally, never pass "4h" through."""
    idx = pd.date_range("2024-01-01", periods=8, freq="1h", tz="UTC")
    raw = pd.DataFrame(
        {
            "Open": range(8),
            "High": [v + 1 for v in range(8)],
            "Low": [v - 1 for v in range(8)],
            "Close": list(range(8)),
        },
        index=idx,
    )

    monkeypatch.setattr(mo, "is_twelvedata_available", lambda: False)
    captured = {}

    def fake_download(ticker, period, interval, progress, auto_adjust):
        captured["interval"] = interval
        return raw.copy()

    monkeypatch.setattr(mo.yf, "download", fake_download)
    mo._ohlc_cache.clear()

    df, source = mo._download_ohlc("XAUUSD", period="5d", interval="4h")
    assert captured["interval"] == "1h"
    assert source == "yfinance"
    assert len(df) == 2
