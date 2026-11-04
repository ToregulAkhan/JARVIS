"""Hand-added macro events that the economic-calendar feed (faireconomy /
ForexFactory) never carries — elections, political deadlines, etc.

DISPLAY ONLY. These rows never enter calendar_block["events"]: they live in
their own calendar_block["manual_events"] key, so nothing that computes —
calendar_impact (verdict_for_event / compute_surprise), actuals extraction,
"Толпа ждёт", gold reaction, false_breakout_risk_note, the technical
analysis verdict / scenarios / zones / ATR / _alignment_score, the AI prompt
and AI summary — ever receives them. No forecast/previous/actual, no
direction for gold, no time of day, no countdown.

Adding an event = one more dict in MANUAL_EVENTS, nothing else:
  date        "YYYY-MM-DD", Kazakhstan local date
  title       display title
  importance  number of stars (2 or 3)
  note        one line shown under the title
  hide_after  "YYYY-MM-DD HH:MM", Kazakhstan local time (Asia/Qyzylorda,
              GMT+5 — the project's USER_TIMEZONE_OFFSET_HOURS); the event
              is hidden once local time is past this moment
"""
from __future__ import annotations

from datetime import date, datetime, timedelta, timezone

MANUAL_EVENTS: list[dict] = [
    {
        "date": "2026-11-03",
        "title": "Выборы в Конгресс США (midterms)",
        "importance": 3,
        "note": "Итоги придут ночью и утром 04.11 по Казахстану, время зависит от подсчёта. "
                "Возможна повышенная волатильность.",
        "hide_after": "2026-11-04 23:59",
    },
]

NO_VERDICT_LABEL = "без вердикта: влияние на золото заранее не определено"
# The event's date is already behind (local), but hide_after hasn't come
# yet — e.g. midterms on 03.11 while the count runs through 04.11. Such a
# row is shown among the PAST events, not under "Ожидаются".
PAST_STATUS_LABEL = "итоги подводятся"


def manual_events_for_week(
    now_utc: datetime, offset_hours: int,
    week_start_local: datetime, week_end_local: datetime,
    events: list[dict] | None = None,
) -> list[dict]:
    """Display rows for the manual events whose date falls inside the shown
    week and whose hide_after hasn't passed yet, sorted by date. A row
    whose date is already behind the local today carries past=True and
    status_label="итоги подводятся" (shown among past events). A broken
    entry is skipped, never allowed to break the rest of the block."""
    source = MANUAL_EVENTS if events is None else events
    tz = timezone(timedelta(hours=offset_hours))
    now_local = now_utc.astimezone(tz)
    rows: list[dict] = []
    for entry in source:
        try:
            day = date.fromisoformat(entry["date"])
            hide_after = datetime.strptime(entry["hide_after"], "%Y-%m-%d %H:%M").replace(tzinfo=tz)
            title = str(entry["title"])
            stars = int(entry["importance"])
        except (KeyError, TypeError, ValueError):
            continue
        if not (week_start_local.date() <= day <= week_end_local.date()):
            continue
        if now_local > hide_after:
            continue
        past = day < now_local.date()
        rows.append({
            "manual": True,
            "title": title,
            "stars": stars,
            "note": str(entry.get("note") or ""),
            "date_key": day.isoformat(),
            "date_local": day.strftime("%d.%m"),
            "verdict_label": NO_VERDICT_LABEL,
            "past": past,
            "status_label": PAST_STATUS_LABEL if past else "",
        })
    rows.sort(key=lambda r: r["date_key"])
    return rows
