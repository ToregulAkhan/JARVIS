"""«🎯 Все ждут»: what the market expects for GOLD before a calendar release,
the way a trader guesses a direction without knowing the number.

Built only from data already at hand — no fact search, no AI, no FRED:
  S1 forecast vs previous (weight 1);
  S2 this event's last surprise: "previous" in the feed (= the last fact)
     vs the archived forecast of that release (weight 1);
  S3 the last surprise of a related, earlier release, the same way (weight 2);
  S4 news previews (weight 2).
A missing input just drops its signal. Polarity, thresholds and mechanisms
come from app.calendar_impact; previews from app.calendar_preview.
"""
from __future__ import annotations

import re
from datetime import datetime, timedelta
from typing import Callable

from app.calendar_impact import (
    NFP_KEYWORDS, classify_event, compute_surprise, expectation_for_event, is_adp_event,
)
from app.calendar_preview import preview_direction, shown_previews

WEIGHTS: dict[str, int] = {"forecast": 1, "last_surprise": 1, "related": 2, "news": 2}

# Related releases that came out earlier, by target-title keyword (first match wins).
RELATED_EVENTS: tuple[tuple[tuple[str, ...], tuple[str, ...]], ...] = (
    (("core pce",), ("Core CPI m/m",)),
    (("cpi",), ("PPI m/m",)),
    (NFP_KEYWORDS, ("ADP Non-Farm Employment Change", "ISM Services PMI", "ISM Manufacturing PMI")),
    (("ism services",), ("ISM Manufacturing PMI",)),
)

# Consecutive releases further apart than this mean one is missing from the
# archive — pairing them would compare a fact with the wrong forecast.
MAX_RELEASE_GAP = timedelta(days=40)
_GAP_FACTOR = 1.6

_HAWK_RE = re.compile(r"\b(hawkish\w*|hikes?|hiking|hold(s|ing)? higher|higher for longer|tighten\w*)\b",
                      re.IGNORECASE)
_DOVE_RE = re.compile(r"\b(dovish\w*|cuts?|cutting|eas(e|es|ing)|loosen\w*)\b", re.IGNORECASE)

HistoryFor = Callable[[str], list[dict]]


def related_titles(title: str) -> tuple[str, ...]:
    if is_adp_event(title):
        return ()
    lower = (title or "").lower()
    return next((related for keys, related in RELATED_EVENTS if any(k in lower for k in keys)), ())


def _gold(data_up: bool, polarity: str, currency: str) -> str:
    """Gold direction for a higher/lower print (or a hike/cut) of this event."""
    if polarity == "rate_decision":
        is_fed = (currency or "USD").upper() == "USD"
        gold_down = data_up if is_fed else not data_up
    elif polarity == "higher_bad":
        gold_down = data_up
    else:  # higher_good: more unemployment = weaker economy = gold up
        gold_down = not data_up
    return "down" if gold_down else "up"


def last_surprise(history: list[dict], before_utc: datetime, title: str) -> dict | None:
    """The latest release before `before_utc` whose fact is known: its
    forecast (archive) vs the next release's "previous". None if that
    release's fact is not known yet, the archive lacks it, or a release is
    missing in between."""
    rows = sorted(history, key=lambda r: r["time_utc"])
    gaps = [b["time_utc"] - a["time_utc"] for a, b in zip(rows, rows[1:])]
    max_gap = MAX_RELEASE_GAP if len(rows) < 3 else min(MAX_RELEASE_GAP, min(gaps) * _GAP_FACTOR)
    for released, following in zip(rows, rows[1:]):
        if not (released["time_utc"] < before_utc <= following["time_utc"]):
            continue
        if following["time_utc"] - released["time_utc"] > max_gap:
            return None
        surprise = compute_surprise(following.get("previous"), released.get("forecast"), title)
        if surprise is None:
            return None
        return {"fact": following["previous"].strip(), "forecast": released["forecast"].strip(),
                "direction": "in_line" if surprise["in_line"] else surprise["direction"],
                "released_utc": released["time_utc"]}
    return None


def _surprise_signal(kind: str, surprise: dict | None, polarity: str, currency: str, **extra) -> dict | None:
    if surprise is None:
        return None
    gold = None if surprise["direction"] == "in_line" else _gold(surprise["direction"] == "above", polarity, currency)
    return {"kind": kind, "weight": WEIGHTS[kind], "gold": gold, "fact": surprise["fact"],
            "forecast": surprise["forecast"], "data_up": surprise["direction"] == "above", **extra}


# FOMC statement / press conference / Fed speeches have no headline search
# terms of their own; their previews are the same Fed-meeting headlines as
# the rate decision's.
_FED_MEETING_TITLE = "Federal Funds Rate"


def _news_signal(title: str, currency: str, polarity: str, event_time_utc: datetime,
                 news_items: list[dict], now_utc: datetime) -> dict | None:
    search_title = _FED_MEETING_TITLE if polarity == "tone_dependent" and currency == "USD" else title
    shown = shown_previews(search_title, currency, event_time_utc, news_items, now_utc)
    directions = set()
    for item in shown:
        headline = item.get("title") or ""
        if polarity in ("tone_dependent", "rate_decision"):
            hawk, dove = bool(_HAWK_RE.search(headline)), bool(_DOVE_RE.search(headline))
            direction = None if hawk == dove else ("up" if hawk else "down")
        else:
            direction = preview_direction(headline)
        if direction:
            directions.add(direction)
    if not directions:
        return None
    if len(directions) > 1:  # "мнения расходятся" = signal 0
        return {"kind": "news", "weight": WEIGHTS["news"], "gold": None, "data_up": None}
    data_up = directions == {"up"}
    if polarity == "tone_dependent":
        gold = "down" if data_up else "up"  # hawkish -> gold down
    else:
        gold = _gold(data_up, polarity, currency)
    return {"kind": "news", "weight": WEIGHTS["news"], "gold": gold, "data_up": data_up}


def collect_signals(title: str, currency: str, forecast: str | None, previous: str | None,
                    event_time_utc: datetime, *, history_for: HistoryFor | None = None,
                    news_items: list[dict] | None = None, now_utc: datetime | None = None) -> list[dict]:
    """S1–S4 for one upcoming event. Each: {"kind", "weight", "gold": "up" |
    "down" | None (neutral), ...details}. `news_items` None = no S4 (the
    block only looks for previews close to ⭐⭐⭐ releases)."""
    polarity = classify_event(title)
    if polarity == "unknown":
        return []
    signals: list[dict] = []
    if polarity != "tone_dependent":
        expectation = expectation_for_event(title, forecast, previous, currency)
        if expectation is not None:
            flat = expectation["direction"] == "flat"
            signals.append({
                "kind": "forecast", "weight": WEIGHTS["forecast"],
                "gold": None if flat else _gold(expectation["direction"] == "up", polarity, currency),
                "data_up": None if flat else expectation["direction"] == "up",
                "forecast": (forecast or "").strip(), "previous": (previous or "").strip(),
            })
    if polarity in ("higher_bad", "higher_good") and history_for is not None:
        own = _surprise_signal("last_surprise", last_surprise(history_for(title), event_time_utc, title),
                               polarity, currency)
        if own:
            signals.append(own)
        related = []
        for related_title in related_titles(title):
            surprise = last_surprise(history_for(related_title), event_time_utc, related_title)
            if surprise is not None:
                related.append((surprise["released_utc"], related_title, surprise))
        if related:
            _, related_title, surprise = max(related, key=lambda r: r[0])
            signal = _surprise_signal("related", surprise, classify_event(related_title), currency,
                                      related_title=related_title)
            if signal:
                signals.append(signal)
    if news_items:
        news = _news_signal(title, currency, polarity, event_time_utc, news_items, now_utc or event_time_utc)
        if news:
            signals.append(news)
    return signals


# A zero sum goes to the heaviest signal; among equals, news first.
TIE_PRIORITY: tuple[str, ...] = ("news", "related", "forecast", "last_surprise")


def decide_direction(signals: list[dict], polarity: str) -> str:
    """"up" / "down" (gold) whenever any signal points somewhere; "flat" when
    the only thing known is forecast ≈ previous; "tone" for a tone event
    without a preview; "unknown" when nothing is known."""
    directional = [s for s in signals if s.get("gold")]
    if directional:
        total = sum(s["weight"] * (1 if s["gold"] == "up" else -1) for s in directional)
        if total:
            return "up" if total > 0 else "down"
        return min(directional, key=lambda s: TIE_PRIORITY.index(s["kind"]))["gold"]
    if polarity == "tone_dependent":
        return "tone"
    if any(s["kind"] == "forecast" for s in signals):
        return "flat"
    return "unknown"
