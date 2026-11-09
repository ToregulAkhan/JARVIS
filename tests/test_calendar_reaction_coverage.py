"""Bug 1: identical "gold reaction" for different calendar events.

300 x 15m bars cover only ~3 trading days; events before the frame start
were treated as "market closed" and all anchored to the frame's first bar.
"""
from unittest.mock import Mock

import numpy as np
import pandas as pd
import pytest

import app.market_overview as mo
from app import news_market_context as market
from app.market_analysis import _reaction_for_event


def _frame(start, periods, freq):
    idx = pd.date_range(start, periods=periods, freq=freq, tz="UTC")
    # Non-linear prices so different anchors give different % changes.
    close = 2000 + np.sin(np.arange(periods) / 7.0) * 20 + np.arange(periods) * 0.05
    return pd.DataFrame({"Open": close - 0.5, "High": close + 1, "Low": close - 1, "Close": close}, index=idx)


def _m15_last_300():
    # 300 x 15m bars ending Fri 2026-11-06 21:00 UTC (last bar opens 20:45).
    end = pd.Timestamp("2026-11-06T21:00Z")
    return _frame(end - pd.Timedelta(minutes=15 * 300), 300, "15min")


def _h1_60d():
    end = pd.Timestamp("2026-11-06T21:00Z")
    return _frame(end - pd.Timedelta(hours=24 * 20), 24 * 20, "h")


ISM = pd.Timestamp("2026-11-02T15:00Z")    # Mon
JOLTS = pd.Timestamp("2026-11-03T15:00Z")  # Tue
NOW = pd.Timestamp("2026-11-07T10:00Z")


def test_events_before_15m_frame_start_are_unavailable_not_off_session():
    m15 = _m15_last_300()
    assert m15.index[0] > JOLTS  # both events precede the 15M frame
    for ts in (ISM, JOLTS):
        r = market.measure_reaction({"published_at": ts}, m15, NOW, bar_width_hours=0.25,
                                    windows=(0.25, 1, 4), detect_rolls=False)
        assert r["status"] == "unavailable"
        assert "base_price_at" not in r


def test_events_before_15m_frame_get_distinct_reactions_from_1h():
    m15, h1 = _m15_last_300(), _h1_60d()
    ism = _reaction_for_event(ISM.to_pydatetime(), "DOWN", m15, h1, NOW.to_pydatetime())
    jolts = _reaction_for_event(JOLTS.to_pydatetime(), "DOWN", m15, h1, NOW.to_pydatetime())
    assert ism is not None and jolts is not None
    assert ism["base_price_at"] != jolts["base_price_at"]
    # Read off 1H (windows 1h/4h), not the 15M first bar.
    assert [w["hours"] for w in ism["windows"]] == [1, 4]
    assert ism["base_price_at"].startswith("2026-11-02T15:00")


def test_event_before_both_frames_returns_none():
    m15 = _m15_last_300()
    h1 = _frame(pd.Timestamp("2026-11-04T00:00Z"), 70, "h")
    assert _reaction_for_event(ISM.to_pydatetime(), "UP", m15, h1, NOW.to_pydatetime()) is None
    assert _reaction_for_event(ISM.to_pydatetime(), "UP", m15, None, NOW.to_pydatetime()) is None


def test_real_weekend_gap_still_uses_off_session_open():
    # Bars until Fri 21:00, reopen Sun 23:00; event on Saturday.
    fri = _frame(pd.Timestamp("2026-11-06T09:00Z"), 48, "15min")
    sun = _frame(pd.Timestamp("2026-11-08T23:00Z"), 40, "15min")
    m15 = pd.concat([fri, sun])
    sat = pd.Timestamp("2026-11-07T12:00Z")
    r = market.measure_reaction({"published_at": sat}, m15, pd.Timestamp("2026-11-09T12:00Z"),
                                bar_width_hours=0.25, windows=(0.25, 1, 4), detect_rolls=False)
    assert r["status"] == "ok"
    assert r["from_market_open"] is True
    assert r["anchor_at"] == "2026-11-08T23:00:00+00:00"


@pytest.mark.parametrize("period,interval,expected", [
    ("60d", "15m", 5000),          # 60*96 = 5760 -> capped at Twelve Data max
    ("60d", "1h", 60 * 24),
    ("60d", "4h", 60 * 6),
    ("6mo", "1d", 180),
    ("2y", "1w", 104),
    ("5d", "5m", 5 * 288),
])
def test_bars_for_period(period, interval, expected):
    assert mo._bars_for_period(period, interval) == expected


@pytest.mark.parametrize("period,interval,expected", [
    ("60d", "15m", 5000),
    ("2y", "1w", 300),    # 104 by period, but never fewer bars than the old fixed 300
    ("6mo", "1d", 300),
    ("60d", "4h", 300),   # zone timeframe: exactly main's fixed 300
    ("60d", "1h", 60 * 24),
])
def test_fetch_ohlc_requests_count_from_period(monkeypatch, period, interval, expected):
    mo._ohlc_cache.clear()
    td = Mock(return_value=_frame(pd.Timestamp("2026-11-01"), 10, "h").tz_localize(None))
    monkeypatch.setattr(mo, "get_twelvedata_ohlc", td)
    monkeypatch.setattr(mo, "is_twelvedata_available", lambda: True)
    mo._download_ohlc("XAUUSD", period=period, interval=interval, source="twelvedata")
    assert td.call_args.kwargs["count"] == expected
    mo._ohlc_cache.clear()


def test_every_market_analysis_timeframe_requests_at_least_300_bars(monkeypatch):
    from app.market_analysis import _TF_SPECS
    mo._ohlc_cache.clear()
    td = Mock(return_value=_frame(pd.Timestamp("2026-11-01"), 10, "h").tz_localize(None))
    monkeypatch.setattr(mo, "get_twelvedata_ohlc", td)
    monkeypatch.setattr(mo, "is_twelvedata_available", lambda: True)
    for name, (period, interval) in _TF_SPECS.items():
        mo._download_ohlc("XAUUSD", period=period, interval=interval, source="twelvedata")
        count = td.call_args.kwargs["count"]
        assert 300 <= count <= 5000, (name, count)
    mo._ohlc_cache.clear()


def test_zone_timeframes_request_exactly_300_bars():
    from app.market_analysis import _TF_SPECS
    for name in ("4H", "Daily", "Weekly"):
        assert mo._twelvedata_count(*_TF_SPECS[name]) == 300, name


def test_build_zones_identical_to_main_on_fixed_candles(monkeypatch):
    """main requested a fixed 300 bars for every timeframe. On a fixed series,
    the zones built from what this branch fetches must equal zones built from
    the last 300 bars (main's input)."""
    import app.market_analysis as ma

    freq = {"1w": "7D", "1d": "1D", "4h": "4h", "1h": "1h", "15m": "15min"}
    rng = np.random.default_rng(42)
    data = {}
    for tf, f in freq.items():
        n = 6000
        close = 2000 + np.cumsum(rng.normal(0, 8, n))
        idx = pd.date_range(end=pd.Timestamp("2026-11-06 21:00"), periods=n, freq=f)
        data[tf] = pd.DataFrame({"Open": close + rng.normal(0, 4, n), "High": close + 10, "Low": close - 10,
                                 "Close": close, "Volume": 1000.0}, index=idx)

    monkeypatch.setattr(mo, "get_twelvedata_ohlc", lambda symbol, timeframe, count=300: data[timeframe].tail(count).copy())
    monkeypatch.setattr(mo, "is_twelvedata_available", lambda: True)
    mo._ohlc_cache.clear()
    frames = {k: v[0] for k, v in ma._fetch_all_timeframes("XAUUSD").items()}
    mo._ohlc_cache.clear()

    main_frames = {name: mo._normalize_ohlc(data[interval].tail(300).copy())
                   for name, (_, interval) in ma._TF_SPECS.items()}
    price = float(main_frames["Daily"]["Close"].iloc[-1])
    zone_tfs = ("Weekly", "Daily", "4H")
    for tf in zone_tfs:
        pd.testing.assert_frame_equal(frames[tf], main_frames[tf])
    branch = ma._build_zones({k: frames[k] for k in zone_tfs}, price, None, None, None, None, "Bullish")
    main = ma._build_zones({k: main_frames[k] for k in zone_tfs}, price, None, None, None, None, "Bullish")
    assert branch == main


def test_ohlc_cache_key_includes_period(monkeypatch):
    mo._ohlc_cache.clear()
    dl = Mock(return_value=_frame(pd.Timestamp("2026-11-01"), 10, "h").tz_localize(None))
    monkeypatch.setattr(mo.yf, "download", dl)
    mo._download_ohlc("XAUUSD", period="5d", interval="1h", source="yfinance")
    mo._download_ohlc("XAUUSD", period="60d", interval="1h", source="yfinance")
    # A short cached frame must not be served for a longer period.
    assert [c.kwargs["period"] for c in dl.call_args_list] == ["5d", "60d"]
    mo._ohlc_cache.clear()
