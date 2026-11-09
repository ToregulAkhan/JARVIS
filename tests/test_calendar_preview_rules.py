"""Section 3: Jarvis never guesses — "❔ … не знаем" rules a-d."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

import app.calendar_engine as ce
import app.market_analysis as ma
from app.calendar_preview import event_preview_lines
from app.config import settings

NOW = datetime(2026, 11, 9, 1, 0, tzinfo=timezone.utc)
NO_FORECAST = "❔ Прогноза нет — ожидание оценить нельзя"
NOTHING = "❔ Нет ни прогноза, ни предыдущего — направление не оцениваем"
UNKNOWN = "❔ Влияние на золото не определено — правила для этого события нет, направление не оцениваем"
TONE = "⚪ Зависит от тона: жёсткий → золото↓, мягкий → золото↑. Заранее предсказать нельзя"


# --- a) no forecast -----------------------------------------------------------

def test_no_forecast_compares_with_previous_explicitly():
    assert event_preview_lines("CPI m/m", "USD", "", "0.3%") == [
        "Пред. 0.3%",
        NO_FORECAST,
        "🔴 Выше 0.3% (пред.) → инфляция горячее → ФРС жёстче → доллар↑ → золото↓ · "
        "🟢 Ниже 0.3% (пред.) → инфляция холоднее → ожидания смягчения ФРС растут → золото↑",
    ]


def test_no_forecast_unemployment_is_mirrored():
    assert event_preview_lines("Unemployment Rate", "USD", None, "4.2%")[2] == (
        "🟢 Выше 4.2% (пред.) → рынок труда слабее → ожидания смягчения ФРС растут → золото↑ · "
        "🔴 Ниже 4.2% (пред.) → рынок труда сильнее → ФРС жёстче → доллар↑ → золото↓")


def test_no_forecast_and_no_previous():
    assert event_preview_lines("Non-Farm Employment Change", "USD", "", "") == [NOTHING]


def test_forecast_without_previous_has_no_expectation_but_scenarios():
    lines = event_preview_lines("CPI m/m", "USD", "0.3%", "")
    assert lines[:2] == ["Прогноз 0.3%", "❔ Предыдущего нет — ожидание оценить нельзя"]
    assert lines[2].startswith("🔴 Выше прогноза →")


# --- b) tone dependent -----------------------------------------------------------

@pytest.mark.parametrize("title", ["FOMC Statement", "FOMC Press Conference"])
def test_tone_dependent(title):
    lines = event_preview_lines(title, "USD", "", "")
    assert lines == [TONE]
    assert not any("Ожидание" in line for line in lines)


# --- c) rate decision ------------------------------------------------------------

def test_rate_decision():
    assert event_preview_lines("Federal Funds Rate", "USD", "4.00%", "4.25%") == [
        "Прогноз 4.00% · Пред. 4.25%",
        "📉 Ожидание: прогноз ниже предыдущего → рынок ждёт снижения ставки",
        "🔴 Выше прогноза (жёстче) → золото↓ · 🟢 Ниже (мягче) → золото↑ · ⚪ Совпадёт → смотри заявление и пресс-конференцию",
    ]


def test_rate_decision_hold_expected():
    assert event_preview_lines("Federal Funds Rate", "USD", "4.25%", "4.25%")[1] == "➖ Ожидание: прогноз ≈ предыдущему"


def test_fed_combo_shows_rate_rules_once(monkeypatch):
    monkeypatch.setattr(settings, "CALENDAR_ACTUALS_ENABLED", False)
    t = "2026-11-12T14:00:00-05:00"
    feed = [_ff("Federal Funds Rate", t, "4.00%", "4.25%"), _ff("FOMC Statement", t),
            _ff("FOMC Press Conference", "2026-11-12T14:30:00-05:00")]
    (ev,) = _block(monkeypatch, feed)["events"]
    assert ev["title"] == "ФРС: ставка + заявление + пресс-конференция"
    assert ev["preview_lines"][-1].startswith("🔴 Выше прогноза (жёстче)")
    assert TONE not in ev["preview_lines"]


# --- d) important (FF High) USD event without a rule ----------------------------

def _ff(title, when, forecast="", previous="", impact="High", country="USD"):
    return {"title": title, "country": country, "date": when, "impact": impact,
            "forecast": forecast, "previous": previous, "actual": ""}


def _block(monkeypatch, feed, now=NOW):
    monkeypatch.setattr(ce, "_fetch_calendar_raw", lambda *a, **k: feed)  # ForexFactory network
    return ma.build_calendar_impact_block(db=None, m15_frame=None, h1_frame=None, now_utc=now, offset_hours=5)


ELECTIONS = _ff("Congressional Elections", "2026-11-10T10:16:00-05:00")


def test_unknown_high_impact_event_is_shown_not_guessed(monkeypatch):
    monkeypatch.setattr(settings, "CALENDAR_ACTUALS_ENABLED", False)
    block = _block(monkeypatch, [ELECTIONS])
    (ev,) = block["events"]
    assert ev["unknown_high"] is True
    assert ev["preview_lines"] == [UNKNOWN]
    lines = ma._format_calendar_impact_ru(block, NOW)
    assert "<b>10.11 20:16 ❗ Congressional Elections (США)</b> · важное по ForexFactory · через 1 дн 14ч" in lines
    assert not any("🔴" in line or "🟢" in line or "⭐" in line for line in lines)


@pytest.mark.parametrize("override", [
    {"impact": "Medium"},       # not important by ForexFactory
    {"country": "CAD"},         # not USD
])
def test_unknown_event_hidden_when_not_usd_high(monkeypatch, override):
    monkeypatch.setattr(settings, "CALENDAR_ACTUALS_ENABLED", False)
    assert _block(monkeypatch, [{**ELECTIONS, **override}])["events"] == []


def test_unknown_high_impact_can_be_switched_off(monkeypatch):
    monkeypatch.setattr(settings, "CALENDAR_ACTUALS_ENABLED", False)
    monkeypatch.setattr(settings, "CALENDAR_SHOW_UNKNOWN_HIGH_IMPACT", False)
    assert _block(monkeypatch, [ELECTIONS])["events"] == []


def test_unknown_high_impact_not_cut_by_the_ten_event_cap(monkeypatch):
    monkeypatch.setattr(settings, "CALENDAR_ACTUALS_ENABLED", False)
    stars = [_ff(f"Retail Sales m/m #{i}", f"2026-11-1{i % 5}T08:30:00-05:00", "0.1%", "0.2%") for i in range(12)]
    titles = [e["title"] for e in _block(monkeypatch, stars + [ELECTIONS])["events"]]
    assert "Congressional Elections" in titles


def test_old_mode_still_hides_unknown_events(monkeypatch):
    monkeypatch.setattr(settings, "CALENDAR_ACTUALS_ENABLED", True)
    assert _block(monkeypatch, [ELECTIONS])["events"] == []


def test_setting_declared():
    from pathlib import Path
    root = Path(__file__).resolve().parents[1]
    assert 'os.getenv("CALENDAR_SHOW_UNKNOWN_HIGH_IMPACT", "true")' in (root / "app" / "config.py").read_text(encoding="utf-8")
    assert "CALENDAR_SHOW_UNKNOWN_HIGH_IMPACT=true" in (root / ".env.example").read_text(encoding="utf-8")
    assert "CALENDAR_SHOW_UNKNOWN_HIGH_IMPACT" in (root / "README.md").read_text(encoding="utf-8")
