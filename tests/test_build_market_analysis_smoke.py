"""
End-to-end smoke test for build_market_analysis() — the full pipeline
chaining _find_swing_points, _find_order_blocks, _levels_near_price,
_find_liquidity, structure/divergence detection, zone clustering, and
scenario building, all the way through to the returned dict. No existing
test exercised this with real-shaped data end-to-end before (every other
test either mocks build_market_analysis() away entirely, like the bot
handler tests, or tests individual pieces in isolation) — exactly the
kind of gap that let a bad call site (_find_swing_points(..., lookback=100)
in build_market_overview) through undetected. Network-free: OHLC fetch,
AI summary, AI scenario narration, and news risk are all stubbed with
synthetic data.
"""
from __future__ import annotations

import numpy as np
import pandas as pd
import pytest

import app.market_analysis as ma


def _zigzag_ohlc(start: float, step: float, n: int, freq: str) -> pd.DataFrame:
    closes = [start]
    for i in range(1, n):
        if i % 8 < 5:
            closes.append(closes[-1] + step)
        else:
            closes.append(closes[-1] - step * 0.35)
    closes = np.array(closes)
    idx = pd.date_range("2024-01-01", periods=n, freq=freq, tz="UTC")
    rng = np.random.default_rng(7)
    highs = closes + np.abs(rng.normal(0.5, 0.2, n))
    lows = closes - np.abs(rng.normal(0.5, 0.2, n))
    opens = closes - rng.normal(0, 0.3, n)
    return pd.DataFrame(
        {"Open": opens, "High": highs, "Low": lows, "Close": closes, "Volume": 1000.0},
        index=idx,
    )


# "W-MON" (week anchored on Monday), not bare "1W" (pandas default:
# anchored on SUNDAY 00:00 UTC, which lands Saturday evening in
# America/New_York -- i.e. always inside the closed-market window added
# in app/market_analysis.py, which would silently wipe every synthetic
# Weekly candle in these fixtures). Real Weekly bars open on Monday.
_FREQ_BY_INTERVAL = {"1w": "W-MON", "1d": "1D", "4h": "4h", "1h": "1h", "15m": "15min"}


@pytest.fixture(autouse=True)
def _stub_network_and_ai(monkeypatch):
    def fake_download_ohlc(asset, period="60d", interval="1h", source="auto"):
        freq = _FREQ_BY_INTERVAL.get(interval, "1h")
        return _zigzag_ohlc(2400.0, 2.0, 220, freq), "yfinance"

    monkeypatch.setattr(ma, "_download_ohlc", fake_download_ohlc)
    monkeypatch.setattr(ma, "_ai_summarize", lambda data, fallback: fallback)
    monkeypatch.setattr(ma, "_ai_describe_scenarios", lambda payload, price, fallback: fallback)
    monkeypatch.setattr(ma, "_news_risk_block", lambda: "No High Impact News")


def test_build_market_analysis_runs_end_to_end_without_crashing():
    result = ma.build_market_analysis()

    assert isinstance(result, dict)
    assert result["asset"] == "XAUUSD"
    assert isinstance(result["price"], float) and result["price"] > 0
    assert set(result["structures"].keys()) == {"Weekly", "Daily", "4H", "1H", "15M"}
    assert result["verdict_label"]
    assert isinstance(result["zones"], list)
    assert isinstance(result["scenarios"], list)
    assert "_charts_data" in result

    # Weekly/Daily structure must actually be computed off non-empty,
    # post-closed-market-filter data, not silently fall back to "Range"
    # because the filter wiped the frame -- the zigzag fixture always
    # produces a real trend, so "Range" here is itself proof the input
    # was empty/too short (see _detect_structure_with_recency).
    assert result["structures"]["Weekly"] != "Range"
    assert result["structures"]["Daily"] != "Range"
    assert result["recency"]["Weekly"] >= 0
    assert result["recency"]["Daily"] >= 0
    # atr is computed from the post-filter Daily frame (_build_zones ->
    # _atr(daily_c)) -- a zero/None ATR means Daily collapsed to empty.
    assert result["atr"] is not None and result["atr"] > 0
    assert not result["_charts_data"]["daily_df"].empty


def test_fixture_weekly_and_daily_frames_survive_the_closed_market_filter():
    """Guards the smoke-test fixture itself: Weekly through
    _drop_closed_market_candles, and Daily through
    _drop_closed_market_candles + _merge_sunday_fragment_into_next_bar,
    must still have plenty of bars left -- if a future change to the
    filter (or to _FREQ_BY_INTERVAL/the fixture) started wiping most of
    either frame, the structure/atr assertions above could still pass by
    accident on a short-but-nonempty remainder. N is picked with margin
    below the actual counts measured on this fixture (220 raw Weekly ->
    220 kept, 220 raw Daily -> 158 kept after drop+merge)."""
    weekly_raw = _zigzag_ohlc(2400.0, 2.0, 220, "W-MON")
    daily_raw = _zigzag_ohlc(2400.0, 2.0, 220, "1D")

    weekly_filtered = ma._drop_closed_market_candles(weekly_raw, "1w")
    daily_filtered = ma._merge_sunday_fragment_into_next_bar(
        ma._drop_closed_market_candles(daily_raw, "1d")
    )

    assert len(weekly_filtered) >= 200
    assert len(daily_filtered) >= 140


def test_build_market_analysis_survives_weekly_entirely_in_closed_window(monkeypatch):
    """Regression: a Weekly bar's own 7-day span can never read as "fully
    closed" (see _is_fully_closed_span's weekly-duration guard), so
    _drop_closed_market_candles only ever drops a Weekly row via its
    OTHER rule -- flat (O==H==L==C) AND opening inside the window. A feed
    emitting flat filler Weekly candles that all happen to open on a
    Saturday is exactly that case, and wipes the whole Weekly frame. The
    report must not crash on an empty Weekly frame -- it must fall back
    to structures["Weekly"] == "Range" with recency 0, exactly like
    _detect_structure_with_recency already does for an empty df, and
    every other timeframe/field must still build normally."""
    all_closed_idx = pd.date_range("2024-01-06", periods=10, freq="7D", tz="UTC")  # every Saturday
    all_closed_weekly = pd.DataFrame(
        {"Open": 2400.0, "High": 2400.0, "Low": 2400.0, "Close": 2400.0, "Volume": 1000.0},
        index=all_closed_idx,
    )
    assert all((ma._is_closed_market_time(ts) for ts in all_closed_idx))
    assert ma._drop_closed_market_candles(all_closed_weekly, "1w").empty

    def fake_download_ohlc(asset, period="60d", interval="1h", source="auto"):
        if interval == "1w":
            return all_closed_weekly, "yfinance"
        freq = _FREQ_BY_INTERVAL.get(interval, "1h")
        return _zigzag_ohlc(2400.0, 2.0, 220, freq), "yfinance"

    monkeypatch.setattr(ma, "_download_ohlc", fake_download_ohlc)

    result = ma.build_market_analysis()

    assert result["structures"]["Weekly"] == "Range"
    assert result["recency"]["Weekly"] == 0
    assert result["structures"]["Daily"] != "Range"
    assert result["atr"] is not None and result["atr"] > 0


def test_build_market_analysis_chart_data_is_reusable_without_refetching(monkeypatch):
    """generate_market_analysis_chart() must be able to render straight off
    _charts_data without calling _download_ohlc again."""
    result = ma.build_market_analysis()

    def _fail_if_called(*args, **kwargs):
        raise AssertionError("chart rendering must not re-fetch OHLC")

    monkeypatch.setattr(ma, "_download_ohlc", _fail_if_called)
    chart_4h, chart_d1 = ma.generate_market_analysis_chart(result)
    assert chart_4h.startswith(b"\x89PNG\r\n\x1a\n")
    assert chart_d1.startswith(b"\x89PNG\r\n\x1a\n")


def test_two_concurrent_build_market_analysis_calls_fetch_only_once(monkeypatch):
    """Regression: the live report showed each of the 5 timeframes hit
    Twelve Data TWICE (10 requests instead of 5) when two concurrent web
    requests both triggered build_market_analysis(). The single_flight
    wrapper around build_market_analysis() must collapse concurrent
    callers into ONE execution — so two threads calling it at the same
    time must only cause get_twelvedata_ohlc to be called exactly 5
    times (once per timeframe), not 10."""
    import threading
    import time as time_module

    import app.market_overview as mo

    call_count = {"n": 0}
    lock = threading.Lock()
    barrier = threading.Barrier(2, timeout=5)

    def fake_get_twelvedata_ohlc(symbol, timeframe, count=300):
        with lock:
            call_count["n"] += 1
        # Hold the "network call" open briefly so both threads are
        # genuinely racing on the SAME build_market_analysis() execution,
        # not just happening to run sequentially fast enough to look ok.
        time_module.sleep(0.05)
        freq = _FREQ_BY_INTERVAL.get(timeframe, "1h")
        return _zigzag_ohlc(2400.0, 2.0, 220, freq)

    monkeypatch.setattr(mo, "get_twelvedata_ohlc", fake_get_twelvedata_ohlc)
    monkeypatch.setattr(mo, "is_twelvedata_available", lambda: True)
    monkeypatch.setattr(ma, "_download_ohlc", mo._download_ohlc)  # use the REAL wrapper (single_flight + cache)
    mo._ohlc_cache.clear()

    results = []
    errors = []

    def _run():
        barrier.wait()
        try:
            results.append(ma.build_market_analysis())
        except Exception as exc:
            errors.append(exc)

    threads = [threading.Thread(target=_run) for _ in range(2)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=10)

    assert not errors, errors
    assert len(results) == 2
    assert call_count["n"] == 5


def test_build_market_analysis_survives_one_timeframe_coming_back_empty(monkeypatch):
    """A single failed timeframe fetch must not crash the whole report —
    _fetch_all_timeframes already swallows exceptions per-timeframe; this
    proves the downstream structure/zone/scenario code tolerates an empty
    frame for one of the five timeframes."""
    def fake_download_ohlc(asset, period="60d", interval="1h", source="auto"):
        if interval == "1w":
            return pd.DataFrame(), "unknown"
        freq = _FREQ_BY_INTERVAL.get(interval, "1h")
        return _zigzag_ohlc(2400.0, 2.0, 220, freq), "yfinance"

    monkeypatch.setattr(ma, "_download_ohlc", fake_download_ohlc)
    result = ma.build_market_analysis()
    assert isinstance(result, dict)
    assert result["structures"]["Weekly"] == "Range"


def test_build_market_analysis_zones_have_tf_confirmations_and_internal_events():
    """Every real zone must carry the new tf_confirmations field, plus an
    internal "_events" list used for honest touch counting — the latter
    must never be mistaken for public API shape (see the API-level test
    below, which asserts it's stripped before the JSON response)."""
    result = ma.build_market_analysis()
    for zone in result["zones"]:
        assert "tf_confirmations" in zone
        assert zone["tf_confirmations"] >= 1
        assert "_events" in zone
        assert zone["touches"] == len(zone["_events"])


_LEAKED_ENGLISH_LABELS = [
    "Discount Zone", "Premium Zone", "Equilibrium",
    "Strong Bullish", "Weak Bullish", "Strong Bearish", "Weak Bearish",
    "Bullish Trend", "Bearish Trend", "Bullish Pullback", "Bearish Pullback",
    "Better to Wait", "Conditions Favorable", "Favorable Bias",
]


def test_main_ai_payload_has_no_leaked_english_labels_and_carries_position(monkeypatch):
    """The main AI-summary payload must carry Russian labels (the same
    translations Telegram shows), not the internal English ones, AND each
    OB/FVG range must carry a code-computed "position" field so the model
    never has to guess above/below itself."""
    import json

    captured = {}

    def _capture(data, fallback):
        captured["data"] = data
        return fallback

    monkeypatch.setattr(ma, "_ai_summarize", _capture)
    ma.build_market_analysis()

    payload = captured["data"]
    dumped = json.dumps(payload, ensure_ascii=False)
    for label in _LEAKED_ENGLISH_LABELS:
        assert label not in dumped, f"leaked English label: {label}"

    for key in ("bullish_ob", "bearish_ob", "bullish_fvg", "bearish_fvg"):
        item = payload.get(key)
        if item is not None:
            assert set(item.keys()) == {"range", "position"}
            assert item["position"] in ("выше цены", "ниже цены", "цена внутри")

    # Keyed in Russian so the prompt never contains a literal "buy"/
    # "sell" the model could echo back as if it were a trading call.
    assert "buy_liquidity" not in payload and "sell_liquidity" not in payload
    assert "ликвидность сверху" in payload and "ликвидность снизу" in payload

    # Every non-SMC English KEY name is Russian too — "alignment" leaked
    # verbatim into a live summary's prose. OB/FVG/confluence/premium_
    # discount keep their SMC-exempt English keys.
    for english_key in ("price", "structures_with_recency", "alignment", "momentum",
                        "divergence", "verdict", "data_source", "zones", "scenarios"):
        assert english_key not in payload, f"English key leaked: {english_key}"
    for russian_key in ("цена", "структуры_по_тф", "согласованность ТФ", "импульс",
                        "дивергенция", "вердикт", "источник_данных", "зоны", "сценарии"):
        assert russian_key in payload, f"missing Russian key: {russian_key}"


@pytest.mark.asyncio
async def test_get_market_analysis_service_strips_events_and_stays_json_serializable(monkeypatch):
    """app/api/service.py:get_market_analysis_service already strips the
    internal "_charts_data" dict before returning (it holds raw
    DataFrames); it must do the same for each zone's "_events" (it holds
    pd.Timestamp/set values) — otherwise the JSON response either leaks
    an internal field or fails to serialize outright.

    build_market_analysis_async() (the calendar/sentiment/COT collection)
    is mocked here — it has its own dedicated tests; this one only checks
    the service's stripping/serialization contract."""
    import json
    from unittest.mock import AsyncMock

    from app.api import service as api_service

    fake_analysis = {
        "asset": "XAUUSD", "price": 2650.5,
        "_charts_data": {"m15_df": object()},
        "zones": [{"low": 1.0, "high": 2.0, "_events": {1, 2, 3}}],
    }
    monkeypatch.setattr(api_service, "build_market_analysis_async", AsyncMock(return_value=fake_analysis))
    monkeypatch.setattr(api_service, "run_blocking", AsyncMock(return_value=(b"", b"")))

    result = await api_service.get_market_analysis_service(db=None, asset="XAUUSD")
    analysis = result["analysis"]
    assert "_charts_data" not in analysis
    for zone in analysis.get("zones", []):
        assert "_events" not in zone
    json.dumps(result)  # must not raise (no pd.Timestamp/set leaking through)
