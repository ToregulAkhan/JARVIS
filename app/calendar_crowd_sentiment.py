""""Толпа ждёт" — what the market's own preview/expectation coverage (RSS
headlines already fetched for other purposes, never a new source) thinks
gold will do AFTER an upcoming ⭐⭐⭐ event releases. Distinct from
app/calendar_actuals.py (which extracts the ACTUAL figure once an event
has released): this one looks at forward-looking "preview/expect/..."
language for events that HAVEN'T released yet.

One AI call per event, over an already country+keyword+core+period
filtered (app.calendar_actuals.filter_candidate_news) AND preview-language
filtered pool — the model never free-associates from unrelated headlines.
"""
from __future__ import annotations

import json
import logging

from app.calendar_actuals import filter_candidate_news
from app.calendar_impact import classify_event

logger = logging.getLogger(__name__)

MIN_MATERIALS = 2

_PREVIEW_WORDS = (
    "preview", "expect", "expectation", "expectations", "consensus",
    "priced in", "fedwatch", "ahead of",
)
_FED_WORDS = ("fed", "fomc", "rate", "powell", "warsh", "hike", "cut", "pause")


def _is_fed_event(event_title: str) -> bool:
    return classify_event(event_title) in ("rate_decision", "tone_dependent")


def gather_crowd_materials(event_title: str, currency: str, news_items: list[dict]) -> list[dict]:
    """News items that are both (a) about THIS event (country/keyword/
    core/period-matched, same guards as the fact-extraction pipeline) and
    (b) forward-looking preview/expectation language — never a headline
    merely mentioning the event in passing."""
    candidates = filter_candidate_news(event_title, currency, news_items)
    is_fed = _is_fed_event(event_title)
    materials = []
    for item in candidates:
        title_lower = (item.get("title") or "").lower()
        if any(word in title_lower for word in _PREVIEW_WORDS):
            materials.append(item)
        elif is_fed and any(word in title_lower for word in _FED_WORDS):
            materials.append(item)
    return materials


_CROWD_PROMPT = """You analyze what the market's own preview/expectation coverage thinks
GOLD (XAUUSD) will do AFTER an upcoming economic event releases — based ONLY on the
headlines below (already filtered to this exact event).

Event: {event_title}

Headlines ({count} total):
{headlines}

Decide which direction the MAJORITY of these headlines expect GOLD to move after this
event (not the economic indicator itself — gold).

Respond ONLY with JSON:
{{"gold_direction": "UP"|"DOWN"|"MIXED", "reason": "<3-5 words in RUSSIAN, no digits>",
  "agree_count": <how many of the {count} headlines agree with gold_direction>}}

Use "MIXED" if opinions are genuinely split roughly evenly — don't force a side.
Do not add anything else."""


def _truncate_reason(reason: str, max_words: int = 6) -> str:
    words = reason.split()
    return " ".join(words[:max_words])


def ai_crowd_sentiment(event_title: str, materials: list[dict]) -> dict | None:
    """One AI call. Returns {"gold_direction": "UP"|"DOWN"|"MIXED",
    "reason": str, "materials_count": int, "agree_count": int} or None on
    any invalid/malformed response — never guessed, never raised."""
    count = len(materials)
    if count < MIN_MATERIALS:
        return None
    from app.ai_analyzer import ModelTask, _call_completion

    headlines_text = "\n".join(f"- {m.get('title', '')}" for m in materials[:10])
    prompt = _CROWD_PROMPT.format(event_title=event_title, count=count, headlines=headlines_text)
    reply = _call_completion(
        prompt, prompt, label="calendar_crowd_sentiment", task=ModelTask.CLASSIFY,
        disable_thinking=True, max_tokens=120,
    )
    if not reply:
        return None
    try:
        data = json.loads(reply.replace("```json", "").replace("```", "").strip())
    except (json.JSONDecodeError, TypeError):
        return None

    direction = data.get("gold_direction")
    reason = data.get("reason")
    agree_count = data.get("agree_count")
    if direction not in ("UP", "DOWN", "MIXED"):
        return None
    if not isinstance(reason, str) or not reason.strip():
        return None
    if not isinstance(agree_count, (int, float)):
        return None
    agree_count = max(0, min(int(agree_count), count))

    return {
        "gold_direction": direction,
        "reason": _truncate_reason(reason.strip()),
        # Code-counted, never the model's own echo — matches "код считает, не AI".
        "materials_count": count,
        "agree_count": agree_count,
    }


def format_crowd_line_ru(result: dict | None) -> str | None:
    if not result:
        return None
    direction = result["gold_direction"]
    if direction == "MIXED":
        return "🗣 Толпа ждёт: ⚪ мнения разделились"
    arrow = {"UP": "🟢↑", "DOWN": "🔴↓"}[direction]
    line = f"🗣 Толпа ждёт: золото {arrow} — {result['reason']} ({result['agree_count']} из {result['materials_count']})"
    count = result["materials_count"]
    if count and result["agree_count"] / count >= 0.8:
        line += " · всё в цене?"
    return line
