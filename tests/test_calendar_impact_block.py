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
        "event": "Core PCE Price Index m/m", "importance": "High", "stars": 3,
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
        "event": "Core PCE Price Index m/m", "importance": "High", "stars": 3,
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
        "event": "CPI m/m", "importance": "High", "stars": 3,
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


def test_build_calendar_impact_block_pre_hint_inverted_for_non_fed_rate(monkeypatch):
    """Live bug: BOJ Policy Rate (not yet released) showed the Fed's own
    hike=🔴 wording before the currency was threaded into pre_release_hint()."""
    now = datetime(2026, 10, 29, 13, 0, tzinfo=timezone.utc)
    rows = [_row("BOJ Policy Rate", 3, now + timedelta(hours=5), currency="JPY", country="Япония",
                 forecast="<1.25%", previous="<1.25%", actual="")]
    monkeypatch.setattr(ma, "get_events_in_window", MagicMock(return_value=rows))

    block = ma.build_calendar_impact_block(db=None, m15_frame=None, h1_frame=None, now_utc=now)
    ev = block["events"][0]
    assert ev["pre_hint"] == "повышение ставки → 🟢, снижение → 🔴, без изменений → ⚪"


def test_build_calendar_impact_block_actual_not_available_yet():
    now = datetime(2026, 10, 29, 13, 0, tzinfo=timezone.utc)
    rows = [{
        "time": "18:00", "time_utc": now - timedelta(minutes=10), "country": "США", "currency": "USD",
        "event": "CPI m/m", "importance": "High", "stars": 3,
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


def _row(title, stars, time_utc, currency="USD", country="США", forecast="0.3%", previous="0.2%", actual=""):
    return {
        "time": time_utc.strftime("%H:%M"), "time_utc": time_utc, "country": country, "currency": currency,
        "event": title, "importance": "High", "stars": stars,
        "forecast": forecast, "previous": previous, "actual": actual,
    }


def test_select_top_events_prioritizes_three_star_then_closeness():
    now = datetime(2026, 10, 29, 13, 0, tzinfo=timezone.utc)
    rows = [
        _row("two-star far", 2, now + timedelta(hours=1)),
        _row("three-star near-1", 3, now + timedelta(hours=10)),
        _row("three-star near-2", 3, now + timedelta(hours=2)),
        _row("two-star near", 2, now + timedelta(hours=3)),
        _row("three-star near-3", 3, now - timedelta(hours=1)),
        _row("three-star near-4", 3, now + timedelta(hours=20)),
        _row("three-star near-5", 3, now + timedelta(hours=30)),
        _row("two-star closest", 2, now + timedelta(minutes=5)),
    ]
    selected = ma._select_top_events(rows, now, limit=6)
    titles = [r["event"] for r in selected]
    assert len(titles) == 6
    # All 5 three-star events must be kept (priority tier), + the single
    # closest two-star event fills the last slot.
    assert titles.count("two-star closest") == 1
    assert "two-star far" not in titles and "two-star near" not in titles
    assert all("three-star" in t for t in titles if t != "two-star closest")
    # Final order is chronological, not priority order.
    assert titles == sorted(titles, key=lambda t: next(r["time_utc"] for r in rows if r["event"] == t))


def test_build_calendar_impact_block_caps_at_six_events(monkeypatch):
    now = datetime(2026, 10, 29, 13, 0, tzinfo=timezone.utc)
    rows = [_row(f"NFP #{i}", 3, now + timedelta(hours=i)) for i in range(10)]
    monkeypatch.setattr(ma, "get_events_in_window", MagicMock(return_value=rows))

    block = ma.build_calendar_impact_block(db=None, m15_frame=None, h1_frame=None, now_utc=now)
    assert len(block["events"]) == 6


def test_simultaneous_events_share_reaction_and_agree_on_combined_verdict(monkeypatch):
    released_at = datetime(2026, 10, 29, 12, 30, tzinfo=timezone.utc)
    now = released_at + timedelta(hours=5)
    rows = [
        _row("CPI m/m", 3, released_at, forecast="0.3%", previous="0.2%", actual="0.5%"),
        _row("Core CPI m/m", 3, released_at, forecast="0.2%", previous="0.2%", actual="0.4%"),
    ]
    monkeypatch.setattr(ma, "get_events_in_window", MagicMock(return_value=rows))
    frame = _m15_frame(released_at)

    block = ma.build_calendar_impact_block(db=None, m15_frame=frame, h1_frame=None, now_utc=now)
    events = block["events"]
    assert len(events) == 2
    # Both above forecast -> both 🔴 -> the group agrees.
    assert events[0]["verdict_emoji"] == "🔴"
    assert events[1]["verdict_emoji"] == "🔴"
    assert events[0]["reaction"] is events[1]["reaction"]
    assert events[0]["reaction"]["shared_news_count"] == 2
    assert events[0]["group_verdict"] == {"size": 2, "emoji": "🔴"}
    assert "group_verdict" not in events[1]


def test_simultaneous_events_with_mixed_verdicts_have_no_combined_emoji(monkeypatch):
    released_at = datetime(2026, 10, 29, 12, 30, tzinfo=timezone.utc)
    now = released_at + timedelta(hours=5)
    rows = [
        # CPI higher_bad: above forecast -> 🔴
        _row("CPI m/m", 3, released_at, forecast="0.3%", previous="0.2%", actual="0.5%"),
        # Unemployment Rate higher_good: above forecast -> 🟢
        _row("Unemployment Rate", 3, released_at, forecast="4.1%", previous="4.0%", actual="4.5%"),
    ]
    monkeypatch.setattr(ma, "get_events_in_window", MagicMock(return_value=rows))

    block = ma.build_calendar_impact_block(db=None, m15_frame=None, h1_frame=None, now_utc=now)
    assert block["events"][0]["group_verdict"] == {"size": 2, "emoji": None}


def test_tone_dependent_member_excluded_from_group_verdict(monkeypatch):
    """ECB's "Main Refinancing Rate" (numeric, rate_decision) and "Monetary
    Policy Statement" (tone_dependent, no number) often release at the
    exact same minute. They still share one reaction, but the statement
    must NOT participate in the combined verdict — only the rate decision's
    own emoji counts, even though it's the only "participant"."""
    released_at = datetime(2026, 10, 29, 12, 15, tzinfo=timezone.utc)
    now = released_at + timedelta(hours=5)
    rows = [
        _row("Main Refinancing Rate", 3, released_at, currency="EUR", country="Еврозона",
             forecast="2.65%", previous="2.65%", actual="2.65%"),
        _row("Monetary Policy Statement", 3, released_at, currency="EUR", country="Еврозона", actual=""),
    ]
    monkeypatch.setattr(ma, "get_events_in_window", MagicMock(return_value=rows))

    block = ma.build_calendar_impact_block(db=None, m15_frame=None, h1_frame=None, now_utc=now)
    events = block["events"]
    rate_ev = next(e for e in events if e["title"] == "Main Refinancing Rate")
    statement_ev = next(e for e in events if e["title"] == "Monetary Policy Statement")
    assert statement_ev["verdict_emoji"] == "⚪"
    assert statement_ev["verdict_text"] == "зависит от тона"
    assert statement_ev["polarity"] == "tone_dependent"
    # Only 1 real participant (the rate decision) -> not enough to combine (<2) -> no group_verdict at all.
    assert "group_verdict" not in events[0]
    assert "group_verdict" not in events[1]
    # But they still share the SAME reaction (price moved once, for both).
    if rate_ev.get("reaction") and statement_ev.get("reaction"):
        assert rate_ev["reaction"] is statement_ev["reaction"]


def test_group_verdict_counts_only_non_tone_dependent_participants(monkeypatch):
    """Three simultaneous events: two numeric (agreeing 🔴) + one
    tone-dependent. The combined verdict must reflect only the two real
    participants, not be diluted/blocked by the tone-dependent member."""
    released_at = datetime(2026, 10, 29, 12, 15, tzinfo=timezone.utc)
    now = released_at + timedelta(hours=5)
    rows = [
        _row("CPI m/m", 3, released_at, forecast="0.3%", previous="0.2%", actual="0.5%"),
        _row("Core CPI m/m", 3, released_at, forecast="0.2%", previous="0.2%", actual="0.4%"),
        _row("FOMC Press Conference", 3, released_at, actual=""),
    ]
    monkeypatch.setattr(ma, "get_events_in_window", MagicMock(return_value=rows))

    block = ma.build_calendar_impact_block(db=None, m15_frame=None, h1_frame=None, now_utc=now)
    group_verdict = block["events"][0]["group_verdict"]
    assert group_verdict == {"size": 2, "emoji": "🔴"}


def test_non_simultaneous_events_are_not_grouped(monkeypatch):
    t1 = datetime(2026, 10, 29, 12, 30, tzinfo=timezone.utc)
    t2 = t1 + timedelta(minutes=5)
    now = t1 + timedelta(hours=5)
    rows = [
        _row("CPI m/m", 3, t1, actual="0.5%"),
        _row("Core CPI m/m", 3, t2, actual="0.4%"),
    ]
    monkeypatch.setattr(ma, "get_events_in_window", MagicMock(return_value=rows))

    block = ma.build_calendar_impact_block(db=None, m15_frame=None, h1_frame=None, now_utc=now)
    assert "group_verdict" not in block["events"][0]
    assert "group_verdict" not in block["events"][1]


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
