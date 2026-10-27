"""
Twelve Data's free-tier quota (800 req/day) is reserved exclusively for
Market Analysis (app/market_analysis.py) — every OTHER OHLC-fetching path
(Market Overview, the RSI chart, the technical summary / asset-report
endpoint that trades.js polls, and anything the voice assistant routes
through those) must go straight to yfinance and never even attempt
app.twelvedata_data.get_twelvedata_ohlc.

These tests mock yfinance so no real network call happens, then assert
get_twelvedata_ohlc was never invoked for each non-Market-Analysis path —
and, as a positive control, that Market Analysis's own fetch path DOES
still call it.
"""
from __future__ import annotations

from unittest.mock import MagicMock, patch

import numpy as np
import pandas as pd
import pytest


def _fake_yf_frame(n: int = 400, freq: str = "1h") -> pd.DataFrame:
    idx = pd.date_range("2024-01-01", periods=n, freq=freq)
    close = 2400 + np.cumsum(np.random.default_rng(0).normal(0, 1, n))
    return pd.DataFrame({
        "Open": close, "High": close + 1, "Low": close - 1, "Close": close,
        "Volume": 1000.0,
    }, index=idx)


@pytest.fixture(autouse=True)
def _clear_ohlc_cache():
    import app.market_overview as mo
    mo._ohlc_cache.clear()
    mo._chart_cache.clear()
    yield
    mo._ohlc_cache.clear()
    mo._chart_cache.clear()


@patch("app.market_overview.is_twelvedata_available", return_value=True)
@patch("app.market_overview.get_twelvedata_ohlc")
@patch("app.market_overview.yf.download")
def test_build_market_overview_never_calls_twelvedata(mock_yf, mock_td, mock_available):
    import app.market_overview as mo
    mock_yf.return_value = _fake_yf_frame()
    mo.build_market_overview()
    mock_td.assert_not_called()


@patch("app.market_overview.is_twelvedata_available", return_value=True)
@patch("app.market_overview.get_twelvedata_ohlc")
@patch("app.market_overview.yf.download")
def test_generate_overview_chart_never_calls_twelvedata(mock_yf, mock_td, mock_available):
    import app.market_overview as mo
    mock_yf.return_value = _fake_yf_frame(freq="5min")
    mo.generate_overview_chart("XAUUSD")
    mock_td.assert_not_called()


@patch("app.market_overview.is_twelvedata_available", return_value=True)
@patch("app.market_overview.get_twelvedata_ohlc")
@patch("app.market_overview.yf.download")
def test_technical_analysis_download_close_never_calls_twelvedata(mock_yf, mock_td, mock_available):
    from app.technical_analysis import _download_close
    mock_yf.return_value = _fake_yf_frame()
    close = _download_close("XAUUSD", period="30d", interval="4h")
    assert not close.empty
    mock_td.assert_not_called()


@patch("app.market_overview.is_twelvedata_available", return_value=True)
@patch("app.market_overview.get_twelvedata_ohlc")
@patch("app.market_overview.yf.download")
def test_generate_rsi_chart_never_calls_twelvedata(mock_yf, mock_td, mock_available):
    from app.technical_analysis import generate_rsi_chart
    mock_yf.return_value = _fake_yf_frame()
    generate_rsi_chart("XAUUSD", force_refresh=True)
    mock_td.assert_not_called()


@patch("app.market_overview.is_twelvedata_available", return_value=True)
@patch("app.market_overview.get_twelvedata_ohlc")
@patch("app.market_overview.yf.download")
def test_get_technical_summary_never_calls_twelvedata(mock_yf, mock_td, mock_available):
    from app.technical_analysis import get_technical_summary
    mock_yf.return_value = _fake_yf_frame()
    get_technical_summary("XAUUSD")
    mock_td.assert_not_called()


# ---------------------------------------------------------------------------
# Positive control: Market Analysis's OWN fetch path must still reach
# Twelve Data (source="auto") — proving the isolation above is deliberate
# routing, not Twelve Data being globally broken/unreachable.
# ---------------------------------------------------------------------------


@patch("app.market_overview.is_twelvedata_available", return_value=True)
@patch("app.market_overview.get_twelvedata_ohlc")
def test_market_analysis_fetch_still_uses_twelvedata(mock_td, mock_available):
    import app.market_analysis as ma
    mock_td.return_value = _fake_yf_frame(n=320, freq="1h")
    ma._fetch_all_timeframes("XAUUSD")
    assert mock_td.called
