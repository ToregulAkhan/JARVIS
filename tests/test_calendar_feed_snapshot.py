"""On-disk fallback for the ForexFactory feed (app.calendar_engine): when a
fetch fails and there's no in-memory cache, serve the last successfully
fetched feed from a dedicated snapshot file (never any other data/ file)."""
from __future__ import annotations

from unittest.mock import MagicMock

import pytest
import requests

import app.calendar_engine as calendar_engine_module
from app.calendar_engine import _fetch_calendar_raw, calendar_feed_status


def _reset_module_state():
    calendar_engine_module._calendar_cache_raw = None
    calendar_engine_module._calendar_cache_date = ""
    calendar_engine_module._calendar_cache_ts = 0.0
    calendar_engine_module._calendar_snapshot_stale = False
    calendar_engine_module._calendar_snapshot_as_of_utc = None


@pytest.fixture(autouse=True)
def _clean_state(tmp_path, monkeypatch):
    snapshot_path = tmp_path / "calendar_feed_snapshot.json"
    from app.config import settings
    monkeypatch.setattr(settings, "CALENDAR_FEED_SNAPSHOT_PATH", str(snapshot_path))
    _reset_module_state()
    yield
    _reset_module_state()


def _make_response(json_data, status_code=200):
    resp = MagicMock()
    resp.status_code = status_code
    resp.raise_for_status.side_effect = None if status_code == 200 else requests.HTTPError(response=resp)
    resp.json.return_value = json_data
    return resp


def test_successful_fetch_writes_snapshot_and_is_not_stale(monkeypatch):
    feed = [{"title": "NFP", "country": "USD", "impact": "High", "date": "2026-10-29T08:30:00-04:00"}]
    monkeypatch.setattr(requests, "get", MagicMock(return_value=_make_response(feed)))

    data = _fetch_calendar_raw()
    assert data == feed
    assert calendar_feed_status() == {"stale": False, "as_of_utc": None}

    from app.config import settings
    import json
    saved = json.loads(open(settings.CALENDAR_FEED_SNAPSHOT_PATH, encoding="utf-8").read())
    assert saved["data"] == feed
    assert saved["fetched_at_utc"]


def test_failure_with_no_cache_falls_back_to_snapshot(monkeypatch):
    feed = [{"title": "NFP", "country": "USD", "impact": "High", "date": "2026-10-29T08:30:00-04:00"}]
    get_mock = MagicMock(side_effect=[_make_response(feed), _make_response(None, status_code=429)])
    monkeypatch.setattr(requests, "get", get_mock)

    # First call succeeds and writes the snapshot.
    data = _fetch_calendar_raw()
    assert data == feed

    # Second call: force a cache miss (new "day") and a 429 -> must serve the snapshot, flagged stale.
    _reset_module_state_but_keep_snapshot = None  # noop, keeps linter calm
    calendar_engine_module._calendar_cache_raw = None
    calendar_engine_module._calendar_cache_date = ""
    result = _fetch_calendar_raw()
    assert result == feed
    status = calendar_feed_status()
    assert status["stale"] is True
    assert status["as_of_utc"]


def test_failure_with_no_cache_and_no_snapshot_returns_empty_not_stale(monkeypatch):
    monkeypatch.setattr(requests, "get", MagicMock(return_value=_make_response(None, status_code=429)))

    result = _fetch_calendar_raw()
    assert result == []
    assert calendar_feed_status() == {"stale": False, "as_of_utc": None}


def test_successful_refetch_after_stale_clears_the_stale_flag(monkeypatch):
    feed_v1 = [{"title": "v1"}]
    feed_v2 = [{"title": "v2"}]
    get_mock = MagicMock(side_effect=[
        _make_response(feed_v1), _make_response(None, status_code=429), _make_response(feed_v2),
    ])
    monkeypatch.setattr(requests, "get", get_mock)

    _fetch_calendar_raw()  # writes snapshot v1
    calendar_engine_module._calendar_cache_raw = None
    calendar_engine_module._calendar_cache_date = ""
    _fetch_calendar_raw()  # 429, falls back to snapshot v1, stale=True
    assert calendar_feed_status()["stale"] is True

    calendar_engine_module._calendar_cache_raw = None
    calendar_engine_module._calendar_cache_date = ""
    result = _fetch_calendar_raw()  # succeeds again
    assert result == feed_v2
    assert calendar_feed_status() == {"stale": False, "as_of_utc": None}


def test_snapshot_file_is_its_own_dedicated_path(monkeypatch, tmp_path):
    """Must never touch any OTHER file under data/ — only its own configured path."""
    from app.config import settings
    other_file = tmp_path / "some_other_data_file.json"
    other_file.write_text('{"untouched": true}', encoding="utf-8")

    feed = [{"title": "NFP"}]
    monkeypatch.setattr(requests, "get", MagicMock(return_value=_make_response(feed)))
    _fetch_calendar_raw()

    assert other_file.read_text(encoding="utf-8") == '{"untouched": true}'
    assert str(settings.CALENDAR_FEED_SNAPSHOT_PATH) != str(other_file)
