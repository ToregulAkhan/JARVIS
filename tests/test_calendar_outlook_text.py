"""«🎯 Все ждут», section 3: the line itself — not a price call:
«🎯 Все ждут: {ожидание с цифрами} — фон для золота {мягкий 🟢 / жёсткий 🔴 /
нейтральный ⚪}. {1–3 причины}. Это уже в цене; движение даст факт: выше
{прогноз} → …, ниже → ….»"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

from app.calendar_outlook import MAX_OUTLOOK_CHARS, market_outlook

T = datetime(2026, 11, 12, 13, 30, tzinfo=timezone.utc)
NOW = T - timedelta(hours=20)


def _rel(time, forecast="", previous=""):
    return {"time_utc": time, "forecast": forecast, "previous": previous}


def _news(title, hours_before=5):
    return {"title": title, "source": "FXStreet Forex & Commodities News", "published_at": NOW - timedelta(hours=hours_before)}


def _line(outlook):
    return outlook["head"] + (" " + outlook["text"] if outlook["text"] else "")


def _no_price_call(outlook):
    line = _line(outlook)
    assert "золото вверх" not in line and "золото вниз" not in line and "золото↑" not in line and "золото↓" not in line
    assert len(line) <= MAX_OUTLOOK_CHARS


def test_cpi_three_signals_hawkish_background_with_reasons():
    history = {
        "CPI m/m": [_rel(T - timedelta(days=29), forecast="0.2%"), _rel(T, "0.3%", "0.2%")],  # in line last time
        "PPI m/m": [_rel(T - timedelta(days=28), forecast="0.2%"), _rel(T + timedelta(days=1), "0.3%", "0.5%")],
    }
    outlook = market_outlook("CPI m/m", "USD", "0.3%", "0.2%", T, history_for=lambda t: history.get(t, []),
                             news_items=[_news("US CPI preview: sticky inflation expected in October")], now_utc=NOW)
    assert outlook["head"] == "🎯 Все ждут: ускорения инфляции (0.3% против 0.2%) — фон для золота жёсткий 🔴."
    assert outlook["text"] == (
        "В новостях ждут ускорения инфляции, цены производителей (PPI) в прошлый раз вышли горячее прогноза "
        "(0.5% при прогнозе 0.2%). Это уже в цене; движение даст факт: выше 0.3% → 🔴, ниже → 🟢.")
    _no_price_call(outlook)


def test_ppi_forecast_below_previous_soft_background():
    outlook = market_outlook("PPI m/m", "USD", "0.2%", "0.3%", T, history_for=lambda t: [])
    assert _line(outlook) == ("🎯 Все ждут: замедления инфляции (0.2% против 0.3%) — фон для золота мягкий 🟢. "
                              "Это уже в цене; движение даст факт: выше 0.2% → 🔴, ниже → 🟢.")


def test_unemployment_rate_mirrored_including_the_fact_arrows():
    outlook = market_outlook("Unemployment Rate", "USD", "4.3%", "4.2%", T)
    assert _line(outlook) == ("🎯 Все ждут: роста безработицы (4.3% против 4.2%) — фон для золота мягкий 🟢. "
                              "Это уже в цене; движение даст факт: выше 4.3% → 🟢, ниже → 🔴.")


def test_tie_s1_vs_s2_resolved_by_news_and_the_forecast_named_as_counter_argument():
    history = {"CPI m/m": [_rel(T - timedelta(days=29), forecast="0.2%"), _rel(T, "0.2%", "0.4%")]}
    outlook = market_outlook("CPI m/m", "USD", "0.2%", "0.4%", T, history_for=lambda t: history.get(t, []),
                             news_items=[_news("US CPI expected to run hotter in October")], now_utc=NOW)
    # S1 forecast 0.2 < 0.4 -> soft (1); S2 last print 0.4 vs 0.2, hotter -> hawkish (1); S4 hotter -> hawkish (2).
    assert outlook["head"] == "🎯 Все ждут: замедления инфляции (0.2% против 0.4%) — фон для золота жёсткий 🔴."
    assert outlook["text"] == (
        "В новостях ждут ускорения инфляции, в прошлый раз инфляция вышла горячее прогноза (0.4% при прогнозе 0.2%). "
        "Но сам прогноз говорит об обратном. Это уже в цене; движение даст факт: выше 0.2% → 🔴, ниже → 🟢.")
    _no_price_call(outlook)


def test_only_flat_forecast_is_a_neutral_background():
    assert _line(market_outlook("CPI m/m", "USD", "0.2%", "0.2%", T)) == (
        "🎯 Все ждут: инфляции на прошлом уровне (0.2% ≈ 0.2%) — фон для золота нейтральный ⚪. "
        "Это уже в цене; движение даст факт: выше 0.2% → 🔴, ниже → 🟢.")


def test_no_data_is_unknown_no_forecast():
    assert _line(market_outlook("JOLTS Job Openings", "USD", "", "", T)) == "🎯 Чего ждёт рынок — неизвестно: прогноза нет."
    assert _line(market_outlook("Core PCE Price Index m/m", "USD", "", "0.2%", T, history_for=lambda t: [])) == \
        "🎯 Чего ждёт рынок — неизвестно: прогноза нет."


def test_fomc_without_preview_is_decided_by_tone():
    assert _line(market_outlook("FOMC Statement", "USD", "", "", T)) == \
        "🎯 Всё решит тон ФРС: жёстче ожиданий → 🔴, мягче → 🟢."


def test_fomc_with_dovish_preview_names_the_tone_not_a_price():
    outlook = market_outlook("FOMC Statement", "USD", "", "", T,
                             news_items=[_news("Fed seen dovish at this week's FOMC meeting")], now_utc=NOW)
    assert _line(outlook) == ("🎯 Все ждут: мягкой ФРС (по новостям) — фон для золота мягкий 🟢. "
                              "Это уже в цене; движение даст тон: жёстче → 🔴, мягче → 🟢.")
    _no_price_call(outlook)


def test_rate_decision_cut_expected():
    assert _line(market_outlook("Federal Funds Rate", "USD", "3.75%", "4.00%", T)) == (
        "🎯 Все ждут: снижения ставки (3.75% против 4.00%) — фон для золота мягкий 🟢. "
        "Это уже в цене; движение даст факт: выше 3.75% → 🔴, ниже → 🟢.")


def test_missing_archive_skips_s2_s3_without_errors():
    outlook = market_outlook("Non-Farm Employment Change", "USD", "60K", "30K", T, history_for=lambda t: [])
    assert outlook["head"] == "🎯 Все ждут: более сильного рынка труда (60K против 30K) — фон для золота жёсткий 🔴."


def test_unknown_event_has_no_line():
    assert market_outlook("Congressional Elections", "USD", "", "", T) is None


def test_long_text_is_cut_to_the_limit_keeping_the_heaviest_reason():
    history = {
        "Core CPI m/m": [_rel(T - timedelta(days=29), forecast="0.2%"), _rel(T, "0.312345%", "0.512345%")],
        "PPI m/m": [_rel(T - timedelta(days=28), forecast="0.123456%"),
                    _rel(T + timedelta(days=1), "0.3%", "0.567891%")],
    }
    outlook = market_outlook("Core CPI m/m", "USD", "0.312345%", "0.112345%", T,
                             history_for=lambda t: history.get(t, []),
                             news_items=[_news("US core CPI preview: sticky core inflation expected to stay hotter")],
                             now_utc=NOW)
    _no_price_call(outlook)
    assert outlook["text"].startswith("В новостях ждут ускорения инфляции")
