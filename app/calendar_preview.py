"""Pre-release preview of a calendar event (CALENDAR_ACTUALS_ENABLED=false):
forecast/previous, what the forecast implies, and the 🔴/🟢/⚪ scenarios.

Plain-text lines, computed once here and shown as-is by Telegram and both
web renderers. Polarity, thresholds and mechanisms all come from
app.calendar_impact — this module only composes the wording. Jarvis never
guesses: without a polarity rule there is no 🔴/🟢 line.
"""
from __future__ import annotations

import re
from datetime import datetime, timedelta

from app.calendar_actuals import filter_candidate_news, short_source_name
from app.calendar_impact import (
    _mechanism_pair, classify_event, combo_member_short_name, expectation_for_event, mechanism_category,
)

SCENARIO_FLAT = "⚪ Совпадёт с прогнозом → сюрприза нет, сильного движения от самих цифр обычно не бывает"
NO_FORECAST = "❔ Прогноза нет — ожидание оценить нельзя"
NO_PREVIOUS = "❔ Предыдущего нет — ожидание оценить нельзя"
UNITS_DIFFER = "❔ Прогноз и пред. в разных единицах — ожидание оценить нельзя"
NO_NUMBERS = "❔ Нет ни прогноза, ни предыдущего — направление не оцениваем"
TONE_DEPENDENT = "⚪ Зависит от тона: жёсткий → золото↓, мягкий → золото↑. Заранее предсказать нельзя"
NO_RULE = "❔ Влияние на золото не определено — правила для этого события нет, направление не оцениваем"

# What a higher/lower forecast (vs previous) means, by mechanism category.
_EXPECTATION_WORDS: dict[str, tuple[str, str]] = {
    "inflation": ("ускорения инфляции", "замедления инфляции"),
    "labor_strong": ("более сильного рынка труда", "более слабого рынка труда"),
    "labor_weak": ("более слабого рынка труда", "более сильного рынка труда"),
    "growth": ("более сильной экономики", "более слабой экономики"),
    "generic": ("роста показателя", "снижения показателя"),
    "rate": ("повышения ставки", "снижения ставки"),
}


def _numbers_line(forecast: str, previous: str) -> str | None:
    parts = []
    if forecast:
        parts.append(f"Прогноз {forecast}")
    if previous:
        parts.append(f"Пред. {previous}")
    return " · ".join(parts) or None


def _member_lines(members: list[dict] | None) -> list[str]:
    """"Безработица: прогноз 4.2% · пред. 4.2%" for every non-main combo member."""
    lines = []
    for m in (members or [])[1:]:
        parts = []
        if m.get("forecast"):
            parts.append(f"прогноз {m['forecast']}")
        if m.get("previous"):
            parts.append(f"пред. {m['previous']}")
        if parts:
            lines.append(f"{combo_member_short_name(m['event'])}: " + " · ".join(parts))
    return lines


def _expectation_line(title: str, currency: str, forecast: str, previous: str, polarity: str) -> str:
    """📈/📉/➖ by forecast vs previous, or why it can't be judged."""
    if not forecast:
        return NO_FORECAST
    if not previous:
        return NO_PREVIOUS
    result = expectation_for_event(title, forecast, previous, currency)
    if result is None:
        return UNITS_DIFFER
    if result["direction"] == "flat":
        return "➖ Ожидание: прогноз ≈ предыдущему"
    category = "rate" if polarity == "rate_decision" else mechanism_category(title, polarity)
    up_word, down_word = _EXPECTATION_WORDS[category]
    if result["direction"] == "up":
        return f"📈 Ожидание: прогноз выше предыдущего → рынок ждёт {up_word}"
    return f"📉 Ожидание: прогноз ниже предыдущего → рынок ждёт {down_word}"


def _scenario_lines(title: str, polarity: str, forecast: str, previous: str) -> list[str]:
    above_text, below_text = _mechanism_pair(title, polarity)
    above, below = ("🔴", "🟢") if polarity == "higher_bad" else ("🟢", "🔴")
    if forecast:
        return [f"{above} Выше прогноза → {above_text}", f"{below} Ниже прогноза → {below_text}", SCENARIO_FLAT]
    # No forecast: compare with the previous value, and say so.
    above_text, below_text = above_text.replace(" ожиданий", ""), below_text.replace(" ожиданий", "")
    return [f"{above} Выше {previous} (пред.) → {above_text} · {below} Ниже {previous} (пред.) → {below_text}"]


def _rate_scenario_line(currency: str, forecast: str, previous: str) -> str:
    # A foreign central bank's hike strengthens its currency vs the dollar -> gold up.
    is_fed = (currency or "USD").upper() == "USD"
    hawk, dove = ("🔴", "золото↓"), ("🟢", "золото↑")
    if not is_fed:
        hawk, dove = dove, hawk
    if forecast:
        return (f"{hawk[0]} Выше прогноза (жёстче) → {hawk[1]} · {dove[0]} Ниже (мягче) → {dove[1]} · "
                "⚪ Совпадёт → смотри заявление и пресс-конференцию")
    return (f"{hawk[0]} Выше {previous} (пред.) (жёстче) → {hawk[1]} · "
            f"{dove[0]} Ниже {previous} (пред.) (мягче) → {dove[1]}")


# ---------------------------------------------------------------------------
# Previews from already collected news headlines (no AI)
# ---------------------------------------------------------------------------
PREVIEW_MAX_AHEAD = timedelta(hours=48)    # only for events due within 48h
PREVIEW_LOOKBACK = timedelta(hours=72)     # headlines up to 72h before the release
PREVIEW_MAX_SHOWN = 2

_PREVIEW_WORDS_RE = re.compile(
    r"\b(expected|preview|forecast to|seen|consensus|set to|awaited|on tap|ahead of)\b", re.IGNORECASE)
_UP_RE = re.compile(r"\b(pick(s|ed|ing)? up|accelerat\w*|ris(e|es|ing)|higher|hotter|strong\w*|sticky)\b",
                    re.IGNORECASE)
_DOWN_RE = re.compile(r"\b(slow\w*|cool\w*|eas(e|es|ing)|declin\w*|lower|soft\w*|weak\w*)\b", re.IGNORECASE)
# When a headline is about a market ("Gold rises ahead of US CPI"), its
# direction words describe that market, not the data.
_MARKET_WORDS_RE = re.compile(
    r"\b(gold|xau\w*|silver|dollar|usd|eur/usd|gbp/usd|usd/jpy|yields?|treasur\w*|stocks?|equities|"
    r"s&p|nasdaq|dow|oil|bitcoin)\b", re.IGNORECASE)


def preview_direction(headline: str) -> str | None:
    """"up" / "down" from the word list, None if unclear (none, both, or the
    words describe a market rather than the release)."""
    if _MARKET_WORDS_RE.search(headline):
        return None
    up, down = bool(_UP_RE.search(headline)), bool(_DOWN_RE.search(headline))
    if up == down:
        return None
    return "up" if up else "down"


def shown_previews(event_title: str, currency: str, event_time_utc: datetime,
                   news_items: list[dict], now_utc: datetime) -> list[dict]:
    """The (at most PREVIEW_MAX_SHOWN) preview headlines for one event, newest first."""
    window = [
        n for n in news_items
        if n.get("published_at") is not None
        and event_time_utc - PREVIEW_LOOKBACK <= n["published_at"] < event_time_utc
        and n["published_at"] <= now_utc
        and _PREVIEW_WORDS_RE.search(n.get("title") or "")
    ]
    matched = filter_candidate_news(event_title, currency, window,
                                    period_mode="exclude_other", reject_other_countries=True)
    return sorted(matched, key=lambda n: n["published_at"], reverse=True)[:PREVIEW_MAX_SHOWN]


def news_preview_lines(event_title: str, currency: str, event_time_utc: datetime,
                       news_items: list[dict], now_utc: datetime) -> list[str]:
    """📰 lines for one event, or [] (no line at all) when nothing qualifies.
    Never changes the 🔴/🟢 scenarios and adds no verdict of its own."""
    shown = shown_previews(event_title, currency, event_time_utc, news_items, now_utc)
    if not shown:
        return []
    sources = [short_source_name(n.get("source")) or (n.get("source") or "источник") for n in shown]
    directions = [preview_direction(n["title"]) for n in shown]
    if set(directions) == {"up", "down"}:
        up_src, down_src = sources[directions.index("up")], sources[directions.index("down")]
        return [f"📰 Из новостей: мнения расходятся — {up_src} ждёт роста, {down_src} снижения. "
                "Направление не подтверждено"]
    return [f"📰 Из новостей: «{n['title']}» — {src}" for n, src in zip(shown, sources)]


def event_preview_lines(title: str, currency: str, forecast: str | None, previous: str | None,
                        members: list[dict] | None = None) -> list[str]:
    forecast, previous = (forecast or "").strip(), (previous or "").strip()
    polarity = classify_event(title)
    if polarity == "unknown":
        return [NO_RULE]
    if polarity == "tone_dependent":
        return [TONE_DEPENDENT]
    lines: list[str] = []
    numbers = _numbers_line(forecast, previous)
    if numbers:
        lines.append(numbers)
    lines.extend(_member_lines(members))
    if not forecast and not previous:
        return lines + [NO_NUMBERS]
    lines.append(_expectation_line(title, currency, forecast, previous, polarity))
    if polarity == "rate_decision":
        lines.append(_rate_scenario_line(currency, forecast, previous))
    else:
        lines.extend(_scenario_lines(title, polarity, forecast, previous))
    return lines
