"""
Calendar engine — fetches today's economic events from the ForexFactory calendar feed.
"""

import logging
from datetime import datetime, timezone

import requests

logger = logging.getLogger(__name__)

CALENDAR_URL = "https://nfs.faireconomy.media/ff_calendar_thisweek.json"
REQUEST_TIMEOUT = 10

IMPORTANCE_MAP = {
    "High": "High",
    "Medium": "Medium",
    "Low": "Low",
}


def _parse_time(iso_str: str) -> str:
    """Extract HH:MM (UTC) from an ISO‑like datetime string."""
    try:
        dt = datetime.fromisoformat(iso_str)
        return dt.strftime("%H:%M")
    except (ValueError, TypeError):
        return ""


def _today_utc_str() -> str:
    """Return today's date as YYYY-MM-DD in UTC."""
    return datetime.now(timezone.utc).strftime("%Y-%m-%d")


def get_today_events(min_importance: str = "medium") -> list[dict]:
    """
    Download the ForexFactory calendar feed and return today's events
    filtered by importance.

    Parameters
    ----------
    min_importance : str
        One of "medium" (default) or "high".
        - "medium" → keep High and Medium events.
        - "high"   → keep only High events.

    Returns
    -------
    list[dict]
        Each dict has keys: time, country, event, importance, forecast, previous.
        Returns an empty list on any error.
    """
    try:
        resp = requests.get(CALENDAR_URL, timeout=REQUEST_TIMEOUT)
        resp.raise_for_status()
        data = resp.json()
    except Exception:
        logger.warning("Failed to fetch calendar feed from %s", CALENDAR_URL, exc_info=True)
        return []

    today = _today_utc_str()
    result: list[dict] = []

    for item in data:
        # --- date filter ---
        event_date = item.get("date", "")
        if not event_date.startswith(today):
            continue

        # --- importance filter ---
        importance = item.get("impact", "")
        if importance not in IMPORTANCE_MAP:
            continue

        if min_importance == "high" and importance != "High":
            continue
        if min_importance == "medium" and importance == "Low":
            continue

        result.append(
            {
                "time": _parse_time(event_date),
                "country": item.get("country", ""),
                "event": item.get("title", ""),
                "importance": importance,
                "forecast": item.get("forecast", ""),
                "previous": item.get("previous", ""),
            }
        )

    return result