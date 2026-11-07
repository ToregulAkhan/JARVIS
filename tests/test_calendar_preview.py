"""Section 2: an UPCOMING event is a pure pre-release preview — forecast /
previous, expectation by forecast vs previous, 🔴/🟢/⚪ scenarios by
polarity (mechanism from calendar_impact). Same lines in Telegram and web."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

import app.calendar_engine as ce
import app.market_analysis as ma
from app.calendar_preview import event_preview_lines
from app.config import settings

FLAT = "⚪ Совпадёт с прогнозом → сюрприза нет, сильного движения от самих цифр обычно не бывает"
NOW = datetime(2026, 11, 9, 0, 0, tzinfo=timezone.utc)


def test_cpi_preview_lines():
    assert event_preview_lines("CPI m/m", "USD", "0.3%", "0.2%") == [
        "Прогноз 0.3% · Пред. 0.2%",
        "📈 Ожидание: прогноз выше предыдущего → рынок ждёт ускорения инфляции",
        "🔴 Выше прогноза → инфляция горячее ожиданий → ФРС жёстче → доллар↑ → золото↓",
        "🟢 Ниже прогноза → инфляция холоднее ожиданий → ожидания смягчения ФРС растут → золото↑",
        FLAT,
    ]


def test_unemployment_rate_scenarios_are_mirrored():
    lines = event_preview_lines("Unemployment Rate", "USD", "4.3%", "4.2%")
    assert lines == [
        "Прогноз 4.3% · Пред. 4.2%",
        "📈 Ожидание: прогноз выше предыдущего → рынок ждёт более слабого рынка труда",
        "🟢 Выше прогноза → рынок труда слабее ожиданий → ожидания смягчения ФРС растут → золото↑",
        "🔴 Ниже прогноза → рынок труда сильнее ожиданий → ФРС жёстче → доллар↑ → золото↓",
        FLAT,
    ]


def test_expectation_down_and_flat_use_existing_thresholds():
    assert event_preview_lines("Retail Sales m/m", "USD", "0.1%", "0.4%")[1] == \
        "📉 Ожидание: прогноз ниже предыдущего → рынок ждёт более слабой экономики"
    # %-values: |0.25-0.2| < EXPECTATION_EPS_PERCENT_PP (0.1)
    assert event_preview_lines("Core CPI m/m", "USD", "0.25%", "0.2%")[1] == "➖ Ожидание: прогноз ≈ предыдущему"
    # ISM: index points, |49.2-49.0| < INDEX_EPS_POINTS (0.5)
    assert event_preview_lines("ISM Manufacturing PMI", "USD", "49.2", "49.0")[1] == "➖ Ожидание: прогноз ≈ предыдущему"


def _ff(title, when, forecast, previous, impact="High"):
    return {"title": title, "country": "USD", "date": when.isoformat(), "impact": impact,
            "forecast": forecast, "previous": previous, "actual": ""}


NFP_TIME = datetime(2026, 11, 13, 13, 30, tzinfo=timezone.utc)  # 18:30 GMT+5


@pytest.fixture
def preview_block(monkeypatch):
    monkeypatch.setattr(settings, "CALENDAR_ACTUALS_ENABLED", False)

    def build(feed, now=NOW):
        monkeypatch.setattr(ce, "_fetch_calendar_raw", lambda *a, **k: feed)  # ForexFactory network
        return ma.build_calendar_impact_block(db=None, m15_frame=None, h1_frame=None, now_utc=now, offset_hours=5)
    return build


def test_employment_combo_preview(preview_block):
    block = preview_block([
        _ff("Unemployment Rate", NFP_TIME, "4.2%", "4.2%"),
        _ff("Average Hourly Earnings m/m", NFP_TIME, "0.3%", "0.1%"),
        _ff("Non-Farm Employment Change", NFP_TIME, "63K", "29K"),
    ])
    assert block["mode"] == "preview"
    (ev,) = block["events"]
    assert ev["title"] == "Non-Farm Employment Change + Unemployment Rate + Average Hourly Earnings m/m"
    assert ev["preview_lines"] == [
        "Прогноз 63K · Пред. 29K",
        "Безработица: прогноз 4.2% · пред. 4.2%",
        "Зарплаты: прогноз 0.3% · пред. 0.1%",
        "📈 Ожидание: прогноз выше предыдущего → рынок ждёт более сильного рынка труда",
        "🔴 Выше прогноза → рынок труда сильнее ожиданий → ФРС жёстче → доллар↑ → золото↓",
        "🟢 Ниже прогноза → рынок труда слабее ожиданий → ожидания смягчения ФРС растут → золото↑",
        FLAT,
    ]
    assert ev.get("crowd_sentiment") is None


def test_telegram_render_bold_header_countdown_and_escaping(preview_block):
    block = preview_block([_ff("S&P Global Services PMI", datetime(2026, 11, 11, 14, 45, tzinfo=timezone.utc),
                               "55.0", "54.8"),
                           _ff("CPI m/m", datetime(2026, 11, 11, 21, 30, tzinfo=timezone.utc), "0.3%", "0.2%")])
    lines = ma._format_calendar_impact_ru(block, NOW)
    assert "<b>12.11 02:30 ⭐⭐⭐ CPI m/m (США)</b> · через 2 дн 21ч" in lines
    assert "   Прогноз 0.3% · Пред. 0.2%" in lines
    assert "   📈 Ожидание: прогноз выше предыдущего → рынок ждёт ускорения инфляции" in lines
    assert any("S&amp;P Global Services PMI" in line for line in lines)
    assert not any("S&P" in line for line in lines)  # raw "&" would break Telegram HTML


def test_switch_on_keeps_old_view(monkeypatch):
    monkeypatch.setattr(settings, "CALENDAR_ACTUALS_ENABLED", True)
    monkeypatch.setattr(ce, "_fetch_calendar_raw", lambda *a, **k: [_ff("CPI m/m", NFP_TIME, "0.3%", "0.2%")])
    block = ma.build_calendar_impact_block(db=None, m15_frame=None, h1_frame=None, now_utc=NOW, offset_hours=5)
    assert block.get("mode") != "preview"
    assert "preview_lines" not in block["events"][0]
    assert block["events"][0]["pre_hint"]  # old pre-release hint still there
