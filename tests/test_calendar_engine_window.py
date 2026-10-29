"""Tests for app.calendar_engine.get_events_in_window: 24h-back/36h-forward
window, Kazakhstan (GMT+5) local time, US DST transition, central-bank
rate filtering, and the rate-limited early-refresh-on-pending-actual path."""
from __future__ import annotations

from datetime import datetime, timezone, timedelta
from unittest.mock import MagicMock

import pytest
import requests

import app.calendar_engine as calendar_engine_module
from app.calendar_engine import get_events_in_window


def _reset_module_state() -> None:
    calendar_engine_module._calendar_cache_raw = None
    calendar_engine_module._calendar_cache_date = ""
    calendar_engine_module._calendar_cache_ts = 0.0
    calendar_engine_module._window_force_refresh_ts = 0.0


@pytest.fixture(autouse=True)
def _clean_state():
    _reset_module_state()
    yield
    _reset_module_state()


def _make_response(json_data):
    resp = MagicMock()
    resp.status_code = 200
    resp.raise_for_status.side_effect = None
    resp.json.return_value = json_data
    return resp


def _item(dt_utc: datetime, country="USD", title="Some High Impact Event", impact="High", **kw):
    """Build a raw ForexFactory-shaped item whose UTC time_utc is `dt_utc`,
    emitted with a -04:00 (EDT) offset like the real feed."""
    local = dt_utc.astimezone(timezone(timedelta(hours=-4)))
    row = {"date": local.isoformat(), "country": country, "title": title, "impact": impact,
           "forecast": "1.0", "previous": "0.9", "actual": ""}
    row.update(kw)
    return row


def test_window_includes_released_24h_back_and_due_36h_forward(monkeypatch):
    # "NFP" (ours star >=2) keeps these rows past the new star-level filter —
    # see test_calendar_impact.py for star-level coverage; this test is only
    # about the 24h-back/36h-forward boundary.
    now = datetime(2026, 10, 29, 12, 0, tzinfo=timezone.utc)
    feed = [
        _item(now - timedelta(hours=25), title="NFP Too old"),       # excluded
        _item(now - timedelta(hours=23), title="NFP Just released"),  # included
        _item(now + timedelta(hours=35), title="NFP Due soon"),       # included
        _item(now + timedelta(hours=37), title="NFP Too far"),        # excluded
    ]
    monkeypatch.setattr(requests, "get", MagicMock(return_value=_make_response(feed)))

    rows = get_events_in_window(hours_back=24, hours_forward=36, now_utc=now)
    titles = [r["event"] for r in rows]
    assert titles == ["NFP Just released", "NFP Due soon"]


def test_window_filters_importance_and_is_usd_only(monkeypatch):
    """Non-USD events (ECB/BOJ/other central banks) are never included —
    gold's dollar-mediated reaction to them is weak enough to be noise in
    this window, even when ForexFactory tags them "High"."""
    now = datetime(2026, 10, 29, 12, 0, tzinfo=timezone.utc)
    feed = [
        _item(now + timedelta(hours=1), country="USD", title="Medium USD thing", impact="Medium"),
        _item(now + timedelta(hours=1), country="GBP", title="BOE Rate Decision", impact="High"),
        _item(now + timedelta(hours=1), country="EUR", title="ECB Interest Rate Decision", impact="High"),
        _item(now + timedelta(hours=1), country="JPY", title="BOJ Press Conference", impact="High"),
        _item(now + timedelta(hours=1), country="CNY", title="CNY Trade Balance", impact="High"),
        _item(now + timedelta(hours=1), country="USD", title="NFP", impact="High"),
    ]
    monkeypatch.setattr(requests, "get", MagicMock(return_value=_make_response(feed)))

    rows = get_events_in_window(hours_back=24, hours_forward=36, now_utc=now)
    titles = {r["event"] for r in rows}
    assert titles == {"NFP"}


def test_window_uses_kazakhstan_local_time_for_display(monkeypatch):
    now = datetime(2026, 10, 29, 12, 0, tzinfo=timezone.utc)
    feed = [_item(now + timedelta(hours=2), title="NFP")]  # 14:00 UTC -> 19:00 GMT+5
    monkeypatch.setattr(requests, "get", MagicMock(return_value=_make_response(feed)))

    rows = get_events_in_window(hours_back=24, hours_forward=36, offset_hours=5, now_utc=now)
    assert rows[0]["time"] == "19:00"


def test_window_unaffected_by_us_dst_fallback_on_nov_1(monkeypatch):
    """2026-11-01 02:00 America/New_York is when EDT (-04:00) falls back to
    EST (-05:00). Two events straddling that transition, both emitted with
    their OWN correct fixed offset (as the real feed does), must still land
    in the right absolute-UTC window — the offset switch must never get
    double-applied or dropped."""
    now = datetime(2026, 11, 1, 3, 0, tzinfo=timezone.utc)
    before_fallback = {
        "date": "2026-11-01T00:30:00-04:00",  # still EDT -> 04:30 UTC
        "country": "USD", "title": "NFP Before fallback", "impact": "High",
        "forecast": "", "previous": "", "actual": "",
    }
    after_fallback = {
        "date": "2026-11-01T01:30:00-05:00",  # already EST -> 06:30 UTC
        "country": "USD", "title": "NFP After fallback", "impact": "High",
        "forecast": "", "previous": "", "actual": "",
    }
    feed = [before_fallback, after_fallback]
    monkeypatch.setattr(requests, "get", MagicMock(return_value=_make_response(feed)))

    rows = get_events_in_window(hours_back=24, hours_forward=36, now_utc=now)
    by_title = {r["event"]: r["time_utc"] for r in rows}
    assert by_title["NFP Before fallback"] == datetime(2026, 11, 1, 4, 30, tzinfo=timezone.utc)
    assert by_title["NFP After fallback"] == datetime(2026, 11, 1, 6, 30, tzinfo=timezone.utc)


def test_pending_actual_triggers_one_rate_limited_early_refresh(monkeypatch):
    now = datetime(2026, 10, 29, 12, 0, tzinfo=timezone.utc)
    # Released 30 minutes ago, actual still empty -> pending.
    feed = [_item(now - timedelta(minutes=30), title="NFP")]
    get_mock = MagicMock(return_value=_make_response(feed))
    monkeypatch.setattr(requests, "get", get_mock)

    get_events_in_window(hours_back=24, hours_forward=36, now_utc=now)
    # Cache miss (1) + pending-actual forced refetch (2).
    assert get_mock.call_count == 2

    # Immediately calling again must NOT force a third fetch (rate limit).
    get_events_in_window(hours_back=24, hours_forward=36, now_utc=now)
    assert get_mock.call_count == 2


def test_no_pending_actual_does_not_force_refresh(monkeypatch):
    now = datetime(2026, 10, 29, 12, 0, tzinfo=timezone.utc)
    feed = [_item(now - timedelta(hours=2), title="Old news, has actual", actual="1.5")]
    get_mock = MagicMock(return_value=_make_response(feed))
    monkeypatch.setattr(requests, "get", get_mock)

    get_events_in_window(hours_back=24, hours_forward=36, now_utc=now)
    assert get_mock.call_count == 1


def test_window_uses_our_own_star_rating_not_forexfactory_impact(monkeypatch):
    """Weekly jobless claims is tagged "High" on ForexFactory even though
    it's ⭐ (not shown) by our own rating; NFP is our ⭐⭐⭐ regardless of
    whatever impact tag the feed happens to give it."""
    now = datetime(2026, 10, 29, 12, 0, tzinfo=timezone.utc)
    feed = [
        _item(now + timedelta(hours=1), title="Initial Jobless Claims", impact="High"),   # excluded: our ⭐
        _item(now + timedelta(hours=1), title="NFP", impact="Medium"),                     # included: our ⭐⭐⭐
        _item(now + timedelta(hours=1), title="Advance GDP q/q", impact="Medium"),         # included: our ⭐⭐
        _item(now + timedelta(hours=1), title="ADP Employment Change", impact="High"),     # excluded: our ⭐
    ]
    monkeypatch.setattr(requests, "get", MagicMock(return_value=_make_response(feed)))

    rows = get_events_in_window(hours_back=24, hours_forward=36, now_utc=now)
    titles = {r["event"] for r in rows}
    assert titles == {"NFP", "Advance GDP q/q"}
    stars_by_title = {r["event"]: r["stars"] for r in rows}
    assert stars_by_title == {"NFP": 3, "Advance GDP q/q": 2}
