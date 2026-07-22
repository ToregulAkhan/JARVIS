"""
Test that yfinance MultiIndex columns are handled correctly.
"""

from __future__ import annotations

import pandas as pd
import pytest

from app.market_overview import _normalize_ohlc


def test_normalize_ohlc_squeezes_multindex_columns() -> None:
    """Simulate yfinance returning DataFrame with MultiIndex columns."""
    idx = pd.date_range("2024-01-01", periods=3, freq="h")
    df = pd.DataFrame(
        {
            ("Open", "GC=F"): [100.0, 101.0, 102.0],
            ("High", "GC=F"): [101.0, 102.0, 103.0],
            ("Low", "GC=F"): [99.0, 100.0, 101.0],
            ("Close", "GC=F"): [100.5, 101.5, 102.5],
            ("Volume", "GC=F"): [1000, 1100, 1200],
        },
        index=idx,
    )
    df.columns = pd.MultiIndex.from_tuples(df.columns)

    normalized = _normalize_ohlc(df)

    assert normalized["Close"].iloc[-1] == 102.5
    assert isinstance(normalized["Close"], pd.Series)
    assert normalized["High"].iloc[0] == 101.0
    assert normalized["Low"].iloc[-1] == 101.0


def test_normalize_ohlc_passthrough_normal_columns() -> None:
    """Ensure normal 1D columns are left unchanged."""
    idx = pd.date_range("2024-01-01", periods=3, freq="h")
    df = pd.DataFrame(
        {
            "Open": [100.0, 101.0, 102.0],
            "High": [101.0, 102.0, 103.0],
            "Low": [99.0, 100.0, 101.0],
            "Close": [100.5, 101.5, 102.5],
            "Volume": [1000, 1100, 1200],
        },
        index=idx,
    )

    normalized = _normalize_ohlc(df)

    assert normalized["Close"].iloc[-1] == 102.5
    assert isinstance(normalized["Close"], pd.Series)
    assert normalized is df  # same object


def test_normalize_ohlc_empty() -> None:
    """Empty DataFrames should pass through unchanged."""
    df = pd.DataFrame()
    result = _normalize_ohlc(df)
    assert result is df