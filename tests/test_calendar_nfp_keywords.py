"""Bug 2: ForexFactory names NFP "Non-Farm Employment Change"; it fell to
⭐ / unknown / no combo and vanished from the calendar block."""
from __future__ import annotations

from datetime import datetime, timezone
from unittest.mock import MagicMock

import pytest

import app.market_analysis as ma
from app.calendar_actuals import extract_actual_from_news, filter_candidate_news
from app.calendar_engine import _apply_star_usd_filter
from app.calendar_impact import classify_event, combo_is_main, combo_key, event_star_level

NFP = "Non-Farm Employment Change"
ADP = "ADP Non-Farm Employment Change"


@pytest.mark.parametrize("title", [NFP, "Nonfarm Payrolls", "Non-Farm Payrolls"])
def test_nfp_titles_are_three_star_employment_main(title):
    assert event_star_level(title) == 3
    assert classify_event(title) == "higher_bad"
    assert combo_key(title) == "employment"
    assert combo_is_main("employment", title) is True


def test_ff_nfp_title_gets_gold_explanation():
    from app.calendar_engine import explain_gold_impact
    assert explain_gold_impact(NFP, "USD") is not None


def test_adp_is_not_employment_combo_nor_main():
    assert combo_key(ADP) is None
    assert combo_is_main("employment", ADP) is False
    assert classify_event(ADP) == "higher_bad"
    assert event_star_level(ADP) == 1  # own tier (as before), not NFP's ⭐⭐⭐


def test_nonfarm_productivity_is_not_nfp():
    title = "Prelim Nonfarm Productivity q/q"
    assert combo_key(title) is None
    assert event_star_level(title) < 3


def _raw(title, forecast, previous):
    t = datetime(2026, 11, 6, 13, 30, tzinfo=timezone.utc)  # 18:30 at GMT+5
    return {"time": "18:30", "time_utc": t, "country": "США", "currency": "USD", "event": title,
            "importance": "High", "forecast": forecast, "previous": previous, "actual": ""}


def test_employment_combo_row_shows_nfp_numbers(monkeypatch):
    raw = [
        _raw(NFP, "63K", "29K"),
        _raw("Unemployment Rate", "4.2%", "4.2%"),
        _raw("Average Hourly Earnings m/m", "0.3%", "0.1%"),
    ]
    rows = _apply_star_usd_filter(raw)
    assert len(rows) == 3  # NFP is no longer filtered out as ⭐
    monkeypatch.setattr(ma, "get_current_week_events", MagicMock(return_value=(rows, True)))
    now = datetime(2026, 11, 6, 10, 0, tzinfo=timezone.utc)
    events = ma.build_calendar_impact_block(db=None, m15_frame=None, h1_frame=None, now_utc=now)["events"]
    assert len(events) == 1
    assert NFP in events[0]["title"]
    assert events[0]["forecast"] == "63K"
    assert events[0]["previous"] == "29K"


FXSTREET_NFP = {"title": "United States Nonfarm Payrolls rose by 165K in October, above expectations (59K)",
                "source": "FXStreet"}


def test_actual_extracted_from_fxstreet_nonfarm_headline():
    found = extract_actual_from_news(NFP, "USD", "63K", "29K", [FXSTREET_NFP])
    assert found is not None
    assert found["actual"] == "165K"


def test_nfp_ignores_adp_headline_and_adp_ignores_nfp_headline():
    adp_news = {"title": "US ADP private payrolls rose by 42K in October vs. 30K expected", "source": "FXStreet"}
    assert filter_candidate_news(NFP, "USD", [adp_news]) == []
    assert filter_candidate_news(ADP, "USD", [FXSTREET_NFP]) == []
    assert filter_candidate_news(ADP, "USD", [adp_news]) == [adp_news]
