"""Tests for app.calendar_engine get_today_events caching + 429 fallback + tz conversion."""

from __future__ import annotations

import time
from datetime import datetime, timezone, timedelta
from unittest.mock import MagicMock, patch

import pytest
import requests

from app.calendar_engine import (
    get_today_events,
    _to_local_time,
    _CALENDAR_CACHE_TTL,
    explain_gold_impact,
)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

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


def _today_ny() -> str:
    """Date for daytime NY feed samples that must land on today in GMT+5."""
    target_tz = timezone(timedelta(hours=5))
    today = datetime.now(target_tz).strftime("%Y-%m-%d")
    return today


# Realistic feed items — all use -04:00 (EDT) matching the real ForexFactory feed.
_SAMPLE_THISWEEK = [
    # yesterday (in NY) — should be filtered out
    {
        "date": "2099-12-31T23:59:00-04:00",
        "country": "USD",
        "title": "Old event",
        "impact": "High",
        "forecast": "1.5",
        "previous": "1.2",
    },
    # today event
    {
        "date": _today_ny() + "T14:30:00-04:00",
        "country": "USD",
        "title": "Non-Farm Payrolls",
        "impact": "High",
        "forecast": "200K",
        "previous": "180K",
    },
    # today event with EUR currency
    {
        "date": _today_ny() + "T10:00:00-04:00",
        "country": "EUR",
        "title": "EUR Medium Event",
        "impact": "Medium",
        "forecast": "",
        "previous": "",
    },
    # today event Low impact — should be excluded by default
    {
        "date": _today_ny() + "T08:00:00-04:00",
        "country": "GBP",
        "title": "GBP Low Event",
        "impact": "Low",
        "forecast": "",
        "previous": "",
    },
]


# ---------------------------------------------------------------------------
# Timezone conversion tests (5 sample pairs from the real feed)
# ---------------------------------------------------------------------------

TZ_CONVERSION_SAMPLES = [
    ("2026-07-22T15:00:00-04:00", 5, "2026-07-23", "00:00",
     "President Trump Speaks — crosses midnight (Jul 22 NY -> Jul 23 GMT+5)"),
    ("2026-07-22T21:30:00-04:00", 5, "2026-07-23", "06:30",
     "AUD Employment Change — crosses midnight"),
    ("2026-07-23T08:15:00-04:00", 5, "2026-07-23", "17:15",
     "EUR Main Refinancing Rate — same day"),
    ("2026-07-23T08:30:00-04:00", 5, "2026-07-23", "17:30",
     "USD Unemployment Claims — same day"),
    ("2026-07-23T08:45:00-04:00", 5, "2026-07-23", "17:45",
     "EUR ECB Press Conference — same day"),
]


class TestTimezoneConversion:
    def test_to_local_time_all_samples(self):
        """Verify that _to_local_time converts correctly for all 5 sample pairs."""
        for iso_str, offset, _, expected_time, label in TZ_CONVERSION_SAMPLES:
            result = _to_local_time(iso_str, offset)
            assert result == expected_time, (
                f"FAIL: {label}\n  input: {iso_str}\n"
                f"  offset: +{offset}\n  expected: {expected_time}\n  got: {result}"
            )

    def test_local_date_changes_at_midnight(self):
        """Events that cross midnight (feed date Jul 22 -> local date Jul 23)."""
        from app.calendar_engine import _to_local_time
        for iso_str, offset, expected_date, _, label in TZ_CONVERSION_SAMPLES:
            if expected_date == "2026-07-23":
                dt = datetime.fromisoformat(iso_str)
                target_tz = timezone(timedelta(hours=offset))
                local_dt = dt.astimezone(target_tz)
                local_date = local_dt.strftime("%Y-%m-%d")
                assert local_date == "2026-07-23", (
                    f"FAIL: {label}\n  input: {iso_str}\n"
                    f"  expected local date: 2026-07-23\n  got: {local_date}"
                )

    def test_midnight_crossing_included_in_today(self):
        """Verify that the feed's 2026-07-22 15:00 ET becomes local 2026-07-23
        and would be included when today_local is 2026-07-23."""
        target_tz = timezone(timedelta(hours=5))
        local_now = datetime(2026, 7, 23, 12, 0, 0, tzinfo=target_tz)
        with patch("app.calendar_engine.datetime") as mock_dt:
            # Make datetime.now(target_tz) return our fixed local time
            def mock_now(tz=None):
                if tz == target_tz:
                    return local_now
                return datetime.now(tz)
            mock_dt.now = mock_now
            mock_dt.fromisoformat = datetime.fromisoformat

            # Mock the feed response to return only the President Trump Speaks event
            event_data = [
                {"date": "2026-07-22T15:00:00-04:00", "country": "USD",
                 "title": "President Trump Speaks", "impact": "High",
                 "forecast": "", "previous": ""},
            ]
            _clear_cache()
            with patch("requests.get") as mock_get:
                mock_get.return_value = _make_response(event_data)
                # today_utc must = cache_date — must patch time.monotonic too for cache miss
                with patch("app.calendar_engine.time.monotonic", return_value=1000.0):
                    results = get_today_events(offset_hours=5)
                    assert len(results) == 1, (
                        f"Expected 1 event for local 2026-07-23, got {len(results)}"
                    )
                    assert results[0]["time"] == "00:00"
                    assert results[0]["event"] == "President Trump Speaks"

    def test_time_utc_field_is_the_real_utc_instant_not_gmt5_relabeled(self):
        """"time_utc" must be the event's actual UTC instant — NOT the
        GMT+5 display clock re-stamped as if it were UTC (the bug: a
        countdown built from "time" by re-stamping it onto UTC silently
        added +5h to every delta)."""
        target_tz = timezone(timedelta(hours=5))
        local_now = datetime(2026, 10, 28, 16, 34, 0, tzinfo=target_tz)
        with patch("app.calendar_engine.datetime") as mock_dt:
            def mock_now(tz=None):
                return local_now if tz == target_tz else datetime.now(tz)
            mock_dt.now = mock_now
            mock_dt.fromisoformat = datetime.fromisoformat

            event_data = [
                {"date": "2026-10-28T14:00:00-04:00", "country": "USD",
                 "title": "Federal Funds Rate", "impact": "High", "forecast": "", "previous": ""},
            ]
            _clear_cache()
            with patch("requests.get") as mock_get:
                mock_get.return_value = _make_response(event_data)
                with patch("app.calendar_engine.time.monotonic", return_value=3000.0):
                    results = get_today_events(offset_hours=5)

        assert len(results) == 1
        assert results[0]["time"] == "23:00"  # GMT+5 display clock
        assert results[0]["time_utc"] == datetime(2026, 10, 28, 18, 0, 0, tzinfo=timezone.utc)

    def test_time_utc_correct_before_us_dst_fallback(self):
        """DST ends in the US on 2026-11-01 (EDT -04:00 -> EST -05:00).
        Before the switch, the feed's NY offset is still -04:00 — the
        UTC conversion must use that, not a stale assumption."""
        target_tz = timezone(timedelta(hours=5))
        local_now = datetime(2026, 10, 31, 12, 0, 0, tzinfo=target_tz)
        with patch("app.calendar_engine.datetime") as mock_dt:
            def mock_now(tz=None):
                return local_now if tz == target_tz else datetime.now(tz)
            mock_dt.now = mock_now
            mock_dt.fromisoformat = datetime.fromisoformat

            event_data = [
                {"date": "2026-10-31T14:00:00-04:00", "country": "USD",
                 "title": "Federal Funds Rate", "impact": "High", "forecast": "", "previous": ""},
            ]
            _clear_cache()
            with patch("requests.get") as mock_get:
                mock_get.return_value = _make_response(event_data)
                with patch("app.calendar_engine.time.monotonic", return_value=4000.0):
                    results = get_today_events(offset_hours=5)

        assert len(results) == 1
        assert results[0]["time_utc"] == datetime(2026, 10, 31, 18, 0, 0, tzinfo=timezone.utc)

    def test_time_utc_correct_after_us_dst_fallback(self):
        """After 2026-11-01, the feed's NY offset becomes -05:00 (EST) —
        the same wall-clock hour now maps to a DIFFERENT UTC instant than
        it would have under EDT; the conversion must follow the feed's
        own offset, not a hardcoded one."""
        target_tz = timezone(timedelta(hours=5))
        local_now = datetime(2026, 11, 2, 12, 0, 0, tzinfo=target_tz)
        with patch("app.calendar_engine.datetime") as mock_dt:
            def mock_now(tz=None):
                return local_now if tz == target_tz else datetime.now(tz)
            mock_dt.now = mock_now
            mock_dt.fromisoformat = datetime.fromisoformat

            event_data = [
                {"date": "2026-11-02T13:00:00-05:00", "country": "USD",
                 "title": "Federal Funds Rate", "impact": "High", "forecast": "", "previous": ""},
            ]
            _clear_cache()
            with patch("requests.get") as mock_get:
                mock_get.return_value = _make_response(event_data)
                with patch("app.calendar_engine.time.monotonic", return_value=5000.0):
                    results = get_today_events(offset_hours=5)

        assert len(results) == 1
        assert results[0]["time_utc"] == datetime(2026, 11, 2, 18, 0, 0, tzinfo=timezone.utc)


# ---------------------------------------------------------------------------
# Cache tests
# ---------------------------------------------------------------------------


class TestCacheHit:
    def test_second_call_within_ttl_skips_http_request(self):
        _clear_cache()
        with patch("requests.get") as mock_get:
            mock_get.return_value = _make_response(_SAMPLE_THISWEEK)

            result1 = get_today_events()
            assert mock_get.call_count == 1
            assert len(result1) == 2
            events_found = {r["event"] for r in result1}
            assert "Non-Farm Payrolls" in events_found
            assert "EUR Medium Event" in events_found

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
            assert len(result1) == 2
            assert mock_get.call_count == 1

            result2 = get_today_events()
            assert mock_get.call_count == 2, "HTTP request should repeat after TTL expire"
            assert len(result2) == 2


class Test429Fallback:
    def test_429_with_existing_cache_returns_stale_data(self):
        _clear_cache()
        with patch("requests.get") as mock_get:
            mock_get.return_value = _make_response(_SAMPLE_THISWEEK)
            result1 = get_today_events()
            assert len(result1) == 2
            assert mock_get.call_count == 1

            resp_429 = _make_response([], status_code=429)
            mock_get.return_value = resp_429

            result2 = get_today_events()
            assert len(result2) == 2, "Should return stale cached events on 429"
            assert result2[0]["event"] == "Non-Farm Payrolls"

    def test_429_without_cache_returns_empty(self, tmp_path, monkeypatch):
        # No on-disk snapshot fallback either (see test_calendar_feed_snapshot.py
        # for that path) — point it at an empty tmp dir so a real leftover
        # snapshot file on this machine can never leak into this assertion.
        from app.config import settings
        monkeypatch.setattr(settings, "CALENDAR_FEED_SNAPSHOT_PATH", str(tmp_path / "no_snapshot_here.json"))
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
            assert len(result1) == 2
            assert mock_get.call_count == 1

            mock_get.return_value = _make_response([], status_code=500)
            result2 = get_today_events()
            assert len(result2) == 2, "Should return stale cached events on 500"


class TestFilteringPreserved:
    def test_filters_still_apply_after_cache(self):
        _clear_cache()
        today_ny = _today_ny()
        sample = [
            {"date": today_ny + "T08:00:00-04:00", "country": "USD",
             "title": "USD Event High", "impact": "High"},
            {"date": today_ny + "T10:00:00-04:00", "country": "EUR",
             "title": "EUR Event Medium", "impact": "Medium"},
            {"date": today_ny + "T12:00:00-04:00", "country": "GBP",
             "title": "GBP Event Low", "impact": "Low"},
        ]
        with patch("requests.get") as mock_get:
            mock_get.return_value = _make_response(sample)
            result = get_today_events(offset_hours=5)
            # Low excluded, allowed currencies include USD, EUR, GBP
            assert len(result) == 2
            countries = {r["country"] for r in result}
            assert "США" in countries
            assert "Еврозона" in countries

    def test_min_importance_filter_applies(self):
        _clear_cache()
        today_ny = _today_ny()
        sample = [
            {"date": today_ny + "T08:00:00-04:00", "country": "USD",
             "title": "USD High", "impact": "High"},
            {"date": today_ny + "T09:00:00-04:00", "country": "EUR",
             "title": "EUR Medium", "impact": "Medium"},
        ]
        with patch("requests.get") as mock_get:
            mock_get.return_value = _make_response(sample)
            result_medium = get_today_events(min_importance="medium", offset_hours=5)
            result_high = get_today_events(min_importance="high", offset_hours=5)

            assert len(result_medium) == 2
            assert len(result_high) == 1
            assert result_high[0]["event"] == "USD High"


class TestTimezoneFiltering:
    def test_event_crossing_midnight_included(self):
        """A feed event on 'yesterday' ET that becomes 'today' in GMT+5 should be included."""
        _clear_cache()
        # Simulate: now in GMT+5 is 2026-07-23, feed has 2026-07-22 15:00 ET
        # which becomes 2026-07-23 00:00 GMT+5 — so it IS today locally.
        target_tz = timezone(timedelta(hours=5))
        local_now = datetime(2026, 7, 23, 10, 0, 0, tzinfo=target_tz)

        with patch("app.calendar_engine.datetime") as mock_dt:
            def mock_now(tz=None):
                if tz == target_tz:
                    return local_now
                return datetime.now(tz)
            mock_dt.now = staticmethod(mock_now)
            mock_dt.fromisoformat = staticmethod(datetime.fromisoformat)

            event_data = [
                {"date": "2026-07-22T15:00:00-04:00", "country": "USD",
                 "title": "President Trump Speaks", "impact": "High",
                 "forecast": "", "previous": ""},
            ]
            with patch("requests.get") as mock_get, patch(
                "app.calendar_engine.time.monotonic", return_value=1000.0
            ):
                mock_get.return_value = _make_response(event_data)
                results = get_today_events(offset_hours=5)
                assert len(results) == 1, "Cross-midnight event should be included"


# ---------------------------------------------------------------------------
# Gold impact explanation tests (explain_gold_impact)
# ---------------------------------------------------------------------------


class TestExplainGoldImpact:
    """Tests for the static, rule-based explain_gold_impact() function."""

    def test_federal_funds_rate_usd_returns_explanation(self):
        result = explain_gold_impact("Federal Funds Rate", "USD")
        assert result is not None
        assert "ставк" in result.lower()

    def test_non_farm_payrolls_usd_returns_explanation(self):
        result = explain_gold_impact("Non-Farm Payrolls", "USD")
        assert result is not None
        assert "занят" in result.lower()

    def test_non_farm_payrolls_with_hyphen_variant(self):
        """Both 'Non-Farm' and 'Non Farm' spellings should match."""
        result1 = explain_gold_impact("Non-Farm Payrolls", "USD")
        result2 = explain_gold_impact("Non Farm Payrolls", "USD")
        assert result1 is not None
        assert result2 is not None

    def test_cpi_usd_returns_explanation(self):
        result = explain_gold_impact("Core CPI m/m", "USD")
        assert result is not None
        assert "инфляц" in result.lower()

    def test_fomc_usd_returns_explanation(self):
        result = explain_gold_impact("FOMC Statement", "USD")
        assert result is not None
        assert "фрс" in result.lower()

    def test_gdp_usd_returns_explanation(self):
        result = explain_gold_impact("Advance GDP", "USD")
        assert result is not None
        assert "ввп" in result.lower()

    def test_unemployment_claims_usd_returns_explanation(self):
        result = explain_gold_impact("Unemployment Claims", "USD")
        assert result is not None
        assert "безработ" in result.lower()

    def test_pce_price_index_usd_returns_explanation(self):
        result = explain_gold_impact("Core PCE Price Index m/m", "USD")
        assert result is not None
        assert "инфляц" in result.lower()

    def test_retail_sales_usd_returns_explanation(self):
        result = explain_gold_impact("Core Retail Sales m/m", "USD")
        assert result is not None
        assert "розничн" in result.lower()

    def test_ism_manufacturing_usd_returns_explanation(self):
        result = explain_gold_impact("ISM Manufacturing PMI", "USD")
        assert result is not None
        assert "промышлен" in result.lower()

    def test_ism_services_usd_returns_explanation(self):
        result = explain_gold_impact("ISM Services PMI", "USD")
        assert result is not None
        assert "услуг" in result.lower()

    def test_consumer_confidence_usd_returns_explanation(self):
        result = explain_gold_impact("Consumer Confidence", "USD")
        assert result is not None
        assert "потребитель" in result.lower()

    def test_ppi_usd_returns_explanation(self):
        result = explain_gold_impact("Core PPI m/m", "USD")
        assert result is not None
        assert "производител" in result.lower()

    def test_trimmed_mean_cpi_aud_returns_explanation(self):
        result = explain_gold_impact("Trimmed Mean CPI q/q", "AUD")
        assert result is not None
        assert "австрали" in result.lower()

    def test_irrelevant_event_returns_none(self):
        """A small regional index not in the rules should return None."""
        result = explain_gold_impact("ECB Economic Bulletin", "EUR")
        assert result is None

    def test_non_usd_currency_for_usd_rule_returns_none(self):
        """CPI is USD-only — a CPI event tagged EUR should not match."""
        result = explain_gold_impact("French Flash CPI m/m", "EUR")
        assert result is None

    def test_empty_title_returns_none(self):
        assert explain_gold_impact("", "USD") is None

    def test_none_title_returns_none(self):
        assert explain_gold_impact(None, "USD") is None

    def test_empty_currency_returns_none(self):
        """No currency → no match even if keyword matches."""
        assert explain_gold_impact("CPI", "") is None

    def test_case_insensitive_matching(self):
        """Keyword matching should be case-insensitive."""
        result = explain_gold_impact("FEDERAL FUNDS RATE", "USD")
        assert result is not None
        result_lower = explain_gold_impact("federal funds rate", "usd")
        assert result_lower is not None

    def test_specific_pattern_before_general(self):
        """'FOMC Statement' should match the specific rule, not the generic 'fomc' rule."""
        result = explain_gold_impact("FOMC Statement", "USD")
        assert result is not None
        # The specific FOMC Statement rule mentions "Заявление"
        assert "заявление" in result.lower()

    def test_fomc_press_conference_specific(self):
        """'FOMC Press Conference' should match its specific rule."""
        result = explain_gold_impact("FOMC Press Conference", "USD")
        assert result is not None
        assert "пресс-конференц" in result.lower()

    def test_generic_fomc_fallback(self):
        """A title with 'FOMC' but not matching a more specific rule should
        fall back to the generic 'fomc' rule."""
        result = explain_gold_impact("FOMC Minutes", "USD")
        assert result is not None
        # The generic FOMC rule mentions "Решения и комментарии"
        assert "решения" in result.lower()
