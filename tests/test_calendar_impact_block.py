"""build_calendar_impact_block (app/market_analysis.py): verdicts from
get_events_in_window + gold's reaction read off already-loaded 15M/1H
candles only — never a new Twelve Data call."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from unittest.mock import MagicMock

import numpy as np
import pandas as pd
import pytest

import app.market_analysis as ma


def _m15_frame(anchor: datetime, n=40):
    idx = pd.date_range(anchor - timedelta(hours=2), periods=n, freq="15min", tz="UTC")
    close = np.linspace(2600.0, 2600.0 - n * 0.05, n)  # gentle downtrend after the event
    return pd.DataFrame({"Open": close + 0.1, "High": close + 0.3, "Low": close - 0.3, "Close": close}, index=idx)


def test_build_calendar_impact_block_never_calls_twelve_data(monkeypatch):
    released_at = datetime(2026, 10, 29, 13, 0, tzinfo=timezone.utc)
    now = released_at + timedelta(hours=5)
    rows = [{
        "time": "18:00", "time_utc": released_at, "country": "США", "currency": "USD",
        "event": "Core PCE Price Index m/m", "importance": "High",
        "forecast": "0.3%", "previous": "0.3%", "actual": "0.4%",
    }]
    monkeypatch.setattr(ma, "get_events_in_window", MagicMock(return_value=rows))

    td_mock = MagicMock()
    monkeypatch.setattr("app.twelvedata_data.get_twelvedata_ohlc", td_mock)

    frame = _m15_frame(released_at)
    block = ma.build_calendar_impact_block(db=None, m15_frame=frame, h1_frame=None, now_utc=now)

    td_mock.assert_not_called()
    assert block["events"][0]["verdict_emoji"] == "🔴"
    assert block["events"][0]["reaction"] is not None
    assert block["events"][0]["reaction"]["status"] == "ok"
    # 15m/1h/4h windows should be present (0.25h bars support all three).
    hours_seen = {w["hours"] for w in block["events"][0]["reaction"]["windows"]}
    assert hours_seen == {0.25, 1, 4}


def test_build_calendar_impact_block_handles_tz_naive_twelvedata_frame(monkeypatch):
    """Twelve Data/yfinance frames from _download_ohlc() come back with a
    tz-NAIVE index (values already UTC) — this crashed with
    'Invalid comparison between dtype=datetime64[ns] and Timestamp' before
    _ensure_utc_index(), caught only by a live run against real data."""
    released_at = datetime(2026, 10, 29, 13, 0, tzinfo=timezone.utc)
    now = released_at + timedelta(hours=5)
    rows = [{
        "time": "18:00", "time_utc": released_at, "country": "США", "currency": "USD",
        "event": "Core PCE Price Index m/m", "importance": "High",
        "forecast": "0.3%", "previous": "0.3%", "actual": "0.4%",
    }]
    monkeypatch.setattr(ma, "get_events_in_window", MagicMock(return_value=rows))

    frame = _m15_frame(released_at)
    frame.index = frame.index.tz_localize(None)  # simulate Twelve Data's naive-but-UTC index
    assert frame.index.tz is None

    block = ma.build_calendar_impact_block(db=None, m15_frame=frame, h1_frame=None, now_utc=now)
    assert block["events"][0]["reaction"]["status"] == "ok"


def test_build_calendar_impact_block_not_released_has_pre_hint_and_no_reaction():
    now = datetime(2026, 10, 29, 13, 0, tzinfo=timezone.utc)
    rows = [{
        "time": "18:00", "time_utc": now + timedelta(hours=5), "country": "США", "currency": "USD",
        "event": "CPI m/m", "importance": "High",
        "forecast": "0.3%", "previous": "0.2%", "actual": "",
    }]
    import unittest.mock as mock
    with mock.patch.object(ma, "get_events_in_window", return_value=rows):
        block = ma.build_calendar_impact_block(db=None, m15_frame=None, h1_frame=None, now_utc=now)

    ev = block["events"][0]
    assert ev["released"] is False
    assert ev["pre_hint"] == "выше прогноза → 🔴, ниже → 🟢"
    assert ev["reaction"] is None
    assert ev["verdict_emoji"] is None


def test_build_calendar_impact_block_actual_not_available_yet():
    now = datetime(2026, 10, 29, 13, 0, tzinfo=timezone.utc)
    rows = [{
        "time": "18:00", "time_utc": now - timedelta(minutes=10), "country": "США", "currency": "USD",
        "event": "CPI m/m", "importance": "High",
        "forecast": "0.3%", "previous": "0.2%", "actual": "",
    }]
    import unittest.mock as mock
    with mock.patch.object(ma, "get_events_in_window", return_value=rows):
        block = ma.build_calendar_impact_block(db=None, m15_frame=None, h1_frame=None, now_utc=now)

    ev = block["events"][0]
    assert ev["released"] is True
    assert ev["available"] is False
    assert ev["verdict_text"] == "факт ещё не доступен"
    assert ev["reaction"] is None


def test_false_breakout_risk_note_within_6h_only():
    now = datetime(2026, 10, 29, 13, 0, tzinfo=timezone.utc)
    near_block = {"events": [{
        "released": False, "time_utc": (now + timedelta(hours=3)).isoformat(),
        "title": "NFP", "country": "США",
    }]}
    far_block = {"events": [{
        "released": False, "time_utc": (now + timedelta(hours=20)).isoformat(),
        "title": "NFP", "country": "США",
    }]}
    assert "ложного пробоя" in ma.false_breakout_risk_note(near_block, now)
    assert ma.false_breakout_risk_note(far_block, now) is None
    assert ma.false_breakout_risk_note(None, now) is None
    assert ma.false_breakout_risk_note({"events": []}, now) is None
