"""
Market Overview service for XAUUSD (Gold).

⚠️  DISCLAIMER:
Support/Resistance, Liquidity, Order Blocks, and Market Structure in this
module are HEURISTICS based on simple swing-point detection.  They are NOT
professional SMC/ICT-grade levels and should NOT be treated as trading signals.
"""

from __future__ import annotations

import json
import logging
import re
import threading
import time
from io import BytesIO
import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt
import mplfinance as mpf
import numpy as np
import pandas as pd
import yfinance as yf
from app.twelvedata_data import get_twelvedata_ohlc, is_twelvedata_available

from app.assets import get_asset
from app.calendar_engine import get_today_events
from app.config import settings
from app.single_flight import single_flight

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Cache for the 5M chart (same approach as technical_analysis.py)
# ---------------------------------------------------------------------------

_chart_cache: dict[str, dict] = {}
_CHART_LOCK = threading.RLock()

def _normalize_ohlc(df: pd.DataFrame) -> pd.DataFrame:
    """Squeeze MultiIndex columns from yfinance into plain 1D columns.

    yfinance sometimes returns a DataFrame whose columns are a MultiIndex
    (e.g. ``("Close", "GC=F")``).  In that case ``df["Close"]`` is itself a
    DataFrame rather than a Series, which causes ``TypeError: float()
    argument must be a string or a real number, not 'Series'`` downstream.

    Fix: flatten the MultiIndex to its first level so every OHLC column
    becomes a plain 1-D Series — the same approach used in
    ``technical_analysis._download_close``.
    """
    if df is None or df.empty:
        return df
    if isinstance(df.columns, pd.MultiIndex):
        df.columns = df.columns.get_level_values(0)
    return df


# ---------------------------------------------------------------------------
# OHLC cache (TTL scaled to timeframe) — avoids hammering Twelve Data's
# 8 requests/minute free-tier quota and repeated yfinance downloads when
# several callers (Market Overview, Market Analysis, API) ask for the same
# timeframe within a short window.
# ---------------------------------------------------------------------------

_OHLC_CACHE_TTL_SECONDS = {
    "15m": 300,
    "1h": 300,
    "4h": 1200,
    "1d": 7200,
    "1w": 7200,
}
_DEFAULT_OHLC_CACHE_TTL = 300

_ohlc_cache: dict[tuple, dict] = {}
_OHLC_CACHE_LOCK = threading.RLock()

# yfinance interval strings for timeframes it supports directly. "4h" is
# intentionally absent — yfinance does NOT support interval="4h" (valid
# intervals are 1h, 1d, 1wk, ...); it must be built by resampling 1h bars.
_YF_INTERVAL_MAP = {
    "1w": "1wk",
    "1d": "1d",
    "1h": "1h",
    "15m": "15m",
    "5m": "5m",
}


_TWELVEDATA_MAX_OUTPUTSIZE = 5000
_INTERVAL_MINUTES = {"5m": 5, "15m": 15, "1h": 60, "4h": 240, "1d": 1440, "1w": 10080}
_PERIOD_UNIT_DAYS = {"d": 1, "wk": 7, "mo": 30, "y": 365}


def _bars_for_period(period: str, interval: str) -> int:
    """How many `interval` bars cover `period` (calendar time), capped at
    Twelve Data's max outputsize. A fixed 300 gave only ~3 days of 15m bars,
    so events earlier in the week had no candles at all."""
    match = re.fullmatch(r"(\d+)(d|wk|mo|y)", period or "")
    minutes = _INTERVAL_MINUTES.get(interval)
    if not match or not minutes:
        return 300
    days = int(match.group(1)) * _PERIOD_UNIT_DAYS[match.group(2)]
    return max(1, min(days * 1440 // minutes, _TWELVEDATA_MAX_OUTPUTSIZE))


_TWELVEDATA_MIN_OUTPUTSIZE = 300  # the old fixed count; fewer bars would change Weekly/Daily zones
# Market Analysis zones/structure are built from these: keep main's fixed 300
# exactly so zones don't change. Only intraday frames (event reactions) scale.
_FIXED_COUNT_INTERVALS = {"4h", "1d", "1w"}


def _twelvedata_count(period: str, interval: str) -> int:
    """Bars to request: exactly 300 for zone timeframes (4h/1d/1w); otherwise
    cover `period`, but never fewer than 300 and never more than 5000."""
    if interval in _FIXED_COUNT_INTERVALS:
        return _TWELVEDATA_MIN_OUTPUTSIZE
    return min(_TWELVEDATA_MAX_OUTPUTSIZE, max(_TWELVEDATA_MIN_OUTPUTSIZE, _bars_for_period(period, interval)))


def _span_label(df: pd.DataFrame) -> str:
    """
    Human-readable label for the ACTUAL time span covered by `df`
    (first candle open to last). Twelve Data's `count=` parameter returns
    the latest N bars regardless of the `period=` string requested from
    yfinance — e.g. 300 5-minute bars is ~25h, not "5 days" — so chart
    titles/captions must read the real span off the data, never assume
    the requested period was honored.
    """
    if df is None or len(df) < 2:
        return "—"
    span = df.index[-1] - df.index[0]
    hours = span.total_seconds() / 3600
    if hours >= 24:
        return f"last ~{hours / 24:.1f}d"
    return f"last ~{hours:.1f}h"


def _resample_ohlc(df: pd.DataFrame, rule: str) -> pd.DataFrame:
    """Resample OHLC(V) bars to a coarser timeframe (e.g. 1h -> 4h)."""
    agg = {"Open": "first", "High": "max", "Low": "min", "Close": "last"}
    if "Volume" in df.columns:
        agg["Volume"] = "sum"
    resampled = df.resample(rule).agg(agg)
    return resampled.dropna(subset=["Open", "High", "Low", "Close"])


def _download_ohlc(
    asset: str,
    period: str = "60d",
    interval: str = "1h",
    source: str = "auto",
) -> tuple[pd.DataFrame, str]:
    """Download OHLCV, cached with a per-timeframe TTL.

    `source`:
      - "auto" (default): Twelve Data first, yfinance fallback.
      - "twelvedata": force Twelve Data only; raises if unavailable.
      - "yfinance": force yfinance only (used to guarantee a single data
        source across an entire multi-timeframe report — see
        app/market_analysis.py — so spot XAU/USD and GC=F futures prices,
        which can differ by $10-40, are never mixed within one analysis).

    Returns (DataFrame, source) where source is 'twelvedata' or 'yfinance'.
    """
    cfg = get_asset(asset)
    if not cfg:
        raise ValueError(f"Unknown asset: {asset}")

    # period is part of the key: a short frame must never stand in for a long one.
    cache_key = (asset, period, interval, source)
    ttl = _OHLC_CACHE_TTL_SECONDS.get(interval, _DEFAULT_OHLC_CACHE_TTL)
    with _OHLC_CACHE_LOCK:
        cached = _ohlc_cache.get(cache_key)
        if cached is not None and time.time() - cached["ts"] < ttl:
            return cached["df"].copy(), cached["source"]

    # Single-flight on a cache miss: concurrent callers for the SAME
    # (asset, interval, source) — e.g. two build_market_analysis() calls
    # racing — must not each independently hit Twelve Data/yfinance. Only
    # the first actually fetches; everyone else waits for that result and
    # then takes their own .copy() below (never a shared mutable frame).
    df_result, source_result = single_flight(
        f"download_ohlc:{cache_key}", lambda: _fetch_ohlc(asset, cfg, period, interval, source, cache_key),
    )
    return df_result.copy(), source_result


def _fetch_ohlc(
    asset: str, cfg: dict, period: str, interval: str, source: str, cache_key: tuple,
) -> tuple[pd.DataFrame, str]:
    """The actual network fetch (Twelve Data then yfinance fallback),
    run under single_flight by `_download_ohlc` — stores into the shared
    OHLC cache on success."""
    df_result: pd.DataFrame | None = None
    source_result: str | None = None

    if source in ("auto", "twelvedata") and is_twelvedata_available():
        df = get_twelvedata_ohlc(symbol=asset, timeframe=interval, count=_twelvedata_count(period, interval))
        if df is not None and not df.empty:
            logger.info(f"Using Twelve Data for {asset}/{interval}")
            df_result, source_result = _normalize_ohlc(df), "twelvedata"
        elif source == "twelvedata":
            raise RuntimeError(f"Twelve Data unavailable for {asset}/{interval}")
        else:
            logger.info(f"Twelve Data unavailable/exhausted for {asset}, falling back to yfinance")

    if df_result is None:
        if interval == "4h":
            raw = yf.download(
                cfg["yfinance"], period=period, interval="1h", progress=False, auto_adjust=True,
            )
            raw = _normalize_ohlc(raw)
            if raw is None or raw.empty:
                raise RuntimeError(
                    f"Could not fetch market data for {asset} ({cfg['yfinance']})."
                )
            df = _resample_ohlc(raw, "4h")
        else:
            yf_interval = _YF_INTERVAL_MAP.get(interval, interval)
            yf_period = "2y" if interval == "1w" else period
            df = yf.download(
                cfg["yfinance"], period=yf_period, interval=yf_interval, progress=False, auto_adjust=True,
            )
            df = _normalize_ohlc(df)
        if df is None or df.empty:
            raise RuntimeError(
                f"Could not fetch market data for {asset} ({cfg['yfinance']})."
            )
        df_result, source_result = df, "yfinance"

    with _OHLC_CACHE_LOCK:
        _ohlc_cache[cache_key] = {"df": df_result, "source": source_result, "ts": time.time()}
    return df_result, source_result

def _detect_trend(df: pd.DataFrame) -> str:
    """Heuristic trend detection using EMA50 vs close (🟢/🔴)."""
    if len(df) < 51:
        return "⚪"
    ema50 = df["Close"].ewm(span=50, adjust=False).mean()
    last_close = float(df["Close"].iloc[-1])
    last_ema = float(ema50.iloc[-1])
    return "🟢" if last_close > last_ema else "🔴"


def _find_swing_points(df: pd.DataFrame, left: int = 3, right: int = 3) -> pd.DataFrame:
    """
    Fractal swing-point detector on the HIGH / LOW series: a candle is a
    swing high if its High is STRICTLY greater than each of the `left`
    candles before it, and greater than or equal to each of the `right`
    candles after it; symmetrically (with < / <=) for swing low. A candle
    CAN be both (e.g. a long-wick reversal candle).

    The left/right asymmetry (strict vs non-strict) is deliberate: on a
    PLATEAU of equal values (e.g. a closed-market feed repeating the same
    flat candle), a symmetric `== window.max()` check would mark EVERY
    candle in the plateau as its own swing point. Requiring the left side
    to be strictly exceeded means only the FIRST candle of a plateau ever
    qualifies — later candles in the same plateau see that first one (an
    equal value) among their own left neighbours and fail the strict
    check. For a genuine, non-tied fractal extremum this gives the exact
    same result as the old symmetric check (nothing to disambiguate).

    Unlike a trailing ±window scan, this only requires `right` candles of
    confirmation — so swings near the END of `df` (the most recent price
    action) are still detected, instead of being excluded by a window that
    reaches past the end of the data.

    Returns the subset of `df` with two added boolean columns:
    `is_swing_high` and `is_swing_low`.
    """
    n = len(df)
    if n < left + right + 1:
        return df.iloc[:0].copy()

    highs = df["High"].values
    lows = df["Low"].values

    is_high = np.zeros(n, dtype=bool)
    is_low = np.zeros(n, dtype=bool)

    for i in range(left, n - right):
        left_high, right_high = highs[i - left : i], highs[i + 1 : i + right + 1]
        left_low, right_low = lows[i - left : i], lows[i + 1 : i + right + 1]
        if highs[i] > left_high.max() and (right_high.size == 0 or highs[i] >= right_high.max()):
            is_high[i] = True
        if lows[i] < left_low.min() and (right_low.size == 0 or lows[i] <= right_low.min()):
            is_low[i] = True

    mask = is_high | is_low
    result = df[mask].copy()
    result["is_swing_high"] = is_high[mask]
    result["is_swing_low"] = is_low[mask]
    return result


def _ema_trend_filter(df: pd.DataFrame) -> str:
    """Secondary EMA20/EMA50 filter: 'bullish' / 'bearish' / 'neutral',
    based on the last closed candle's close vs EMA alignment. Used only to
    decide Trend-vs-Pullback wording once the swing-based bias is known —
    it is NOT the structure classifier itself."""
    if len(df) < 51:
        return "neutral"
    ema20 = df["Close"].ewm(span=20, adjust=False).mean()
    ema50 = df["Close"].ewm(span=50, adjust=False).mean()
    last_close = float(df["Close"].iloc[-1])
    last_ema20 = float(ema20.iloc[-1])
    last_ema50 = float(ema50.iloc[-1])
    if last_close > last_ema20 > last_ema50:
        return "bullish"
    if last_close < last_ema20 < last_ema50:
        return "bearish"
    return "neutral"


def _detect_bos_choch(
    data: pd.DataFrame, swing_highs: pd.DataFrame, swing_lows: pd.DataFrame, bias: str
) -> tuple[str | None, int | None]:
    """
    Find the most recent candle (positional index within `data`, which must
    have a plain RangeIndex) whose CLOSE broke ANY prior swing high (upside
    break) or swing low (downside break) — scanning every swing, not just
    the single latest one.

    Checking only the latest swing is fragile: once a newer, still-unbroken
    swing gets confirmed near the tail of the data (which happens on every
    new candle, as price naturally wiggles), it replaces the reference
    level the old code searched from — silently discarding a real, recent
    break and making recency jump straight to "no event found" even though
    nothing about the market actually changed. Scanning all swings and
    keeping the break with the LARGEST index means a newly confirmed,
    not-yet-broken swing simply contributes no candidate; it can't erase an
    already-found historical break.

    An upside break is a BOS (continuation) when `bias == "bullish"`, a
    CHoCH (reversal) when `bias == "bearish"`, and a (directionless) BOS
    when `bias == "range"` — there's no established trend to reverse.
    Mirrored for downside breaks.
    """
    closes = data["Close"].values
    n = len(data)

    def _first_close_break(level: float, after_pos: int, direction: str) -> int | None:
        for i in range(after_pos + 1, n):
            c = closes[i]
            if direction == "above" and c > level:
                return i
            if direction == "below" and c < level:
                return i
        return None

    candidates: list[tuple[int, str]] = []

    aligns_up = bias == "bullish"
    event_up = "BOS" if (aligns_up or bias == "range") else "CHoCH"
    for pos, level in zip(swing_highs.index, swing_highs["High"].values):
        idx = _first_close_break(float(level), int(pos), "above")
        if idx is not None:
            candidates.append((idx, event_up))

    aligns_down = bias == "bearish"
    event_down = "BOS" if (aligns_down or bias == "range") else "CHoCH"
    for pos, level in zip(swing_lows.index, swing_lows["Low"].values):
        idx = _first_close_break(float(level), int(pos), "below")
        if idx is not None:
            candidates.append((idx, event_down))

    if not candidates:
        return None, None
    candidates.sort(key=lambda t: t[0])
    return candidates[-1][1], candidates[-1][0]


def _structure_components(df: pd.DataFrame, left: int = 3, right: int = 3) -> dict:
    """
    Real market-structure classifier on CLOSED candles:
      - bias from the last two swing highs / swing lows: HH+HL -> bullish,
        LH+LL -> bearish, anything else -> range
      - BOS (continuation break) / CHoCH (reversal break) of the last swing,
        by candle CLOSE (not wick)
      - EMA20/50 as a secondary filter deciding Trend vs Pullback wording

    Returns {"label", "bias", "event", "event_index"} — `event_index` is the
    positional index (0-based within `df`) of the candle whose close
    triggered the last BOS/CHoCH, or None if none was found.
    """
    n = len(df)
    if n < left + right + 5:
        return {"label": "Range", "bias": "range", "event": None, "event_index": None}

    data = df.reset_index(drop=True)
    swing = _find_swing_points(data, left=left, right=right)
    swing_highs = swing[swing["is_swing_high"]]
    swing_lows = swing[swing["is_swing_low"]]

    if len(swing_highs) < 2 or len(swing_lows) < 2:
        bias = "range"
    else:
        last_high, prev_high = float(swing_highs["High"].iloc[-1]), float(swing_highs["High"].iloc[-2])
        last_low, prev_low = float(swing_lows["Low"].iloc[-1]), float(swing_lows["Low"].iloc[-2])
        if last_high > prev_high and last_low > prev_low:
            bias = "bullish"
        elif last_high < prev_high and last_low < prev_low:
            bias = "bearish"
        else:
            bias = "range"

    event, event_index = _detect_bos_choch(data, swing_highs, swing_lows, bias)

    if bias == "bullish":
        label = "Bullish Trend" if _ema_trend_filter(df) == "bullish" else "Bullish Pullback"
    elif bias == "bearish":
        label = "Bearish Trend" if _ema_trend_filter(df) == "bearish" else "Bearish Pullback"
    else:
        label = "Range"

    return {"label": label, "bias": bias, "event": event, "event_index": event_index}


def _detect_structure(hourly: pd.DataFrame) -> str:
    """
    Market structure classification for XAUUSD:
    Bullish Trend / Bearish Trend / Bullish Pullback / Bearish Pullback / Range.

    Thin wrapper around `_structure_components` for callers that only need
    the label (see `_structure_components` for BOS/CHoCH + recency details).
    """
    return _structure_components(hourly)["label"]


def _levels_near_price(
    swing: pd.DataFrame,
    current_price: float,
    n: int = 2,
    direction: str = "resistance",
) -> list[float]:
    """
    Return up to `n` swing points above (resistance) or below (support)
    the current price, sorted by proximity.

    If `swing` carries `is_swing_high`/`is_swing_low` columns (as produced
    by `_find_swing_points`), only the matching swing type is used for each
    direction — a candle's High is only a resistance candidate if it was
    actually detected as a swing high (and symmetrically for Low/support).
    Callers that pass a plain High/Low frame without those columns (e.g.
    hand-built test fixtures) get the old behaviour of using every row.
    """
    if swing.empty or n <= 0:
        return []

    if direction == "resistance":
        if "is_swing_high" in swing.columns:
            rows = swing[swing["is_swing_high"]]
        else:
            rows = swing
        candidates = sorted({float(p) for p in rows["High"].values if p > current_price})
    else:
        if "is_swing_low" in swing.columns:
            rows = swing[swing["is_swing_low"]]
        else:
            rows = swing
        candidates = sorted({float(p) for p in rows["Low"].values if p < current_price}, reverse=True)

    return candidates[:n]


def _find_liquidity(
    swing: pd.DataFrame, current_price: float
) -> tuple[str, str]:
    """
    Heuristic liquidity zones:
      buy-side  = nearest swing high above price
      sell-side = nearest swing low below price
    """
    buy_zone = _levels_near_price(swing, current_price, n=1, direction="resistance")
    sell_zone = _levels_near_price(swing, current_price, n=1, direction="support")

    buy = f"{buy_zone[0]:.2f}" if buy_zone else "—"
    sell = f"{sell_zone[0]:.2f}" if sell_zone else "—"
    return buy, sell


def _ob_mitigated(ob: tuple[float, float, int, int], data: pd.DataFrame, kind: str) -> bool:
    """
    An OB is mitigated once price trades back INTO its range AFTER the
    impulse that created it has finished breaking out (checked from
    `breakout_idx + 1`, not `ob_idx + 1` — the breakout candle itself
    commonly still wicks through the zone on its way out).
    """
    _lo, hi, _idx, breakout_idx = ob
    if kind == "bullish":
        later_lows = data["Low"].values[breakout_idx + 1 :]
        return bool((later_lows <= hi).any()) if len(later_lows) else False
    lo = ob[0]
    later_highs = data["High"].values[breakout_idx + 1 :]
    return bool((later_highs >= lo).any()) if len(later_highs) else False


def _collect_order_block_candidates(
    data: pd.DataFrame, swing_positions: list[int], ref_values: pd.Series, kind: str, impulse_window: int,
) -> list[tuple[float, float, int, int]]:
    """
    Scan for OB-forming candles of one type:
      kind="bullish": last BEARISH candle before an impulse whose CLOSE
        breaks above the most recent prior swing HIGH (a bullish BOS).
      kind="bearish": last BULLISH candle before an impulse whose CLOSE
        breaks below the most recent prior swing LOW (a bearish BOS).
    """
    opens = data["Open"].values
    highs = data["High"].values
    lows = data["Low"].values
    closes = data["Close"].values
    n = len(data)

    is_candidate_color = (closes < opens) if kind == "bullish" else (closes > opens)

    # (ob_low, ob_high, ob_idx, breakout_idx) — breakout_idx is tracked so
    # mitigation checking can start AFTER the impulse candle, not from
    # ob_idx+1: the impulse candle itself commonly still wicks back into
    # the OB zone on its way out (it's leaving, not retesting).
    raw: list[tuple[float, float, int, int]] = []
    for idx in range(n - 1):
        if not is_candidate_color[idx]:
            continue
        prior = [p for p in swing_positions if p < idx]
        if not prior:
            continue
        ref_level = float(ref_values.loc[prior[-1]])

        end = min(n, idx + 1 + impulse_window)
        break_idx = None
        for j in range(idx + 1, end):
            if kind == "bullish" and closes[j] > ref_level:
                break_idx = j
                break
            if kind == "bearish" and closes[j] < ref_level:
                break_idx = j
                break
        if break_idx is None:
            continue
        raw.append((float(lows[idx]), float(highs[idx]), idx, break_idx))

    # Keep only the LAST candle of each run of consecutive same-colour
    # candles sharing the same reference level — that's the actual
    # "last opposite candle before the impulse", not every candle in the
    # preceding flush/rally.
    filtered: list[tuple[float, float, int, int]] = []
    for ob in raw:
        if filtered and ob[2] == filtered[-1][2] + 1:
            filtered[-1] = ob
        else:
            filtered.append(ob)
    return filtered


def _find_order_blocks(
    df: pd.DataFrame, left: int = 3, right: int = 3, impulse_window: int = 10,
) -> tuple[str | None, str | None]:
    """
    Order block detection, SMC-style:
      Bullish OB = last BEARISH candle before an impulse that breaks
        structure upward (closes above the prior swing high).
      Bearish OB = last BULLISH candle before an impulse that breaks
        structure downward (closes below the prior swing low).
    Mitigated OBs (price has already traded back into the zone) are
    excluded. Returns the OB nearest to the current price in the
    structurally-correct direction: bullish below price, bearish above.
    """
    if len(df) < left + right + 5:
        return None, None

    data = df.reset_index(drop=True)
    current_price = float(data["Close"].iloc[-1])

    swing = _find_swing_points(data, left=left, right=right)
    swing_highs = swing[swing["is_swing_high"]]
    swing_lows = swing[swing["is_swing_low"]]

    bullish_candidates = _collect_order_block_candidates(
        data, swing_highs.index.tolist(), swing_highs["High"], "bullish", impulse_window,
    )
    bearish_candidates = _collect_order_block_candidates(
        data, swing_lows.index.tolist(), swing_lows["Low"], "bearish", impulse_window,
    )

    bullish_active = [
        ob for ob in bullish_candidates
        if not _ob_mitigated(ob, data, "bullish") and ob[1] < current_price
    ]
    bearish_active = [
        ob for ob in bearish_candidates
        if not _ob_mitigated(ob, data, "bearish") and ob[0] > current_price
    ]

    bullish_ob = None
    if bullish_active:
        best = max(bullish_active, key=lambda ob: ob[1])
        bullish_ob = f"{best[0]:.2f}-{best[1]:.2f}"

    bearish_ob = None
    if bearish_active:
        best = min(bearish_active, key=lambda ob: ob[0])
        bearish_ob = f"{best[0]:.2f}-{best[1]:.2f}"

    return bullish_ob, bearish_ob


def _news_risk_block() -> str:
    """Return formatted news risk string using calendar_engine cache.

    Countdown math MUST happen entirely in UTC, on both sides, using the
    event's real aware timestamp ("time_utc") — never by re-stamping the
    display-only local "HH:MM" string onto "now"'s date (that silently
    added the user's +5h offset to every countdown, and also broke
    around local-midnight-crossing events)."""
    try:
        events = get_today_events(min_importance="high", allowed_currencies={"USD"})
        if not events:
            return "No High Impact News"

        now = pd.Timestamp.now(tz="UTC")
        offset_hours = settings.USER_TIMEZONE_OFFSET_HOURS
        lines: list[str] = []
        for e in events:
            evt_dt = e.get("time_utc")
            if evt_dt is None:
                continue

            delta = (pd.Timestamp(evt_dt) - now).total_seconds()
            if delta < 0:
                lines.append(f"🔴 {e['event']} ({e['country']}) — началось")
            else:
                hours = int(delta // 3600)
                minutes = int((delta % 3600) // 60)
                # Only show if in the next 12 hours
                if hours < 12:
                    lines.append(
                        f"🔴 {e['event']} ({e['country']}) — через {hours}ч {minutes}м "
                        f"({e['time']} GMT{offset_hours:+d})"
                    )

        return "\n".join(lines) if lines else "No High Impact News"
    except Exception as exc:
        logger.warning("_news_risk_block failed: %s", exc)
        return "No High Impact News"


def _build_ai_prompt(data: dict) -> str:
    """Build a structured prompt for the AI summarizer."""
    return f"""You are a professional financial analyst. Respond ONLY with valid JSON (no markdown).

Given this XAUUSD market data JSON:
{json.dumps(data, ensure_ascii=False)}

Return exactly:
{{
  "summary": "<=4 sentences key driver context in Russian",
  "score": 0-100
}}

Do not add anything else."""


def _ai_summarize(data: dict) -> tuple[str, int | None]:
    """Return (summary, score) from existing ai_analyzer, else fallback."""
    from app.ai_analyzer import _call_completion

    score = None
    if not settings.OPENROUTER_API_KEY:
        return ("AI unavailable — manual analysis required.", None)

    prompt = _build_ai_prompt(data)
    text = _call_completion(prompt, prompt, label="market_overview_ai")
    if not text:
        return ("AI unavailable — manual analysis required.", None)

    try:
        obj = json.loads(text.replace("```json", "").replace("```", "").strip())
        summary = obj.get("summary", "")
        score = int(obj.get("score", 50))
        score = max(0, min(100, score))
        return (summary or "No summary.", score)
    except Exception:
        return ("AI returned malformed JSON.", None)


def build_market_overview() -> dict:
    """
    Main entry point used by telegram_handlers.py.
    Returns a dict with the complete pre-computed overview.
    """
    asset = "XAUUSD"
    cfg = get_asset(asset)

    # --- fetch TFs ---
    # Forced to yfinance: Twelve Data's quota is reserved for Market
    # Analysis (app/market_analysis.py) only.
    try:
        daily, _ = _download_ohlc(asset, period="6mo", interval="1d", source="yfinance")
    except Exception as exc:
        logger.warning("daily tf fetch failed: %s", exc)
        daily = pd.DataFrame()

    try:
        h4, _ = _download_ohlc(asset, period="60d", interval="4h", source="yfinance")
    except Exception as exc:
        logger.warning("4h tf fetch failed: %s", exc)
        h4 = pd.DataFrame()

    try:
        h1, _ = _download_ohlc(asset, period="60d", interval="1h", source="yfinance")
    except Exception as exc:
        logger.warning("1h tf fetch failed: %s", exc)
        h1 = pd.DataFrame()

    try:
        m15, _ = _download_ohlc(asset, period="60d", interval="15m", source="yfinance")
    except Exception as exc:
        logger.warning("15m tf fetch failed: %s", exc)
        m15 = pd.DataFrame()

    current_price = (
        float(m15["Close"].iloc[-1]) if not m15.empty else
        float(h1["Close"].iloc[-1]) if not h1.empty else
        float(h4["Close"].iloc[-1]) if not h4.empty else
        float(daily["Close"].iloc[-1]) if not daily.empty else
        0.0
    )

    # --- TFs trend ---
    daily_trend = _detect_trend(daily) if not daily.empty else "⚪"
    h4_trend = _detect_trend(h4) if not h4.empty else "⚪"
    h1_trend = _detect_trend(h1) if not h1.empty else "⚪"
    m15_trend = _detect_trend(m15) if not m15.empty else "⚪"

    # --- structure ---
    structure = _detect_structure(h1 if not h1.empty else h4)

    # --- swing levels: prefer 1H if available, fallback to 4H ---
    swing_df = _find_swing_points(h1 if not h1.empty else h4)
    resistances = _levels_near_price(swing_df, current_price, n=2, direction="resistance")
    supports = _levels_near_price(swing_df, current_price, n=2, direction="support")

    buy_liq, sell_liq = _find_liquidity(swing_df, current_price)
    bull_ob, bear_ob = _find_order_blocks(h4 if not h4.empty else h1)

    # --- premium/discount ---
    high = float(max(resistances)) if resistances else current_price * 1.01
    low = float(min(supports)) if supports else current_price * 0.99
    premium_discount = (
        "Premium"
        if current_price > (high + low) / 2
        else "Discount"
        if current_price < (high + low) / 2
        else "Mid"
    )

    news_text = _news_risk_block()

    ai_payload = {
        "price": round(current_price, 2),
        "structure": structure,
        "premium_discount": premium_discount,
        "buy_liquidity": buy_liq,
        "sell_liquidity": sell_liq,
        "bullish_ob": bull_ob,
        "bearish_ob": bear_ob,
    }
    ai_summary, ai_score = _ai_summarize(ai_payload)

    overview = {
        "asset": asset,
        "emoji": cfg["emoji"] if cfg else "🥇",
        "name": cfg["name"] if cfg else "Gold",
        "price": round(current_price, 2),
        "trends": {
            "Daily": daily_trend,
            "4H": h4_trend,
            "1H": h1_trend,
            "15M": m15_trend,
        },
        "structure": structure,
        "premium_discount": premium_discount,
        "resistances": resistances,
        "supports": supports,
        "buy_liquidity": buy_liq,
        "sell_liquidity": sell_liq,
        "bullish_ob": bull_ob,
        "bearish_ob": bear_ob,
        "news_risk": news_text,
        "ai_summary": ai_summary,
        "ai_score": ai_score,
    }
    return overview


def format_market_overview(ov: dict) -> str:
    """Render the overview dict into the exact Telegram message format."""
    lines = [
        f"📊 <b>MARKET OVERVIEW — {ov['emoji']} {ov['name']} ({ov['asset']})</b>",
        "━━━━━━━━━━━━━━",
        "",
        f"Price: <b>{ov['price']:.2f}</b>",
        "",
        "📅 <b>Trend</b>",
    ]
    for tf, emoji in ov["trends"].items():
        lines.append(f"• {tf}: {emoji}")
    lines += [
        "",
        "📐 <b>Current Structure</b>",
        f"• {ov['structure']}  ({ov['premium_discount']})",
        "",
        "📍 <b>Key Levels</b>",
        "• Resistance: " + ", ".join(f"{r:.2f}" for r in ov["resistances"]) if ov["resistances"] else "• Resistance: —",
        "• Support: " + ", ".join(f"{s:.2f}" for s in ov["supports"]) if ov["supports"] else "• Support: —",
        "",
        "💧 <b>Liquidity</b>",
        f"• Buy Side: {ov['buy_liquidity']}",
        f"• Sell Side: {ov['sell_liquidity']}",
        "",
        "🧱 <b>Order Blocks</b>",
        f"• Bullish OB: {ov['bullish_ob'] or '—'}",
        f"• Bearish OB: {ov['bearish_ob'] or '—'}",
        "",
        "⚠ <b>News Risk</b>",
    ]
    for nl in (ov["news_risk"] or "").split("\n"):
        lines.append(f"• {nl}")
    lines += [
        "",
        "🧠 <b>AI Summary</b>",
        f"• Score: {ov['ai_score'] if ov['ai_score'] is not None else '—'}/100",
        f"• {ov['ai_summary']}",
        "",
        "━━━━━━━━━━━━━━",
        "⚠️ Support/Resistance, OB and Structure are heuristic approximations.",
    ]
    text = "\n".join(lines)
    return _truncate(text)


def _format_levels_lines(levels: list[float], label: str) -> list[str]:
    out = []
    if not levels:
        out.append(f"• {label}: —")
    else:
        out.append(f"• {label}: " + ", ".join(f"{v:.2f}" for v in levels))
    return out


def _truncate(text: str, limit: int = 4000) -> str:
    if len(text) <= limit:
        return text
    return text[: limit - 1].rstrip() + "…"


def generate_overview_chart(asset: str, force_refresh: bool = False) -> bytes:
    """
    Build a clean 5M chart (price only) for the overview, following the same
    in-memory caching pattern used in `technical_analysis.generate_rsi_chart`.
    """
    cfg = get_asset(asset)
    if not cfg:
        raise ValueError(f"Unknown asset: {asset}")

    now = time.time()
    with _CHART_LOCK:
        cached = _chart_cache.get(asset, {})
        age = now - cached.get("ts", 0)

        if (
            not force_refresh
            and cached.get("image_bytes") is not None
            and age < getattr(settings, "RSI_CACHE_TTL_SECONDS", 240)
        ):
            return cached["image_bytes"]

    # Forced to yfinance: Twelve Data's quota is reserved for Market Analysis.
    m5, _ = _download_ohlc(asset, period="5d", interval="5m", source="yfinance")
    if m5 is None or m5.empty:
        raise RuntimeError(f"Could not fetch 5M chart data for {asset}")

    # _download_ohlc already normalizes MultiIndex columns via _normalize_ohlc.
    ohlc = m5[["Open", "High", "Low", "Close"]].copy()

    fig, _ = mpf.plot(
        ohlc,
        type="candle",
        style="charles",
        title=f"{cfg['name']} ({asset}) - 5M - {_span_label(m5)}",
        ylabel="Price",
        figratio=(10, 6),
        figscale=1.0,
        returnfig=True,
    )
    buf = BytesIO()
    fig.savefig(buf, format="png", dpi=110, bbox_inches="tight")
    buf.seek(0)
    image_bytes = buf.getvalue()

    plt.close(fig)

    with _CHART_LOCK:
        _chart_cache[asset] = {"image_bytes": image_bytes, "ts": now}

    return image_bytes


