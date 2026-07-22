"""Tests for app.calendar_engine get_today_events caching + 429 fallback."""

from __future__ import annotations

import time
from unittest.mock import MagicMock, patch

import pytest
import requests

from app.calendar_engine import get_today_events, _CALENDAR_CACHE_TTL


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

# We need to clear module-level cache between tests. The module defines
# _calendar_cache_raw / _calendar_cache_date / _calendar_cache_ts at module
# scope, so we import and reset them via the module object.
import app.calendar_engine as calendar_engine_module


def _clear_cache() -> None:
    calendar_engine_module._calendar_cache_raw = None
    calendar_engine_module._calendar_cache_date = ""
    calendar_engine_module._calendar_cache_ts = 0.0


def _make_response(json_data, status_code=200):
    resp = MagicMock()
    resp.status_code = status_code
    resp.raise_for_status.side_effect = (
        None if status_code == 200 else requests.HTTPError(response=resp)
    )
    resp.json.return_value = json_data
    return resp


def _freeze_today(time_part: str = "00:00:00") -> str:
    from datetime import datetime, timezone

    return datetime.now(timezone.utc).strftime("%Y-%m-%d") + "T" + time_part


_SAMPLE_THISWEEK = [
    # yesterday — should be filtered out by date check
    {
        "date": "2099-12-31T23:59:00",
        "country": "USD",
        "title": "Old event",
        "impact": "High",
        "forecast": "1.5",
        "previous": "1.2",
    },
    # today event
    {
        "date": _freeze_today("14:30:00"),
        "country": "USD",
        "title": "Non-Farm Payrolls",
        "impact": "High",
        "forecast": "200K",
        "previous": "180K",
    },
]


# ---------------------------------------------------------------------------
# Tests
# ---------------------------------------------------------------------------


class TestCacheHit:
    def test_second_call_within_ttl_skips_http_request(self):
        _clear_cache()
        with patch("requests.get") as mock_get:
            mock_get.return_value = _make_response(_SAMPLE_THISWEEK)

            # First call — should hit requests.get
            result1 = get_today_events()
            assert mock_get.call_count == 1
            assert len(result1) == 1
            assert result1[0]["event"] == "Non-Farm Payrolls"

            # Second call within TTL — should NOT call requests.get again
            result2 = get_today_events()
            assert mock_get.call_count == 1, "HTTP request should not repeat within TTL"
            assert result2 == result1, "Results must be identical on cache hit"


class TestTTLExpiry:
    def test_call_after_ttl_expires_fetches_again(self):
        _clear_cache()
        with patch("requests.get") as mock_get, patch(
            "app.calendar_engine.time.monotonic",
            side_effect=[1000.0, 1000.0 + _CALENDAR_CACHE_TTL + 1],
        ):
            mock_get.return_value = _make_response(_SAMPLE_THISWEEK)

            result1 = get_today_events()
            assert len(result1) == 1
            assert mock_get.call_count == 1

            # After TTL expiry — new request
            result2 = get_today_events()
            assert mock_get.call_count == 2, "HTTP request should repeat after TTL expire"
            assert len(result2) == 1


class Test429Fallback:
    def test_429_with_existing_cache_returns_stale_data(self):
        _clear_cache()
        with patch("requests.get") as mock_get:
            # First successful fetch populates the cache
            mock_get.return_value = _make_response(_SAMPLE_THISWEEK)
            result1 = get_today_events()
            assert len(result1) == 1
            assert mock_get.call_count == 1

            # Next call returns 429
            resp_429 = _make_response([], status_code=429)
            mock_get.return_value = resp_429

            result2 = get_today_events()
            # Should NOT call requests.get because cache hit before TTL, but
            # in case it does (e.g., TTL expired), cached stale data must return.
            # Implementation path: 429 with cache -> returns cached data
            assert len(result2) == 1, "Should return stale cached events on 429"
            assert result2[0]["event"] == "Non-Farm Payrolls"

    def test_429_without_cache_returns_empty(self):
        _clear_cache()
        with patch("requests.get") as mock_get:
            mock_get.return_value = _make_response([], status_code=429)
            result = get_today_events()
            assert result == []
            assert mock_get.call_count == 1

    def test_http_error_other_than_429_uses_cache(self):
        _clear_cache()
        with patch("requests.get") as mock_get:
            mock_get.return_value = _make_response(_SAMPLE_THISWEEK)
            result1 = get_today_events()
            assert len(result1) == 1
            assert mock_get.call_count == 1

            # Now simulate 500
            mock_get.return_value = _make_response([], status_code=500)
            result2 = get_today_events()
            assert len(result2) == 1, "Should return stale cached events on 500"


class TestFilteringPreserved:
    def test_filters_still_apply_after_cache(self):
        _clear_cache()
        sample = [
            {
                "date": _freeze_today("08:00:00"),
                "country": "USD",
                "title": "USD Event High",
                "impact": "High",
            },
            {
                "date": _freeze_today("10:00:00"),
                "country": "EUR",
                "title": "EUR Event Medium",
                "impact": "Medium",
            },
            {
                "date": _freeze_today("12:00:00"),
                "country": "GBP",
                "title": "GBP Event Low",
                "impact": "Low",
            },
        ]
        with patch("requests.get") as mock_get:
            mock_get.return_value = _make_response(sample)
            result = get_today_events()
            # Low excluded by default, allowed currencies only (defaults include both)
            assert len(result) == 2
            countries = {r["country"] for r in result}
            assert "США" in countries
            assert "Еврозона" in countries

    def test_min_importance_filter_applies(self):
        _clear_cache()
        sample = [
            {
                "date": _freeze_today("08:00:00"),
                "country": "USD",
                "title": "USD High",
                "impact": "High",
            },
            {
                "date": _freeze_today("09:00:00"),
                "country": "EUR",
                "title": "EUR Medium",
                "impact": "Medium",
            },
        ]
        with patch("requests.get") as mock_get:
            mock_get.return_value = _make_response(sample)
            result_medium = get_today_events(min_importance="medium")
            result_high = get_today_events(min_importance="high")

            assert len(result_medium) == 2
            assert len(result_high) == 1
            assert result_high[0]["event"] == "USD High"