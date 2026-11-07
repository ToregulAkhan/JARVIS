"""«🎯 Все ждут», section 3: the line itself — head + 1–3 plain-Russian
reasons (heaviest first, with numbers) + the mechanism chain."""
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


def test_cpi_three_signals_down_with_all_three_reasons():
    history = {
        "CPI m/m": [_rel(T - timedelta(days=29), forecast="0.2%"), _rel(T, "0.3%", "0.2%")],  # in line last time
        "PPI m/m": [_rel(T - timedelta(days=28), forecast="0.2%"), _rel(T + timedelta(days=1), "0.3%", "0.5%")],
    }
    outlook = market_outlook("CPI m/m", "USD", "0.3%", "0.2%", T, history_for=lambda t: history.get(t, []),
                             news_items=[_news("US CPI preview: sticky inflation expected in October")], now_utc=NOW)
    assert outlook["head"] == "🎯 Все ждут: золото вниз."
    text = outlook["text"]
    assert "цены производителей (PPI) в прошлый раз вышли горячее прогноза (0.5% при прогнозе 0.2%)" in text
    assert text.startswith("В новостях ждут ускорения инфляции")
    assert "инфляция, по прогнозу, ускорится (0.3% против 0.2%)" in text
    assert text.endswith("Значит, ФРС жёстче → доллар↑ → золото↓.")
    assert "Но " not in text
    assert "сигнал" not in text and "вес" not in text and "S1" not in text
    assert len(_line(outlook)) <= MAX_OUTLOOK_CHARS


def test_ppi_forecast_below_previous_is_gold_up_with_one_reason():
    outlook = market_outlook("PPI m/m", "USD", "0.2%", "0.3%", T, history_for=lambda t: [])
    assert outlook["head"] == "🎯 Все ждут: золото вверх."
    assert outlook["text"] == ("Инфляция, по прогнозу, замедлится (0.2% против 0.3%). "
                               "Значит, ожидания смягчения ФРС растут → золото↑.")


def test_unemployment_rate_rising_forecast_is_gold_up_mirrored_wording():
    outlook = market_outlook("Unemployment Rate", "USD", "4.3%", "4.2%", T)
    assert outlook["head"] == "🎯 Все ждут: золото вверх."
    assert outlook["text"] == ("Безработица, по прогнозу, вырастет (4.3% против 4.2%) — рынок труда слабеет. "
                               "Значит, ожидания смягчения ФРС растут → золото↑.")


def test_tie_s1_up_vs_s2_down_resolved_by_news_down_and_minority_named():
    history = {"CPI m/m": [_rel(T - timedelta(days=29), forecast="0.2%"), _rel(T, "0.2%", "0.4%")]}
    outlook = market_outlook("CPI m/m", "USD", "0.2%", "0.4%", T, history_for=lambda t: history.get(t, []),
                             news_items=[_news("US CPI expected to run hotter in October")], now_utc=NOW)
    # S1 forecast 0.2 < 0.4 -> gold up (1); S2 last print 0.4 vs forecast 0.2, hotter -> gold down (1);
    # S4 hotter -> gold down (2). The S1/S2 tie is broken by the heavier news.
    assert outlook["head"] == "🎯 Все ждут: золото вниз."
    assert outlook["text"] == (
        "В новостях ждут ускорения инфляции, в прошлый раз инфляция вышла горячее прогноза (0.4% при прогнозе 0.2%). "
        "Но инфляция, по прогнозу, замедлится (0.2% против 0.4%) — это говорит об обратном. "
        "Значит, ФРС жёстче → доллар↑ → золото↓.")


def test_only_flat_forecast_is_no_surprise():
    outlook = market_outlook("CPI m/m", "USD", "0.2%", "0.2%", T)
    assert _line(outlook) == ("🎯 Все ждут: без сюрприза. Прогноз почти равен прошлому значению — "
                              "сильного движения от самих цифр не ждут.")


def test_no_data_is_unknown_no_forecast():
    assert _line(market_outlook("JOLTS Job Openings", "USD", "", "", T)) == "🎯 Чего ждёт рынок — неизвестно: прогноза нет."
    assert _line(market_outlook("Core PCE Price Index m/m", "USD", "", "0.2%", T, history_for=lambda t: [])) == \
        "🎯 Чего ждёт рынок — неизвестно: прогноза нет."


def test_fomc_without_preview_is_decided_by_tone():
    assert _line(market_outlook("FOMC Statement", "USD", "", "", T)) == \
        "🎯 Всё решит тон ФРС: жёсткий → золото вниз, мягкий → золото вверх."


def test_fomc_with_dovish_preview_is_gold_up():
    outlook = market_outlook("FOMC Statement", "USD", "", "", T,
                             news_items=[_news("Fed seen dovish at this week's FOMC meeting")], now_utc=NOW)
    assert outlook["head"] == "🎯 Все ждут: золото вверх."
    assert outlook["text"] == "В новостях ждут мягкой ФРС."


def test_rate_decision_cut_expected_is_gold_up():
    outlook = market_outlook("Federal Funds Rate", "USD", "3.75%", "4.00%", T)
    assert outlook["head"] == "🎯 Все ждут: золото вверх."
    assert outlook["text"] == ("Ставку, по прогнозу, снизят (3.75% против 4.00%). "
                               "Значит, доллар↓, доходности↓ → золото↑.")


def test_missing_archive_skips_s2_s3_without_errors():
    outlook = market_outlook("Non-Farm Employment Change", "USD", "60K", "30K", T, history_for=lambda t: [])
    assert outlook["head"] == "🎯 Все ждут: золото вниз."
    assert outlook["text"].startswith("Рынок труда, по прогнозу, окрепнет (60K против 30K).")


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
    assert len(_line(outlook)) <= MAX_OUTLOOK_CHARS
    assert outlook["text"].startswith("В новостях ждут ускорения инфляции")
