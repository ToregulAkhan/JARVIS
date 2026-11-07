"""Section 5: a RELEASED event is one line — no fact, no verdict, no
reaction — with a link to ForexFactory."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from unittest.mock import Mock

import app.calendar_engine as ce
import app.market_analysis as ma
from app.config import settings

NOW = datetime(2026, 11, 12, 20, 0, tzinfo=timezone.utc)
CPI_AT = datetime(2026, 11, 12, 13, 30, tzinfo=timezone.utc)  # 18:30 GMT+5
LINK = '<a href="https://www.forexfactory.com/calendar">ForexFactory</a>'


def _ff(title, when, forecast, previous, actual):
    return {"title": title, "country": "USD", "date": when.isoformat(), "impact": "High",
            "forecast": forecast, "previous": previous, "actual": actual}


def _block(monkeypatch, feed):
    monkeypatch.setattr(settings, "CALENDAR_ACTUALS_ENABLED", False)
    monkeypatch.setattr(ce, "_fetch_calendar_raw", lambda *a, **k: feed)  # ForexFactory network
    monkeypatch.setattr(ma, "measure_reaction", Mock(side_effect=AssertionError("no reaction")))
    return ma.build_calendar_impact_block(db=None, m15_frame=None, h1_frame=None, now_utc=NOW, offset_hours=5)


FEED = [_ff("CPI m/m", CPI_AT, "0.3%", "0.2%", "0.4%"), _ff("Core CPI m/m", CPI_AT, "0.3%", "0.3%", "0.5%")]


def test_released_event_carries_no_fact_verdict_or_reaction(monkeypatch):
    (ev,) = _block(monkeypatch, FEED)["events"]
    assert ev["released"] is True
    assert ev["actual"] == ""
    assert ev["verdict_emoji"] is None and ev["mechanism"] is None and ev["surprise"] is None
    assert ev["reaction"] is None
    assert not ev.get("member_facts_line")


def test_released_event_is_one_line_with_forexfactory_link(monkeypatch):
    block = _block(monkeypatch, FEED)
    lines = ma._format_calendar_impact_ru(block, NOW)
    assert lines[1:] == [
        f"12.11 18:30 ⭐⭐⭐ Core CPI m/m + CPI m/m (США) — ✅ вышло, факт смотри на {LINK}",
    ]
    text = "\n".join(lines)
    for forbidden in ("Факт", "0.4%", "0.5%", "Прогноз", "Реакция", "для золота", "🔴", "🟢", "вердикт"):
        assert forbidden not in text, forbidden


def test_released_unknown_high_impact_event_keeps_its_mark(monkeypatch):
    feed = [_ff("Congressional Elections", NOW - timedelta(hours=3), "", "", "")]
    lines = ma._format_calendar_impact_ru(_block(monkeypatch, feed), NOW)
    assert lines[1] == f"12.11 22:00 ❗ Congressional Elections (США) — ✅ вышло, факт смотри на {LINK}"
