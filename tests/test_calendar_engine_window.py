"""Tests for app.calendar_engine.get_current_week_events: CURRENT Kazakhstan
calendar week only (Monday 00:00 - Sunday 23:59:59.999999 GMT+5), never the
previous week, USD-only + our own star rating, US DST transition, the
rate-limited early-refresh-on-pending-actual path, and the
feed_has_week_data signal."""
from __future__ import annotations

from datetime import datetime, timezone, timedelta
from unittest.mock import MagicMock

import pytest
import requests

import app.calendar_engine as calendar_engine_module
from app.calendar_engine import current_week_bounds, get_current_week_events

# The module's own "never refreshed yet" value, captured at import (before any test ran).
_INITIAL_WINDOW_REFRESH_TS = calendar_engine_module._window_force_refresh_ts


def _reset_module_state() -> None:
    calendar_engine_module._calendar_cache_raw = None
    calendar_engine_module._calendar_cache_date = ""
    calendar_engine_module._calendar_cache_ts = 0.0
    calendar_engine_module._window_force_refresh_ts = _INITIAL_WINDOW_REFRESH_TS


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


def _item(dt_utc: datetime, country="USD", title="NFP", impact="High", **kw):
    """Build a raw ForexFactory-shaped item whose UTC time_utc is `dt_utc`,
    emitted with a -04:00 (EDT) offset like the real feed."""
    local = dt_utc.astimezone(timezone(timedelta(hours=-4)))
    row = {"date": local.isoformat(), "country": country, "title": title, "impact": impact,
           "forecast": "1.0", "previous": "0.9", "actual": ""}
    row.update(kw)
    return row


# Reference week: Monday 2026-10-26 to Sunday 2026-11-01 (Kazakhstan/GMT+5).
# "now" = Thursday 2026-10-29 noon UTC, comfortably inside that week.
_NOW = datetime(2026, 10, 29, 12, 0, tzinfo=timezone.utc)
_WEEK_START_UTC = datetime(2026, 10, 25, 19, 0, tzinfo=timezone.utc)  # Mon 00:00 GMT+5
_WEEK_END_UTC = datetime(2026, 11, 1, 18, 59, 59, 999999, tzinfo=timezone.utc)  # Sun 23:59:59.999999 GMT+5


def test_current_week_bounds_match_kazakhstan_monday_to_sunday():
    monday_local, sunday_local = current_week_bounds(offset_hours=5, now_utc=_NOW)
    assert monday_local.isoformat() == "2026-10-26T00:00:00+05:00"
    assert sunday_local.isoformat() == "2026-11-01T23:59:59.999999+05:00"
    assert monday_local.astimezone(timezone.utc) == _WEEK_START_UTC
    assert sunday_local.astimezone(timezone.utc) == _WEEK_END_UTC


def test_week_includes_events_just_inside_both_boundaries(monkeypatch):
    feed = [
        _item(_WEEK_START_UTC + timedelta(minutes=1), title="NFP near Monday start"),
        _item(_WEEK_END_UTC - timedelta(minutes=1), title="NFP near Sunday end"),
    ]
    monkeypatch.setattr(requests, "get", MagicMock(return_value=_make_response(feed)))

    rows, feed_has_week_data = get_current_week_events(now_utc=_NOW)
    titles = {r["event"] for r in rows}
    assert titles == {"NFP near Monday start", "NFP near Sunday end"}
    assert feed_has_week_data is True


def test_previous_week_is_never_included_even_if_in_feed(monkeypatch):
    """Sunday 23:59 GMT+5 of the PREVIOUS week (one minute before this
    week's Monday starts) must never leak in, regardless of how
    ForexFactory's own "thisweek" feed buckets days."""
    feed = [
        _item(_WEEK_START_UTC - timedelta(minutes=1), title="NFP last week sunday 23:59"),
        _item(_WEEK_START_UTC - timedelta(days=3), title="NFP last week friday"),
    ]
    monkeypatch.setattr(requests, "get", MagicMock(return_value=_make_response(feed)))

    rows, _ = get_current_week_events(now_utc=_NOW)
    assert rows == []


def test_next_week_is_never_included(monkeypatch):
    feed = [_item(_WEEK_END_UTC + timedelta(minutes=1), title="NFP next monday")]
    monkeypatch.setattr(requests, "get", MagicMock(return_value=_make_response(feed)))

    rows, _ = get_current_week_events(now_utc=_NOW)
    assert rows == []


def test_week_is_usd_only_and_uses_our_own_star_rating(monkeypatch):
    """Weekly jobless claims is tagged "High" on ForexFactory even though
    it's ⭐ (not shown) by our own rating; NFP is our ⭐⭐⭐ regardless of
    the feed's own impact tag; non-USD currencies are excluded outright."""
    mid_week = _NOW
    feed = [
        _item(mid_week, title="Initial Jobless Claims", impact="High"),   # excluded: our ⭐
        _item(mid_week, title="NFP", impact="Medium"),                     # included: our ⭐⭐⭐
        _item(mid_week, title="Advance GDP q/q", impact="Medium"),         # included: our ⭐⭐
        _item(mid_week, title="ADP Employment Change", impact="High"),     # excluded: our ⭐
        _item(mid_week, country="EUR", title="ECB Interest Rate Decision", impact="High"),  # excluded: not USD
    ]
    monkeypatch.setattr(requests, "get", MagicMock(return_value=_make_response(feed)))

    rows, _ = get_current_week_events(now_utc=_NOW)
    titles = {r["event"] for r in rows}
    assert titles == {"NFP", "Advance GDP q/q"}
    stars_by_title = {r["event"]: r["stars"] for r in rows}
    assert stars_by_title == {"NFP": 3, "Advance GDP q/q": 2}


def test_week_uses_kazakhstan_local_time_for_display(monkeypatch):
    feed = [_item(_NOW + timedelta(hours=2), title="NFP")]  # 14:00 UTC -> 19:00 GMT+5
    monkeypatch.setattr(requests, "get", MagicMock(return_value=_make_response(feed)))

    rows, _ = get_current_week_events(offset_hours=5, now_utc=_NOW)
    assert rows[0]["time"] == "19:00"


def test_week_unaffected_by_us_dst_fallback_on_nov_1(monkeypatch):
    """2026-11-01 02:00 America/New_York is when EDT (-04:00) falls back to
    EST (-05:00) — both still inside this test's reference week. Two
    events straddling that transition, both emitted with their OWN
    correct fixed offset (as the real feed does), must still land in the
    right absolute-UTC window."""
    before_fallback = {
        "date": "2026-11-01T00:30:00-04:00",  # still EDT -> 04:30 UTC, Sun 09:30 GMT+5
        "country": "USD", "title": "NFP Before fallback", "impact": "High",
        "forecast": "", "previous": "", "actual": "",
    }
    after_fallback = {
        "date": "2026-11-01T01:30:00-05:00",  # already EST -> 06:30 UTC, Sun 11:30 GMT+5
        "country": "USD", "title": "NFP After fallback", "impact": "High",
        "forecast": "", "previous": "", "actual": "",
    }
    feed = [before_fallback, after_fallback]
    monkeypatch.setattr(requests, "get", MagicMock(return_value=_make_response(feed)))

    rows, _ = get_current_week_events(now_utc=_NOW)
    by_title = {r["event"]: r["time_utc"] for r in rows}
    assert by_title["NFP Before fallback"] == datetime(2026, 11, 1, 4, 30, tzinfo=timezone.utc)
    assert by_title["NFP After fallback"] == datetime(2026, 11, 1, 6, 30, tzinfo=timezone.utc)


def test_pending_actual_triggers_one_rate_limited_early_refresh(monkeypatch):
    # Released 30 minutes ago, actual still empty -> pending.
    feed = [_item(_NOW - timedelta(minutes=30), title="NFP")]
    get_mock = MagicMock(return_value=_make_response(feed))
    monkeypatch.setattr(requests, "get", get_mock)

    get_current_week_events(now_utc=_NOW)
    # Cache miss (1) + pending-actual forced refetch (2).
    assert get_mock.call_count == 2

    # Immediately calling again must NOT force a third fetch (rate limit).
    get_current_week_events(now_utc=_NOW)
    assert get_mock.call_count == 2


def test_early_refresh_works_right_after_os_boot(monkeypatch):
    """time.monotonic() counts from OS boot: 60s after switching the PC on,
    the very first early refresh must still be allowed."""
    monkeypatch.setattr(calendar_engine_module.time, "monotonic", lambda: 60.0)
    test_pending_actual_triggers_one_rate_limited_early_refresh(monkeypatch)


def test_no_pending_actual_does_not_force_refresh(monkeypatch):
    feed = [_item(_NOW - timedelta(hours=2), title="NFP", actual="200K")]
    get_mock = MagicMock(return_value=_make_response(feed))
    monkeypatch.setattr(requests, "get", get_mock)

    get_current_week_events(now_utc=_NOW)
    assert get_mock.call_count == 1


def test_feed_has_week_data_false_when_feed_has_nothing_for_this_week(monkeypatch):
    """Even a non-star, non-USD event counts as "the feed has this week
    loaded" — distinguishing "nothing important this week" from "the feed
    doesn't cover this week at all"."""
    feed = [_item(_WEEK_START_UTC - timedelta(days=7), title="NFP (entirely different week)")]
    monkeypatch.setattr(requests, "get", MagicMock(return_value=_make_response(feed)))

    rows, feed_has_week_data = get_current_week_events(now_utc=_NOW)
    assert rows == []
    assert feed_has_week_data is False


def test_feed_has_week_data_true_even_for_non_star_events(monkeypatch):
    # Medium impact (not Low — Low is filtered out upstream regardless of
    # week) but ⭐-only by our own rating, so it's a non-empty raw fetch
    # that still yields zero IMPORTANT rows.
    feed = [_item(_NOW, title="Some Totally Unimportant Indicator", impact="Medium")]
    monkeypatch.setattr(requests, "get", MagicMock(return_value=_make_response(feed)))

    rows, feed_has_week_data = get_current_week_events(now_utc=_NOW)
    assert rows == []
    assert feed_has_week_data is True
