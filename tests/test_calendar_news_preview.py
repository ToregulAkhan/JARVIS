"""Section 4: news previews (no AI) under ⭐⭐⭐ events due within 48h.
Rules 3e (no preview -> no line) and 3f (conflicting previews)."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from unittest.mock import Mock

import pytest

import app.calendar_engine as ce
import app.market_analysis as ma
from app import ai_analyzer
from app.calendar_preview import news_preview_lines, preview_direction
from app.config import settings
from app.models import News

NOW = datetime(2026, 11, 12, 6, 0, tzinfo=timezone.utc)
NFP_AT = NOW + timedelta(hours=30)
FXS = "FXStreet Forex & Commodities News"
IL = "InvestingLive"


def _news(title, hours_before_now=5, source=FXS):
    return {"title": title, "source": source, "published_at": NOW - timedelta(hours=hours_before_now)}


def _lines(event, items, at=NFP_AT):
    return news_preview_lines(event, "USD", at, items, NOW)


# --- matching -----------------------------------------------------------------

def test_nfp_preview_is_shown_with_source():
    title = "US Nonfarm Payrolls expected to pick up in October"
    assert _lines("Non-Farm Employment Change", [_news(title)]) == [f"📰 Из новостей: «{title}» — FXStreet"]
    assert preview_direction(title) == "up"


@pytest.mark.parametrize("event,title", [
    ("Unemployment Rate", "Canada Unemployment Rate set to hold at 6.5%"),          # other country
    ("Unemployment Rate", "US Unemployment Rate seen at 4.2%, Canada's at 6.5%"),   # mentions another country
    ("Core PCE Price Index m/m", "Core PCE 3.1% YoY expected"),                      # y/y, no country
    ("Core PCE Price Index m/m", "US Core PCE seen at 3.1% YoY"),                    # y/y vs m/m
    ("CPI m/m", "US CPI expected to rise 3.0% annual rate"),                         # annual vs m/m
    ("CPI m/m", "US Core CPI seen rising 0.3% in October"),                          # core vs headline
    ("Core CPI m/m", "US CPI expected to accelerate in October"),                    # headline vs core
    ("Non-Farm Employment Change", "US ADP private payrolls expected to slow"),       # ADP != NFP
    ("Non-Farm Employment Change", "US Nonfarm Payrolls rose by 165K in October"),    # not a preview
])
def test_strict_matching_rejects(event, title):
    assert _lines(event, [_news(title)]) == []


def test_core_preview_matches_core_event():
    title = "US Core CPI seen rising 0.3% in October"
    assert _lines("Core CPI m/m", [_news(title)]) == [f"📰 Из новостей: «{title}» — FXStreet"]


def test_time_window_72h_before_and_strictly_before_release():
    title = "US Nonfarm Payrolls expected to pick up in October"
    too_old = {"title": title, "source": FXS, "published_at": NFP_AT - timedelta(hours=73)}
    after = {"title": title, "source": FXS, "published_at": NFP_AT + timedelta(minutes=1)}
    assert _lines("Non-Farm Employment Change", [too_old, after]) == []


# --- direction / display ----------------------------------------------------------

@pytest.mark.parametrize("title,direction", [
    ("US CPI expected to accelerate in October", "up"),
    ("US retail sales seen higher in October", "up"),
    ("US job growth expected to slow in October", "down"),
    ("US inflation set to cool further", "down"),
    ("US CPI preview: what to expect", None),                      # no direction words
    ("US payrolls seen rising while wage growth may ease", None),  # both directions
    ("Gold rises ahead of US CPI", None),                           # the move is about gold, not the data
])
def test_preview_direction(title, direction):
    assert preview_direction(title) == direction


def test_two_freshest_previews_shown():
    items = [_news("US Nonfarm Payrolls preview: what to expect", 30),
             _news("US Nonfarm Payrolls expected at 60K, consensus", 2, IL),
             _news("US Nonfarm Payrolls on tap: market awaits jobs data", 10)]
    assert _lines("Non-Farm Employment Change", items) == [
        "📰 Из новостей: «US Nonfarm Payrolls expected at 60K, consensus» — InvestingLive",
        "📰 Из новостей: «US Nonfarm Payrolls on tap: market awaits jobs data» — FXStreet",
    ]


def test_conflicting_previews_are_reported_not_resolved():
    items = [_news("US Nonfarm Payrolls expected to pick up in October", 3),
             _news("US Nonfarm Payrolls seen slowing sharply", 4, IL)]
    assert _lines("Non-Farm Employment Change", items) == [
        "📰 Из новостей: мнения расходятся — FXStreet ждёт роста, InvestingLive снижения. Направление не подтверждено"]


# --- inside the calendar block -------------------------------------------------------

def _ff(title, when, forecast="", previous=""):
    return {"title": title, "country": "USD", "date": when.isoformat(), "impact": "High",
            "forecast": forecast, "previous": previous, "actual": ""}


@pytest.fixture
def block(monkeypatch, db_session):
    monkeypatch.setattr(settings, "CALENDAR_ACTUALS_ENABLED", False)
    ai = Mock(side_effect=AssertionError("no AI for previews"))
    monkeypatch.setattr(ai_analyzer, "_call_completion", ai)

    def build(feed, headlines=()):
        for title, hours in headlines:
            db_session.add(News(title=title, source=FXS, link=f"https://example.com/{hash(title)}",
                                published_at=(NOW - timedelta(hours=hours)).replace(tzinfo=None)))
        db_session.commit()
        monkeypatch.setattr(ce, "_fetch_calendar_raw", lambda *a, **k: feed)  # ForexFactory network
        return ma.build_calendar_impact_block(db=db_session, m15_frame=None, h1_frame=None, now_utc=NOW,
                                              offset_hours=5)
    return build


def test_preview_appended_after_scenarios_and_changes_nothing_else(block):
    feed = [_ff("Non-Farm Employment Change", NFP_AT, "63K", "29K")]
    plain = block(feed)["events"][0]["preview_lines"]
    with_news = block(feed, [("US Nonfarm Payrolls expected to pick up in October", 5)])["events"][0]["preview_lines"]
    assert with_news[:-1] == plain
    assert with_news[-1] == "📰 Из новостей: «US Nonfarm Payrolls expected to pick up in October» — FXStreet"


def test_no_preview_no_line(block):
    lines = block([_ff("Non-Farm Employment Change", NFP_AT, "63K", "29K")])["events"][0]["preview_lines"]
    assert not any(line.startswith("📰") or "нет новостей" in line for line in lines)


def test_only_three_star_events_within_48h(block):
    feed = [_ff("Retail Sales m/m", NFP_AT, "0.1%", "0.2%"),                      # ⭐⭐
            _ff("CPI m/m", NOW + timedelta(hours=50), "0.3%", "0.2%")]            # > 48h
    events = block(feed, [("US retail sales expected to rise", 2), ("US CPI expected to accelerate", 2)])["events"]
    assert not any(line.startswith("📰") for e in events for line in e["preview_lines"])
