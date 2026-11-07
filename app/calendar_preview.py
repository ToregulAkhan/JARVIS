"""Pre-release preview of a calendar event (CALENDAR_ACTUALS_ENABLED=false):
forecast/previous, what the forecast implies, and the 🔴/🟢/⚪ scenarios.

Plain-text lines, computed once here and shown as-is by Telegram and both
web renderers. Polarity, thresholds and mechanisms all come from
app.calendar_impact — this module only composes the wording. Jarvis never
guesses: without a polarity rule there is no 🔴/🟢 line.
"""
from __future__ import annotations

from app.calendar_impact import (
    _mechanism_pair, classify_event, combo_member_short_name, expectation_for_event, mechanism_category,
)

SCENARIO_FLAT = "⚪ Совпадёт с прогнозом → сюрприза нет, сильного движения от самих цифр обычно не бывает"

# What a higher/lower forecast (vs previous) means, by mechanism category.
_EXPECTATION_WORDS: dict[str, tuple[str, str]] = {
    "inflation": ("ускорения инфляции", "замедления инфляции"),
    "labor_strong": ("более сильного рынка труда", "более слабого рынка труда"),
    "labor_weak": ("более слабого рынка труда", "более сильного рынка труда"),
    "growth": ("более сильной экономики", "более слабой экономики"),
    "generic": ("роста показателя", "снижения показателя"),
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


def _expectation_line(title: str, currency: str, forecast: str, previous: str, polarity: str) -> str | None:
    result = expectation_for_event(title, forecast, previous, currency)
    if result is None:
        return None
    if result["direction"] == "flat":
        return "➖ Ожидание: прогноз ≈ предыдущему"
    up_word, down_word = _EXPECTATION_WORDS[mechanism_category(title, polarity)]
    if result["direction"] == "up":
        return f"📈 Ожидание: прогноз выше предыдущего → рынок ждёт {up_word}"
    return f"📉 Ожидание: прогноз ниже предыдущего → рынок ждёт {down_word}"


def _scenario_lines(title: str, polarity: str) -> list[str]:
    above_text, below_text = _mechanism_pair(title, polarity)
    above, below = ("🔴", "🟢") if polarity == "higher_bad" else ("🟢", "🔴")
    return [f"{above} Выше прогноза → {above_text}", f"{below} Ниже прогноза → {below_text}", SCENARIO_FLAT]


def event_preview_lines(title: str, currency: str, forecast: str | None, previous: str | None,
                        members: list[dict] | None = None) -> list[str]:
    forecast, previous = (forecast or "").strip(), (previous or "").strip()
    polarity = classify_event(title)
    lines: list[str] = []
    numbers = _numbers_line(forecast, previous)
    if numbers:
        lines.append(numbers)
    lines.extend(_member_lines(members))
    if polarity in ("higher_bad", "higher_good") and forecast and previous:
        expectation = _expectation_line(title, currency, forecast, previous, polarity)
        if expectation:
            lines.append(expectation)
        lines.extend(_scenario_lines(title, polarity))
    return lines
