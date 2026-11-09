"""Twelve Data REST API integration for OHLC data.

Endpoint: https://api.twelvedata.com/time_series
Free tier: 800 requests/day, no volume for forex/commodities.
Returns bars in reverse chronological order (newest first) → must reverse before use.
"""

import inspect
import logging
import re
import threading
import time
from datetime import datetime, timedelta, timezone
from typing import Optional

import pandas as pd
import requests
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.exc import SQLAlchemyError

from app.config import settings
from app.models import ProviderUsage, SessionLocal

logger = logging.getLogger(__name__)

# Modules that just relay the call (this module itself, and the
# `_download_ohlc` wrapper in market_overview.py) — skipped when looking
# for "who actually asked for this data" so the attribution points at the
# real feature (Market Analysis, Market Overview, technical_analysis, a
# voice-assistant tool, ...), not at internal plumbing.
_PLUMBING_MODULES = {__name__, "app.market_overview", "app.single_flight"}


def _caller_label() -> str:
    """Best-effort "module.function" of the first stack frame outside the
    plumbing modules above — used to attribute every Twelve Data request
    to the feature that actually triggered it (item 1: caller logging)."""
    for frame_info in inspect.stack()[1:]:
        module = frame_info.frame.f_globals.get("__name__", "")
        if module not in _PLUMBING_MODULES:
            return f"{module}.{frame_info.function}"
    return "unknown"


# ---------------------------------------------------------------------------
# Shared (cross-process) request counter, backed by the `provider_usage`
# SQLite table (app/models.py) — the bot (main:8000) and web server
# (web_server:8010) run as separate OS processes with no shared memory, so
# an in-memory counter in either one is blind to what the other is doing.
# Persisting counts in the DB they both already read/write gives both
# processes the SAME quota truth for the 8/min and 800/day free-tier
# limits. `date` holds a minute bucket ("YYYY-MM-DD HH:MM") for the 8/min
# counter and a day bucket ("YYYY-MM-DD") for the 800/day counter,
# distinguished by `provider`.
# ---------------------------------------------------------------------------

_DAILY_QUOTA = 800
_MAX_REQUESTS_PER_MINUTE = 8
_WARN_THRESHOLD_PCT = 80

_PROVIDER_DAY = "twelvedata"
_PROVIDER_MINUTE = "twelvedata_minute"

# Retention: minute-bucket rows only matter for ~1 minute, day-bucket rows
# only for quota math within the current day — keep a little history for
# debugging (1 day / 30 days) and no more, so the table never grows
# unbounded. Checked opportunistically at most once per process per day
# (see get_twelvedata_ohlc), not on a dedicated schedule.
_MINUTE_ROW_RETENTION = timedelta(days=1)
_DAY_ROW_RETENTION = timedelta(days=30)
_CLEANUP_INTERVAL_SECONDS = 86400
_last_cleanup_monotonic = 0.0
_cleanup_lock = threading.Lock()


def _ensure_table() -> None:
    """Create `provider_usage` if it isn't there yet (e.g. a test's
    in-memory DB, or a DB that hasn't run the Alembic migration).
    `checkfirst=True` makes this a cheap no-op once the table exists —
    at this request volume (<=8/min) the extra inspector round-trip per
    call is negligible, and NOT caching a "ready" flag means this stays
    correct even when a test swaps SessionLocal to a different engine."""
    session = SessionLocal()
    try:
        ProviderUsage.__table__.create(bind=session.get_bind(), checkfirst=True)
    finally:
        session.close()


def _get_count(provider: str, bucket: str) -> int:
    _ensure_table()
    session = SessionLocal()
    try:
        row = session.query(ProviderUsage).filter_by(provider=provider, date=bucket).one_or_none()
        return row.count if row else 0
    finally:
        session.close()


def _increment_count(provider: str, bucket: str) -> int:
    """Atomically bump (provider, bucket)'s count via a single SQLite
    UPSERT (INSERT ... ON CONFLICT DO UPDATE SET count = count + 1) and
    return the new total. This is a single write statement — unlike a
    query-then-update pair, two processes racing on the same bucket can't
    produce a lost update, because the increment happens inside SQLite's
    own write, not in Python after a read."""
    _ensure_table()
    session = SessionLocal()
    try:
        stmt = sqlite_insert(ProviderUsage).values(provider=provider, date=bucket, count=1)
        stmt = stmt.on_conflict_do_update(
            index_elements=[ProviderUsage.date, ProviderUsage.provider],
            set_={"count": ProviderUsage.count + 1},
        )
        session.execute(stmt)
        session.commit()
        row = session.query(ProviderUsage).filter_by(provider=provider, date=bucket).one()
        return row.count
    finally:
        session.close()


def _cleanup_old_usage_rows() -> None:
    """Delete minute-bucket rows older than 1 day and day-bucket rows
    older than 30 days. Runs at most once per day per process (checked
    opportunistically on each request, not on a dedicated scheduler job).
    Bucket strings are zero-padded ISO-like ("YYYY-MM-DD[ HH:MM]"), so
    lexicographic string comparison matches chronological order."""
    global _last_cleanup_monotonic
    now_monotonic = time.monotonic()
    if now_monotonic - _last_cleanup_monotonic < _CLEANUP_INTERVAL_SECONDS:
        return
    with _cleanup_lock:
        if now_monotonic - _last_cleanup_monotonic < _CLEANUP_INTERVAL_SECONDS:
            return
        _last_cleanup_monotonic = now_monotonic

    try:
        _ensure_table()
        now = datetime.now(timezone.utc)
        minute_cutoff = (now - _MINUTE_ROW_RETENTION).strftime("%Y-%m-%d %H:%M")
        day_cutoff = (now - _DAY_ROW_RETENTION).strftime("%Y-%m-%d")
        session = SessionLocal()
        try:
            session.query(ProviderUsage).filter(
                ProviderUsage.provider == _PROVIDER_MINUTE, ProviderUsage.date < minute_cutoff,
            ).delete(synchronize_session=False)
            session.query(ProviderUsage).filter(
                ProviderUsage.provider == _PROVIDER_DAY, ProviderUsage.date < day_cutoff,
            ).delete(synchronize_session=False)
            session.commit()
        finally:
            session.close()
    except SQLAlchemyError as e:
        logger.warning(f"Twelve Data: usage-table cleanup failed ({type(e).__name__}: {e})")


# Per-process, for the human-readable "who's calling" breakdown only — the
# HARD quota checks above are DB-backed and shared; this is diagnostic
# logging, not enforcement, so it's fine that it only sees this process's
# own calls.
_caller_lock = threading.Lock()
_caller_date: str | None = None
_caller_counts: dict[str, int] = {}
_last_logged_hour: int | None = None


def _record_caller(caller: str, day_total: int) -> None:
    global _caller_date, _caller_counts, _last_logged_hour
    now = datetime.now(timezone.utc)
    today = now.strftime("%Y-%m-%d")

    with _caller_lock:
        if _caller_date != today:
            _caller_date = today
            _caller_counts = {}
            _last_logged_hour = None
        _caller_counts[caller] = _caller_counts.get(caller, 0) + 1
        by_caller = dict(_caller_counts)
        should_log_hourly = _last_logged_hour != now.hour
        if should_log_hourly:
            _last_logged_hour = now.hour

    breakdown = ", ".join(f"{k}={v}" for k, v in sorted(by_caller.items(), key=lambda kv: -kv[1]))
    if should_log_hourly:
        logger.info(f"Twelve Data daily usage: {day_total}/{_DAILY_QUOTA} (shared) — this process: {breakdown}")

    if day_total == round(_DAILY_QUOTA * _WARN_THRESHOLD_PCT / 100):
        logger.warning(
            f"Twelve Data: reached {_WARN_THRESHOLD_PCT}% of the daily quota "
            f"({day_total}/{_DAILY_QUOTA}, shared across bot+web) — this process's breakdown: {breakdown}"
        )


def get_daily_usage_snapshot() -> dict:
    """{"total": int, "by_caller": {label: count}}. `total` is the
    authoritative, DB-backed count shared across the bot and web
    processes; `by_caller` is this process's own breakdown only (caller
    attribution isn't persisted, just logged — see _record_caller)."""
    now = datetime.now(timezone.utc)
    total = _get_count(_PROVIDER_DAY, now.strftime("%Y-%m-%d"))
    with _caller_lock:
        by_caller = dict(_caller_counts) if _caller_date == now.strftime("%Y-%m-%d") else {}
    return {"total": total, "by_caller": by_caller}


def _redact(value: object) -> str:
    """Provider errors may echo the request URL or the supplied API key."""
    text = str(value)
    key = settings.TWELVEDATA_API_KEY
    if key:
        text = text.replace(key, "[REDACTED]")
    return re.sub(r"(?i)(apikey[=:\s]+)[^&\s\"'<>]+", r"\1[REDACTED]", text)

# Timeframe mapping: standard interval strings → Twelve Data API format
TIMEFRAME_MAP = {
    "1w": "1week",
    "1d": "1day",
    "4h": "4h",
    "1h": "1h",
    "15m": "15min",
    "5m": "5min",
}

# Symbol mapping: canonical ticker → Twelve Data symbol
TWELVEDATA_SYMBOL_MAP = {
    "XAUUSD": "XAU/USD",
    "EURUSD": "EUR/USD",
}

# Rate limiting: track last request time per symbol (1 req/sec per symbol)
# — purely local pacing, doesn't need to be cross-process.
_last_request_time = {}
_pacing_lock = threading.Lock()
# Quota check + record as one step within this process (see get_twelvedata_ohlc).
_quota_lock = threading.Lock()

# Seconds this thread spent waiting for the 8/min quota (for the
# Market Analysis timings line) — read and reset by take_quota_wait().
_quota_wait = threading.local()


def _add_quota_wait(seconds: float) -> None:
    _quota_wait.seconds = getattr(_quota_wait, "seconds", 0.0) + seconds


def take_quota_wait() -> float:
    seconds = getattr(_quota_wait, "seconds", 0.0)
    _quota_wait.seconds = 0.0
    return seconds


def _quota_block_reason() -> str | None:
    """None if a request can be made right now; otherwise "minute", "day",
    or "error" naming WHICH limit is blocking it, read from the shared
    `provider_usage` counts (both bot and web processes' requests count
    against this, since both draw from the same Twelve Data account).

    If the DB itself is unreachable (locked, corrupted, whatever), that's
    not a reason to crash the caller — treat the quota as unavailable and
    let it fall back to yfinance, same as if Twelve Data itself were down."""
    try:
        now = datetime.now(timezone.utc)
        if _get_count(_PROVIDER_MINUTE, now.strftime("%Y-%m-%d %H:%M")) >= _MAX_REQUESTS_PER_MINUTE:
            return "minute"
        if _get_count(_PROVIDER_DAY, now.strftime("%Y-%m-%d")) >= _DAILY_QUOTA:
            return "day"
        return None
    except SQLAlchemyError as e:
        logger.warning(
            f"Twelve Data: quota check failed ({type(e).__name__}: {e}) — treating quota as unavailable"
        )
        return "error"


def _quota_available() -> bool:
    """Non-blocking check: True if a request can be made right now without
    exceeding EITHER the 8/min or the 800/day free-tier quota. Never
    sleeps for a free slot — a blocked bot handler is worse than an
    immediate yfinance fallback. (get_twelvedata_ohlc itself DOES wait a
    bounded amount when the blocker is specifically the 8/min limit — see
    `_seconds_until_next_minute` — since one report needing 5 requests
    shouldn't fall back entirely to yfinance just because the LAST of
    those 5 landed on an already-busy minute.)"""
    return _quota_block_reason() is None


def _seconds_until_next_minute() -> float:
    now = datetime.now(timezone.utc)
    return 60.0 - now.second - now.microsecond / 1_000_000.0


def _record_request(caller: str) -> None:
    """Bump both the shared minute and day counters, and this process's
    local caller breakdown (for logging only). A DB failure here must not
    crash the request that's already been cleared to proceed — it just
    means this one request goes unrecorded."""
    now = datetime.now(timezone.utc)
    try:
        _increment_count(_PROVIDER_MINUTE, now.strftime("%Y-%m-%d %H:%M"))
        day_total = _increment_count(_PROVIDER_DAY, now.strftime("%Y-%m-%d"))
    except SQLAlchemyError as e:
        logger.warning(f"Twelve Data: failed to record usage ({type(e).__name__}: {e})")
        return
    _record_caller(caller, day_total)


def get_twelvedata_ohlc(
    symbol: str,
    timeframe: str,
    count: int = 300,
) -> Optional[pd.DataFrame]:
    """Fetch OHLC data from Twelve Data REST API.

    Args:
        symbol: Canonical ticker (e.g. 'XAUUSD')
        timeframe: Interval string ('1d', '4h', '1h', '15m', '5m')
        count: Number of bars to retrieve

    Returns:
        DataFrame with columns [Open, High, Low, Close, Volume] and DatetimeIndex,
        or None if unavailable/error.
    """
    if not is_twelvedata_available():
        return None

    _cleanup_old_usage_rows()
    caller = _caller_label()

    td_symbol = TWELVEDATA_SYMBOL_MAP.get(symbol)
    if not td_symbol:
        logger.debug(
            f"Twelve Data: symbol {symbol} not mapped. Available: {list(TWELVEDATA_SYMBOL_MAP.keys())}"
        )
        return None

    td_interval = TIMEFRAME_MAP.get(timeframe)
    if not td_interval:
        logger.debug(
            f"Twelve Data: timeframe {timeframe} not mapped. Available: {list(TIMEFRAME_MAP.keys())}"
        )
        return None

    # Shared account-wide quota (8/min + 800/day free tier, both bot and
    # web processes draw from the same account). The 800/day limit fails
    # fast — no free slot is coming soon, so waiting would just block a
    # bot handler for nothing. The 8/min limit is different: a single
    # Market Analysis report makes 5 requests, and the LAST one or two
    # landing on an already-busy minute shouldn't doom the whole report
    # to yfinance — wait up to 10s for the next minute to start, then
    # check once more, before giving up.
    # Check + record happen under one lock, so parallel timeframe fetches
    # (app/market_analysis._fetch_all_timeframes) can't all pass the check
    # before any of them is counted.
    with _quota_lock:
        reason = _quota_block_reason()
        if reason is None:
            _record_request(caller)
    if reason == "minute":
        wait_s = min(_seconds_until_next_minute(), 10.0)
        if wait_s > 0.05:
            logger.info(
                f"Twelve Data: 8/min quota exhausted, waiting {wait_s:.1f}s for next minute "
                f"caller={caller} {symbol}/{timeframe}"
            )
            time.sleep(wait_s)
            _add_quota_wait(wait_s)
        with _quota_lock:
            reason = _quota_block_reason()
            if reason is None:
                _record_request(caller)
    if reason is not None:
        logger.info(
            f"Twelve Data: quota exhausted ({reason}), skipping {symbol}/{timeframe} caller={caller}"
        )
        return None

    # Per-symbol pacing: ensure 1+ second between requests for the same
    # symbol (short, bounded sleep — not a quota wait). Each thread reserves
    # its own start slot, so parallel requests are staggered, not bunched.
    with _pacing_lock:
        start_at = max(time.time(), _last_request_time.get(symbol, 0.0) + 1.0)
        _last_request_time[symbol] = start_at
    delay = start_at - time.time()
    if delay > 0:
        time.sleep(delay)
    logger.info(f"Twelve Data request: {symbol}/{timeframe} caller={caller}")

    url = "https://api.twelvedata.com/time_series"
    params = {
        "symbol": td_symbol,
        "interval": td_interval,
        "outputsize": count,
        "format": "JSON",
        "timezone": "UTC",
        "apikey": settings.TWELVEDATA_API_KEY,
    }

    # A plain timeout is transient (not a quota/auth/HTTP error) — worth
    # ONE retry at a longer timeout before giving up and falling back to
    # yfinance, instead of burning a quota slot on the very first hiccup.
    try:
        response = requests.get(url, params=params, timeout=10)
        response.raise_for_status()
    except requests.Timeout:
        logger.info(f"Twelve Data timed out for {symbol}/{timeframe}, retrying once with timeout=20 caller={caller}")
        with _quota_lock:
            can_retry = _quota_available()
            if can_retry:
                _record_request(caller)
        if not can_retry:
            logger.info(f"Twelve Data: quota exhausted, skipping retry for {symbol}/{timeframe} caller={caller}")
            return None
        try:
            response = requests.get(url, params=params, timeout=20)
            response.raise_for_status()
        except requests.RequestException as e:
            logger.warning(
                f"Twelve Data HTTP error for {symbol}/{timeframe} (after retry): {type(e).__name__}: {_redact(e)}"
            )
            return None
    except requests.RequestException as e:
        logger.warning(
            f"Twelve Data HTTP error for {symbol}/{timeframe}: {type(e).__name__}: {_redact(e)}"
        )
        return None

    try:
        data = response.json()
    except ValueError as e:
        logger.warning(
            f"Twelve Data JSON parse error for {symbol}/{timeframe}: {_redact(e)}"
        )
        return None

    # Check for API error response
    if data.get("status") == "error":
        message = data.get("message", "unknown error")
        logger.warning(
            f"Twelve Data API error for {symbol}/{timeframe}: {_redact(message)}"
        )
        return None

    # Extract values (reverse order: newest first)
    values = data.get("values", [])
    if not values:
        logger.warning(
            f"Twelve Data: empty response for {symbol}/{timeframe}"
        )
        return None

    # Parse bars and reverse to chronological order
    rows = []
    for bar in reversed(values):
        try:
            rows.append(
                {
                    "datetime": pd.to_datetime(bar["datetime"]),
                    "Open": float(bar["open"]),
                    "High": float(bar["high"]),
                    "Low": float(bar["low"]),
                    "Close": float(bar["close"]),
                    "Volume": float(bar.get("volume", 0.0)),
                }
            )
        except (KeyError, ValueError, TypeError) as e:
            logger.debug("Twelve Data: failed to parse bar: %s", _redact(e))
            continue

    if not rows:
        logger.warning(
            f"Twelve Data: no valid bars parsed for {symbol}/{timeframe}"
        )
        return None

    df = pd.DataFrame(rows)
    df.set_index("datetime", inplace=True)
    df.index.name = "Date"

    logger.debug(
        f"Twelve Data: fetched {len(df)} bars for {symbol}/{timeframe}"
    )
    return df


def is_twelvedata_available() -> bool:
    """Check if Twelve Data API key is configured.

    Does NOT make a real request (Twelve Data has no free health check).
    Actual availability is tested by get_twelvedata_ohlc() on first call.
    """
    key = getattr(settings, "TWELVEDATA_API_KEY", "").strip()
    return bool(key)
