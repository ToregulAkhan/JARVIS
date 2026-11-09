"""
Calendar engine — fetches today's economic events from the ForexFactory calendar feed.
"""

import json
import logging
import time
from datetime import datetime, timezone, timedelta
from pathlib import Path

import requests

from app.calendar_impact import NFP_KEYWORDS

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

# Separate, much shorter rate-limit for the "important events" window feed
# (get_events_in_window): a forced early refresh is only allowed when an
# in-window event has already released but the feed still shows no actual
# value — and even then, never more often than this, so a stuck feed can't
# make us hammer ForexFactory every request.
_WINDOW_FORCE_REFRESH_MIN_INTERVAL = 5 * 60
# None = never refreshed yet. Not 0.0: time.monotonic() counts from OS boot,
# so 0.0 blocked the first refresh for 5 minutes after switching the PC on.
_window_force_refresh_ts: float | None = None

# On-disk fallback for when ForexFactory is unreachable (429/network) AND
# the in-memory cache is also empty (e.g. right after a restart) — the
# alternative today is an empty calendar block with no explanation. This
# is a dedicated file (see settings.CALENDAR_FEED_SNAPSHOT_PATH); it never
# reads or writes any other file under data/.
_calendar_snapshot_stale: bool = False
_calendar_snapshot_as_of_utc: str | None = None


def _snapshot_path() -> Path:
    from app.config import settings
    return Path(settings.CALENDAR_FEED_SNAPSHOT_PATH)


def _save_calendar_snapshot(data: list) -> None:
    try:
        path = _snapshot_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        payload = {"fetched_at_utc": datetime.now(timezone.utc).isoformat(), "data": data}
        path.write_text(json.dumps(payload), encoding="utf-8")
    except Exception:
        logger.warning("Could not save calendar feed snapshot", exc_info=True)


def _load_calendar_snapshot() -> tuple[list, str] | None:
    try:
        path = _snapshot_path()
        if not path.exists():
            return None
        payload = json.loads(path.read_text(encoding="utf-8"))
        data = payload.get("data")
        as_of = payload.get("fetched_at_utc")
        if not isinstance(data, list) or not as_of:
            return None
        return data, as_of
    except Exception:
        logger.warning("Could not load calendar feed snapshot", exc_info=True)
        return None


def calendar_feed_status() -> dict:
    """Whether the calendar is currently serving a stale on-disk snapshot
    (ForexFactory unreachable, no in-memory cache either) and since when —
    for the "календарь от HH:MM" display marker."""
    return {"stale": _calendar_snapshot_stale, "as_of_utc": _calendar_snapshot_as_of_utc}


def _fallback_to_snapshot() -> list:
    """Last resort when ForexFactory is unreachable AND there's no
    in-memory cache (e.g. right after a restart): serve the last
    successfully fetched feed from disk, flagged as stale via
    calendar_feed_status(). An empty list (not stale) if there's no
    snapshot either."""
    global _calendar_snapshot_stale, _calendar_snapshot_as_of_utc
    snapshot = _load_calendar_snapshot()
    if snapshot is None:
        return []
    data, as_of = snapshot
    _calendar_snapshot_stale = True
    _calendar_snapshot_as_of_utc = as_of
    return data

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


# ---------------------------------------------------------------------------
# Gold (XAUUSD) impact explanations
# ---------------------------------------------------------------------------
# Static, rule-based mapping from event-title keywords to a short Russian
# explanation of how that macro event tends to affect gold. Purely keyword
# driven — no AI call, no network. The first matching rule wins, so more
# specific patterns must come before more general ones (e.g. "Non-Farm"
# before "Employment"). Events that don't match any rule simply get no
# explanation line (we never print "не влияет").
_EMPLOYMENT_EXPLANATION = (
    "Сильные данные по занятости укрепляют доллар и снижают ожидания смягчения ФРС — обычно давит на золото; "
    "слабые данные — поддерживают золото."
)
_GOLD_IMPACT_RULES: list[tuple[str, set[str], str]] = [
    # Same keyword list as calendar_impact (incl. FF's "Non-Farm Employment Change").
    *[(kw, {"USD"}, _EMPLOYMENT_EXPLANATION) for kw in NFP_KEYWORDS],
    (
        "unemployment claims",
        {"USD"},
        "Рост заявок на пособие по безработице сигнализирует об ослаблении экономики США и повышает ожидания снижения ставки — обычно поддерживает золото.",
    ),
    (
        "unemployment rate",
        {"USD"},
        "Рост безработицы повышает ожидания смягчения политики ФРС — обычно поддерживает золото; снижение безработицы — давит на золото.",
    ),
    (
        "cpi",
        {"USD"},
        "Инфляционные данные напрямую влияют на ожидания по ставке ФРС: высокая инфляция повышает шансы ужесточения (давит на золото), низкая — наоборот поддерживает золото как защиту от инфляции.",
    ),
    (
        "pce price index",
        {"USD"},
        "Ключевой инфляционный индикатор для ФРС — так же, как CPI, сильно двигает ожидания по ставке и, соответственно, золото.",
    ),
    (
        "ppi",
        {"USD"},
        "Индекс цен производителей — опережающий индикатор потребительской инфляции, влияет на ожидания по ставке ФРС и, соответственно, на золото.",
    ),
    (
        "federal funds rate",
        {"USD"},
        "Решение по ставке — один из главных драйверов золота: повышение ставки укрепляет доллар и повышает доходность облигаций (давит на золото вниз), снижение — поддерживает золото.",
    ),
    (
        "fomc statement",
        {"USD"},
        "Заявление ФРС задаёт тон по будущей денежно-кредитной политике — рынок золота реагирует на сигналы о будущих ставках сильнее, чем на само текущее решение.",
    ),
    (
        "fomc press conference",
        {"USD"},
        "На пресс-конференции председатель ФРС даёт сигналы о будущей политике — часто вызывает резкую волатильность по золоту сильнее, чем сам релиз ставки.",
    ),
    (
        "fomc",
        {"USD"},
        "Решения и комментарии ФРС — один из главных факторов для золота через ожидания по ставке и курс доллара.",
    ),
    (
        "gdp",
        {"USD"},
        "Данные по ВВП отражают силу экономики США и влияют на ожидания по ставке ФРС — сильный ВВП обычно давит на золото, слабый — поддерживает.",
    ),
    (
        "retail sales",
        {"USD"},
        "Розничные продажи — индикатор потребительской активности в США, влияет на ожидания по ставке ФРС и курс доллара, косвенно двигает золото.",
    ),
    (
        "ism manufacturing",
        {"USD"},
        "Индекс деловой активности в промышленности — индикатор состояния экономики США, влияет на ожидания по ставке и доллар, косвенно двигает золото.",
    ),
    (
        "ism services",
        {"USD"},
        "Индекс деловой активности в сфере услуг — аналогично промышленному PMI, влияет на ожидания по ставке ФРС и, соответственно, на золото.",
    ),
    (
        "consumer confidence",
        {"USD"},
        "Индекс потребительской уверенности отражает настроения в экономике США и может сдвигать ожидания по ставке ФРС, что влияет на золото.",
    ),
    (
        "trimmed mean cpi",
        {"AUD"},
        "Базовая инфляция Австралии влияет на ожидания по ставке RBA и курс AUD — на золото влияет слабее, чем аналогичные данные по США, но всё же значимо через общий аппетит к риску и доллар.",
    ),
]


def explain_gold_impact(event_title: str, currency: str) -> str | None:
    """Return a short Russian explanation of how this calendar event tends to
    affect gold (XAUUSD), or None if this event is not meaningfully linked to
    gold. Purely rule-based (keyword match) — no AI call, no network.
    """
    if not event_title:
        return None
    title_lower = event_title.lower()
    currency_upper = (currency or "").upper()
    for keyword, currencies, explanation in _GOLD_IMPACT_RULES:
        if keyword in title_lower and currency_upper in currencies:
            return explanation
    return None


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


def _calendar_value(item: dict, field: str) -> str:
    """Read a calendar value defensively across feed key variants.

    The public ForexFactory feed normally uses lowercase ``actual``,
    ``forecast`` and ``previous``. Some mirrors/exporters have emitted title
    case or ``act``/``actualValue``; accepting those variants prevents Actual
    from silently becoming an empty string while Forecast/Previous still work.
    """
    aliases = {
        "actual": ("actual", "Actual", "act", "actualValue"),
        "forecast": ("forecast", "Forecast", "fcst", "forecastValue"),
        "previous": ("previous", "Previous", "prev", "previousValue"),
    }.get(field, (field,))
    for key in aliases:
        value = item.get(key)
        if value is not None and str(value).strip() != "":
            return str(value).strip()
    return ""


def _fetch_calendar_raw(url: str = CALENDAR_URL, force: bool = False) -> list[dict]:
    """Fetch raw calendar JSON from ForexFactory with cache/error handling.

    This is the shared fetch/cache logic used by both get_today_events() and
    get_week_events(). It respects the module-level cache and TTL, and falls
    back to stale cache on rate-limit / network errors.

    Parameters
    ----------
    url : str
        The calendar feed URL. Defaults to this week; pass last-week URL for
        backfill.
    force : bool
        Bypass the TTL cache-hit check and refetch now, still writing the
        result into the shared cache afterwards. Used only by
        get_events_in_window()'s rate-limited early-refresh path (see
        _WINDOW_FORCE_REFRESH_MIN_INTERVAL) — never set this from a plain
        polling loop, it does not relax ForexFactory's own rate limits.

    Returns
    -------
    list[dict]
        Raw parsed JSON list, or an empty list on hard failure.
    """
    global _calendar_cache_raw, _calendar_cache_date, _calendar_cache_ts
    global _calendar_snapshot_stale, _calendar_snapshot_as_of_utc

    today_utc = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    now = time.monotonic()

    # --- cache hit? (same UTC day AND still within TTL) ---
    # Note: we only reuse cache when fetching the default this-week URL.
    # For backfill (last week), we always fetch fresh.
    cache_hit = (
        not force
        and url == CALENDAR_URL
        and _calendar_cache_raw is not None
        and _calendar_cache_date == today_utc
        and (now - _calendar_cache_ts) < _CALENDAR_CACHE_TTL
    )

    if cache_hit:
        return _calendar_cache_raw

    try:
        resp = requests.get(url, timeout=REQUEST_TIMEOUT)
        resp.raise_for_status()
        data = resp.json()
    except requests.HTTPError as http_err:
        status = getattr(http_err.response, "status_code", None)
        if status == 429:
            logger.warning(
                "Rate limited by ForexFactory (429) for %s; serving cached data. "
                "Using cached/stale data if available.",
                url,
            )
            if _calendar_cache_raw is not None:
                return _calendar_cache_raw
            logger.warning("Rate limited on very first fetch — no cache yet, trying on-disk snapshot.")
            return _fallback_to_snapshot()
        else:
            logger.warning("Failed to fetch calendar feed from %s", url, exc_info=True)
            if _calendar_cache_raw is not None:
                return _calendar_cache_raw
            return _fallback_to_snapshot()
    except Exception:
        logger.warning("Failed to fetch calendar feed from %s", url, exc_info=True)
        if _calendar_cache_raw is not None:
            return _calendar_cache_raw
        return _fallback_to_snapshot()
    else:
        # Only update the module-level cache for the default this-week URL
        if url == CALENDAR_URL:
            _calendar_cache_raw = data
            _calendar_cache_date = today_utc
            _calendar_cache_ts = now
            _calendar_snapshot_stale = False
            _calendar_snapshot_as_of_utc = None
            _save_calendar_snapshot(data)
        if data:
            sample = [it for it in data if it.get("country") == "GBP" and "GDP" in it.get("title", "")]
            logger.debug("Calendar raw feed sample (%d items): %r", len(data), sample[:3] if sample else data[:1])
        return data


def _enrich_events_from_archive_in_range(result: list[dict], db, day_start, day_end) -> list[dict]:
    """Fill missing live values (actual/forecast/previous) for `result` from
    EconomicEvent rows whose naive-local event_date falls in [day_start,
    day_end), without fetching the feed. Shared by enrich_today_events_from_archive
    (single local day) and get_events_in_window (a rolling UTC window)."""
    if db is None or not result:
        return result
    from app.models import EconomicEvent
    currencies = {row["currency"] for row in result}
    titles = {row["event"] for row in result}
    archived = (db.query(EconomicEvent)
                .filter(EconomicEvent.currency.in_(currencies))
                .filter(EconomicEvent.title.in_(titles))
                .filter(EconomicEvent.event_date >= day_start,
                        EconomicEvent.event_date < day_end)
                .all())
    by_key = {}
    for row in archived:
        key = (row.currency, row.title)
        current = by_key.get(key)
        if current is None or (row.actual and not current.actual) or (row.id > current.id):
            by_key[key] = row
    for row in result:
        archived_row = by_key.get((row["currency"], row["event"]))
        if archived_row is None:
            continue
        if not row.get("actual") and archived_row.actual:
            row["actual"] = archived_row.actual
            # Carries the "news_regex"/"news_ai" provenance (see
            # app/calendar_actuals.py) along with the fact itself, so a
            # previously-extracted actual still shows its source marker
            # on a later run that reuses the archive instead of
            # re-extracting from RSS.
            row["actual_source"] = archived_row.actual_source
            row["actual_source_title"] = archived_row.actual_source_title
        if not row.get("forecast") and archived_row.forecast:
            row["forecast"] = archived_row.forecast
        if not row.get("previous") and archived_row.previous:
            row["previous"] = archived_row.previous
    return result


def enrich_today_events_from_archive(result: list[dict], db, offset_hours: int = 5) -> list[dict]:
    """Fill missing live values from EconomicEvent without fetching the feed."""
    local_today = datetime.now(timezone(timedelta(hours=offset_hours))).date()
    day_start = datetime.combine(local_today, datetime.min.time())
    day_end = day_start + timedelta(days=1)
    return _enrich_events_from_archive_in_range(result, db, day_start, day_end)


def _row_from_item(item: dict, target_tz: timezone) -> dict | None:
    """Build one calendar_engine output row from a raw feed item, or None
    if the item has no usable date/importance. Shared by get_today_events(),
    get_week_events() and get_events_in_window() so the row shape (and its
    actual/forecast/previous parsing) never drifts between them."""
    raw_date_str = item.get("date", "")
    if not raw_date_str:
        return None
    try:
        dt_feed = datetime.fromisoformat(raw_date_str)
    except (ValueError, TypeError):
        return None
    local_dt = dt_feed.astimezone(target_tz)

    importance = item.get("impact", "")
    if importance not in IMPORTANCE_MAP or importance == "Low":
        return None

    currency = item.get("country", "")
    title = item.get("title", "")

    return {
        "time": local_dt.strftime("%H:%M"),
        "time_utc": dt_feed.astimezone(timezone.utc),
        "country": _country_name_ru(currency, title),
        "currency": currency,
        "event": title,
        "importance": importance,
        "forecast": _calendar_value(item, "forecast"),
        "previous": _calendar_value(item, "previous"),
        "actual": _calendar_value(item, "actual"),
    }


def get_today_events(
    min_importance: str = "medium",
    allowed_currencies: set[str] | None = DEFAULT_ALLOWED_CURRENCIES,
    offset_hours: int = 5,
    db=None,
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
        Each dict has keys: time (local HH:MM), time_utc (aware UTC
        datetime — for any countdown/"time until" math; "time" is
        display-only local wall clock, never for arithmetic), country
        (Russian name), currency, event, importance, forecast, previous.
        Returns an empty list on any error.
    """
    data = _fetch_calendar_raw(CALENDAR_URL)

    target_tz = timezone(timedelta(hours=offset_hours))
    today_local = datetime.now(target_tz).date()

    result: list[dict] = []

    for item in data:
        row = _row_from_item(item, target_tz)
        if row is None:
            continue

        # --- date filter: keep only events whose local date is today ---
        if row["time_utc"].astimezone(target_tz).date() != today_local:
            continue

        if min_importance == "high" and row["importance"] != "High":
            continue

        # --- country / currency filter ---
        if allowed_currencies is not None and row["currency"] not in allowed_currencies:
            continue

        result.append(row)

    if db is not None:
        result = enrich_today_events_from_archive(result, db, offset_hours=offset_hours)

    return result


# ---------------------------------------------------------------------------
# "Important events" window (used by the Market Analysis calendar-impact
# block) — the CURRENT calendar week only (Monday 00:00 to Sunday
# 23:59:59.999999, in the user's local timezone), filtered by actual UTC
# time_utc — never by how ForexFactory's own "thisweek" feed happens to
# bucket days (it can start its week on Sunday ET), and never the
# previous week.
#
# USD only: a non-USD central bank's rate/statement moves gold only
# indirectly (through the dollar), which is weak enough that it clutters
# more than it informs here. The classification code for those events
# (app.calendar_impact: "main refinancing rate", "boj policy rate", etc. as
# rate_decision/tone_dependent) is kept — it's just not consulted for THIS
# window — in case a future AI-summary pass wants it.
# ---------------------------------------------------------------------------


def current_week_bounds(
    offset_hours: int = 5, now_utc: datetime | None = None,
) -> tuple[datetime, datetime]:
    """(Monday 00:00:00, Sunday 23:59:59.999999) as aware datetimes in the
    LOCAL (GMT+offset_hours) timezone — the single source of truth for
    "this week", shared by get_current_week_events() and the calendar
    block's header date range."""
    now_utc = now_utc or datetime.now(timezone.utc)
    target_tz = timezone(timedelta(hours=offset_hours))
    now_local = now_utc.astimezone(target_tz)
    monday_local = (now_local - timedelta(days=now_local.weekday())).replace(
        hour=0, minute=0, second=0, microsecond=0,
    )
    sunday_end_local = monday_local + timedelta(days=7) - timedelta(microseconds=1)
    return monday_local, sunday_end_local


def _collect_rows_in_range(
    data: list[dict], from_utc: datetime, to_utc: datetime, target_tz: timezone,
) -> list[dict]:
    """Every parseable row in [from_utc, to_utc], with NO currency/star
    filtering — used both as the base for _apply_star_usd_filter() and to
    detect "the feed has nothing for this week at all" vs "nothing
    IMPORTANT this week"."""
    rows: list[dict] = []
    for item in data:
        row = _row_from_item(item, target_tz)
        if row is None:
            continue
        if not (from_utc <= row["time_utc"] <= to_utc):
            continue
        rows.append(row)
    rows.sort(key=lambda r: r["time_utc"])
    return rows


def _apply_star_usd_filter(rows: list[dict], include_unknown_high: bool = False) -> list[dict]:
    """USD ⭐⭐⭐/⭐⭐ rows. With `include_unknown_high`, also ForexFactory
    "High" USD events we have no gold rule for (stars=0, unknown_high=True),
    so they are shown as "не знаем" instead of silently hidden."""
    from app.calendar_impact import classify_event, event_star_level

    result: list[dict] = []
    for row in rows:
        if row["currency"] != "USD":
            continue
        stars = event_star_level(row["event"])
        if stars >= 2:
            result.append({**row, "stars": stars})
        elif include_unknown_high and row.get("importance") == "High" and classify_event(row["event"]) == "unknown":
            result.append({**row, "stars": 0, "unknown_high": True})
    return result


def _has_pending_actual(rows: list[dict], now_utc: datetime) -> bool:
    """True if some row already released (<=60 min ago) but the feed still
    has no actual value — the trigger for an early, rate-limited refresh."""
    return any(
        not row.get("actual")
        and timedelta(0) <= (now_utc - row["time_utc"]) < timedelta(hours=1)
        for row in rows
    )


def _window_refresh_allowed() -> bool:
    if _window_force_refresh_ts is None:
        return True
    return (time.monotonic() - _window_force_refresh_ts) >= _WINDOW_FORCE_REFRESH_MIN_INTERVAL


def _mark_window_refresh() -> None:
    global _window_force_refresh_ts
    _window_force_refresh_ts = time.monotonic()


def get_current_week_events(
    offset_hours: int = 5, db=None, now_utc: datetime | None = None, include_unknown_high: bool = False,
) -> tuple[list[dict], bool]:
    """Our own ⭐⭐⭐/⭐⭐ "important" USD events (see
    app.calendar_impact.event_star_level) for the CURRENT Kazakhstan
    calendar week ONLY — never last week, regardless of what
    ForexFactory's "thisweek" feed itself contains. Sorted by time_utc
    ascending. Other currencies (ECB/BOJ/PBOC/...) are never included.

    Returns (rows, feed_has_week_data): `feed_has_week_data` is False only
    when the feed returned NOTHING at all for this week's date range (not
    even a ⭐ event) — the caller shows "календарь этой недели ещё не
    загружен" in that case, distinct from "nothing important this week".

    Uses the same 20-minute calendar cache as get_today_events() (plus the
    same rate-limited early-refresh-on-pending-actual as the old
    get_events_in_window did). If `db` is given, missing actual/forecast/
    previous are additionally backfilled from the EconomicEvent archive.
    """
    now_utc = now_utc or datetime.now(timezone.utc)
    target_tz = timezone(timedelta(hours=offset_hours))
    monday_local, sunday_end_local = current_week_bounds(offset_hours, now_utc)
    from_utc = monday_local.astimezone(timezone.utc)
    to_utc = sunday_end_local.astimezone(timezone.utc)

    data = _fetch_calendar_raw(CALENDAR_URL)
    raw_rows = _collect_rows_in_range(data, from_utc, to_utc, target_tz)
    rows = _apply_star_usd_filter(raw_rows, include_unknown_high)

    if _has_pending_actual(rows, now_utc) and _window_refresh_allowed():
        _mark_window_refresh()
        fresh_data = _fetch_calendar_raw(CALENDAR_URL, force=True)
        raw_rows = _collect_rows_in_range(fresh_data, from_utc, to_utc, target_tz)
        rows = _apply_star_usd_filter(raw_rows, include_unknown_high)

    feed_has_week_data = bool(raw_rows)

    if db is not None:
        day_start = (from_utc.astimezone(target_tz).replace(tzinfo=None) - timedelta(hours=1))
        day_end = (to_utc.astimezone(target_tz).replace(tzinfo=None) + timedelta(hours=1))
        rows = _enrich_events_from_archive_in_range(rows, db, day_start, day_end)

    return rows, feed_has_week_data


def release_history(db, currency: str, title: str, offset_hours: int = 5,
                    week_rows: list[dict] | None = None) -> list[dict]:
    """Every known release of one event, oldest first: {"time_utc",
    "forecast", "previous"} from the EconomicEvent archive plus this week's
    feed rows — `week_rows` (already loaded by the caller, e.g. from
    get_current_week_events) or else the cached ForexFactory feed. Never an
    "actual" — a release's fact is only ever the NEXT release's "previous"."""
    target_tz = timezone(timedelta(hours=offset_hours))
    by_time: dict[datetime, dict] = {}
    if db is not None:
        from app.models import EconomicEvent
        archived = (db.query(EconomicEvent)
                    .filter(EconomicEvent.currency == currency, EconomicEvent.title == title).all())
        for row in archived:
            if row.event_date is None:
                continue
            # EconomicEvent.event_date is naive local time (see archive_calendar_events).
            time_utc = row.event_date.replace(tzinfo=target_tz).astimezone(timezone.utc)
            by_time[time_utc] = {"time_utc": time_utc, "forecast": row.forecast or "", "previous": row.previous or ""}
    if week_rows is not None:
        feed_rows = [r for r in week_rows if r.get("currency") == currency and r.get("event") == title]
    else:
        feed_rows = [
            row for item in _fetch_calendar_raw(CALENDAR_URL)
            if item.get("country") == currency and item.get("title") == title
            and (row := _row_from_item(item, target_tz)) is not None
        ]
    for row in feed_rows:
        known = by_time.get(row["time_utc"], {})
        by_time[row["time_utc"]] = {
            "time_utc": row["time_utc"],
            "forecast": row["forecast"] or known.get("forecast", ""),
            "previous": row["previous"] or known.get("previous", ""),
        }
    return sorted(by_time.values(), key=lambda r: r["time_utc"])


def get_week_events(
    min_importance: str = "high",
    allowed_currencies: set[str] | None = DEFAULT_ALLOWED_CURRENCIES,
    offset_hours: int = 5,
) -> list[dict]:
    """Same feed/cache/parsing as get_today_events, but returns every event
    in the currently cached week (not just today) — used to archive events
    into EconomicEvent for long-lookback periods (15d/30d).

    Parameters
    ----------
    min_importance : str
        One of "medium" or "high". Defaults to "high" for archiving.
    allowed_currencies : set[str] | None
        Currency codes to keep. Defaults to DEFAULT_ALLOWED_CURRENCIES.
    offset_hours : int
        User's timezone offset in hours.

    Returns
    -------
    list[dict]
        Each dict has keys: date (ISO-8601 local datetime), time (local HH:MM),
        country (Russian name), currency, event, importance, forecast, previous,
        actual. Returns an empty list on any error.
    """
    data = _fetch_calendar_raw(CALENDAR_URL)

    target_tz = timezone(timedelta(hours=offset_hours))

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
                "date": local_dt.isoformat(),
                "time": local_dt.strftime("%H:%M"),
                "country": _country_name_ru(currency, title),
                "currency": currency,
                "event": title,
                "importance": importance,
                "forecast": _calendar_value(item, "forecast"),
                "previous": _calendar_value(item, "previous"),
                "actual": _calendar_value(item, "actual"),
            }
        )

    return result


def archive_calendar_events(db, min_importance: str = "high") -> int:
    """Archive current week's calendar events into EconomicEvent table.

    This function is called periodically to accumulate calendar data for
    long-lookback AI analysis (15d/30d periods). It performs an upsert
    based on dedup_key to avoid duplicates while updating actual/forecast
    values when they become available after event release.

    Parameters
    ----------
    db : Session
        SQLAlchemy database session.
    min_importance : str
        Minimum importance level to archive. Defaults to "high" to keep
        only the most critical events.

    Returns
    -------
    int
        Number of new/updated records.
    """
    from app.models import EconomicEvent

    events = get_week_events(min_importance=min_importance)
    if not events:
        logger.info("No calendar events to archive")
        return 0

    updated_count = 0

    for event_data in events:
        # Parse the ISO datetime string back to datetime object
        try:
            event_date = datetime.fromisoformat(event_data["date"])
            # EconomicEvent.event_date is stored as naive local time everywhere.
            # get_week_events emits +05:00, so strip the offset before persistence.
            if event_date.tzinfo is not None:
                event_date = event_date.replace(tzinfo=None)
        except (ValueError, KeyError):
            continue

        # Build dedup key: currency|title|event_date_iso
        dedup_key = f"{event_data['currency']}|{event_data['event']}|{event_data['date']}"

        # Try to find existing record
        existing = db.query(EconomicEvent).filter_by(dedup_key=dedup_key).first()

        if existing:
            # Update existing record (e.g., actual value became available)
            updated = False
            if event_data.get("actual") and not existing.actual:
                existing.actual = event_data["actual"]
                updated = True
            if event_data.get("forecast") and not existing.forecast:
                existing.forecast = event_data["forecast"]
                updated = True
            if event_data.get("previous") and not existing.previous:
                existing.previous = event_data["previous"]
                updated = True
            if updated:
                existing.fetched_at = datetime.now(timezone.utc).replace(tzinfo=None)
                updated_count += 1
        else:
            # Create new record
            economic_event = EconomicEvent(
                event_date=event_date,
                currency=event_data["currency"],
                country_ru=event_data["country"],
                title=event_data["event"],
                importance=event_data["importance"],
                forecast=event_data.get("forecast", ""),
                previous=event_data.get("previous", ""),
                actual=event_data.get("actual", ""),
                dedup_key=dedup_key,
            )
            db.add(economic_event)
            updated_count += 1

    try:
        db.commit()
        logger.info("Archived %d calendar events (%d new, %d updated)",
                   updated_count,
                   updated_count - sum(1 for e in events if db.query(EconomicEvent)
                                     .filter_by(dedup_key=f"{e['currency']}|{e['event']}|{e['date']}")
                                     .first() is None),
                   sum(1 for e in events if db.query(EconomicEvent)
                       .filter_by(dedup_key=f"{e['currency']}|{e['event']}|{e['date']}")
                       .first() is not None))
    except Exception as exc:
        logger.error("Failed to commit archived calendar events: %s", exc)
        db.rollback()
        return 0

    return updated_count


def backfill_last_week_events(db, min_importance: str = "high") -> int:
    """One-time backfill: fetch last week's calendar and archive it.

    This is called once at startup to populate ~2 weeks of history instead
    of waiting for the bot to accumulate data over time.

    Parameters
    ----------
    db : Session
        SQLAlchemy database session.
    min_importance : str
        Minimum importance level to archive. Defaults to "high".

    Returns
    -------
    int
        Number of archived events from last week.
    """
    last_week_url = CALENDAR_URL.replace("thisweek", "lastweek")
    logger.info("Backfilling last week's calendar from %s", last_week_url)

    # Fetch last week's data directly (bypass cache)
    data = _fetch_calendar_raw(last_week_url)
    if not data:
        logger.warning("No data received from last week calendar feed")
        return 0

    target_tz = timezone(timedelta(hours=5))  # Default to UTC+5 for backfill
    from app.models import EconomicEvent

    archived = 0

    for item in data:
        raw_date_str = item.get("date", "")
        if not raw_date_str:
            continue

        try:
            dt_feed = datetime.fromisoformat(raw_date_str)
        except (ValueError, TypeError):
            continue
        local_dt = dt_feed.astimezone(target_tz)

        # Apply filters
        importance = item.get("impact", "")
        if importance not in IMPORTANCE_MAP or importance == "Low":
            continue
        if min_importance == "high" and importance != "High":
            continue

        currency = item.get("country", "")
        if currency not in DEFAULT_ALLOWED_CURRENCIES:
            continue

        title = item.get("title", "")
        dedup_key = f"{currency}|{title}|{local_dt.isoformat()}"

        # Skip if already exists
        if db.query(EconomicEvent).filter_by(dedup_key=dedup_key).first():
            continue

        economic_event = EconomicEvent(
            event_date=local_dt.replace(tzinfo=None),
            currency=currency,
            country_ru=_country_name_ru(currency, title),
            title=title,
            importance=importance,
            forecast=_calendar_value(item, "forecast"),
            previous=_calendar_value(item, "previous"),
            actual=_calendar_value(item, "actual"),
            dedup_key=dedup_key,
        )
        db.add(economic_event)
        archived += 1

    try:
        db.commit()
        logger.info("Backfilled %d events from last week", archived)
    except Exception as exc:
        logger.error("Failed to commit backfilled events: %s", exc)
        db.rollback()
        return 0

    return archived
