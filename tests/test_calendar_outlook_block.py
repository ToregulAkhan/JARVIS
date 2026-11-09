"""«🎯 Все ждут» in the calendar block: directly under an upcoming event's
header (Telegram), never under a released one, built from the feed +
archive + collected headlines only — no fact search, AI or reaction."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from unittest.mock import Mock

import pytest

import app.calendar_engine as ce
import app.market_analysis as ma
from app import ai_analyzer, calendar_actuals
from app.config import settings
from app.models import EconomicEvent, News

NOW = datetime(2026, 11, 9, 1, 0, tzinfo=timezone.utc)  # Mon 09.11 06:00 GMT+5


def _ff(title, when, forecast="", previous="", impact="High"):
    return {"title": title, "country": "USD", "date": when, "impact": impact,
            "forecast": forecast, "previous": previous, "actual": ""}


FEED = [
    _ff("ISM Services PMI", "2026-11-08T19:30:00-05:00", "50.8", "50.0"),  # already released
    _ff("CPI m/m", "2026-11-10T08:30:00-05:00", "0.3%", "0.2%"),
    _ff("Core CPI m/m", "2026-11-10T08:30:00-05:00", "0.3%", "0.4%"),
    _ff("PPI m/m", "2026-11-12T08:30:00-05:00", "0.2%", "0.5%"),
    _ff("Congressional Elections", "2026-11-10T10:16:00-05:00"),
]


def _boom(name):
    return Mock(side_effect=AssertionError(f"{name} must not be called"))


@pytest.fixture
def block(monkeypatch, db_session):
    monkeypatch.setattr(settings, "CALENDAR_ACTUALS_ENABLED", False)
    monkeypatch.setattr(ce, "_fetch_calendar_raw", lambda *a, **k: FEED)  # ForexFactory network
    mocks = [_boom(n) for n in ("measure_reaction", "extract", "ai_extract", "ai", "fill")]
    monkeypatch.setattr(ma, "measure_reaction", mocks[0])
    monkeypatch.setattr(calendar_actuals, "extract_actual_from_news", mocks[1])
    monkeypatch.setattr(calendar_actuals, "ai_extract_actual", mocks[2])
    monkeypatch.setattr(ai_analyzer, "_call_completion", mocks[3])
    monkeypatch.setattr(calendar_actuals, "fill_pending_week_actuals", mocks[4])
    # Archive: last month's Core CPI and PPI forecasts (their facts are this week's "previous").
    for title, day, forecast in (("Core CPI m/m", 14, "0.2%"), ("PPI m/m", 15, "0.2%")):
        db_session.add(EconomicEvent(event_date=datetime(2026, 10, day, 17, 30), currency="USD", title=title,
                                     importance="High", forecast=forecast, previous="0.1%", actual="",
                                     dedup_key=f"USD|{title}|2026-10-{day}T17:30:00+05:00"))
    db_session.add(News(title="US core CPI preview: sticky core inflation expected", link="https://example.com/1",
                        source="FXStreet Forex & Commodities News",
                        published_at=(NOW - timedelta(hours=3)).replace(tzinfo=None)))
    db_session.commit()
    built = ma.build_calendar_impact_block(db=db_session, m15_frame=None, h1_frame=None, now_utc=NOW,
                                           offset_hours=5)
    yield built
    for mock in mocks:
        mock.assert_not_called()


def _event(block, title_part):
    return next(e for e in block["events"] if title_part in e["title"])


def test_upcoming_event_gets_outlook_from_feed_archive_and_news(block):
    cpi = _event(block, "CPI")
    assert cpi["outlook"]["head"] == "🎯 Все ждут: замедления инфляции (0.3% против 0.4%) — фон для золота жёсткий 🔴."
    text = cpi["outlook"]["text"]
    assert text.startswith("В новостях ждут ускорения инфляции")
    assert "цены производителей (PPI) в прошлый раз вышли горячее прогноза (0.5% при прогнозе 0.2%)" in text
    assert "в прошлый раз инфляция вышла горячее прогноза (0.4% при прогнозе 0.2%)" in text


def test_outlook_line_is_right_under_the_header_in_telegram(block):
    lines = ma._format_calendar_impact_ru(block, NOW)
    head_index = next(i for i, line in enumerate(lines) if "CPI m/m" in line and line.startswith("<b>10.11"))
    assert lines[head_index + 1].startswith("   <b>🎯 Все ждут: замедления инфляции (0.3% против 0.4%) — фон для золота жёсткий 🔴.</b> В новостях ждут")


def test_released_event_has_no_outlook(block):
    ism = _event(block, "ISM Services PMI")
    assert ism["released"] and ism["outlook"] is None
    lines = ma._format_calendar_impact_ru(block, NOW)
    released = next(i for i, line in enumerate(lines) if "ISM Services PMI" in line)
    assert "🎯" not in lines[released] and "🎯" not in lines[released + 1]


def test_event_without_rule_has_no_outlook(block):
    assert _event(block, "Congressional Elections")["outlook"] is None
