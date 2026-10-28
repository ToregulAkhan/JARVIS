"""
Synthetic, network-free tests for app.market_overview._news_risk_block()'s
countdown math. Regression for a live bug: a report generated at 11:34
UTC showed "Federal Funds Rate — in 11h 27m" for an FOMC event actually
at 18:00 UTC (should be ~6h26m) — the countdown was built by re-stamping
the display-only GMT+5 "HH:MM" string onto "now"'s UTC date, which
silently added the user's +5h offset to every delta. The fix: use the
event's own aware "time_utc" field (added to calendar_engine's
get_today_events) directly — never round-trip through the local display
string.
"""
from __future__ import annotations

from datetime import timedelta

import pandas as pd

import app.market_overview as mo


def _event(name: str, time_utc: pd.Timestamp, local_time: str = "00:00", country: str = "США") -> dict:
    return {
        "event": name, "country": country, "currency": "USD",
        "time": local_time, "time_utc": time_utc,
        "importance": "High", "forecast": "", "previous": "", "actual": "",
    }


def test_news_risk_block_countdown_uses_utc_on_both_sides_not_gmt5_offset(monkeypatch):
    """The exact live regression: event at 18:00 UTC, now at 11:34 UTC
    -> "через 6ч 26м", NOT "через 11ч 27м" (the GMT+5-inflated bug)."""
    now = pd.Timestamp.now(tz="UTC")
    # +30s buffer: _news_risk_block() reads "now" again internally a few
    # ms after this snapshot — without slack that can cross a minute
    # boundary and flip 26m to 25m, making the test flaky.
    event_time = now + timedelta(hours=6, minutes=26, seconds=30)
    monkeypatch.setattr(
        mo, "get_today_events",
        lambda min_importance=None, allowed_currencies=None: [
            _event("Federal Funds Rate", event_time, local_time=event_time.strftime("%H:%M"))
        ],
    )
    result = mo._news_risk_block()
    assert "через 6ч 26м" in result
    assert "через 11ч" not in result
    assert "GMT+5" in result


def test_news_risk_block_marks_already_started_event(monkeypatch):
    now = pd.Timestamp.now(tz="UTC")
    past_event = now - timedelta(minutes=5)
    monkeypatch.setattr(
        mo, "get_today_events",
        lambda min_importance=None, allowed_currencies=None: [_event("Non-Farm Payrolls", past_event)],
    )
    result = mo._news_risk_block()
    assert "началось" in result
    assert "через" not in result


def test_news_risk_block_excludes_events_beyond_12_hours(monkeypatch):
    now = pd.Timestamp.now(tz="UTC")
    far_event = now + timedelta(hours=13)
    monkeypatch.setattr(
        mo, "get_today_events",
        lambda min_importance=None, allowed_currencies=None: [_event("CPI", far_event)],
    )
    result = mo._news_risk_block()
    assert result == "No High Impact News"


def test_news_risk_block_no_events_returns_placeholder(monkeypatch):
    monkeypatch.setattr(mo, "get_today_events", lambda min_importance=None, allowed_currencies=None: [])
    assert mo._news_risk_block() == "No High Impact News"


def test_news_risk_block_skips_event_missing_time_utc(monkeypatch):
    """An event dict without "time_utc" (e.g. a stale cache entry from
    before this field existed) must be skipped, not crash the whole
    block."""
    now = pd.Timestamp.now(tz="UTC")
    good_event = _event("Federal Funds Rate", now + timedelta(hours=2))
    bad_event = {"event": "Broken", "country": "США", "time": "00:00"}  # no time_utc
    monkeypatch.setattr(
        mo, "get_today_events",
        lambda min_importance=None, allowed_currencies=None: [bad_event, good_event],
    )
    result = mo._news_risk_block()
    assert "Federal Funds Rate" in result
    assert "Broken" not in result


def test_news_risk_block_multiple_events_each_get_correct_delta(monkeypatch):
    now = pd.Timestamp.now(tz="UTC")
    events = [
        _event("Federal Funds Rate", now + timedelta(hours=6, minutes=26, seconds=30)),
        _event("Non-Farm Payrolls", now + timedelta(hours=1, minutes=5, seconds=30)),
    ]
    monkeypatch.setattr(
        mo, "get_today_events", lambda min_importance=None, allowed_currencies=None: events,
    )
    result = mo._news_risk_block()
    assert "Federal Funds Rate" in result and "через 6ч 26м" in result
    assert "Non-Farm Payrolls" in result and "через 1ч 5м" in result
