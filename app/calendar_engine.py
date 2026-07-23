"""
Calendar engine — fetches today's economic events from the ForexFactory calendar feed.
"""

import logging
import time
from datetime import datetime, timezone, timedelta

import requests

logger = logging.getLogger(__name__)

CALENDAR_URL = "https://nfs.faireconomy.media/ff_calendar_thisweek.json"
REQUEST_TIMEOUT = 10
_CALENDAR_CACHE_TTL = 20 * 60  # 20 minutes in seconds

# Module-level in-memory cache:
# _calendar_cache_raw  -> raw JSON list from ForexFactory
# _calendar_cache_date -> the UTC date ("YYYY-MM-DD") that was current when the
#                         data was fetched. Used to identify stale data when
#                         the day rolls over, even within the same TTL window.
# _calendar_cache_ts   -> monotonic time when the cache was written.
_calendar_cache_raw: list | None = None
_calendar_cache_date: str = ""
_calendar_cache_ts: float = 0.0

IMPORTANCE_MAP = {
    "High": "High",
    "Medium": "Medium",
    "Low": "Low",
}

# ForexFactory's "country" field is actually the currency code (USD, EUR, ...).
# Map each code to a Russian country/region name for display purposes.
CURRENCY_TO_COUNTRY_RU = {
    "USD": "США",
    "CAD": "Канада",
    "NZD": "Новая Зеландия",
    "AUD": "Австралия",
    "JPY": "Япония",
    "CNY": "Китай",
    "GBP": "Великобритания",
    "CHF": "Швейцария",
    "EUR": "Еврозона",
    "RUB": "Россия",
}

# Countries/regions the user wants events for. EUR is kept because Germany,
# France and Austria report their national data under the EUR currency code
# on ForexFactory (the event title usually names the country, e.g.
# "German ZEW Economic Sentiment", "French Flash CPI").
DEFAULT_ALLOWED_CURRENCIES = {
    "USD",  # США
    "CAD",  # Канада
    "NZD",  # Новая Зеландия
    "AUD",  # Австралия
    "JPY",  # Япония
    "CNY",  # Китай
    "GBP",  # Великобритания
    "EUR",  # Германия / Франция / Австрия (Еврозона)
    "RUB",  # Россия
}

# Keywords found in EUR event titles that let us show the specific
# Eurozone country instead of the generic "Еврозона" label.
_EUR_TITLE_COUNTRY_HINTS = [
    ("german", "Германия"),
    ("germany", "Германия"),
    ("french", "Франция"),
    ("france", "Франция"),
    ("austrian", "Австрия"),
    ("austria", "Австрия"),
]


def _country_name_ru(currency: str, title: str) -> str:
    """Resolve a display country name in Russian for a given event."""
    if currency == "EUR":
        title_lower = (title or "").lower()
        for hint, name in _EUR_TITLE_COUNTRY_HINTS:
            if hint in title_lower:
                return name
    return CURRENCY_TO_COUNTRY_RU.get(currency, currency)


def _to_local_time(iso_str: str, offset_hours: int) -> str:
    """Convert an ISO-8601 datetime string to local HH:MM.

    The ForexFactory feed uses America/New_York timezone (-04:00 or -05:00).
    This function parses the aware datetime, converts it to the user's local
    timezone, and returns just the time as "HH:MM".

    Parameters
    ----------
    iso_str : str
        ISO-8601 string like "2026-07-22T15:00:00-04:00".
    offset_hours : int
        User's timezone offset in hours (e.g. +5 for UTC+5).

    Returns
    -------
    str
        Local time "HH:MM" string, or empty string on parse failure.
    """
    try:
        dt = datetime.fromisoformat(iso_str)
        target_tz = timezone(timedelta(hours=offset_hours))
        local_dt = dt.astimezone(target_tz)
        return local_dt.strftime("%H:%M")
    except (ValueError, TypeError):
        return ""


def _today_local_str(offset_hours: int) -> str:
    """Return today's date as YYYY-MM-DD in the user's local timezone."""
    target_tz = timezone(timedelta(hours=offset_hours))
    return datetime.now(target_tz).strftime("%Y-%m-%d")


def get_today_events(
    min_importance: str = "medium",
    allowed_currencies: set[str] | None = DEFAULT_ALLOWED_CURRENCIES,
    offset_hours: int = 5,
) -> list[dict]:
    """
    Download the ForexFactory calendar feed and return today's events
    filtered by importance, country, and user's local timezone.

    Parameters
    ----------
    min_importance : str
        One of "medium" (default) or "high".
        - "medium" → keep High and Medium events (Low is always excluded).
        - "high"   → keep only High events.
    allowed_currencies : set[str] | None
        Currency codes to keep (ForexFactory tags each event with a currency
        code, not a country). Defaults to DEFAULT_ALLOWED_CURRENCIES.
        Pass None to disable the country filter entirely.
    offset_hours : int
        User's timezone offset in hours (e.g. 5 for UTC+5).
        The feed is in America/New_York time, so this drives both the
        local date filter and the time output.

    Returns
    -------
    list[dict]
        Each dict has keys: time (local HH:MM), country (Russian name),
        currency, event, importance, forecast, previous.
        Returns an empty list on any error.
    """
    global _calendar_cache_raw, _calendar_cache_date, _calendar_cache_ts

    today_utc = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    now = time.monotonic()

    # --- cache hit? (same UTC day AND still within TTL) ---
    cache_hit = (
        _calendar_cache_raw is not None
        and _calendar_cache_date == today_utc
        and (now - _calendar_cache_ts) < _CALENDAR_CACHE_TTL
    )

    if cache_hit:
        data = _calendar_cache_raw
    else:
        try:
            resp = requests.get(CALENDAR_URL, timeout=REQUEST_TIMEOUT)
            resp.raise_for_status()
            data = resp.json()
        except requests.HTTPError as http_err:
            status = getattr(http_err.response, "status_code", None)
            if status == 429:
                logger.warning(
                    "Rate limited by ForexFactory (429). "
                    "Using cached/stale data if available."
                )
                if _calendar_cache_raw is not None:
                    data = _calendar_cache_raw
                else:
                    logger.warning(
                        "Rate limited on very first fetch — no cache yet, returning empty list."
                    )
                    return []
            else:
                logger.warning("Failed to fetch calendar feed from %s", CALENDAR_URL, exc_info=True)
                if _calendar_cache_raw is not None:
                    data = _calendar_cache_raw
                else:
                    return []
        except Exception:
            logger.warning("Failed to fetch calendar feed from %s", CALENDAR_URL, exc_info=True)
            if _calendar_cache_raw is not None:
                data = _calendar_cache_raw
            else:
                return []
        else:
            _calendar_cache_raw = data
            _calendar_cache_date = today_utc
            _calendar_cache_ts = now

    target_tz = timezone(timedelta(hours=offset_hours))
    today_local = datetime.now(target_tz).date()

    result: list[dict] = []

    for item in data:
        raw_date_str = item.get("date", "")
        if not raw_date_str:
            continue

        # Parse the feed's aware datetime and convert to local timezone
        try:
            dt_feed = datetime.fromisoformat(raw_date_str)
        except (ValueError, TypeError):
            continue
        local_dt = dt_feed.astimezone(target_tz)

        # --- date filter: keep only events whose local date is today ---
        if local_dt.date() != today_local:
            continue

        # --- importance filter (Low is always excluded) ---
        importance = item.get("impact", "")
        if importance not in IMPORTANCE_MAP or importance == "Low":
            continue

        if min_importance == "high" and importance != "High":
            continue

        # --- country / currency filter ---
        currency = item.get("country", "")
        if allowed_currencies is not None and currency not in allowed_currencies:
            continue

        title = item.get("title", "")

        result.append(
            {
                "time": local_dt.strftime("%H:%M"),
                "country": _country_name_ru(currency, title),
                "currency": currency,
                "event": title,
                "importance": importance,
                "forecast": item.get("forecast", ""),
                "previous": item.get("previous", ""),
            }
        )

    return result
