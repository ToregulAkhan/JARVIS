"""A fact entered by hand (economic_events.actual_source='manual') is shown
with a "(вручную)" source marker, like "(по FXStreet)" for RSS facts."""
from datetime import datetime, timezone

import app.calendar_engine as ce
import app.market_analysis as ma
from app.models import EconomicEvent

ISM_UTC = datetime(2026, 11, 4, 15, 0, tzinfo=timezone.utc)   # 20:00 at GMT+5
NOW = datetime(2026, 11, 5, 10, 0, tzinfo=timezone.utc)


def test_manual_fact_from_archive_is_marked(db_session, monkeypatch):
    monkeypatch.setattr(ce, "_fetch_calendar_raw", lambda *a, **k: [{
        "title": "ISM Services PMI", "country": "USD", "date": ISM_UTC.isoformat(), "impact": "High",
        "forecast": "50.8", "previous": "50.0", "actual": ""}])
    # Exactly what the one-off SQL inserts (naive GMT+5 event_date, same dedup_key scheme).
    db_session.add(EconomicEvent(
        event_date=datetime(2026, 11, 4, 20, 0), currency="USD", country_ru="США", title="ISM Services PMI",
        importance="High", forecast="50.8", previous="50.0", actual="54.5", actual_source="manual",
        actual_source_title="ISM Report On Business, Oct 2026",
        dedup_key="USD|ISM Services PMI|2026-11-04T20:00:00+05:00"))
    db_session.commit()

    block = ma.build_calendar_impact_block(db=db_session, m15_frame=None, h1_frame=None, now_utc=NOW, offset_hours=5)
    ev = next(e for e in block["events"] if e["title"] == "ISM Services PMI")
    assert ev["actual"] == "54.5" and ev["actual_source"] == "manual"
    assert ev["verdict_emoji"] == "🔴"  # 54.5 vs 50.8, higher_bad
    lines = ma._format_calendar_event_line(ev, NOW)
    assert any("Факт 54.5 (вручную)" in line for line in lines), lines
