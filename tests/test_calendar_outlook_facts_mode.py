"""CALENDAR_ACTUALS_ENABLED=true (the default): the current calendar (facts,
verdict, gold reaction, «Толпа ждёт») stays as it is, and «🎯 Все ждут» +
the 📰 news previews are shown under upcoming events too.

The Telegram render of the week is stored in tests/fixtures/calendar_facts_sync.json;
tests/test_calendar_preview_ui.js checks both web renderers against it.
Regenerate after an intended change: JARVIS_REGEN_FIXTURES=1 pytest tests/test_calendar_outlook_facts_mode.py
"""
from __future__ import annotations

import html
import json
import os
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

import app.calendar_engine as ce
import app.market_analysis as ma
from app.config import settings
from app.models import EconomicEvent, News

FIXTURE = Path(__file__).resolve().parent / "fixtures" / "calendar_facts_sync.json"
NOW = datetime(2026, 11, 9, 1, 0, tzinfo=timezone.utc)  # Mon 09.11 06:00 GMT+5


def _ff(title, when, forecast="", previous="", actual="", impact="High"):
    return {"title": title, "country": "USD", "date": when, "impact": impact,
            "forecast": forecast, "previous": previous, "actual": actual}


FEED = [
    _ff("ISM Services PMI", "2026-11-08T19:30:00-05:00", "50.8", "50.0", actual="54.5"),  # released, with a fact
    _ff("CPI m/m", "2026-11-10T08:30:00-05:00", "0.3%", "0.2%"),
    _ff("Core CPI m/m", "2026-11-10T08:30:00-05:00", "0.3%", "0.4%"),
    _ff("PPI m/m", "2026-11-12T08:30:00-05:00", "0.2%", "0.5%"),
]


@pytest.fixture
def block(monkeypatch, db_session):
    assert settings.CALENDAR_ACTUALS_ENABLED is True  # the default (conftest pins it for every test)
    monkeypatch.setattr(ce, "_fetch_calendar_raw", lambda *a, **k: FEED)  # ForexFactory network
    for title, day in (("Core CPI m/m", 14), ("PPI m/m", 15)):
        db_session.add(EconomicEvent(event_date=datetime(2026, 10, day, 17, 30), currency="USD", title=title,
                                     importance="High", forecast="0.2%", previous="0.1%", actual="",
                                     dedup_key=f"USD|{title}|2026-10-{day}T17:30:00+05:00"))
    db_session.add(News(title="US core CPI preview: sticky core inflation expected", link="https://example.com/1",
                        source="FXStreet Forex & Commodities News",
                        published_at=(NOW - timedelta(hours=3)).replace(tzinfo=None)))
    db_session.commit()
    built = ma.build_calendar_impact_block(db=db_session, m15_frame=None, h1_frame=None, now_utc=NOW, offset_hours=5)
    built["generated_at_utc"] = NOW.isoformat()
    built["feed_stale"], built["feed_as_of_local"] = False, None
    return built


def _event(block, part):
    return next(e for e in block["events"] if part in e["title"])


def _plain(line: str) -> str:
    return html.unescape(re.sub(r"<[^>]+>", "", line))


def test_default_mode_keeps_facts_and_adds_outlook_and_news(block):
    assert block["mode"] == "facts"
    cpi = _event(block, "CPI m/m")
    assert cpi["outlook"]["head"] == "🎯 Все ждут: замедления инфляции (0.3% против 0.4%) — фон для золота жёсткий 🔴."
    assert cpi["news_preview_lines"] == [
        "📰 Из новостей: «US core CPI preview: sticky core inflation expected» — FXStreet"]
    assert "preview_lines" not in cpi  # the preview-only view is not used
    assert cpi["expectation_lines"] and cpi["pre_hint"]  # current pre-release lines kept


def test_telegram_outlook_right_under_header_news_after_current_lines(block):
    lines = ma._format_calendar_impact_ru(block, NOW)
    head = next(i for i, line in enumerate(lines) if "⏳" in line and "CPI m/m" in line)
    assert lines[head + 1].startswith("   <b>🎯 Все ждут: замедления инфляции (0.3% против 0.4%) — фон для золота жёсткий 🔴.</b> В новостях ждут ускорения инфляции")
    news = next(i for i, line in enumerate(lines) if line.startswith("   📰 Из новостей"))
    assert news > head + 2 and "факт > прогноза" in "\n".join(lines[head:news])  # after the current pre_hint


def test_released_event_unchanged_fact_and_verdict(block):
    ism = _event(block, "ISM Services PMI")
    assert ism["released"] and ism["actual"] == "54.5" and ism["verdict_emoji"] == "🔴"
    assert ism.get("outlook") is None and not ism.get("news_preview_lines")
    text = "\n".join(ma._format_calendar_impact_ru(block, NOW))
    assert "Факт 54.5" in text and "плохо для золота" in text
    assert "ForexFactory" not in text and "✅ вышло, факт смотри" not in text


def test_shared_fixture_for_the_web_renderers(block):
    lines = [_plain(line) for line in ma._format_calendar_impact_ru(block, NOW)[1:]]
    payload = {"now_ms": int(NOW.timestamp() * 1000), "calendar_impact": block, "lines": lines}
    if os.getenv("JARVIS_REGEN_FIXTURES") == "1":
        FIXTURE.write_text(json.dumps(payload, ensure_ascii=False, indent=1, default=str) + "\n", encoding="utf-8")
    stored = json.loads(FIXTURE.read_text(encoding="utf-8"))
    assert stored["lines"] == lines
    assert stored["calendar_impact"] == json.loads(json.dumps(block, ensure_ascii=False, default=str))
