"""Telegram vs web sync: the Python (Telegram) render of a fixed week is
stored in tests/fixtures/calendar_preview_sync.json; tests/test_calendar_preview_ui.js
renders the same block with both web renderers and must produce the same lines.

Regenerate after an intended change: JARVIS_REGEN_FIXTURES=1 pytest tests/test_calendar_preview_sync.py
"""
from __future__ import annotations

import html
import json
import os
import re
from datetime import datetime, timezone
from pathlib import Path

import app.calendar_engine as ce
import app.market_analysis as ma
from app.config import settings

FIXTURE = Path(__file__).resolve().parent / "fixtures" / "calendar_preview_sync.json"
NOW = datetime(2026, 11, 9, 1, 0, tzinfo=timezone.utc)  # Mon 06:00 GMT+5


def _ff(title, when, forecast="", previous="", impact="High", actual=""):
    return {"title": title, "country": "USD", "date": when, "impact": impact,
            "forecast": forecast, "previous": previous, "actual": actual}


FEED = [
    _ff("CPI m/m", "2026-11-12T08:30:00-05:00", "0.3%", "0.2%"),
    _ff("Core CPI m/m", "2026-11-12T08:30:00-05:00", "0.3%", "0.3%"),
    _ff("Unemployment Claims", "2026-11-12T08:30:00-05:00", "220K", "218K"),
    _ff("S&P Global Services PMI", "2026-11-11T09:45:00-05:00", "55.0", "54.8", impact="Medium"),
    _ff("ISM Manufacturing PMI", "2026-11-10T10:00:00-05:00", "49.2", "49.0"),
    _ff("Retail Sales m/m", "2026-11-13T08:30:00-05:00", "0.1%", "0.4%"),
    _ff("Unemployment Rate", "2026-11-10T08:30:00-05:00", "4.3%", "4.2%"),
    # Section 3: no forecast, nothing at all, rate decision + tone members, FF-important without a rule.
    _ff("Core PCE Price Index m/m", "2026-11-14T08:30:00-05:00", "", "0.2%"),
    _ff("JOLTS Job Openings", "2026-11-10T10:00:00-05:00"),
    _ff("Federal Funds Rate", "2026-11-11T14:00:00-05:00", "4.00%", "4.25%"),
    _ff("FOMC Statement", "2026-11-11T14:00:00-05:00"),
    _ff("FOMC Press Conference", "2026-11-11T14:30:00-05:00"),
    _ff("Congressional Elections", "2026-11-10T10:16:00-05:00"),
    # Section 4: ⭐⭐⭐ within 48h with a news preview.
    _ff("Non-Farm Employment Change", "2026-11-10T08:30:00-05:00", "63K", "29K"),
    # Section 5: already released (a fact in the feed must NOT be shown).
    _ff("ISM Services PMI", "2026-11-08T19:30:00-05:00", "50.8", "50.0", actual="54.5"),
]
HEADLINES = [("US Nonfarm Payrolls expected to pick up in October", "FXStreet Forex & Commodities News", 5)]


def _plain(line: str) -> str:
    return html.unescape(re.sub(r"<[^>]+>", "", line))


def test_python_render_matches_shared_fixture(monkeypatch, db_session):
    from datetime import timedelta
    from app.models import News
    for title, source, hours in HEADLINES:
        db_session.add(News(title=title, source=source, link="https://example.com/" + str(hours),
                            published_at=(NOW - timedelta(hours=hours)).replace(tzinfo=None)))
    db_session.commit()
    monkeypatch.setattr(settings, "CALENDAR_ACTUALS_ENABLED", False)
    monkeypatch.setattr(ce, "_fetch_calendar_raw", lambda *a, **k: FEED)  # ForexFactory network
    block = ma.build_calendar_impact_block(db=db_session, m15_frame=None, h1_frame=None, now_utc=NOW,
                                           offset_hours=5)
    block["generated_at_utc"] = NOW.isoformat()
    block["feed_stale"], block["feed_as_of_local"] = False, None
    # Line 0 is the Telegram section header, which the web block draws as its own card title.
    lines = [_plain(line) for line in ma._format_calendar_impact_ru(block, NOW)[1:]]
    payload = {"now_ms": int(NOW.timestamp() * 1000), "calendar_impact": block, "lines": lines}

    if os.getenv("JARVIS_REGEN_FIXTURES") == "1":
        FIXTURE.parent.mkdir(exist_ok=True)
        FIXTURE.write_text(json.dumps(payload, ensure_ascii=False, indent=1, default=str) + "\n", encoding="utf-8")
    stored = json.loads(FIXTURE.read_text(encoding="utf-8"))
    assert stored["lines"] == lines
    assert stored["calendar_impact"] == json.loads(json.dumps(block, ensure_ascii=False, default=str))
