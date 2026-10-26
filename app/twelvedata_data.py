"""Twelve Data REST API integration for OHLC data.

Endpoint: https://api.twelvedata.com/time_series
Free tier: 800 requests/day, no volume for forex/commodities.
Returns bars in reverse chronological order (newest first) → must reverse before use.
"""

import logging
import re
import threading
import time
from typing import Optional

import pandas as pd
import requests

from app.config import settings

logger = logging.getLogger(__name__)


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
_last_request_time = {}

# Free-tier quota: 8 requests/minute account-wide (not per-symbol). Tracked as
# a sliding window of request timestamps. When the quota is exhausted we must
# NOT sleep until a slot frees up (that could block a bot handler for tens of
# seconds) — instead we fail fast so the caller falls back to yfinance.
_REQUEST_WINDOW_SECONDS = 60.0
_MAX_REQUESTS_PER_WINDOW = 8
_request_timestamps: list[float] = []
_rate_lock = threading.Lock()


def _quota_available() -> bool:
    """Non-blocking check: True if a request can be made right now without
    exceeding the 8 requests/minute free-tier quota."""
    now = time.time()
    with _rate_lock:
        while _request_timestamps and now - _request_timestamps[0] > _REQUEST_WINDOW_SECONDS:
            _request_timestamps.pop(0)
        return len(_request_timestamps) < _MAX_REQUESTS_PER_WINDOW


def _record_request() -> None:
    with _rate_lock:
        _request_timestamps.append(time.time())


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

    # Account-wide quota (8 req/min free tier): fail fast, never sleep for a
    # free slot — a blocked bot handler is worse than an immediate yfinance
    # fallback.
    if not _quota_available():
        logger.info(
            f"Twelve Data: 8 req/min quota exhausted, skipping {symbol}/{timeframe}"
        )
        return None

    # Per-symbol pacing: ensure 1+ second between requests for the same
    # symbol (short, bounded sleep — not a quota wait).
    now = time.time()
    if symbol in _last_request_time:
        elapsed = now - _last_request_time[symbol]
        if elapsed < 1.0:
            time.sleep(1.0 - elapsed)
    _last_request_time[symbol] = time.time()
    _record_request()

    url = "https://api.twelvedata.com/time_series"
    params = {
        "symbol": td_symbol,
        "interval": td_interval,
        "outputsize": count,
        "format": "JSON",
        "timezone": "UTC",
        "apikey": settings.TWELVEDATA_API_KEY,
    }

    try:
        response = requests.get(url, params=params, timeout=10)
        response.raise_for_status()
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
