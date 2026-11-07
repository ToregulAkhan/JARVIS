"""Combo rows: main member first in the title; the other members' facts
are shown under the row."""
from datetime import datetime, timedelta, timezone
from unittest.mock import MagicMock

import app.market_analysis as ma

T = datetime(2026, 11, 6, 13, 30, tzinfo=timezone.utc)


def _row(title, actual, forecast, previous, stars=3):
    return {"time": "18:30", "time_utc": T, "country": "США", "currency": "USD", "event": title,
            "importance": "High", "stars": stars, "forecast": forecast, "previous": previous, "actual": actual}


def _block(monkeypatch, rows, now):
    monkeypatch.setattr(ma, "get_current_week_events", MagicMock(return_value=(rows, True)))
    return ma.build_calendar_impact_block(db=None, m15_frame=None, h1_frame=None, now_utc=now)


EMPLOYMENT = [
    # Feed order puts NFP last on purpose.
    ("Unemployment Rate", "4.1%", "4.2%", "4.2%"),
    ("Average Hourly Earnings m/m", "0.3%", "0.3%", "0.1%"),
    ("Non-Farm Employment Change", "165K", "63K", "29K"),
]


def test_employment_combo_title_starts_with_nfp(monkeypatch):
    ev = _block(monkeypatch, [_row(*r) for r in EMPLOYMENT], T + timedelta(hours=2))["events"][0]
    assert ev["title"] == "Non-Farm Employment Change + Unemployment Rate + Average Hourly Earnings m/m"
    assert ev["actual"] == "165K"


def test_employment_combo_shows_other_members_facts(monkeypatch):
    ev = _block(monkeypatch, [_row(*r) for r in EMPLOYMENT], T + timedelta(hours=2))["events"][0]
    assert ev["member_facts_line"] == "Безработица 4.1% (прогноз 4.2%) · Зарплаты 0.3% (прогноз 0.3%)"
    lines = ma._format_calendar_event_line(ev, T + timedelta(hours=2))
    assert "   Безработица 4.1% (прогноз 4.2%) · Зарплаты 0.3% (прогноз 0.3%)" in lines
    # Right under the main member's own facts line.
    assert lines.index("   Безработица 4.1% (прогноз 4.2%) · Зарплаты 0.3% (прогноз 0.3%)") == 2


def test_member_without_fact_is_skipped(monkeypatch):
    rows = [_row("Unemployment Rate", "", "4.2%", "4.2%"),
            _row("Average Hourly Earnings m/m", "0.3%", "0.3%", "0.1%"),
            _row("Non-Farm Employment Change", "165K", "63K", "29K")]
    ev = _block(monkeypatch, rows, T + timedelta(hours=2))["events"][0]
    assert ev["member_facts_line"] == "Зарплаты 0.3% (прогноз 0.3%)"


def test_cpi_combo_core_first_and_headline_fact(monkeypatch):
    rows = [_row("CPI m/m", "0.5%", "0.3%", "0.2%"), _row("Core CPI m/m", "0.4%", "0.2%", "0.2%")]
    ev = _block(monkeypatch, rows, T + timedelta(hours=2))["events"][0]
    assert ev["title"] == "Core CPI m/m + CPI m/m"
    assert ev["member_facts_line"] == "CPI 0.5% (прогноз 0.3%)"


def test_upcoming_combo_has_no_member_facts(monkeypatch):
    rows = [_row(t, "", f, p) for t, _, f, p in EMPLOYMENT]
    ev = _block(monkeypatch, rows, T - timedelta(hours=2))["events"][0]
    assert ev.get("member_facts_line") is None
