"""
Market Analysis service for XAUUSD (Gold).

Unlike Market Overview (a quick snapshot), Market Analysis answers a
specific question the trader asks BEFORE considering an entry: "are
current structural conditions favorable, or is it better to wait?"

It reuses the data-fetching and heuristic building blocks already defined
in app/market_overview.py (trend/structure detection, swing points,
liquidity, order blocks, AI call pattern) and adds:

  - per-timeframe structure WITH recency (how many candles ago it shifted),
    now including Weekly
  - Fair Value Gap detection
  - Premium/Discount zone (reuses the same logic as market_overview)
  - Momentum via RSI (reuses technical_analysis.calculate_rsi)
  - Momentum/price divergence detection (bullish/bearish evaluated
    separately — never mixing a swing high with a swing low)
  - Multi-timeframe alignment score
  - Confluence detection between Order Blocks / FVG / Liquidity
  - Ranged S/R Zones clustered across timeframes, with strength grading,
    "vulnerable" and "possible trend reversal" tags
  - Deterministic probability-weighted Scenarios (2-4), summing to 100%
  - An explicit qualitative Verdict: "Conditions Favorable" vs "Better to
    Wait" — NOT a trading signal (no Entry/SL/TP/Buy/Sell/Confidence)

⚠️  DISCLAIMER: same as market_overview.py — these are heuristics based on
simple swing-point/EMA/RSI detection, not professional SMC/ICT-grade
analysis, and must not be treated as a trading signal.
"""

from __future__ import annotations

import html
import json
import logging
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor, wait as wait_futures
from datetime import datetime, timedelta, timezone
from io import BytesIO
from zoneinfo import ZoneInfo

import numpy as np

import matplotlib

matplotlib.use("Agg")
from matplotlib.backends.backend_agg import FigureCanvasAgg
from matplotlib.figure import Figure
from matplotlib.lines import Line2D
from matplotlib.patches import Rectangle
import pandas as pd

from app.assets import get_asset
from app.config import settings
from app.single_flight import single_flight
from app.market_overview import (
    _collect_order_block_candidates,
    _download_ohlc,
    _find_liquidity,
    _find_order_blocks,
    _find_swing_points,
    _levels_near_price,
    _news_risk_block,
    _ob_mitigated,
    _structure_components,
    _truncate,
)
from app.technical_analysis import calculate_rsi
from app.twelvedata_data import take_quota_wait
from app.calendar_engine import calendar_feed_status, current_week_bounds, get_current_week_events, release_history
from app.calendar_outlook import market_outlook
from app.calendar_actuals import source_feed_label
from app.calendar_impact import (
    classify_event, combo_member_short_name, expectation_lines, pre_release_hint, verdict_for_event,
)
from app.calendar_actuals import recent_news_items
from app.calendar_preview import PREVIEW_LOOKBACK, PREVIEW_MAX_AHEAD, event_preview_lines, news_preview_lines
from app.calendar_crowd_sentiment import format_crowd_line_ru
from app.manual_events import manual_events_for_week
from app.news_market_context import CALENDAR_REACTION_LABELS, calendar_reaction_type, measure_reaction
from app.cot_service import format_cot_line_ru, latest_cot_summary

logger = logging.getLogger(__name__)

# Phrases that must NEVER appear in the Verdict or AI summary — this
# feature is explicitly not a trading signal (that's what AI Analysis is
# for). Word-boundary regexes, not bare substrings — a bare "buy"/"sell"
# substring check also matches inside legitimate SMC terms like
# "buy-side liquidity" or "Buy Stops", which _ALLOWED_LIQUIDITY_PATTERNS
# below masks out before this list is checked.
_FORBIDDEN_SIGNAL_PATTERNS = [
    re.compile(r"\bentry\b", re.IGNORECASE),
    re.compile(r"\bstop[\s-]?loss\b", re.IGNORECASE),
    re.compile(r"\btake[\s-]?profit\b", re.IGNORECASE),
    re.compile(r"\bsignal\b", re.IGNORECASE),
    re.compile(r"\bconfidence\b", re.IGNORECASE),
    re.compile(r"\bbuy\b", re.IGNORECASE),
    re.compile(r"\bsell\b", re.IGNORECASE),
    re.compile(r"вход\w*", re.IGNORECASE),
    re.compile(r"покупай\w*", re.IGNORECASE),
    re.compile(r"продавай\w*", re.IGNORECASE),
]

# SMC terminology that legitimately contains "buy"/"sell" and must NOT be
# flagged as a trading call — masked out before the forbidden-word check.
_ALLOWED_LIQUIDITY_PATTERNS = [
    re.compile(r"\bbuy[\s-]side\b", re.IGNORECASE),
    re.compile(r"\bsell[\s-]side\b", re.IGNORECASE),
    re.compile(r"\bbuy\s+stops?\b", re.IGNORECASE),
    re.compile(r"\bsell\s+stops?\b", re.IGNORECASE),
    re.compile(r"ликвидность\s+покупателей", re.IGNORECASE),
    re.compile(r"ликвидность\s+продавцов", re.IGNORECASE),
]

_STRUCTURE_RECENCY_MAX_LOOKBACK = 60

# Telegram message limit + a private marker format_market_analysis() uses to
# tell the caller "split here into a second message" instead of truncating
# the Zones & Scenarios block away. See split handling in
# app/bot/handlers/market.py.
_TG_MESSAGE_LIMIT = 4000
_TG_SPLIT_MARKER = "\x00--SPLIT--\x00"


# ---------------------------------------------------------------------------
# Closed-candle handling — never use an in-progress candle for structure,
# swings, OB or FVG; current price always comes from the latest raw candle.
# ---------------------------------------------------------------------------

_TIMEFRAME_DURATIONS = {
    "1w": timedelta(weeks=1),
    "1d": timedelta(days=1),
    "4h": timedelta(hours=4),
    "1h": timedelta(hours=1),
    "15m": timedelta(minutes=15),
}


def _closed_candles(df: pd.DataFrame, interval: str) -> pd.DataFrame:
    """
    Drop the last candle only if it hasn't actually closed yet:
    (candle open time + timeframe duration) > current UTC time.

    This matters on weekends/holidays when the market is shut: the last
    D1/W1 candle IS closed even though "now" is much later than its open —
    blindly dropping the last row would discard a valid, closed candle and
    make levels/structure look stale.
    """
    if df is None or df.empty:
        return df
    duration = _TIMEFRAME_DURATIONS.get(interval)
    if duration is None:
        return df

    last_open = df.index[-1]
    if not isinstance(last_open, pd.Timestamp):
        last_open = pd.Timestamp(last_open)
    if last_open.tzinfo is None:
        # Twelve Data is requested with timezone="UTC" (see
        # twelvedata_data.get_twelvedata_ohlc) — its naive timestamps are
        # exactly UTC, not an approximation. The yfinance FALLBACK path
        # (used only when Twelve Data is unavailable) can still hand back
        # naive/exchange-local timestamps; treating those as UTC there
        # remains a best-effort approximation.
        last_open = last_open.tz_localize("UTC")

    now = pd.Timestamp.now(tz="UTC")
    if last_open + duration > now:
        return df.iloc[:-1]
    return df


# Gold/XAU trading week convention: closed from Friday 17:00 to Sunday
# 17:00 America/New_York (COMEX/FX standard) -- zoneinfo, not a fixed UTC
# offset, since the US DST boundary (e.g. 2026-11-01) shifts the UTC
# equivalent of "17:00 NY" by an hour either side of it.
_NY_TZ = ZoneInfo("America/New_York")


def _is_closed_market_time(ts: pd.Timestamp) -> bool:
    """Whether `ts` (a candle's OPEN time) falls inside the weekly closed
    window. Naive timestamps are treated as UTC (matches _closed_candles'
    own convention for Twelve Data)."""
    if ts.tzinfo is None:
        ts = ts.tz_localize("UTC")
    ny = ts.tz_convert(_NY_TZ)
    weekday = ny.weekday()  # Mon=0 ... Sun=6
    if weekday == 5:  # Saturday: closed all day
        return True
    if weekday == 4:  # Friday: closed from 17:00 NY
        return ny.hour >= 17
    if weekday == 6:  # Sunday: closed until 17:00 NY
        return ny.hour < 17
    return False


_MAX_CLOSED_WINDOW_SPAN = timedelta(hours=49)  # Fri17:00-Sun17:00 NY, +1h slack for DST


def _is_fully_closed_span(open_ts: pd.Timestamp, duration: timedelta) -> bool:
    """Whether the ENTIRE [open, open+duration) span of a candle lies
    inside the closed-market window -- i.e. there was no real trading at
    ANY point during it, not just at its open. A candle that only
    PARTIALLY overlaps the window (its open is closed, but trading
    resumes before it ends -- e.g. a Sunday-dated D1/4H bar, or a Friday
    bar that closes mid-evening) must NOT be treated as fully closed.

    Bars whose nominal duration is >= the window's own span (Weekly) can
    NEVER be fully closed -- without this guard, checking just the two
    endpoints would alias: a W1 bar's open+7days lands on the exact same
    weekday/hour one week later, which could itself read as "closed"
    purely from the window's weekly periodicity, even though the 7-day
    span in between is overwhelmingly real trading."""
    if duration >= _MAX_CLOSED_WINDOW_SPAN:
        return False
    if open_ts.tzinfo is None:
        open_ts = open_ts.tz_localize("UTC")
    end_ts = open_ts + duration - pd.Timedelta(seconds=1)
    return _is_closed_market_time(open_ts) and _is_closed_market_time(end_ts)


def _drop_closed_market_candles(df: pd.DataFrame, interval: str | None = None) -> pd.DataFrame:
    """Drop candles that have NO real trading in them at all -- either
    the candle's whole span lies inside the closed-market window (see
    _is_fully_closed_span), or its open does and it's flat
    (Open==High==Low==Close), which is itself proof nothing happened in
    it regardless of span. A candle that only PARTIALLY overlaps the
    window (e.g. a Sunday-dated D1/4H bar whose open is closed but which
    runs into real trading before it ends) is NEVER dropped here --
    D1 handles that case by merging the fragment forward instead (see
    _merge_sunday_fragment_into_next_bar), never by discarding it.

    `interval` ("1w"/"1d"/"4h"/"1h"/"15m", matching _TIMEFRAME_DURATIONS)
    selects the full-containment check; without it (back-compat for
    callers that don't know their own timeframe), falls back to the
    simpler "drop if open is in the window" rule -- equivalent in
    practice for intraday granularities, which never meaningfully
    straddle the window boundary.

    No-op for frames without a real DatetimeIndex (e.g. synthetic test
    frames using a plain positional index) -- there's no timestamp to
    classify, so nothing is dropped."""
    if df is None or df.empty:
        return df
    idx = df.index
    if not isinstance(idx, pd.DatetimeIndex):
        return df
    idx_utc = idx.tz_localize("UTC") if idx.tz is None else idx.tz_convert("UTC")
    ny = idx_utc.tz_convert(_NY_TZ)
    weekday = ny.weekday
    hour = ny.hour
    open_is_closed = pd.Series(
        (weekday == 5) | ((weekday == 4) & (hour >= 17)) | ((weekday == 6) & (hour < 17)), index=df.index,
    )
    is_flat = (df["Open"] == df["High"]) & (df["High"] == df["Low"]) & (df["Low"] == df["Close"])

    duration = _TIMEFRAME_DURATIONS.get(interval) if interval else None
    if duration is None:
        drop_mask = open_is_closed
    else:
        fully_closed = pd.Series(
            [_is_fully_closed_span(ts, duration) for ts in idx_utc], index=df.index,
        )
        drop_mask = fully_closed | (is_flat & open_is_closed)
    return df[~drop_mask]


def _merge_sunday_fragment_into_next_bar(df: pd.DataFrame) -> pd.DataFrame:
    """D1-only: a boundary-crossing Sunday fragment (its open is in the
    closed window, but it survived _drop_closed_market_candles because
    real trading resumes before it ends) must not stand alone as its own
    bar -- a ~3-7h partial session masquerading as a full trading day
    would understate its True Range relative to a real full day,
    skewing ATR(D1) low. Merge it into the FOLLOWING bar instead: Open
    stays the fragment's own open, High/Low become the combined extremes,
    Close becomes the following bar's close, Volume (if present) summed.
    Never drops the fragment outright -- its range is still real data,
    just not a standalone trading day."""
    if df is None or df.empty or len(df) < 2:
        return df
    idx = df.index
    if not isinstance(idx, pd.DatetimeIndex):
        return df
    idx_utc = idx.tz_localize("UTC") if idx.tz is None else idx.tz_convert("UTC")
    is_fragment = [_is_closed_market_time(ts) for ts in idx_utc]

    rows = df.to_dict("records")
    out_rows: list[dict] = []
    out_index: list = []
    i, n = 0, len(rows)
    while i < n:
        if is_fragment[i] and i + 1 < n:
            fragment, following = rows[i], rows[i + 1]
            merged = dict(following)
            merged["Open"] = fragment["Open"]
            merged["High"] = max(fragment["High"], following["High"])
            merged["Low"] = min(fragment["Low"], following["Low"])
            if "Volume" in fragment and "Volume" in following:
                merged["Volume"] = fragment["Volume"] + following["Volume"]
            out_rows.append(merged)
            out_index.append(df.index[i + 1])
            i += 2
        else:
            out_rows.append(rows[i])
            out_index.append(df.index[i])
            i += 1
    return pd.DataFrame(out_rows, index=pd.DatetimeIndex(out_index, name=df.index.name))


_WEEKDAY_SHORT_RU = ["пн", "вт", "ср", "чт", "пт", "сб", "вс"]


def _market_closed_banner(
    now_utc: pd.Timestamp, price: float, price_time_utc: pd.Timestamp | None, offset_hours: int,
) -> str | None:
    """"⚠️ Рынок закрыт (выходные)..." banner — shown only while `now_utc`
    itself falls inside the closed-market window (see
    _is_closed_market_time), i.e. only while the user is actually looking
    at a Friday-close snapshot, never during the trading week. `price`/
    `price_time_utc` MUST come from the weekend-filtered candle cascade
    (see _build_market_analysis_impl), not the raw "freshest candle" one —
    otherwise this would just restate the same stale weekend filler price
    it's meant to warn about.

    REPLACES the normal "💲 Цена: ..." line entirely (one line, not two)
    — the market being closed since Friday 17:00 America/New_York has
    nothing to do with what weekday it happens to be RIGHT NOW in the
    user's own (Kazakhstan) timezone, so the weekday/time shown here is
    explicitly the last real candle's, not "today"."""
    if now_utc.tzinfo is None:
        now_utc = now_utc.tz_localize("UTC")
    if not _is_closed_market_time(now_utc):
        return None
    if price_time_utc is None:
        return f"⚠️ Рынок закрыт (выходные). Последняя свеча: {price:.2f}"
    if price_time_utc.tzinfo is None:
        price_time_utc = price_time_utc.tz_localize("UTC")
    local_dt = price_time_utc.tz_convert(timezone(timedelta(hours=offset_hours)))
    weekday_short = _WEEKDAY_SHORT_RU[local_dt.weekday()]
    return (
        f"⚠️ Рынок закрыт (выходные). Последняя свеча: {price:.2f} · "
        f"{weekday_short} {local_dt.strftime('%H:%M')} (GMT+{offset_hours})"
    )


# ---------------------------------------------------------------------------
# Single-source multi-timeframe fetch
# ---------------------------------------------------------------------------

_TF_SPECS: dict[str, tuple[str, str]] = {
    "Weekly": ("2y", "1w"),
    "Daily": ("6mo", "1d"),
    "4H": ("60d", "4h"),
    "1H": ("60d", "1h"),
    "15M": ("60d", "15m"),
}


# Twelve Data requests in flight at once for one report (one per timeframe);
# the shared 8/min quota is still enforced per request in app.twelvedata_data.
_TF_FETCH_WORKERS = 5


def _fetch_one_timeframe(asset: str, name: str, period: str, interval: str) -> tuple[pd.DataFrame, str, float, float]:
    """(df, source, seconds, of which waiting for the Twelve Data quota)."""
    started = time.monotonic()
    take_quota_wait()
    try:
        df, src = _download_ohlc(asset, period=period, interval=interval, source="auto")
    except Exception as exc:
        logger.warning("market_analysis: %s tf fetch failed: %s", name, exc)
        df, src = pd.DataFrame(), "unknown"
    return df, src, time.monotonic() - started, take_quota_wait()


def _fetch_all_timeframes(asset: str, timings: dict | None = None) -> dict[str, tuple[pd.DataFrame, str]]:
    """
    Fetch every timeframe needed for Market Analysis, guaranteeing a SINGLE
    data source across the whole report. Spot XAU/USD (Twelve Data) and
    GC=F futures (yfinance) can differ by $10-40 — mixing them within one
    analysis would make levels/zones inconsistent with each other.

    Strategy: try Twelve Data for all timeframes first (in parallel, cached
    per timeframe by app.market_overview._download_ohlc). If ANY of them came
    back empty or had to fall back to yfinance internally, redo ALL
    timeframes forced through yfinance instead (sequentially).

    `timings`, if given, gets {"quotes": {interval: s}, "quota_wait": s}.
    """
    results: dict[str, tuple[pd.DataFrame, str]] = {}
    all_from_td = True
    quote_times: dict[str, float] = {}
    quota_wait = 0.0
    with ThreadPoolExecutor(max_workers=_TF_FETCH_WORKERS, thread_name_prefix="tf-fetch") as pool:
        futures = {
            name: pool.submit(_fetch_one_timeframe, asset, name, period, interval)
            for name, (period, interval) in _TF_SPECS.items()
        }
    for name, (_, interval) in _TF_SPECS.items():
        df, src, seconds, waited = futures[name].result()
        quote_times[interval] = seconds
        quota_wait += waited
        if df.empty or src != "twelvedata":
            all_from_td = False
        results[name] = (df, src)
    if timings is not None:
        timings["quotes"] = quote_times
        timings["quota_wait"] = quota_wait

    if not all_from_td:
        for name, (period, interval) in _TF_SPECS.items():
            try:
                df, src = _download_ohlc(asset, period=period, interval=interval, source="yfinance")
            except Exception as exc:
                logger.warning("market_analysis: %s tf yfinance fetch failed: %s", name, exc)
                df, src = pd.DataFrame(), "unknown"
            results[name] = (df, src)

    return results


# ---------------------------------------------------------------------------
# Per-timeframe structure + recency
# ---------------------------------------------------------------------------


def _detect_structure_with_recency(df: pd.DataFrame) -> tuple[str, int]:
    """
    Label + "how many candles ago the last BOS/CHoCH happened", read
    directly off `_structure_components`'s event index — exact, not a
    re-run-the-classifier-in-a-loop approximation.
    """
    if df is None or df.empty:
        return "Range", 0

    comp = _structure_components(df)
    if comp["event_index"] is None:
        candles_ago = min(len(df) - 1, _STRUCTURE_RECENCY_MAX_LOOKBACK)
    else:
        candles_ago = (len(df) - 1) - comp["event_index"]
    return comp["label"], candles_ago


def _structure_bias(label: str) -> str:
    """Classify a structure label as bullish-aligned / bearish-aligned / neutral."""
    if label in ("Bullish Trend", "Bullish Pullback"):
        return "bullish"
    if label in ("Bearish Trend", "Bearish Pullback"):
        return "bearish"
    return "neutral"


def _alignment_score(structures: dict[str, str]) -> tuple[int, int, str, str]:
    """
    Count how many timeframes agree on the same directional bias.
    Returns (agree_count, total, overall_bias, description).

    A TIE (bullish_count == bearish_count, including both > 0) is genuinely
    ambiguous — it must NOT default to "bullish" just because `>=` was used
    for the comparison. Ties resolve to overall_bias="neutral".
    """
    biases = [_structure_bias(lbl) for lbl in structures.values()]
    total = len(biases)
    bullish_count = biases.count("bullish")
    bearish_count = biases.count("bearish")

    if bullish_count > bearish_count:
        overall_bias = "bullish"
        agree_count = bullish_count
    elif bearish_count > bullish_count:
        overall_bias = "bearish"
        agree_count = bearish_count
    else:
        overall_bias = "neutral"
        agree_count = bullish_count  # == bearish_count here

    if overall_bias == "neutral":
        desc = "смешанно"
    elif agree_count >= total - 1 and total > 0:
        desc = "strong agreement"
    elif agree_count >= total / 2:
        desc = "mixed, transitional phase"
    else:
        desc = "weak / divergent"

    return agree_count, total, overall_bias, desc


# ---------------------------------------------------------------------------
# Premium/Discount range — last significant impulse leg
# ---------------------------------------------------------------------------


def _find_impulse_leg_range(
    df: pd.DataFrame, current_price: float, lookback: int = 100
) -> tuple[float, float]:
    """
    Frame the Premium/Discount range using the most recent significant
    swing high and the most recent significant swing low (the actual last
    impulse leg), instead of just the 2 nearest swing points in each
    direction.

    Left-strict / right-non-strict comparison (see _find_swing_points for
    the full rationale): on a plateau of equal values this keeps only the
    FIRST candle of the plateau as the match, instead of every member of
    the plateau overwriting `last_high_idx`/`last_low_idx` in turn (which
    the old symmetric `== window.max()` check did, silently ending on the
    LAST, most arbitrary, member).
    """
    if df is None or len(df) < 5:
        return current_price * 1.01, current_price * 0.99

    highs = df["High"].values
    lows = df["Low"].values
    n = len(df)
    half = lookback // 2 if lookback else 25

    last_high_idx: int | None = None
    last_low_idx: int | None = None

    for i in range(half, n - half):
        left_high, right_high = highs[i - half : i], highs[i + 1 : i + half + 1]
        left_low, right_low = lows[i - half : i], lows[i + 1 : i + half + 1]
        if highs[i] > left_high.max() and (right_high.size == 0 or highs[i] >= right_high.max()):
            last_high_idx = i
        if lows[i] < left_low.min() and (right_low.size == 0 or lows[i] <= right_low.min()):
            last_low_idx = i

    if last_high_idx is not None and last_low_idx is not None:
        high_val = float(highs[last_high_idx])
        low_val = float(lows[last_low_idx])
        if high_val > low_val:
            return high_val, low_val

    window = df.tail(lookback) if len(df) >= lookback else df
    return float(window["High"].max()), float(window["Low"].min())


# ---------------------------------------------------------------------------
# Fair Value Gap detection
# ---------------------------------------------------------------------------


def _find_fvg(df: pd.DataFrame) -> tuple[str | None, str | None]:
    """
    Heuristic 3-candle Fair Value Gap detection on the last ~60 CLOSED
    candles:
      Bullish FVG: candle[i-1].High < candle[i+1].Low (gap left unfilled
                   during an upward move).
      Bearish FVG: candle[i-1].Low  > candle[i+1].High (gap left unfilled
                   during a downward move).
    Returns the nearest (most recent) unfilled bullish and bearish FVG as
    "low-high" range strings, mirroring _find_order_blocks()'s return style.
    """
    if df is None or len(df) < 10:
        return None, None

    data = df.tail(60).reset_index(drop=True)
    bullish_fvg: str | None = None
    bearish_fvg: str | None = None

    for i in range(1, len(data) - 1):
        prev_high = float(data["High"].iloc[i - 1])
        prev_low = float(data["Low"].iloc[i - 1])
        next_high = float(data["High"].iloc[i + 1])
        next_low = float(data["Low"].iloc[i + 1])

        if prev_high < next_low:
            gap_low = prev_high
            gap_high = next_low
            later = data.iloc[i + 2 :]
            filled = (later["Low"] <= gap_high).any()
            if not filled:
                bullish_fvg = f"{gap_low:.2f}-{gap_high:.2f}"

        if prev_low > next_high:
            gap_low = next_high
            gap_high = prev_low
            later = data.iloc[i + 2 :]
            filled = (later["High"] >= gap_low).any()
            if not filled:
                bearish_fvg = f"{gap_low:.2f}-{gap_high:.2f}"

    return bullish_fvg, bearish_fvg


# ---------------------------------------------------------------------------
# Momentum (RSI-based) + divergence (bullish/bearish evaluated separately)
# ---------------------------------------------------------------------------


def _momentum_label(df: pd.DataFrame) -> tuple[str, float | None]:
    """Return (label, rsi_value) using RSI(14) thresholds."""
    if df is None or len(df) < 20:
        return "Neutral", None

    rsi = calculate_rsi(df["Close"])
    last_rsi = rsi.iloc[-1]
    if isinstance(last_rsi, pd.Series):
        last_rsi = last_rsi.iloc[0]
    if pd.isna(last_rsi):
        return "Neutral", None
    last_rsi = float(last_rsi)

    if last_rsi >= 60:
        return "Strong Bullish", last_rsi
    if last_rsi >= 50:
        return "Weak Bullish", last_rsi
    if last_rsi <= 40:
        return "Strong Bearish", last_rsi
    return "Weak Bearish", last_rsi


def _divergence_swings_with_rsi(df: pd.DataFrame, swing_type: str) -> pd.DataFrame:
    swing = _find_swing_points(df, left=3, right=3)
    col = "is_swing_high" if swing_type == "high" else "is_swing_low"
    rows = swing[swing[col]].copy()
    if rows.empty:
        return rows
    rsi = calculate_rsi(df["Close"])
    rows["rsi"] = rsi.reindex(rows.index)
    return rows.dropna(subset=["rsi"])


def _detect_bearish_divergence(df: pd.DataFrame) -> str | None:
    """Compare the last TWO swing HIGHS only (never a swing low) — price
    higher high not confirmed by RSI."""
    if df is None or len(df) < 20:
        return None
    highs = _divergence_swings_with_rsi(df, "high")
    if len(highs) < 2:
        return None
    p1, p2 = highs.iloc[-2], highs.iloc[-1]
    if p2["High"] > p1["High"] and p2["rsi"] < p1["rsi"]:
        return "⚠ Bearish Divergence: Price made a higher high, momentum did not"
    return None


def _detect_bullish_divergence(df: pd.DataFrame) -> str | None:
    """Compare the last TWO swing LOWS only (never a swing high) — price
    lower low not confirmed by RSI."""
    if df is None or len(df) < 20:
        return None
    lows = _divergence_swings_with_rsi(df, "low")
    if len(lows) < 2:
        return None
    p1, p2 = lows.iloc[-2], lows.iloc[-1]
    if p2["Low"] < p1["Low"] and p2["rsi"] > p1["rsi"]:
        return "⚠ Bullish Divergence: Price made a lower low, momentum did not"
    return None


def _detect_divergence(df: pd.DataFrame) -> str | None:
    """Combined text for both divergence types (used by confluence/verdict)."""
    parts = [d for d in (_detect_bearish_divergence(df), _detect_bullish_divergence(df)) if d]
    return "; ".join(parts) if parts else None


# ---------------------------------------------------------------------------
# Confluence detection
# ---------------------------------------------------------------------------


def _parse_range(range_str: str | None) -> tuple[float, float] | None:
    if not range_str:
        return None
    try:
        lo, hi = range_str.split("-")
        return float(lo), float(hi)
    except Exception:
        return None


def _position_ru(range_str: str | None, current_price: float) -> str | None:
    """Where a range sits relative to price, computed by CODE so the AI
    never has to (and can't get backwards) — "выше цены" / "ниже цены" /
    "цена внутри"."""
    r = _parse_range(range_str)
    if not r:
        return None
    lo, hi = min(r), max(r)
    if lo <= current_price <= hi:
        return "цена внутри"
    return "выше цены" if lo > current_price else "ниже цены"


def _ob_fvg_for_ai(range_str: str | None, current_price: float) -> dict | None:
    if not range_str:
        return None
    return {"range": range_str, "position": _position_ru(range_str, current_price)}


def _ranges_overlap_or_close(
    a: tuple[float, float], b: tuple[float, float], current_price: float, tolerance_pct: float = 0.005
) -> bool:
    tol = current_price * tolerance_pct
    a_lo, a_hi = min(a), max(a)
    b_lo, b_hi = min(b), max(b)
    if a_lo <= b_hi + tol and b_lo <= a_hi + tol:
        return True
    return False


def _find_confluence(
    bull_ob: str | None,
    bear_ob: str | None,
    bull_fvg: str | None,
    bear_fvg: str | None,
    current_price: float,
) -> str | None:
    """Flag when an Order Block and an FVG of the same bias overlap/are adjacent."""
    lines: list[str] = []

    bull_ob_r = _parse_range(bull_ob)
    bull_fvg_r = _parse_range(bull_fvg)
    if bull_ob_r and bull_fvg_r and _ranges_overlap_or_close(bull_ob_r, bull_fvg_r, current_price):
        lo = min(bull_ob_r[0], bull_fvg_r[0])
        hi = max(bull_ob_r[1], bull_fvg_r[1])
        lines.append(f"Bullish OB + Bullish FVG overlap at {lo:.2f}-{hi:.2f}")

    bear_ob_r = _parse_range(bear_ob)
    bear_fvg_r = _parse_range(bear_fvg)
    if bear_ob_r and bear_fvg_r and _ranges_overlap_or_close(bear_ob_r, bear_fvg_r, current_price):
        lo = min(bear_ob_r[0], bear_fvg_r[0])
        hi = max(bear_ob_r[1], bear_fvg_r[1])
        lines.append(f"Bearish OB + Bearish FVG overlap at {lo:.2f}-{hi:.2f}")

    if not lines:
        return None
    return "; ".join(lines)


# ---------------------------------------------------------------------------
# Verdict: "Conditions Favorable" vs "Better to Wait" (qualitative only)
# ---------------------------------------------------------------------------


_RU_BIAS_INSTR = {
    "bullish": "бычьим смещением",
    "bearish": "медвежьим смещением",
    "neutral": "смешанным смещением",
}

# Display-only translation (item 5) — internal structure labels/keys
# ("Bullish Trend" etc.) are untouched; only the Telegram/web TEXT changes.
_STRUCTURE_LABEL_RU = {
    "Bullish Trend": "бычий тренд",
    "Bearish Trend": "медвежий тренд",
    "Bullish Pullback": "бычий откат",
    "Bearish Pullback": "медвежий откат",
    "Range": "боковик",
}


def _structure_label_ru(label: str) -> str:
    return _STRUCTURE_LABEL_RU.get(label, label)


_TF_LABEL_RU = {"Weekly": "Неделя", "Daily": "День"}


def _tf_label_ru(tf: str) -> str:
    return _TF_LABEL_RU.get(tf, tf)


def _recency_ru(ago: int) -> str:
    if ago >= _STRUCTURE_RECENCY_MAX_LOOKBACK:
        return "смена 60+ свечей назад"
    if ago == 0:
        return "смена на последней свече"
    return f"смена {ago} {_ru_plural(ago, 'свеча', 'свечи', 'свечей')} назад"


def _build_verdict(
    agree_count: int,
    overall_bias: str,
    confluence_text: str | None,
    divergence_text: str | None,
    premium_discount: str,
    momentum_label: str,
    total_tf: int = 4,
) -> tuple[str, str]:
    confluence_matches_bias = False
    if confluence_text:
        if overall_bias == "bullish" and "Bullish OB + Bullish FVG" in confluence_text:
            confluence_matches_bias = True
        if overall_bias == "bearish" and "Bearish OB + Bearish FVG" in confluence_text:
            confluence_matches_bias = True

    divergence_contradicts = False
    if divergence_text:
        if overall_bias == "bullish" and "Bearish Divergence" in divergence_text:
            divergence_contradicts = True
        if overall_bias == "bearish" and "Bullish Divergence" in divergence_text:
            divergence_contradicts = True

    momentum_contradicts = (
        (overall_bias == "bullish" and "Bearish" in momentum_label)
        or (overall_bias == "bearish" and "Bullish" in momentum_label)
    )
    zone_contradicts = (
        (overall_bias == "bullish" and premium_discount == "Premium Zone")
        or (overall_bias == "bearish" and premium_discount == "Discount Zone")
    )

    bias_ru = _RU_BIAS_INSTR.get(overall_bias, overall_bias)

    if agree_count >= 3 and confluence_matches_bias and not divergence_contradicts:
        if momentum_contradicts or zone_contradicts:
            if zone_contradicts:
                zone_clause = (
                    "цена в дисконте — невыгодное место для продаж, дождитесь отката вверх/подтверждения"
                    if overall_bias == "bearish"
                    else "цена в премиуме — невыгодное место для покупок, дождитесь отката вниз"
                )
                if momentum_contradicts:
                    momentum_ru = _MOMENTUM_RU.get(momentum_label, momentum_label)
                    clause = f"{zone_clause}; к тому же моментум против смещения («{momentum_ru}»)"
                else:
                    clause = zone_clause
            else:
                momentum_ru = _MOMENTUM_RU.get(momentum_label, momentum_label)
                clause = f"моментум против смещения («{momentum_ru}») — дождитесь подтверждения"
            reason = f"{agree_count}/{total_tf} таймфреймов согласны с {bias_ru}, но {clause}"
            return "⚠️ Favorable Bias, Wait for Confirmation", reason

        reason = (
            f"{agree_count}/{total_tf} таймфреймов согласны с {bias_ru}, "
            f"и цена находится в зоне слияния (confluence)"
        )
        return "✅ Conditions Favorable", reason

    if divergence_contradicts:
        reason = "дивергенция моментума противоречит смещению на старших таймфреймах"
        return "⏳ Better to Wait", reason

    if not confluence_matches_bias:
        reason = "цена ещё не достигла зоны слияния (confluence), поддерживающей текущее смещение"
        return "⏳ Better to Wait", reason

    reason = "таймфреймы пока недостаточно согласованы"
    return "⏳ Better to Wait", reason


# ---------------------------------------------------------------------------
# Russian pluralization helpers (item 12)
# ---------------------------------------------------------------------------


def _ru_plural(n: int, one: str, few: str, many: str) -> str:
    """Russian plural-form selection, including the 11-14 exception
    (e.g. 12 -> "касаний" even though it ends in 2)."""
    n_abs = abs(n)
    if 11 <= n_abs % 100 <= 14:
        return many
    last = n_abs % 10
    if last == 1:
        return one
    if 2 <= last <= 4:
        return few
    return many


def _touches_ru(n: int) -> str:
    return f"{n} {_ru_plural(n, 'касание', 'касания', 'касаний')}"


# ---------------------------------------------------------------------------
# Zones & Scenarios — all numbers computed in Python; AI only narrates.
# ---------------------------------------------------------------------------

_ZONE_TF_WEIGHT = {"Weekly": 3, "Daily": 2, "4H": 1, "1H": 1}
_STRENGTH_WEIGHT = {"сильная": 3, "средняя": 2, "слабая": 1}

# Scenario-probability weighting — heavier timeframes count more than a
# simple per-timeframe head-count (item 5).
_TF_PROB_WEIGHT = {"Weekly": 3.0, "Daily": 2.5, "4H": 2.0, "1H": 1.0, "15M": 0.5}

# A fractal swing confirmation window (left=3, right=3) means consecutive
# detections within ~2x that span are typically the SAME visit to a level,
# not separate touches.
_SAME_TOUCH_CANDLE_GAP = 7

# Maps a zone's timeframe label to the candle-floor frequency used to
# bucket swing times into real-world "events" (see _dedup_zone_events).
_TF_TO_INTERVAL = {"Weekly": "1w", "Daily": "1d", "4H": "4h", "1H": "1h", "15M": "15m"}
_TF_FLOOR_FREQ = {"Weekly": "7D", "Daily": "1D", "4H": "4h", "1H": "1h", "15M": "15min"}


def _to_utc_ts(t) -> pd.Timestamp | None:
    """Normalize a candle-open time to a tz-aware UTC Timestamp, or None if
    `t` isn't a real timestamp (e.g. the plain ints synthetic tests use as
    placeholder "time" values — those must never be bucketed as if they
    were real candle opens). Naive timestamps are treated as already-UTC,
    matching _closed_candles()'s convention for Twelve Data."""
    if not isinstance(t, (pd.Timestamp, np.datetime64, datetime)):
        return None
    ts = pd.Timestamp(t)
    return ts.tz_localize("UTC") if ts.tzinfo is None else ts.tz_convert("UTC")


def _coarsest_tf(tfs) -> str | None:
    """The timeframe with the LARGEST candle duration among `tfs` — e.g.
    Weekly is coarser ("senior") than Daily, which is coarser than 4H."""
    tfs = list(tfs)
    if not tfs:
        return None
    return max(
        tfs,
        key=lambda t: _TIMEFRAME_DURATIONS.get(_TF_TO_INTERVAL.get(t, "1d"), timedelta(0)),
    )


def _floor_to_tf(ts: pd.Timestamp, tf: str | None) -> pd.Timestamp:
    freq = _TF_FLOOR_FREQ.get(tf, "1D")
    return ts.floor(freq)


def _dedup_zone_events(items: list[dict]) -> list[dict]:
    """
    Collapse swing points/events that are really the SAME real-world market
    event into one — e.g. a single reversal visible as a swing on Daily, 4H
    AND 1H must count as ONE touch, not three.

    `items`: dicts with "type" (high/low), "price", "time", "tfs" (a
    set/iterable of the contributing timeframe labels).

    Highs and lows are NEVER merged with each other (a flip candle that is
    both a swing high and a swing low on the same bar is two events, not
    one). Within one type, every item's time is floored to the start of
    the candle of the SENIOR (coarsest) timeframe present across the WHOLE
    group — a single, fixed granularity, not a pairwise/transitive
    nearest-neighbour chain. A pairwise "merge if close enough" approach
    lets a single Weekly point glue together two otherwise-unrelated Daily
    touches a few days apart (A merges with the Weekly point, then a third
    point merges into THAT merged event because it now inherits the
    Weekly's wide tolerance) — the fixed single-floor-per-group approach
    groups by exact bucket equality instead, so it can never chain two
    buckets together through a third.

    Items whose time isn't a real timestamp (synthetic test placeholders)
    are never bucketed together — each becomes its own event, preserving
    pre-dedup touch counts for those cases.
    """
    events: list[dict] = []
    for type_name in ("high", "low"):
        group = [it for it in items if it["type"] == type_name]
        if not group:
            continue
        all_tfs: set[str] = set()
        for it in group:
            all_tfs |= set(it["tfs"])
        coarse_tf = _coarsest_tf(all_tfs)

        buckets: dict[object, list[dict]] = {}
        order: list[object] = []
        for it in group:
            ts = _to_utc_ts(it["time"])
            key = _floor_to_tf(ts, coarse_tf) if ts is not None else object()
            if key not in buckets:
                buckets[key] = []
                order.append(key)
            buckets[key].append(it)

        for key in order:
            members = buckets[key]
            price = max(m["price"] for m in members) if type_name == "high" else min(m["price"] for m in members)
            tfs: set[str] = set()
            for m in members:
                tfs |= set(m["tfs"])
            best = max(members, key=lambda m: max((_ZONE_TF_WEIGHT.get(t, 0) for t in m["tfs"]), default=0))
            events.append({"type": type_name, "price": price, "time": best["time"], "tfs": tfs})
    return events


# A zone wider than this (as a fraction of ATR(D1)) almost certainly spans
# two distinct real levels, not one — e.g. an ATR of $72 makes a $52-wide
# cluster/merge candidate (0.7xATR) implausible as a single level. Applied
# both when clustering raw swing points (_cluster_zones) and when
# considering whether to merge two already-built zones
# (_merge_overlapping_zones).
_MAX_ZONE_WIDTH_ATR = 0.5


def _split_cluster_by_gap(items: list[dict], max_width: float, price_key: str = "price") -> list[list[dict]]:
    """Recursively split `items` at the single LARGEST price gap between
    consecutive (by `price_key`) items, repeating on each half until every
    resulting group spans <= max_width. A group of 0 or 1 items is always
    within any positive limit."""
    if not items:
        return []
    prices = [it[price_key] for it in items]
    lo, hi = min(prices), max(prices)
    if hi - lo <= max_width or len(items) <= 1:
        return [items]

    ordered = sorted(items, key=lambda it: it[price_key])
    best_gap = -1.0
    split_at = 1
    for i in range(1, len(ordered)):
        gap = ordered[i][price_key] - ordered[i - 1][price_key]
        if gap > best_gap:
            best_gap = gap
            split_at = i
    left, right = ordered[:split_at], ordered[split_at:]
    return _split_cluster_by_gap(left, max_width, price_key) + _split_cluster_by_gap(right, max_width, price_key)


def _zone_from_events(events: list[dict], confluences: list[str], retested: bool, min_width: float | None) -> dict:
    """Build a zone dict straight from a group of events — used when
    _merge_overlapping_zones splits an over-wide merge candidate back into
    separate zones. `confluences`/`retested` are inherited (unioned) from
    whichever original zone(s) the events came from, since that's a
    zone-level property computed from OB/FVG/EMA data this function
    doesn't have access to."""
    prices = [e["price"] for e in events]
    lo, hi = min(prices), max(prices)
    if min_width and hi - lo < min_width:
        pad = (min_width - (hi - lo)) / 2
        lo, hi = lo - pad, hi + pad
    tfs: set[str] = set()
    for e in events:
        tfs |= set(e["tfs"])
    timeframes = sorted(tfs, key=lambda t: -_ZONE_TF_WEIGHT.get(t, 0))
    timeframe = timeframes[0] if timeframes else "1H"
    types = {e["type"] for e in events}
    zone_type = "resistance" if types == {"high"} else "support" if types == {"low"} else "mixed"
    zone = {
        "low": lo, "high": hi, "mid": (lo + hi) / 2,
        "touches": len(events), "timeframe": timeframe, "timeframes": timeframes,
        "type": zone_type, "tf_confirmations": len(timeframes), "_events": events,
        "retested": retested, "confluences": confluences,
    }
    zone["strength"], zone["reason"] = _classify_zone_strength(zone, confluences)
    return zone


def _atr(df: pd.DataFrame, period: int = 14) -> float | None:
    if df is None or len(df) < period + 1:
        return None
    high, low, close = df["High"], df["Low"], df["Close"]
    prev_close = close.shift(1)
    tr = pd.concat(
        [high - low, (high - prev_close).abs(), (low - prev_close).abs()], axis=1
    ).max(axis=1)
    atr = tr.rolling(period).mean().iloc[-1]
    return float(atr) if pd.notna(atr) else None


def _ema_value(df: pd.DataFrame, span: int) -> float | None:
    if df is None or len(df) < span:
        return None
    return float(df["Close"].ewm(span=span, adjust=False).mean().iloc[-1])


def _has_retracement(df: pd.DataFrame, pos: int, price: float, kind: str, min_retracement: float, window: int = 15) -> bool:
    """True if price moved away from `price` by >= min_retracement in the
    direction OPPOSITE `kind` within `window` candles after `pos` — i.e.
    this swing was a real touch-and-reject, not a flat wiggle that stayed
    inside the zone's band."""
    n = len(df)
    end = min(n, pos + 1 + window)
    if end <= pos + 1:
        return False
    if kind == "high":
        seg_low = df["Low"].values[pos + 1 : end]
        return len(seg_low) > 0 and (price - float(seg_low.min())) >= min_retracement
    seg_high = df["High"].values[pos + 1 : end]
    return len(seg_high) > 0 and (float(seg_high.max()) - price) >= min_retracement


def _collect_zone_points(frames: dict[str, pd.DataFrame], atr: float | None = None) -> list[dict]:
    """
    Swing highs/lows across timeframes, filtered to genuine "touches":
      - a real retracement away from the swing (>= 0.5xATR) must follow —
        otherwise it's noise, not a rejection (item 6)
      - consecutive fractal detections within `_SAME_TOUCH_CANDLE_GAP`
        candles of each other are the SAME visit, not separate touches
    """
    min_retracement = 0.5 * atr if atr else 0.0
    points: list[dict] = []
    for tf, df in frames.items():
        if df is None or df.empty or len(df) < 11:
            continue
        data = df.reset_index(drop=True)
        times = df.index.to_numpy()
        swing = _find_swing_points(data, left=3, right=3)

        for kind, flag_col, price_col in (("high", "is_swing_high", "High"), ("low", "is_swing_low", "Low")):
            rows = [
                (pos, times[pos], float(row[price_col]))
                for pos, row in swing.iterrows()
                if bool(row[flag_col])
            ]
            rows.sort(key=lambda r: r[0])
            last_pos: int | None = None
            for pos, ts, price in rows:
                if last_pos is not None and pos - last_pos <= _SAME_TOUCH_CANDLE_GAP:
                    continue
                if min_retracement > 0 and not _has_retracement(data, pos, price, kind, min_retracement):
                    continue
                points.append({"price": price, "type": kind, "tf": tf, "time": ts})
                last_pos = pos
    return points


def _cluster_zones(
    points: list[dict], current_price: float, atr: float | None, tolerance_pct: float = 0.003,
) -> list[dict]:
    """Merge nearby swings (within ~0.3% of price or 0.5xATR, whichever is
    larger) into ranged S/R zones. Zones narrower than 0.3xATR are padded
    symmetrically to that minimum width — a single-touch cluster otherwise
    collapses to a zero-width point, which is neither a realistic "zone"
    nor drawable (item 7). Zones wider than _MAX_ZONE_WIDTH_ATR x ATR are
    split at their largest internal price gap (recursively) — the
    tolerance-chaining above compares each point to the cluster's ANCHOR,
    not a running width cap, so a long run of swings can still chain into
    a cluster spanning multiple ATRs; this is the actual width cap."""
    if not points:
        return []
    tol_pct = current_price * tolerance_pct
    tol_atr = 0.5 * atr if atr else 0.0
    tol = max(tol_pct, tol_atr)
    min_width = 0.3 * atr if atr else current_price * 0.0008
    max_width = _MAX_ZONE_WIDTH_ATR * atr if atr else None

    pts = sorted(points, key=lambda p: p["price"])
    clusters: list[list[dict]] = []
    for p in pts:
        # Compare against the cluster's ANCHOR (first/lowest member), not
        # the last one added — comparing to the previous point lets a long
        # run of closely-spaced swings "chain" into one cluster whose
        # overall width (first-to-last) can be many multiples of `tol`.
        if clusters and p["price"] - clusters[-1][0]["price"] <= tol:
            clusters[-1].append(p)
        else:
            clusters.append([p])

    if max_width:
        split_clusters: list[list[dict]] = []
        for cluster in clusters:
            split_clusters.extend(_split_cluster_by_gap(cluster, max_width))
        clusters = split_clusters

    zones: list[dict] = []
    for cluster in clusters:
        prices = [c["price"] for c in cluster]
        lo, hi = min(prices), max(prices)
        if hi - lo < min_width:
            pad = (min_width - (hi - lo)) / 2
            lo, hi = lo - pad, hi + pad
        tfs = sorted({c["tf"] for c in cluster}, key=lambda t: -_ZONE_TF_WEIGHT.get(t, 0))
        best_tf = tfs[0] if tfs else "1H"
        types = {c["type"] for c in cluster}
        zone_type = "resistance" if types == {"high"} else "support" if types == {"low"} else "mixed"
        events = _dedup_zone_events(
            [{"type": c["type"], "price": c["price"], "time": c["time"], "tfs": {c["tf"]}} for c in cluster]
        )
        zones.append({
            "low": lo, "high": hi, "mid": (lo + hi) / 2,
            "touches": len(events), "timeframe": best_tf, "timeframes": tfs,
            "type": zone_type, "tf_confirmations": len(tfs), "_events": events,
        })
    return zones


def _zone_retested(zone: dict, df: pd.DataFrame | None) -> bool:
    """
    True only for a genuine role-flip: price CLOSED beyond the zone on one
    side, then returned and closed back inside the zone APPROACHING FROM
    THAT SAME SIDE (i.e. the retest candle's predecessor was also beyond
    the zone on that side — confirming the direction of approach), and the
    very next close doesn't immediately blow straight through again
    (item 6 — a looser "any re-entry after any break" check previously
    flagged mere pass-throughs as flips).
    """
    if df is None or df.empty:
        return False
    closes = df["Close"].values
    lo, hi = zone["low"], zone["high"]
    state: str | None = None
    for i in range(1, len(closes)):
        c = closes[i]
        if c > hi:
            state = "above"
            continue
        if c < lo:
            state = "below"
            continue
        if state == "above" and closes[i - 1] > hi:
            if i + 1 < len(closes) and closes[i + 1] > hi:
                continue
            return True
        if state == "below" and closes[i - 1] < lo:
            if i + 1 < len(closes) and closes[i + 1] < lo:
                continue
            return True
    return False


def _zone_confluences(
    zone: dict,
    bull_ob: str | None, bear_ob: str | None,
    bull_fvg: str | None, bear_fvg: str | None,
    ema50: float | None, ema200: float | None,
) -> list[str]:
    hits: list[str] = []
    lo, hi = zone["low"], zone["high"]

    def _overlaps(rng: str | None) -> bool:
        r = _parse_range(rng)
        if not r:
            return False
        r_lo, r_hi = min(r), max(r)
        return not (hi < r_lo or lo > r_hi)

    if _overlaps(bull_ob):
        hits.append("Bullish OB")
    if _overlaps(bear_ob):
        hits.append("Bearish OB")
    if _overlaps(bull_fvg):
        hits.append("Bullish FVG")
    if _overlaps(bear_fvg):
        hits.append("Bearish FVG")
    if ema50 is not None and lo <= ema50 <= hi:
        hits.append("EMA50")
    if ema200 is not None and lo <= ema200 <= hi:
        hits.append("EMA200")
    return hits


def _classify_zone_strength(zone: dict, confluences: list[str]) -> tuple[str, str]:
    """
    Tightened scoring (item 6) — reaching "сильная" now requires a real
    COMBINATION of factors (good touch count AND higher timeframe AND a
    flip/confluence), not any single factor alone. Max score = 8.
    """
    score = 0
    reasons: list[str] = []

    touches = zone["touches"]
    if touches >= 5:
        score += 3
    elif touches >= 3:
        score += 2
    elif touches == 2:
        score += 1
    reasons.append(_touches_ru(touches))

    weight = _ZONE_TF_WEIGHT.get(zone["timeframe"], 1)
    if weight >= 3:
        score += 2
        reasons.append("недельный уровень")
    elif weight == 2:
        score += 1
        reasons.append("дневной уровень")

    if zone.get("retested"):
        score += 2
        reasons.append("пробой+ретест (flip)")

    if confluences:
        score += 1
        reasons.append("совпадение с " + ", ".join(confluences))

    if score >= 6:
        strength = "сильная"
    elif score >= 3:
        strength = "средняя"
    else:
        strength = "слабая"

    # Confirmation bonus: a level seen on 3+ independent timeframes is a
    # stronger signal than touch count alone captures — but only once it
    # has genuinely been touched more than once (a single event seen on
    # 3 TFs simultaneously, e.g. one reversal visible on Daily/4H/1H at
    # once, is still just one touch and must NOT get bumped to "сильная").
    ladder = ["слабая", "средняя", "сильная"]
    if zone.get("tf_confirmations", 0) >= 3 and touches >= 2:
        idx = ladder.index(strength)
        if idx < len(ladder) - 1:
            strength = ladder[idx + 1]
            reasons.append("подтверждено на 3+ ТФ")

    return strength, ", ".join(reasons)


def _tag_vulnerable_and_reversal(
    zones: list[dict], overall_bias: str, current_price: float, atr: float | None,
) -> tuple[list[dict], list[dict]]:
    """
    Vulnerable: weak, 1-2 touches, AND close enough to price (within
    ±3xATR(D1)) to actually matter — a distant weak level isn't a near-term
    risk worth flagging (item 7).
    """
    max_dist = 3 * atr if atr else current_price * 0.03
    vulnerable = [
        z for z in zones
        if z["strength"] == "слабая"
        and z["touches"] in (1, 2)
        and abs(z["mid"] - current_price) <= max_dist
    ]
    reversal = [
        z for z in zones
        if z["strength"] == "сильная"
        and _ZONE_TF_WEIGHT.get(z["timeframe"], 1) >= 2
        and (
            (overall_bias == "bullish" and z["type"] in ("resistance", "mixed"))
            or (overall_bias == "bearish" and z["type"] in ("support", "mixed"))
        )
    ]
    return vulnerable, reversal


def _merge_overlapping_zones(zones: list[dict], atr: float | None = None) -> list[dict]:
    """
    Collapse overlapping/touching zones into one (item 2) — two zones like
    3983.02-4004.58 and 3955.40-3989.10 are the same real level, not two
    independent ones, and showing both breaks the target-chaining logic
    downstream (a "beyond" zone whose near edge sits inside the previous
    zone's range looks un-beyond-able). Touches are NOT summed (that would
    double-count any event shared by both zones) — the two zones' events
    are pooled and re-deduped the same way _cluster_zones does, and
    strength is RE-CLASSIFIED from that deduped touch count (not just the
    stronger of the two pre-merge strengths) — a merge that turns out to
    share most of its events shouldn't keep an inflated strength computed
    back when the two zones looked separate.

    Exception: if the merged range would be wider than _MAX_ZONE_WIDTH_ATR
    x ATR(D1), the two overlapping zones are almost certainly DIFFERENT
    real levels that just happen to touch, not one — merging them would
    produce a zone too wide to be a useful S/R level. Instead, the two
    zones' events are pooled and split at their largest internal price
    gap (the same _split_cluster_by_gap used when first clustering raw
    swing points), producing however many zones that split calls for,
    each within the width cap.
    """
    if not zones:
        return []
    max_width = _MAX_ZONE_WIDTH_ATR * atr if atr else None
    min_width = 0.3 * atr if atr else None
    ordered = sorted((dict(z) for z in zones), key=lambda z: z["low"])
    merged: list[dict] = [ordered[0]]
    for z in ordered[1:]:
        last = merged[-1]
        if z["low"] > last["high"]:
            merged.append(z)
            continue

        if max_width and (max(last["high"], z["high"]) - min(last["low"], z["low"])) > max_width:
            pooled = _dedup_zone_events(last.get("_events", []) + z.get("_events", []))
            confluences = sorted(set(last.get("confluences", [])) | set(z.get("confluences", [])))
            retested = bool(last.get("retested")) or bool(z.get("retested"))
            merged.pop()
            for group in _split_cluster_by_gap(pooled, max_width):
                merged.append(_zone_from_events(group, confluences, retested, min_width))
            continue

        last["low"] = min(last["low"], z["low"])
        last["high"] = max(last["high"], z["high"])
        last["mid"] = (last["low"] + last["high"]) / 2
        last["_events"] = _dedup_zone_events(last.get("_events", []) + z.get("_events", []))
        last["touches"] = len(last["_events"])
        if _ZONE_TF_WEIGHT.get(z["timeframe"], 0) > _ZONE_TF_WEIGHT.get(last["timeframe"], 0):
            last["timeframe"] = z["timeframe"]
        last["timeframes"] = sorted(
            set(last.get("timeframes", [])) | set(z.get("timeframes", [])),
            key=lambda t: -_ZONE_TF_WEIGHT.get(t, 0),
        )
        last["tf_confirmations"] = len(last["timeframes"])
        last["retested"] = bool(last.get("retested")) or bool(z.get("retested"))
        last["type"] = last["type"] if last["type"] == z["type"] else "mixed"
        last["confluences"] = sorted(set(last.get("confluences", [])) | set(z.get("confluences", [])))
        last["strength"], last["reason"] = _classify_zone_strength(last, last["confluences"])
    return merged


def _build_zones(
    frames: dict[str, pd.DataFrame],
    current_price: float,
    bull_ob: str | None, bear_ob: str | None,
    bull_fvg: str | None, bear_fvg: str | None,
    overall_bias: str,
) -> dict:
    daily_df = frames.get("Daily")
    atr = _atr(daily_df) if daily_df is not None else None
    ema50 = _ema_value(daily_df, 50) if daily_df is not None else None
    ema200 = _ema_value(daily_df, 200) if daily_df is not None else None

    points = _collect_zone_points(
        {k: v for k, v in frames.items() if k in ("Weekly", "Daily", "4H")}, atr,
    )
    zones = _cluster_zones(points, current_price, atr)

    for z in zones:
        z["retested"] = _zone_retested(z, daily_df)
        confluences = _zone_confluences(z, bull_ob, bear_ob, bull_fvg, bear_fvg, ema50, ema200)
        z["confluences"] = confluences
        strength, reason = _classify_zone_strength(z, confluences)
        z["strength"] = strength
        z["reason"] = reason

    zones = _merge_overlapping_zones(zones, atr)
    zones.sort(key=lambda z: abs(z["mid"] - current_price))
    vulnerable, reversal = _tag_vulnerable_and_reversal(zones, overall_bias, current_price, atr)

    # Not pre-split into "resistance above / support below" here — that
    # split is positional (relative to current price) and done by the
    # formatters (Telegram/web), which also apply their own 4-per-side cap.
    # Keep a generous pool so both sides can independently fill up.
    return {
        "zones": zones[:24],
        "vulnerable_zones": vulnerable[:3],
        "reversal_zones": reversal[:3],
        "atr": atr,
    }


def _nearest_zone(zones: list[dict], current_price: float, side: str) -> dict | None:
    if side == "above":
        candidates = [z for z in zones if z["mid"] > current_price]
        return min(candidates, key=lambda z: z["mid"]) if candidates else None
    candidates = [z for z in zones if z["mid"] < current_price]
    return max(candidates, key=lambda z: z["mid"]) if candidates else None


# A target must sit at least this many ATR(D1) beyond the previous level
# (the trigger edge for target1, target1 for target2). A zone edge a few
# points past the trigger is not a meaningful target — it is skipped.
_MIN_TARGET_GAP_ATR = 0.5


def _next_chain_candidate(
    zones: list[dict], last_price: float, trigger_edge: float, side: str, max_dist: float, exclude_key,
    min_gap: float = 0.0,
) -> tuple[float, tuple[float, float]] | None:
    """
    The nearest usable target beyond `last_price`, among zones OTHER than
    `exclude_key` (the zone the previous target came from — item:
    target1/target2 must not both come from the same zone when a
    genuinely separate one is available), weak/vulnerable zones included
    (item 1). A zone contributes via its NEAR edge once that clears
    `last_price`; if it only overlaps (near edge not beyond yet), its FAR
    edge is used instead, since the near edge isn't a meaningfully new
    level. Nothing further than `max_dist` from `trigger_edge` is
    considered, nor anything closer than `min_gap` to `last_price` (such
    zones are skipped). Returns (value, zone_key) so the caller can track
    which zone to exclude next, or None if nothing qualifies.
    """
    best: float | None = None
    best_key: tuple[float, float] | None = None
    for z in zones:
        key = _zone_key(z)
        if key == exclude_key:
            continue
        far = z["high"] if side == "above" else z["low"]
        near = z["low"] if side == "above" else z["high"]
        far_beyond = far > last_price if side == "above" else far < last_price
        if not far_beyond:
            continue
        near_beyond = near > last_price if side == "above" else near < last_price
        value = near if near_beyond else far
        if abs(value - trigger_edge) > max_dist:
            continue
        if abs(value - last_price) < min_gap:
            continue
        if best is None or (side == "above" and value < best) or (side == "below" and value > best):
            best = value
            best_key = key
    return (best, best_key) if best is not None else None


def _chain_targets(
    zones: list[dict], start_zone: dict, side: str, current_price: float, atr: float | None, count: int = 2,
) -> list[tuple[float | None, bool]]:
    """
    Up to `count` successive (target_price, by_atr) pairs strictly beyond
    `start_zone`'s edge (the one facing `side`), each one further than the
    last, never the trigger edge itself (item 1). Each target must come
    from a DIFFERENT zone than the previous one when a separate zone
    qualifies within range — the far edge of the zone the previous target
    came from is only a fallback once no other zone is available. No
    target may sit further than 3xATR(D1) from the trigger edge, and none
    may sit closer than _MIN_TARGET_GAP_ATR x ATR(D1) to the previous level
    (trigger edge for target1, target1 for target2) — closer zones are
    skipped.

    If NO zone qualifies at all for a given target (neither another zone
    nor the ref zone's far edge), fall back to the trigger edge offset by
    N×ATR(D1) (N = 1 for the first target, 2 for the second) — flagged
    `by_atr=True` so the caller can label it "(по ATR)". Genuinely
    "не определена" (value None) only when ATR itself is unavailable.
    "above": near edge = zone's LOW, far edge = zone's HIGH (price rising
    INTO the zone from below). "below": mirrored.
    """
    max_dist = 3 * atr if atr else current_price * 0.03
    min_gap = _MIN_TARGET_GAP_ATR * atr if atr else 0.0
    trigger_edge = start_zone["high"] if side == "above" else start_zone["low"]
    targets: list[tuple[float | None, bool]] = []
    last_price = trigger_edge
    ref_key = _zone_key(start_zone)

    for i in range(count):
        found = _next_chain_candidate(zones, last_price, trigger_edge, side, max_dist, ref_key, min_gap)
        if found is None:
            # Fallback #1: the far edge of the zone the previous target came
            # from, since no OTHER zone qualifies within range.
            ref_zone = next((z for z in zones if _zone_key(z) == ref_key), None)
            far_edge = None
            if ref_zone is not None:
                far_edge = ref_zone["high"] if side == "above" else ref_zone["low"]
                beyond_ok = far_edge > last_price if side == "above" else far_edge < last_price
                if not (
                    beyond_ok
                    and abs(far_edge - trigger_edge) <= max_dist
                    and abs(far_edge - last_price) >= min_gap
                ):
                    far_edge = None
            if far_edge is None:
                # Fallback #2: N×ATR(D1) from the trigger edge itself.
                if atr:
                    sign = 1 if side == "above" else -1
                    atr_target = trigger_edge + sign * (i + 1) * atr
                    if sign * (atr_target - last_price) < min_gap:
                        # target1 came from a zone already past trigger±N·ATR:
                        # keep this target a full ATR beyond the previous one.
                        atr_target = last_price + sign * atr
                    atr_target = round(atr_target, 2)
                    targets.append((atr_target, True))
                    last_price = atr_target
                    continue
                targets.append((None, False))
                continue
            targets.append((round(far_edge, 2), False))
            last_price = far_edge
            continue

        candidate, candidate_key = found
        targets.append((round(candidate, 2), False))
        last_price = candidate
        ref_key = candidate_key

    return targets


def _weighted_alignment(structures: dict[str, str], overall_bias: str) -> float:
    """
    Timeframe-weighted agreement fraction (item 5): heavier timeframes
    (Weekly/Daily) count more toward "how aligned is this bias" than a
    simple per-timeframe head-count. Returns 0..1.
    """
    if overall_bias not in ("bullish", "bearish"):
        return 0.0
    total_weight = sum(_TF_PROB_WEIGHT.get(tf, 1.0) for tf in structures)
    if total_weight <= 0:
        return 0.0
    matched_weight = sum(
        _TF_PROB_WEIGHT.get(tf, 1.0)
        for tf, label in structures.items()
        if _structure_bias(label) == overall_bias
    )
    return matched_weight / total_weight


def _scenario_probabilities(
    scenarios: list[dict], overall_bias: str, structures: dict[str, str],
) -> list[int]:
    """Deterministic probability weighting, normalized to sum EXACTLY 100
    via the largest-remainder method. Weighted by timeframe importance
    (item 5), not a flat per-timeframe count."""
    weighted_frac = _weighted_alignment(structures, overall_bias)
    weights: list[float] = []
    for sc in scenarios:
        w = _STRENGTH_WEIGHT.get(sc.get("zone_strength", "средняя"), 2) * 10.0
        if sc["bias"] == overall_bias and overall_bias in ("bullish", "bearish"):
            w += weighted_frac * 60
        if sc["bias"] == "range":
            w += (1 - weighted_frac) * 30 if overall_bias in ("bullish", "bearish") else 25
        if sc["bias"] == "reversal":
            w *= 0.6
        weights.append(max(w, 5.0))

    total_w = sum(weights)
    raw = [w / total_w * 100 for w in weights]
    probs = [int(r) for r in raw]
    remainder = 100 - sum(probs)
    fracs = sorted(range(len(raw)), key=lambda i: raw[i] - probs[i], reverse=True)
    for i in range(remainder):
        probs[fracs[i % len(fracs)]] += 1
    return probs


def _scenario_reasoning(sc: dict, overall_bias: str, agree_count: int, total_tf: int) -> str:
    parts = []
    if sc["bias"] == overall_bias and overall_bias in ("bullish", "bearish"):
        word = "бычьим" if overall_bias == "bullish" else "медвежьим"
        parts.append(f"{agree_count}/{total_tf} таймфреймов согласны с {word} смещением")
    elif sc["bias"] == "range":
        parts.append(f"согласие таймфреймов умеренное ({agree_count}/{total_tf})")
    elif sc["bias"] == "reversal":
        parts.append("против текущего смещения — требует сильной HTF-зоны")
    parts.append(f"сила триггерной зоны: {sc['zone_strength']}")
    return "; ".join(parts)


def _build_scenarios(
    zones: list[dict],
    reversal_zones: list[dict],
    overall_bias: str,
    structures: dict[str, str],
    agree_count: int,
    total_tf: int,
    current_price: float,
    atr: float | None,
) -> list[dict]:
    """2-4 deterministic scenarios. ALL numbers (targets/invalidation) come
    from already-computed zones/price — nothing is invented here, and
    nothing downstream (the AI step) is allowed to add new ones.

    Bull/bear targets are NEVER the trigger zone's own edge (item 1): they
    are the next zone(s) beyond it, via `_chain_targets`. The range
    scenario has no "targets" at all, only its boundaries (item 2). The
    alternative/reversal scenario only appears if it's reachable from the
    current price and isn't a duplicate of the bull/bear scenario (item 3).
    """
    scenarios: list[dict] = []

    zone_above = _nearest_zone(zones, current_price, "above")
    zone_below = _nearest_zone(zones, current_price, "below")

    if zone_above:
        (target1, target1_atr), (target2, target2_atr) = _chain_targets(
            zones, zone_above, "above", current_price, atr, count=2,
        )
        invalidation = zone_below["low"] if zone_below else round(current_price * 0.98, 2)
        scenarios.append({
            "name": "Бычий сценарий",
            "trigger": f"закрытие 4H/D1 выше {zone_above['high']:.2f}",
            "target1": target1,
            "target2": target2,
            "target1_by_atr": target1_atr,
            "target2_by_atr": target2_atr,
            "invalidation": round(invalidation, 2),
            "bias": "bullish",
            "zone_strength": zone_above["strength"],
        })

    if zone_below:
        (target1, target1_atr), (target2, target2_atr) = _chain_targets(
            zones, zone_below, "below", current_price, atr, count=2,
        )
        invalidation = zone_above["high"] if zone_above else round(current_price * 1.02, 2)
        scenarios.append({
            "name": "Медвежий сценарий",
            "trigger": f"закрытие 4H/D1 ниже {zone_below['low']:.2f}",
            "target1": target1,
            "target2": target2,
            "target1_by_atr": target1_atr,
            "target2_by_atr": target2_atr,
            "invalidation": round(invalidation, 2),
            "bias": "bearish",
            "zone_strength": zone_below["strength"],
        })

    if zone_above and zone_below:
        # Range scenario: boundaries only, no price "targets" (item 2) —
        # the current price must never be presented as a target.
        scenarios.append({
            "name": "Боковик (диапазон)",
            "trigger": f"удержание диапазона {zone_below['low']:.2f}-{zone_above['high']:.2f}",
            "target1": None,
            "target2": None,
            "range_low": round(zone_below["low"], 2),
            "range_high": round(zone_above["high"], 2),
            "invalidation": f"{zone_below['low']:.2f} / {zone_above['high']:.2f}",
            "bias": "range",
            "zone_strength": "средняя",
        })
    elif not scenarios:
        # No zones at all (very short history) — minimal ATR-free fallback
        # so the block is never completely empty.
        range_low = round(current_price * 0.99, 2)
        range_high = round(current_price * 1.01, 2)
        scenarios.append({
            "name": "Боковик (диапазон)",
            "trigger": "недостаточно данных для чётких уровней",
            "target1": None,
            "target2": None,
            "range_low": range_low,
            "range_high": range_high,
            "invalidation": f"{range_low:.2f} / {range_high:.2f}",
            "bias": "range",
            "zone_strength": "слабая",
        })

    if reversal_zones:
        direction = "bullish" if overall_bias == "bearish" else "bearish" if overall_bias == "bullish" else None
        if direction:
            reach_side = "above" if direction == "bearish" else "below"
            # Reachable from current price (item 3): the zone must sit on
            # the side price would actually have to travel through to test
            # it — a resistance-rejection reversal only makes sense for a
            # zone ABOVE price, a support-rejection one only for a zone
            # BELOW price.
            reachable = [
                z for z in reversal_zones
                if (z["mid"] > current_price if reach_side == "above" else z["mid"] < current_price)
            ]
            rz = reachable[0] if reachable else None
            if rz and len(scenarios) < 4:
                # Targets chain in the scenario's OWN direction (item 3) —
                # the OPPOSITE side from the rejection zone: a bearish
                # reversal rejects a zone ABOVE price but then targets
                # move DOWN, not further up.
                chain_side = "below" if direction == "bearish" else "above"
                (target1, target1_atr), (target2, target2_atr) = _chain_targets(
                    zones, rz, chain_side, current_price, atr, count=2,
                )
                if direction == "bearish":
                    invalidation = round(rz["high"], 2)
                    trigger = f"отказ от зоны {rz['low']:.2f}-{rz['high']:.2f} ({rz['timeframe']}) после теста и закрытие ниже неё"
                else:
                    invalidation = round(rz["low"], 2)
                    trigger = f"отказ от зоны {rz['low']:.2f}-{rz['high']:.2f} ({rz['timeframe']}) после теста и закрытие выше неё"

                # Skip if it duplicates the existing bull/bear scenario in
                # all but name (same targets) — not a genuinely different
                # scenario (item 3).
                is_duplicate = any(
                    sc["bias"] in ("bullish", "bearish")
                    and sc.get("target1") == target1
                    and sc.get("target2") == target2
                    for sc in scenarios
                )
                if not is_duplicate:
                    scenarios.append({
                        "name": "Альтернативный сценарий (разворот от HTF-зоны)",
                        "trigger": trigger,
                        "target1": target1,
                        "target2": target2,
                        "target1_by_atr": target1_atr,
                        "target2_by_atr": target2_atr,
                        "invalidation": invalidation,
                        "bias": "reversal",
                        "zone_strength": rz["strength"],
                    })

    probs = _scenario_probabilities(scenarios, overall_bias, structures)
    for sc, p in zip(scenarios, probs):
        sc["probability"] = p
        sc["reasoning"] = _scenario_reasoning(sc, overall_bias, agree_count, total_tf)

    return scenarios


_SCENARIO_SHORT_RU = {"bullish": "бычий", "bearish": "медвежий", "range": "боковик", "reversal": "альтернативный"}


def _main_scenario_summary_ru(scenarios: list[dict]) -> str:
    """"Главный сценарий" text, aware of ties (item 4) — when two or more
    scenarios share the same top probability (weight), picking just one
    would be misleading; say they carry equal weight instead."""
    if not scenarios:
        return "Сценарии недоступны — ориентируйтесь на зоны выше."
    max_prob = max(s["probability"] for s in scenarios)
    tied = [s for s in scenarios if s["probability"] == max_prob]
    if len(tied) == 1:
        return f"Главный сценарий — «{tied[0]['name']}» ({max_prob}%)."
    names = " и ".join(_SCENARIO_SHORT_RU.get(s["bias"], s["name"]) for s in tied)
    return f"Равный вес у {names} (по {max_prob}%)."


# ---------------------------------------------------------------------------
# AI Technical Summary (reasoning about relationships, not restating facts)
# ---------------------------------------------------------------------------


def _nearest_zones_for_ai(
    zones: list[dict], current_price: float, atr: float | None, n: int = 2,
) -> dict:
    """Compact resistance/support summary for the AI prompt — strength and
    distance (or "price is at the zone") only, no raw touch/confluence
    noise. Without this the model never sees the zones at all and stays
    silent about them."""
    def _fmt(z: dict) -> dict:
        inside = z["low"] <= current_price <= z["high"]
        return {
            "range": f"{z['low']:.2f}-{z['high']:.2f}",
            "strength": z["strength"],
            "distance": _format_distance_segment(_zone_distance(z, current_price), current_price, atr, inside=inside),
            "price_inside": inside,
        }

    ordered = sorted(zones, key=lambda z: abs(_zone_distance(z, current_price)))
    above = [z for z in ordered if z["mid"] > current_price][:n]
    below = [z for z in ordered if z["mid"] < current_price][:n]
    return {
        "resistance_above": [_fmt(z) for z in above],
        "support_below": [_fmt(z) for z in below],
    }


def _scenarios_for_ai(scenarios: list[dict]) -> list[dict]:
    """Name/probability/trigger only — the numeric targets are the OTHER
    AI call's job (_ai_describe_scenarios); this one just needs to know
    the scenarios exist and how likely each is, so it can reference the
    nearest zones' breakout implications correctly."""
    return [
        {"name": s["name"], "probability_pct": s["probability"], "trigger": s["trigger"]}
        for s in scenarios
    ]


def _build_ai_prompt(data: dict) -> str:
    return f"""You are a professional technical market analyst. Respond ONLY with valid JSON (no markdown).

Given this XAUUSD structural analysis data JSON:
{json.dumps(data, ensure_ascii=False)}

Write a short technical summary (max 5 sentences, in Russian) that EXPLAINS
WHAT THE COMBINATION of these factors implies — do not just restate each
data point in its own sentence. For example, if the higher timeframe is
bullish but momentum is weakening and price sits in Premium without
confluence support, explain that this increases the risk of a false move
before any real continuation, rather than just listing "trend is bullish,
momentum is weak, price is in premium" as separate facts.

STRICT RULES:
- Do NOT generalize beyond what the JSON actually shows — e.g. if 4 of 5
  timeframes are in a Range, do NOT write "across all timeframes" or
  similar. Every claim you make must follow DIRECTLY from a specific
  field in the JSON above.
- You MUST mention the nearest resistance zone AND the nearest support
  zone from "зоны" (resistance_above[0] / support_below[0]), and what a
  break of EACH one would mean structurally (using the matching
  scenario's trigger from "сценарии" if one exists for that direction).
  EXCEPTION: if a zone's "price_inside" is true, do NOT call it the
  "nearest resistance/support zone" — price is literally trading inside
  it right now, so say "цена внутри зоны" (price inside the zone)
  instead, and describe what breaking OUT of it in either direction
  would mean.
- Every scenario's "trigger" already states the exact direction (выше/
  ниже) and price. If you restate a trigger, copy that direction
  EXACTLY — never flip it (a bullish trigger is a close ABOVE its price,
  a bearish one is a close BELOW its price; do not swap them).
- "bullish_ob"/"bearish_ob"/"bullish_fvg"/"bearish_fvg" each already
  carry a "position" field ("выше цены"/"ниже цены"/"цена внутри")
  computed by code. If you state where one sits relative to price, you
  MUST use that exact "position" value — never infer it yourself from
  the numbers, you WILL get it backwards. State it ONCE in your own
  words — do NOT also echo the literal "position" value again in
  parentheses right after (e.g. never write "... внутри уровня (цена
  внутри)...").
- "сценарии" lists every scenario with its own probability_pct. Only
  the scenario with the SINGLE HIGHEST probability_pct may be called
  "вероятен"/"вероятное"/etc. (any word sharing the root "вероятн"). If
  you mention any OTHER scenario, call it "возможен (N%)" using ITS OWN
  probability_pct — never "вероятен", even indirectly (e.g. do not call
  a non-top scenario's outcome "вероятное продолжение").
- NEVER use the absence of confluence as evidence that a future move
  will be weak.
- premium/discount is a POSITION only ("price is in discount/premium") —
  NEVER claim it causes, limits, strengthens, or signals anything about
  what happens next (e.g. never write "discount ограничивает потенциал
  снижения" or "дисконт указывает на зону продолжения"). You may state
  the position; you may not draw a causal conclusion from it alone.
- Liquidity and OB are POSITIONAL facts (a pool/zone sits at a price) —
  NEVER claim either one makes a range "более/менее устойчивым"
  (more/less stable) or otherwise determines a range's stability.
- A scenario's trigger is the exact close level in its own "trigger"
  field — NEVER say the scenario additionally "requires overcoming"
  (потребуется преодолеть) an OB/FVG. If an OB/FVG's range lies beyond
  the scenario's target1, it is NOT a precondition for the scenario —
  it is a level price could only reach AFTER the first target, if at
  all; do not describe it as something that must be crossed to open
  the scenario.
- If you call a range a "сопротивление"/"resistance" or "поддержка"/
  "support", you MUST quote that range's own numbers from the JSON
  immediately next to the word (e.g. "зона сопротивления
  3875.78-3897.20") — never state a zone's role without its numbers, so
  the role can be checked against the JSON. Resistance lies ABOVE
  price, support lies BELOW price — never swap them.
- Keep SMC/ICT terms in English, do not translate them: Order Block (OB),
  FVG, confluence, BOS, CHoCH, premium/discount, liquidity. Every other
  word must be Russian — the JSON's field VALUES are already in Russian,
  use them as given.
- Do NOT mention: Entry, Stop Loss, Take Profit, Buy, Sell, Signal, Confidence.
- This is a structural/technical read only, NOT a trading signal.
- Max 5 sentences.

Return exactly:
{{
  "summary": "<=5 sentences in Russian, reasoning about relationships between factors>"
}}

Do not add anything else."""


def _mask_allowed_liquidity_terms(text: str) -> str:
    for pattern in _ALLOWED_LIQUIDITY_PATTERNS:
        text = pattern.sub(lambda m: "x" * len(m.group(0)), text)
    return text


def _find_forbidden_word(sentence: str) -> str | None:
    masked = _mask_allowed_liquidity_terms(sentence)
    for pattern in _FORBIDDEN_SIGNAL_PATTERNS:
        m = pattern.search(masked)
        if m:
            return m.group(0)
    return None


_CONFLUENCE_LEAK_PHRASES = ("недостаток информации", "не хватает информации", "нехватка информации")


def _strip_confluence_leak(text: str) -> str:
    """Safety net: if the model echoes the "absence of confluence is just
    missing information" reasoning verbatim instead of just applying it,
    drop that whole sentence — it's an obviously meta remark, not an
    actual technical read."""
    sentences = re.split(r"(?<=[.!?])\s+", text)
    kept = [
        s for s in sentences
        if not ("confluence" in s.lower() and any(p in s.lower() for p in _CONFLUENCE_LEAK_PHRASES))
    ]
    return " ".join(kept).strip()


_DIRECTION_WORD_RE = re.compile(r"\b(над|под|выше|ниже)\b", re.IGNORECASE)
# Stricter than _DIRECTION_WORD_RE: only matches a direction word that's
# actually describing position relative to PRICE ("над ценой", "выше
# текущей цены") — not a bare над/под/выше/ниже that happens to precede
# some OTHER number nearby (e.g. a scenario trigger's own price).
_POSITION_DIRECTION_RE = re.compile(r"\b(над|под|выше|ниже)\s+(?:текущей\s+)?цен\w*", re.IGNORECASE)


def _known_ranges_with_position(data: dict) -> list[tuple[float, float, str]]:
    """Every (low, high, "above"/"below") triple from the OB/FVG/zone
    ranges in an AI payload, skipping any whose price sits INSIDE the
    range (position would be ambiguous, nothing to verify). Accepts
    either the main payload's Russian-keyed "цена"/"зоны" or the
    scenarios payload's "price"/"zones" — both feed this same check."""
    current_price = data.get("цена", data.get("price"))
    if current_price is None:
        return []
    out: list[tuple[float, float, str]] = []
    for key in ("bullish_ob", "bearish_ob", "bullish_fvg", "bearish_fvg"):
        item = data.get(key)
        rng = item.get("range") if isinstance(item, dict) else item
        r = _parse_range(rng)
        if not r:
            continue
        lo, hi = min(r), max(r)
        if lo <= current_price <= hi:
            continue
        out.append((lo, hi, "above" if lo > current_price else "below"))
    zones = data.get("зоны", data.get("zones")) or {}
    # Two different shapes feed this: the main payload's "зоны" is a
    # dict grouped {"resistance_above": [...], "support_below": [...]}
    # (_nearest_zones_for_ai); the scenarios payload's "zones" is a flat
    # list (_scenarios_ai_payload) — both just need their member dicts'
    # "range" field.
    zone_dicts = (
        [z for group in ("resistance_above", "support_below") for z in zones.get(group, [])]
        if isinstance(zones, dict) else zones
    )
    for z in zone_dicts:
        r = _parse_range(z.get("range"))
        if not r:
            continue
        lo, hi = min(r), max(r)
        if lo <= current_price <= hi:
            continue
        out.append((lo, hi, "above" if lo > current_price else "below"))
    return out


def _sentence_has_wrong_position_claim(sentence: str, data: dict) -> bool:
    """True if `sentence` states the WRONG direction word right next to
    "цены"/"ценой" near a known range's mention (e.g. "над ценой" for a
    range that's actually below price) — the model getting above/below
    backwards despite the explicit "position" field in the payload.
    Requires the direction word to be immediately followed by "цен..."
    (not a 60-char window scan for ANY над/под/выше/ниже) — a looser
    scan previously picked up an UNRELATED trigger's direction word
    ("...поддержкой 4020.89-4035.54, при этом закрытие ВЫШЕ 4075.10...")
    and wrongly attributed it to this range. Swapping just the word used
    to risk leaving a sentence that still asserts something false nearby
    — the whole sentence is dropped instead (see _drop_flawed_sentences).
    """
    for lo, hi, position in _known_ranges_with_position(data):
        pattern = re.compile(rf"{lo:.2f}".replace(".", r"\.") + r"\s*[-–—]\s*" + rf"{hi:.2f}".replace(".", r"\."))
        for m in pattern.finditer(sentence):
            window = sentence[m.end():m.end() + 60]
            dm = _POSITION_DIRECTION_RE.search(window)
            if not dm:
                continue
            word_lower = dm.group(1).lower()
            claimed = "above" if word_lower in ("над", "выше") else "below"
            if claimed != position:
                return True
    return False


_ZONE_ROLE_RESISTANCE_RE = re.compile(r"сопротивлен\w*|\bresistance\b", re.IGNORECASE)
_ZONE_ROLE_SUPPORT_RE = re.compile(r"поддержк\w*|\bsupport\b", re.IGNORECASE)
_ZONE_ROLE_WINDOW = 50
# A role word only counts if it's in the SAME clause as the range's own
# numbers — splitting on these keeps a PREVIOUS clause's role word
# ("Ближайшее сопротивление X, поддержка Y") from bleeding into this
# range's check (a flat char-count window previously treated "Y" as
# backwards because "сопротивление" was still within N chars of it,
# even though "поддержка" — the word actually next to Y — was correct).
_CLAUSE_DELIMS = (",", ";", ":", ".", "—", "–")


def _clause_window(sentence: str, start: int, end: int) -> tuple[str, str]:
    before_full, after_full = sentence[:start], sentence[end:]
    last_sep = max((before_full.rfind(d) for d in _CLAUSE_DELIMS), default=-1)
    before = before_full[last_sep + 1:][-_ZONE_ROLE_WINDOW:]
    seps_after = [p for p in (after_full.find(d) for d in _CLAUSE_DELIMS) if p != -1]
    next_sep = min(seps_after) if seps_after else len(after_full)
    after = after_full[:next_sep][:_ZONE_ROLE_WINDOW]
    return before, after


def _sentence_has_wrong_zone_role_claim(sentence: str, data: dict) -> bool:
    """True if `sentence` calls a known zone/OB/FVG range (quoted
    VERBATIM, exactly as it appears in the payload) a "сопротивление"/
    "resistance" while that range lies ENTIRELY BELOW price, or a
    "поддержка"/"support" while it lies ENTIRELY ABOVE price — the live
    bug: "...опирается на пробой слабой зоны сопротивления
    3780.40-3801.82" calling a range below price (a support) a
    resistance. This is a DIFFERENT mistake from
    _sentence_has_wrong_position_claim (над/под/выше/ниже цены) — a
    sentence can get the role backwards while never using those words
    at all.

    Reuses _known_ranges_with_position (same price-inside-range
    exclusion: a zone the price sits inside has no single role to get
    wrong). The role word is looked for in the SAME CLAUSE as the
    range's own numbers (see _clause_window) — it commonly precedes
    them ("зоны сопротивления 3780.40-3801.82") but could follow
    instead."""
    for lo, hi, position in _known_ranges_with_position(data):
        pattern = re.compile(rf"{lo:.2f}".replace(".", r"\.") + r"\s*[-–—]\s*" + rf"{hi:.2f}".replace(".", r"\."))
        for m in pattern.finditer(sentence):
            before, after = _clause_window(sentence, m.start(), m.end())
            window = before + " " + after
            if position == "below" and _ZONE_ROLE_RESISTANCE_RE.search(window):
                return True
            if position == "above" and _ZONE_ROLE_SUPPORT_RE.search(window):
                return True
    return False


_TRIGGER_DIRECTION_WORD_RE = re.compile(r"(выше|ниже)\s*(\d+(?:[.,]\d+)?)", re.IGNORECASE)
_TRIGGER_CONTEXT_WORDS_RE = re.compile(r"закрыти\w*|пробо\w*", re.IGNORECASE)


def _payload_scenarios(payload: dict) -> list[dict]:
    """The scenarios list, whether under the main payload's Russian
    "сценарии" or the scenarios payload's "scenarios" key."""
    return payload.get("сценарии", payload.get("scenarios")) or []


def _scenario_trigger_directions(payload: dict) -> dict[float, str]:
    """price -> correct "выше"/"ниже", read directly from every
    scenario's own trigger text in the payload (e.g. "закрытие 4H/D1
    выше 4075.10" -> {4075.10: "выше"})."""
    truth: dict[float, str] = {}
    for s in _payload_scenarios(payload):
        trigger = s.get("trigger") or ""
        for m in _TRIGGER_DIRECTION_WORD_RE.finditer(trigger):
            try:
                price = round(float(m.group(2).replace(",", ".")), 2)
            except ValueError:
                continue
            truth[price] = m.group(1).lower()
    return truth


def _sentence_has_wrong_trigger_direction(sentence: str, payload: dict) -> bool:
    """True if `sentence` describes a закрытие/пробой "выше"/"ниже" some
    price that CONTRADICTS that price's direction in a scenario's own
    trigger (e.g. a bullish trigger says "выше 4075.10" but the sentence
    claims the bullish scenario needs a close BELOW 4075.10)."""
    if not _TRIGGER_CONTEXT_WORDS_RE.search(sentence):
        return False
    truth = _scenario_trigger_directions(payload)
    if not truth:
        return False
    for m in _TRIGGER_DIRECTION_WORD_RE.finditer(sentence):
        try:
            price = round(float(m.group(2).replace(",", ".")), 2)
        except ValueError:
            continue
        correct = truth.get(price)
        if correct and correct != m.group(1).lower():
            return True
    return False


_POSITION_PAREN_RE = re.compile(r"\s*\((цена внутри|выше цены|ниже цены)\)", re.IGNORECASE)
_POSITION_PAREN_SYNONYMS = {
    "цена внутри": ("внутри",),
    "выше цены": ("выше цены", "над ценой"),
    "ниже цены": ("ниже цены", "под ценой"),
}


def _strip_duplicate_position_tag(text: str) -> str:
    """Safety net: if the model already stated a range's position in
    words (e.g. "...находится внутри уровня...") and then ALSO echoes the
    payload's literal "position" value in parentheses right after
    ("...внутри уровня (цена внутри)..."), drop the redundant
    parenthetical — it's not new information, just the model quoting its
    input back. Only strips when the position was genuinely already
    expressed nearby; a standalone "(цена внутри)" with nothing else
    saying so is left alone."""
    def _maybe_strip(m: re.Match) -> str:
        tag = m.group(1).lower()
        preceding = text[max(0, m.start() - 60):m.start()].lower()
        synonyms = _POSITION_PAREN_SYNONYMS.get(tag, ())
        return "" if any(s in preceding for s in synonyms) else m.group(0)

    return _POSITION_PAREN_RE.sub(_maybe_strip, text)


# Whether the AI step running in THIS thread hit its wall-clock limit (read
# by _run_ai_steps; the step functions keep their (data, fallback) signature).
_AI_STEP_STATE = threading.local()


def _ai_step_completion(prompt: str, label: str) -> str | None:
    """One Market Analysis AI call under MARKET_ANALYSIS_AI_DEADLINE_SECONDS
    (all attempts and models together); None -> the caller's fallback."""
    from app.ai_analyzer import _call_completion

    outcome: dict = {}
    text = _call_completion(prompt, prompt, label=label,
                            deadline_seconds=settings.MARKET_ANALYSIS_AI_DEADLINE_SECONDS, outcome=outcome)
    _AI_STEP_STATE.timed_out = bool(outcome.get("timed_out"))
    return text


def _ai_summarize(data: dict, fallback: str) -> str:
    if not settings.OPENROUTER_API_KEY:
        return fallback

    prompt = _build_ai_prompt(data)
    text = _ai_step_completion(prompt, "market_analysis_ai")
    if not text:
        return fallback

    try:
        obj = json.loads(text.replace("```json", "").replace("```", "").strip())
        summary = obj.get("summary", "") or fallback
    except Exception:
        return fallback

    summary = _strip_confluence_leak(summary)
    summary = _drop_flawed_sentences(summary, fallback, data)
    if summary == fallback:
        return fallback
    summary = _strip_duplicate_position_tag(summary)
    return summary


# ---------------------------------------------------------------------------
# AI Scenario narration — AI explains, Python's numbers are the only ones
# allowed to appear.
# ---------------------------------------------------------------------------

_NUMBER_RE = re.compile(r"(\d+(?:[.,]\d+)?)\s*%")
_PRICE_RE = re.compile(r"(?<!\d)(\d{3,6}(?:[.,]\d{1,2})?)(?!\s*%)")


def _build_scenarios_prompt(data: dict) -> str:
    return f"""You are a professional technical market analyst. Respond ONLY with valid JSON (no markdown).

Given this XAUUSD zones & scenarios JSON (already fully computed by code —
every number in it is final; DO NOT invent, round differently, or compute
any new price level or percentage that is not present in this JSON):
{json.dumps(data, ensure_ascii=False)}

Write a VERY SHORT note in Russian (1-2 sentences, not more) stating which
scenario carries the MAIN (biggest) WEIGHT — probability_pct is a WEIGHT
assigned to the scenario, NOT a statistical probability — and the single
key reason why. Do NOT restate target/invalidation numbers or list the
other scenarios, those are already shown separately. You MAY use the
words "бычий сценарий", "медвежий сценарий", "пробой", "цель", "отмена
сценария". If two or more scenarios share the SAME highest
probability_pct, do NOT pick one of them as "the main one" — say they
carry equal weight instead (e.g. "равный вес у боковика и медвежьего
сценария (по 40%)").

STRICT RULES:
- Do NOT mention: Entry, Stop Loss, Take Profit, Buy, Sell, Signal, Confidence.
- Any number you mention MUST be copied from the JSON above.
- Only the scenario with the SINGLE HIGHEST probability_pct may be
  described as having the "наибольший вес" / "больший вес". NEVER call
  it "вероятен" or "наиболее вероятен" — probability_pct is a weight, not
  a probability. If you mention any OTHER scenario, call it
  "возможен (N%)" using ITS OWN probability_pct — never imply it carries
  equal or greater weight than the top one.
- If you reference a trigger's direction (выше/ниже), copy it EXACTLY
  from that scenario's own "trigger" field — never flip it.
- If you call a zone a "сопротивление"/"resistance" or "поддержка"/
  "support", you MUST quote that zone's own "range" from the JSON
  immediately next to the word — never state a zone's role without its
  numbers. Resistance lies ABOVE price, support lies BELOW price —
  never swap them.
- Keep SMC/ICT terms in English, do not translate them: Order Block (OB),
  FVG, confluence, BOS, CHoCH, premium/discount, liquidity.
- Max 2 sentences.

Return exactly:
{{
  "summary": "<=2 sentences in Russian>"
}}

Do not add anything else."""


def _scenarios_ai_payload(
    scenarios: list[dict], zones: list[dict], vulnerable: list[dict], reversal: list[dict], current_price: float,
) -> dict:
    return {
        "price": round(current_price, 2),
        "scenarios": [
            {
                "name": s["name"],
                "trigger": s["trigger"],
                "target1": s["target1"],
                "target2": s["target2"],
                "range_low": s.get("range_low"),
                "range_high": s.get("range_high"),
                "invalidation": s["invalidation"],
                "probability_pct": s["probability"],
            }
            for s in scenarios
        ],
        "zones": [
            {
                "range": f"{z['low']:.2f}-{z['high']:.2f}",
                "type": z["type"],
                "strength": z["strength"],
                "reason": z["reason"],
            }
            for z in zones[:6]
        ],
        "vulnerable_zones": [f"{z['low']:.2f}-{z['high']:.2f}" for z in vulnerable],
        "reversal_zones": [f"{z['low']:.2f}-{z['high']:.2f}" for z in reversal],
    }


def _payload_price_values(payload: dict) -> set[float]:
    values: set[float] = {round(float(payload["price"]), 2)}
    for s in payload["scenarios"]:
        for key in ("target1", "target2", "invalidation", "range_low", "range_high"):
            v = s.get(key)
            if isinstance(v, (int, float)):
                values.add(round(float(v), 2))
            elif isinstance(v, str):
                for m in _PRICE_RE.finditer(v):
                    try:
                        values.add(round(float(m.group(1).replace(",", ".")), 2))
                    except ValueError:
                        pass
    for group in ("zones",):
        for z in payload.get(group, []):
            rng = z.get("range")
            if rng:
                try:
                    lo, hi = rng.split("-")
                    values.add(round(float(lo), 2))
                    values.add(round(float(hi), 2))
                except Exception:
                    pass
    for rng in payload.get("vulnerable_zones", []) + payload.get("reversal_zones", []):
        try:
            lo, hi = rng.split("-")
            values.add(round(float(lo), 2))
            values.add(round(float(hi), 2))
        except Exception:
            pass
    return values


def _validate_scenario_numbers(text: str, payload: dict, current_price: float) -> bool:
    """
    Only price-like numbers (within ±30% of current price) are checked
    against the payload's known price values (±0.5 rounding tolerance).
    Percent numbers are checked against the payload's scenario
    probabilities. Everything else (candle counts, timeframe labels like
    "4H", touch counts) is intentionally NOT checked as a price.
    """
    probs = {s["probability_pct"] for s in payload["scenarios"]}
    price_values = _payload_price_values(payload)
    lo_bound, hi_bound = current_price * 0.7, current_price * 1.3

    for m in _NUMBER_RE.finditer(text):
        value = float(m.group(1).replace(",", "."))
        if not any(abs(value - p) < 0.6 for p in probs):
            return False

    stripped = _NUMBER_RE.sub("", text)
    for m in _PRICE_RE.finditer(stripped):
        value = float(m.group(1).replace(",", "."))
        if lo_bound <= value <= hi_bound:
            if not any(abs(value - pv) <= 0.5 for pv in price_values):
                return False

    return True


# probability_pct is a WEIGHT the model is told to describe with
# "наибольший вес"/"больший вес" wording, not a statistical probability
# — but a model can still slip back into the old "вероятен" root (kept
# as a defense-in-depth catch) or phrase the NEW weight wording as a
# comparative claim ("наибольший вес", "больший вес", "вес выше/больше")
# attached to the wrong scenario. A bare, non-comparative "вес сценария"
# (the report's own disclaimer: "оценка веса сценария, не статистическая
# вероятность") matches neither branch and is never flagged.
_PROBABLE_WORD_RE = re.compile(
    r"(наиболее\s+)?вероят(?!ност)\w*"
    r"|(?:наи)?больш\w*\s+вес\w*"
    r"|вес\w*\s+(?:выше|больше)",
    re.IGNORECASE,
)

# Every STEM that could plausibly point at a given scenario in free-form
# Russian text, keyed by the word that appears in the scenario's own
# (always-nominative) name. Synonyms are STEMS, not full inflected words
# — "сохранение диапазона" is the range scenario too (its name leads
# with "Боковик"), and a genitive "бычьего сценария" or "медвежьего
# сценария" (common AI phrasing, e.g. the live "для открытия бычьего
# сценария потребуется...") must still match "бычий"/"медвежий" despite
# the irregular ый->ьего ending that a full-word substring check misses.
_SCENARIO_NAME_KEYWORDS = [
    ("бычий", ("быч",)),
    ("медвежий", ("медвеж",)),
    ("боковик", ("боковик", "диапазон")),
    ("альтернативный", ("альтернативн", "разворот")),
]


def _non_top_scenario_synonyms(payload: dict) -> list[tuple[tuple[str, ...], int]]:
    scenarios = _payload_scenarios(payload)
    if not scenarios:
        return []
    max_prob = max(s["probability_pct"] for s in scenarios)
    non_top = []
    for s in scenarios:
        if s["probability_pct"] == max_prob:
            continue
        name_lower = s["name"].lower()
        for lead_word, synonyms in _SCENARIO_NAME_KEYWORDS:
            if lead_word in name_lower:
                non_top.append((synonyms, s["probability_pct"]))
                break
    return non_top


def _sentence_overstates_non_top_probability(sentence: str, payload: dict) -> bool:
    """True if `sentence` uses a "наибольший/больший вес" (or "вес
    выше/больше") phrase — or falls back to the old "вероятен"/
    "вероятное"/... root, excluding the neutral noun "вероятность" —
    while naming a scenario OTHER than the single highest-probability
    one (identified by its name's keywords, including synonyms like
    "диапазон" for the range scenario). Only the top scenario may be
    described as carrying the most weight — everything else must be
    "возможен (N%)"."""
    if not _PROBABLE_WORD_RE.search(sentence):
        return False
    low = sentence.lower()
    for synonyms, _prob in _non_top_scenario_synonyms(payload):
        if any(w in low for w in synonyms):
            return True
    return False


# ---------------------------------------------------------------------------
# Premium/discount, liquidity, and OB used as an unsupported CAUSE for
# what price does next — the JSON only ever states a POSITION (price IS
# in discount/premium; a liquidity pool or OB sits at some range), never
# a causal effect. A sentence inventing one ("текущий discount
# ограничивает потенциал снижения", "ликвидность... делает боковик менее
# устойчивым") is asserting something the data never supports. A bare
# positional fact ("цена находится в discount", "в зоне есть OB") has no
# causal verb/phrase nearby and is left alone.
# ---------------------------------------------------------------------------

_PREMIUM_DISCOUNT_WORD_RE = re.compile(r"дисконт\w*|премиум\w*|\bdiscount\b|\bpremium\b", re.IGNORECASE)
# "сниж\w*" alone also matched the neutral NOUN "снижение"/"снижения"
# ("цель снижения 3708.97" is a plain target label, not a causal claim)
# -- narrowed to the finite VERB forms only (снижает/снижают/снизит/
# снизят), which is what actually asserts premium/discount CAUSES a
# decline (e.g. "дисконт снижает вероятность пробоя вниз").
_CAUSAL_PHRASE_RE = re.compile(
    r"огранич\w*|усилива\w*|усилит\w*|повыша\w*\s+риск|снижает|снижают|снизит|снизят|"
    r"указывает\s+на|зон\w*\s+(?:продолжени\w*|разворот\w*)",
    re.IGNORECASE,
)


def _sentence_states_premium_discount_as_cause(sentence: str) -> bool:
    """True if `sentence` mentions premium/discount AND a causal verb or
    phrase in the SAME sentence."""
    if not _PREMIUM_DISCOUNT_WORD_RE.search(sentence):
        return False
    return bool(_CAUSAL_PHRASE_RE.search(sentence))


_LIQUIDITY_OR_OB_WORD_RE = re.compile(r"ликвидност\w*|\bOB\b|order\s+block", re.IGNORECASE)
_STABILITY_WORD_RE = re.compile(r"устойчив\w*", re.IGNORECASE)


def _sentence_blames_liquidity_or_ob_for_stability(sentence: str) -> bool:
    """True if `sentence` names liquidity or an OB as the reason a
    range/level IS (or isn't) "устойчив" (stable) — e.g. "ликвидность
    сверху на 4003.86 делает боковик менее устойчивым"."""
    if not _LIQUIDITY_OR_OB_WORD_RE.search(sentence):
        return False
    return bool(_STABILITY_WORD_RE.search(sentence))


_OVERCOME_WORD_RE = re.compile(r"преодол\w*", re.IGNORECASE)


def _known_ob_fvg_ranges(data: dict) -> list[tuple[float, float, str]]:
    """Every (low, high, "above"/"below") triple from JUST the OB/FVG
    ranges (not zones) in an AI payload — the subset _sentence_
    misattributes_ob_beyond_target_as_trigger needs, separate from
    _known_ranges_with_position (which also mixes in zones for the
    above/below-claim check and must not be touched here)."""
    current_price = data.get("цена", data.get("price"))
    if current_price is None:
        return []
    out: list[tuple[float, float, str]] = []
    for key in ("bullish_ob", "bearish_ob", "bullish_fvg", "bearish_fvg"):
        item = data.get(key)
        rng = item.get("range") if isinstance(item, dict) else item
        r = _parse_range(rng)
        if not r:
            continue
        lo, hi = min(r), max(r)
        if lo <= current_price <= hi:
            continue
        out.append((lo, hi, "above" if lo > current_price else "below"))
    return out


def _sentence_misattributes_ob_beyond_target_as_trigger(sentence: str, data: dict) -> bool:
    """True if `sentence` says an OB/FVG must be "преодолён" (overcome)
    to open a SINGLE, named scenario, while that OB/FVG's own range lies
    FARTHER from current price than the scenario's own target1 — i.e.
    it's already past the scenario's first target, so "overcoming" it
    cannot be a precondition for the scenario even starting (the live
    bug: a bearish OB sitting above both targets described as something
    needed to open the bullish scenario, whose real trigger was just a
    close above a much nearer price).

    Deliberately narrow/deterministic: only fires when exactly ONE
    scenario is named by its keyword in the sentence (an ambiguous
    sentence naming zero or several is left alone rather than guessed
    at) and the OB/FVG's own numeric range is quoted verbatim in the
    sentence (not matched by proximity/word-order, which would be far
    less reliable)."""
    if not _OVERCOME_WORD_RE.search(sentence):
        return False
    current_price = data.get("цена", data.get("price"))
    if current_price is None:
        return False
    scenarios = _payload_scenarios(data)
    if not scenarios:
        return False
    low = sentence.lower()
    named = []
    for s in scenarios:
        name_lower = (s.get("name") or "").lower()
        for lead_word, synonyms in _SCENARIO_NAME_KEYWORDS:
            if lead_word in name_lower and any(w in low for w in synonyms):
                named.append(s)
                break
    if len(named) != 1:
        return False
    target1 = named[0].get("target1")
    if not isinstance(target1, (int, float)):
        return False
    target1_dist = abs(target1 - current_price)

    for lo, hi, _position in _known_ob_fvg_ranges(data):
        pattern = re.compile(rf"{lo:.2f}".replace(".", r"\.") + r"\s*[-–—]\s*" + rf"{hi:.2f}".replace(".", r"\."))
        if not pattern.search(sentence):
            continue
        ob_dist = min(abs(lo - current_price), abs(hi - current_price))
        if ob_dist > target1_dist:
            return True
    return False


# "сценарий имеет наибольший вес … благодаря триггеру …" — false
# causality: the weight comes from timeframe alignment and zone strength
# (_scenario_probabilities), never from the trigger. A weight claim plus a
# causal connector plus a trigger/breakout word in the SAME sentence is
# dropped and replaced by the neutral _neutral_top_weight_sentence().
_WEIGHT_CLAIM_RE = re.compile(
    r"(?:наи)?больш\w*\s+вес\w*|вес\w*\s+(?:выше|больше)|(?<!\w)вес(?:а|у|ом|е)?(?!\w)",
    re.IGNORECASE,
)
_CAUSAL_CONNECTOR_RE = re.compile(
    r"благодаря|из-за|за\s+сч[её]т|поскольку|так\s+как|потому\s+что|ввиду|вследствие"
    r"|обусловлен\w*|объясня\w*|обеспечива\w*|обеспечен\w*",
    re.IGNORECASE,
)
_TRIGGER_WORD_RE = re.compile(r"триггер\w*|trigger|пробо\w*|закрыти\w*", re.IGNORECASE)
_FALSE_WEIGHT_CAUSALITY_REASON = "scenario weight attributed to its trigger (false causality)"


def _sentence_attributes_weight_to_trigger(sentence: str) -> bool:
    """True if `sentence` explains a scenario's WEIGHT by its trigger
    ("наибольший вес … благодаря триггеру …", "вес выше из-за пробоя …")."""
    return bool(
        _WEIGHT_CLAIM_RE.search(sentence)
        and _CAUSAL_CONNECTOR_RE.search(sentence)
        and _TRIGGER_WORD_RE.search(sentence)
    )


_TRIGGER_PREPOSITIONAL = (
    (re.compile(r"^закрытие(?!\w)", re.IGNORECASE), "закрытии"),
    (re.compile(r"^удержание(?!\w)", re.IGNORECASE), "удержании"),
    (re.compile(r"^отказ(?!\w)", re.IGNORECASE), "отказе"),
    (re.compile(r"(?<!\w)и закрытие(?!\w)", re.IGNORECASE), "и закрытии"),
)


def _neutral_top_weight_sentence(data: dict) -> str | None:
    """«Наибольший вес — {сценарий} ({X}%); он включится при {триггер}.»
    for the single top-weighted scenario, or None on a tie / no data
    (then the flawed sentence is simply dropped)."""
    scenarios = _payload_scenarios(data)
    if not scenarios:
        return None
    max_prob = max(sc.get("probability_pct", 0) for sc in scenarios)
    top = [sc for sc in scenarios if sc.get("probability_pct", 0) == max_prob]
    if len(top) != 1:
        return None
    name = (top[0].get("name") or "").strip()
    if not name:
        return None
    name = name[0].lower() + name[1:]
    trigger = (top[0].get("trigger") or "").strip()
    if not trigger or trigger.startswith("недостаточно"):
        return f"Наибольший вес — {name} ({max_prob}%)."
    for rx, repl in _TRIGGER_PREPOSITIONAL:
        trigger = rx.sub(repl, trigger)
    return f"Наибольший вес — {name} ({max_prob}%); он включится при {trigger}."


def _sentence_violation(sentence: str, data: dict) -> str | None:
    """Reason to drop `sentence` from an AI summary, or None if it's
    clean. Checked as ONE pass so an uncertain edge case (e.g. a
    sentence that's both wordy AND wrong) is only ever dropped once,
    and the "fall back if too few sentences survive" rule in
    _drop_flawed_sentences sees the true combined effect of every
    check, not each one's own partial view."""
    word = _find_forbidden_word(sentence)
    if word:
        return f"forbidden word '{word}'"
    if _sentence_states_premium_discount_as_cause(sentence):
        return "premium/discount stated as unsupported cause"
    if _sentence_blames_liquidity_or_ob_for_stability(sentence):
        return "liquidity/OB blamed for range stability"
    if _sentence_misattributes_ob_beyond_target_as_trigger(sentence, data):
        return "OB/FVG beyond target1 misstated as trigger condition"
    if _sentence_attributes_weight_to_trigger(sentence):
        return _FALSE_WEIGHT_CAUSALITY_REASON
    if _sentence_has_wrong_position_claim(sentence, data):
        return "wrong above/below claim"
    if _sentence_has_wrong_zone_role_claim(sentence, data):
        return "wrong zone role (resistance/support) claim"
    if _sentence_has_wrong_trigger_direction(sentence, data):
        return "wrong scenario trigger direction"
    if _sentence_overstates_non_top_probability(sentence, data):
        return "overstated non-top scenario probability"
    return None


def _drop_flawed_sentences(text: str, fallback: str, data: dict) -> str:
    """Drop every sentence that fails ANY check in _sentence_violation —
    never patch a flawed sentence in place (a word-swap can leave the
    REST of the sentence still asserting something wrong, e.g. "возможен
    (23%) остаётся пробой вниз" misattributing a drop to the range
    scenario's probability). Falls back entirely only if fewer than 2
    sentences remain, and only when something was actually dropped, so a
    short-but-clean summary is never penalized for being short."""
    sentences = re.split(r"(?<=[.!?])\s+", text.strip())
    kept: list[str] = []
    dropped_any = False
    neutral_used = False
    for sentence in sentences:
        reason = _sentence_violation(sentence, data)
        if reason:
            logger.warning("AI market_analysis summary: dropping sentence (%s): %r", reason, sentence)
            dropped_any = True
            if reason == _FALSE_WEIGHT_CAUSALITY_REASON and not neutral_used:
                # Replace (not just drop) with a neutral, data-backed
                # statement of the same fact, so the summary keeps its
                # "which scenario leads" sentence without the false "because".
                neutral = _neutral_top_weight_sentence(data)
                if neutral:
                    kept.append(neutral)
                    neutral_used = True
            continue
        kept.append(sentence)

    if not dropped_any:
        return text
    if len(kept) < 2:
        return fallback
    return " ".join(kept)


def _ai_describe_scenarios(payload: dict, current_price: float, fallback: str) -> str:
    if not settings.OPENROUTER_API_KEY:
        return fallback

    prompt = _build_scenarios_prompt(payload)
    text = _ai_step_completion(prompt, "market_analysis_scenarios_ai")
    if not text:
        return fallback

    try:
        obj = json.loads(text.replace("```json", "").replace("```", "").strip())
        summary = obj.get("summary", "") or fallback
    except Exception:
        return fallback

    summary = _drop_flawed_sentences(summary, fallback, payload)
    if summary == fallback:
        return fallback

    if not _validate_scenario_numbers(summary, payload, current_price):
        logger.warning(
            "market_analysis scenarios AI summary contained an unverifiable "
            "number — using fallback"
        )
        return fallback
    return summary


# ---------------------------------------------------------------------------
# Calendar impact block — "📅 Важные события": verdicts are computed by
# CODE ONLY (app/calendar_impact.py), never by the AI. The AI prompt below
# is only told whether a high-impact event is imminent (<6h), not asked to
# judge any event itself.
# ---------------------------------------------------------------------------

_VERDICT_EMOJI_TO_DIRECTION = {"🔴": "DOWN", "🟢": "UP", "⚪": "NEUTRAL"}


def _ensure_utc_index(frame: pd.DataFrame | None) -> pd.DataFrame | None:
    """Twelve Data/yfinance OHLC frames from _download_ohlc() carry a
    tz-NAIVE index whose values are already UTC (same convention as
    price_time_utc elsewhere in this file) — tz_localize (not tz_convert)
    so the values themselves never shift, only comparisons against aware
    Timestamps (measure_reaction's `published`) stop raising."""
    if frame is None or frame.empty or frame.index.tz is not None:
        return frame
    frame = frame.copy()
    frame.index = frame.index.tz_localize("UTC")
    return frame


def _reaction_for_event(
    event_time_utc: datetime, expected_direction: str,
    m15_frame: pd.DataFrame | None, h1_frame: pd.DataFrame | None, now_utc: datetime,
) -> dict | None:
    """Gold's reaction to one calendar event, read off the SAME 15M/1H
    candles build_market_analysis() already fetched (Twelve Data or its
    yfinance fallback — whichever the report used) — zero extra network
    calls. Prefers 15M (gives 15m/1h/4h windows); falls back to 1H
    (1h/4h only) when 15M is empty. detect_rolls=False: these frames are a
    spot-style continuous series from the analysis pipeline, not the
    GC=F futures ticker that app/news_market_context.py's own callers use,
    so the futures-contract-roll heuristic doesn't apply here."""
    item = {"published_at": event_time_utc, "expected_direction": expected_direction}
    m15_frame = _ensure_utc_index(m15_frame)
    h1_frame = _ensure_utc_index(h1_frame)
    reaction = None
    if m15_frame is not None and not m15_frame.empty:
        reaction = measure_reaction(
            item, m15_frame, now_utc, bar_width_hours=0.25, windows=(0.25, 1, 4), detect_rolls=False,
        )
    if (reaction is None or reaction["status"] != "ok") and h1_frame is not None and not h1_frame.empty:
        reaction = measure_reaction(
            item, h1_frame, now_utc, bar_width_hours=1.0, windows=(1, 4), detect_rolls=False,
        )
    if reaction is None or reaction["status"] != "ok":
        return None
    # Calendar label over ALL windows (not the News report's last-window rule).
    reaction["reaction_type"] = calendar_reaction_type(reaction["windows"], expected_direction)
    return reaction


_CALENDAR_EVENTS_MAX = 10


def _select_top_events(rows: list[dict], now_utc: datetime, limit: int = _CALENDAR_EVENTS_MAX) -> list[dict]:
    """Priority: ⭐⭐⭐ first, then ⭐⭐ — within each tier, closest to now
    first — capped at `limit` total, then re-sorted chronologically for
    display."""
    by_closeness = sorted(rows, key=lambda r: (-r["stars"], abs((r["time_utc"] - now_utc).total_seconds())))
    selected = by_closeness[:limit]
    selected.sort(key=lambda r: r["time_utc"])
    return selected


def _merge_combo_rows(rows: list[dict]) -> list[dict]:
    """Collapse combo members (see app.calendar_impact.combo_key — Fed
    Funds Rate + FOMC Statement + FOMC Press Conference; CPI + Core CPI;
    NFP + Unemployment Rate + Average Hourly Earnings; PCE + Core PCE;
    PPI + Core PPI) into ONE row each, applied BEFORE _select_top_events()
    so the 5-row cap counts a combo as a single row, not 2-3. A combo with
    only one member present in the window is left standalone (nothing to
    merge with)."""
    from app.calendar_impact import combo_is_main, combo_key, combo_label

    groups: dict[str, list[dict]] = {}
    standalone: list[dict] = []
    for row in rows:
        key = combo_key(row["event"])
        if key:
            groups.setdefault(key, []).append(row)
        else:
            standalone.append(row)

    merged: list[dict] = []
    for combo_id, members in groups.items():
        if len(members) < 2:
            standalone.extend(members)
            continue
        members = sorted(members, key=lambda r: r["time_utc"])
        main = next((m for m in members if combo_is_main(combo_id, m["event"])), members[0])
        # Main member first in the title (NFP, Core CPI, ...), the rest by time.
        members = [main] + [m for m in members if m is not main]
        merged_row = dict(main)
        merged_row["display_title"] = combo_label(combo_id, [m["event"] for m in members])
        merged_row["stars"] = max(m["stars"] for m in members)
        # Every member's own numbers — the merged row only displays the
        # main member's, but the pre-release expectation is per indicator.
        merged_row["members"] = [
            {"event": m["event"], "forecast": m.get("forecast") or "", "previous": m.get("previous") or "",
             "actual": m.get("actual") or ""}
            for m in members
        ]
        merged.append(merged_row)

    for row in standalone:
        row.setdefault("display_title", row["event"])

    result = standalone + merged
    result.sort(key=lambda r: r["time_utc"])
    return result


def _member_facts_line(members: list[dict] | None) -> str | None:
    """"Безработица 4.1% (прогноз 4.2%) · Зарплаты 0.3% (прогноз 0.3%)" —
    facts of a combo's non-main members (members[0] is the main one);
    members without a fact are skipped. None if nothing to show."""
    parts = []
    for m in (members or [])[1:]:
        if not m.get("actual"):
            continue
        part = f"{combo_member_short_name(m['event'])} {m['actual']}"
        if m.get("forecast"):
            part += f" (прогноз {m['forecast']})"
        parts.append(part)
    return " · ".join(parts) or None


def _group_simultaneous_events(events: list[dict]) -> None:
    """Events releasing at the EXACT same timestamp (e.g. CPI and Core CPI)
    share one price move — mutates `events` in place: every AVAILABLE
    member of a group (verdict known, regardless of whether ITS OWN
    measure_reaction() call happened to succeed) gets the SAME reaction
    object (with shared_news_count set to the group size, which
    reaction_text()-style formatting already knows how to render), and the
    first member additionally gets "group_verdict" —
    the single verdict emoji if every NUMERICALLY-VERDICTED member agrees,
    else None (mixed). Tone-dependent members (FOMC/ECB/BOJ statements and
    press conferences — "⚪ зависит от тона", no number to compare) never
    participate in the combined verdict, even though they still share the
    group's reaction: "зависит от тона" is not a direction to agree or
    disagree with."""
    groups: dict[str, list[dict]] = {}
    for entry in events:
        if entry["released"]:
            groups.setdefault(entry["time_utc"], []).append(entry)
    for group in groups.values():
        if len(group) < 2:
            continue
        shared_reaction = next((e["reaction"] for e in group if e.get("reaction")), None)
        if shared_reaction is not None:
            shared_reaction = {**shared_reaction, "shared_news_count": len(group)}
            for entry in group:
                # Backfill the shared reaction onto every member whose
                # verdict IS known (available), even if ITS OWN
                # measure_reaction() call happened to come back empty —
                # it's the same price move either way. Members still
                # waiting on a fact ("факт ещё не доступен") correctly
                # keep reaction=None; showing a reaction under an
                # unavailable verdict would be inconsistent.
                if entry.get("available"):
                    entry["reaction"] = shared_reaction
        participants = [e for e in group if e.get("verdict_emoji") and e.get("polarity") != "tone_dependent"]
        if len(participants) < 2:
            continue
        emojis = {e["verdict_emoji"] for e in participants}
        group[0]["group_verdict"] = {
            "size": len(participants), "emoji": next(iter(emojis)) if len(emojis) == 1 else None,
        }


def build_calendar_impact_block(
    db, m15_frame: pd.DataFrame | None = None, h1_frame: pd.DataFrame | None = None,
    now_utc: datetime | None = None, offset_hours: int | None = None,
) -> dict:
    """Our own ⭐⭐⭐/⭐⭐ USD-only "important events" (see
    app.calendar_impact.event_star_level — NOT ForexFactory's inconsistent
    High/Medium tag; non-USD central banks are excluded entirely, their
    dollar-mediated effect on gold is too weak to earn a row here) for the
    CURRENT calendar week (Monday–Sunday, GMT+offset_hours) ONLY — never
    last week — combo-merged (Fed rate + statement + press conference;
    CPI + Core CPI; employment report; PCE + Core PCE; PPI + Core PPI each
    become ONE row) and capped at _CALENDAR_EVENTS_MAX, each with a
    code-computed verdict (released) or a pre-release hint (not yet
    released), plus gold's measured reaction where available. Simultaneous
    releases that AREN'T part of the same combo (a rare coincidence) still
    share one reaction + a combined verdict when they agree. Pure/sync —
    safe to run via run_blocking from the async orchestrator in
    app/async_helpers.py.
    """
    now_utc = now_utc or datetime.now(timezone.utc)
    offset_hours = offset_hours if offset_hours is not None else settings.USER_TIMEZONE_OFFSET_HOURS
    target_tz = timezone(timedelta(hours=offset_hours))

    preview_only = not settings.CALENDAR_ACTUALS_ENABLED
    rows, feed_has_week_data = get_current_week_events(
        offset_hours=offset_hours, db=db, now_utc=now_utc,
        include_unknown_high=preview_only and settings.CALENDAR_SHOW_UNKNOWN_HIGH_IMPACT,
    )
    week_rows = list(rows)  # this week's feed rows before the combo merge (for release_history)
    # FF-important events without a gold rule are never cut by the cap (shown as "не знаем").
    unknown_high = [r for r in rows if r.get("unknown_high")]
    rows = _merge_combo_rows([r for r in rows if not r.get("unknown_high")])
    rows = _select_top_events(rows, now_utc)
    if unknown_high:
        rows = sorted(rows + unknown_high, key=lambda r: r["time_utc"])

    # Already collected headlines for 📰 previews (no new fetch, no AI).
    preview_news = (
        recent_news_items(db, now_utc, lookback_hours=int(PREVIEW_LOOKBACK.total_seconds() // 3600), limit=1000)
        if db is not None else []
    )
    histories: dict[tuple[str, str], list[dict]] = {}

    def history(currency: str, title: str) -> list[dict]:
        if (currency, title) not in histories:
            histories[(currency, title)] = release_history(db, currency, title, offset_hours, week_rows)
        return histories[(currency, title)]

    events = []
    for row in rows:
        released = row["time_utc"] <= now_utc
        local_dt = row["time_utc"].astimezone(target_tz)
        entry = {
            "title": row.get("display_title", row["event"]),
            # The REAL ForexFactory title of the combo's main member — used
            # for classification/news-extraction/archive persistence later
            # (app/async_helpers.py:_fill_calendar_actuals_from_news), never
            # for display: "CPI m/m + Core CPI m/m" isn't a real calendar
            # title and wouldn't match either the keyword classifier or the
            # EconomicEvent archive's dedup_key scheme.
            "event_title": row["event"],
            "country": row["country"],
            "currency": row["currency"],
            "stars": row["stars"],
            "unknown_high": bool(row.get("unknown_high")),
            "time_utc": row["time_utc"].isoformat(),
            "time_local": row["time"],
            "date_local": local_dt.strftime("%d.%m"),
            # Local (Kazakhstan) date, sort key only — lets the renderers
            # slot display-only manual events in by date (see manual_events).
            "date_key": local_dt.strftime("%Y-%m-%d"),
            "forecast": row.get("forecast") or "",
            "previous": row.get("previous") or "",
            "actual": row.get("actual") or "",
            "actual_source": row.get("actual_source"),
            "actual_source_title": row.get("actual_source_title"),
            "released": released,
            "member_facts_line": _member_facts_line(row.get("members")) if released else None,
        }
        if released and preview_only:
            # Preview-only calendar: a released event is just "вышло" + a
            # ForexFactory link — no fact, no verdict, no reaction.
            entry.update(
                actual="", actual_source=None, actual_source_title=None, member_facts_line=None,
                verdict_emoji=None, verdict_text=None, mechanism=None, surprise=None, available=False,
                polarity=classify_event(row["event"]), pre_hint=None, expectation_lines=[],
                reaction=None, preview_lines=[], outlook=None,
            )
        elif released:
            verdict = verdict_for_event(
                row["event"], row.get("actual"), row.get("forecast"), row.get("previous"), row["currency"],
            )
            entry.update(
                verdict_emoji=verdict["emoji"],
                verdict_text=verdict["text"],
                mechanism=verdict["mechanism"],
                surprise=verdict["surprise"],
                available=verdict["available"],
                polarity=verdict["polarity"],
                pre_hint=None,
                expectation_lines=[],
            )
            if verdict["available"] and settings.CALENDAR_ACTUALS_ENABLED:
                direction = _VERDICT_EMOJI_TO_DIRECTION.get(verdict["emoji"], "NEUTRAL")
                entry["reaction"] = _reaction_for_event(row["time_utc"], direction, m15_frame, h1_frame, now_utc)
            else:
                entry["reaction"] = None
        else:
            entry.update(
                verdict_emoji=None, verdict_text=None, mechanism=None, surprise=None,
                available=False,
                pre_hint=pre_release_hint(classify_event(row["event"]), row["currency"]),
                expectation_lines=expectation_lines(
                    row.get("members") or [{
                        "event": row["event"], "forecast": row.get("forecast") or "",
                        "previous": row.get("previous") or "",
                    }],
                    row["currency"],
                ),
                reaction=None,
            )
            # 📰 previews and «🎯 Все ждут» in both modes — feed + archive +
            # already collected headlines only, no AI.
            near_news = row["stars"] == 3 and row["time_utc"] - now_utc <= PREVIEW_MAX_AHEAD
            news_lines = (
                news_preview_lines(row["event"], row["currency"], row["time_utc"], preview_news, now_utc)
                if near_news else []
            )
            entry["outlook"] = market_outlook(
                row["event"], row["currency"], row.get("forecast"), row.get("previous"), row["time_utc"],
                history_for=lambda title, cur=row["currency"]: history(cur, title),
                news_items=preview_news if near_news else None, now_utc=now_utc,
            )
            if settings.CALENDAR_ACTUALS_ENABLED:
                # Current calendar view: shown under its own pre-release lines.
                entry["news_preview_lines"] = news_lines
            else:
                # Preview-only calendar: the same lines in Telegram and on the web.
                entry["preview_lines"] = event_preview_lines(
                    row["event"], row["currency"], row.get("forecast"), row.get("previous"), row.get("members"),
                ) + news_lines
        events.append(entry)

    # A bare "⚪ зависит от тона" row with no fact adds nothing on its own —
    # in practice this only happens if a combo's statement/press-conference
    # member ends up alone in the window (its rate/main sibling fell
    # outside it), since normal combo members never surface standalone.
    events = [e for e in events if not (e["released"] and e.get("polarity") == "tone_dependent" and not e["actual"])]

    _group_simultaneous_events(events)

    feed_status = calendar_feed_status()
    feed_as_of_local = None
    if feed_status["stale"] and feed_status["as_of_utc"]:
        feed_as_of_local = datetime.fromisoformat(feed_status["as_of_utc"]).astimezone(target_tz).strftime("%H:%M")

    monday_local, sunday_local = current_week_bounds(offset_hours, now_utc)

    # ISOLATION BOUNDARY: hand-added macro events (app/manual_events.py) go
    # into their OWN key, never into "events" — every computing consumer
    # (actuals fill, "Толпа ждёт", reactions, false_breakout_risk_note →
    # ai_summary) reads "events" only. Only the three renderers
    # (_format_calendar_impact_ru, calendarImpactTextJs,
    # buildCalendarEventsWindow) merge them in, for display.
    manual_rows = manual_events_for_week(now_utc, offset_hours, monday_local, sunday_local)

    return {
        "mode": "facts" if settings.CALENDAR_ACTUALS_ENABLED else "preview",
        "events": events, "manual_events": manual_rows, "generated_at_utc": now_utc.isoformat(),
        "feed_stale": feed_status["stale"], "feed_as_of_local": feed_as_of_local,
        "feed_has_week_data": feed_has_week_data,
        "week_start_local": monday_local.strftime("%d.%m"),
        "week_end_local": sunday_local.strftime("%d.%m"),
    }


def _format_surprise_ru(surprise: dict | None) -> str | None:
    if not surprise:
        return None
    diff = surprise["diff"]
    sign = "+" if diff >= 0 else "-"
    if surprise["unit"] == "percent":
        return f"сюрприз {sign}{abs(diff):.1f} п.п."
    forecast = surprise["forecast"]
    rel = (diff / abs(forecast) * 100) if forecast else 0.0
    return f"сюрприз {sign}{abs(diff):,.0f} ({sign}{abs(rel):.1f}%)".replace(",", " ")


def _plural_events_ru(count: int) -> str:
    """Genitive case — this is always used after "для" ("для N событий"),
    which takes genitive singular for 1 ("события") and genitive PLURAL
    for everything else, including 2-4 ("двух/трёх/четырёх событий"), not
    the nominative-plural "события" that count-agreement normally uses."""
    count = int(count)
    if count % 10 == 1 and count % 100 != 11:
        word = "события"
    else:
        word = "событий"
    return f"{count} {word}"


def _format_reaction_hours_ru(hours: float) -> str:
    if hours < 1:
        return f"{round(hours * 60)}м"
    if float(hours).is_integer():
        return f"{int(hours)}ч"
    return f"{hours:g}ч"


def _format_calendar_reaction_line(reaction: dict | None, verdict_emoji: str | None = None) -> str | None:
    """`verdict_emoji` is the event's own verdict (🔴/🟢/⚪), not a property
    of the reaction itself: a ⚪ verdict feeds "NEUTRAL" as the expected
    direction into the reaction measurement (see _VERDICT_EMOJI_TO_DIRECTION),
    which CALENDAR_REACTION_LABELS calls "нейтральное ожидание" — misleading
    here, since there was never an expectation to react to in the first
    place. Override that one label to "без вердикта"."""
    if not reaction or reaction.get("status") != "ok":
        return None
    changes = " / ".join(
        f"{w['change_pct']:+.2f}% за {_format_reaction_hours_ru(w['hours'])}" for w in reaction["windows"]
    )
    if reaction.get("reaction_type") == "neutral" and verdict_emoji == "⚪":
        label = "без вердикта"
    else:
        label = CALENDAR_REACTION_LABELS.get(reaction.get("reaction_type"), "нет данных")
    line = f"📊 Реакция золота: {changes} · {label}"
    shared = reaction.get("shared_news_count", 1)
    if shared > 1:
        line += f" · общая реакция для {_plural_events_ru(shared)}"
    return line


_STAR_EMOJI = {3: "⭐⭐⭐", 2: "⭐⭐"}


def _format_countdown_ru(delta_seconds: float) -> str:
    """"через 3ч 20м" for anything under a day, "через 2 дн 16ч" (no
    minutes — not useful at that distance) beyond it."""
    total_minutes = int(delta_seconds // 60)
    hours, minutes = divmod(total_minutes, 60)
    if hours >= 24:
        days, hours = divmod(hours, 24)
        return f"через {days} дн {hours}ч"
    return f"через {hours}ч {minutes}м"


def _format_calendar_event_line(ev: dict, now_utc: datetime) -> list[str]:
    """Header + facts + this event's OWN verdict only — never the shared
    group reaction/combined-verdict trailer (see
    _format_calendar_group_trailer_lines), which must print once, after
    every member of a simultaneous-release group, not under the first one."""
    emoji = ev.get("verdict_emoji") or "⚪"
    star_prefix = _STAR_EMOJI.get(ev.get("stars"))
    header = f"{star_prefix} " if star_prefix else ""
    status = "✅" if ev["released"] else "⏳"
    header += f"{status} {emoji} {ev['title']} ({ev['country']})"
    if ev["released"]:
        header += f" — вышло {ev['date_local']} {ev['time_local']}"
    else:
        event_time = datetime.fromisoformat(ev["time_utc"])
        delta = (event_time - now_utc).total_seconds()
        header += f" — {ev['date_local']} {ev['time_local']} · {_format_countdown_ru(delta)}"

    lines = [header]
    lines.extend(_outlook_lines(ev))
    if ev["released"]:
        parts = []
        if ev["actual"]:
            fact = f"Факт {ev['actual']}"
            if ev.get("actual_source") in ("news_regex", "news_ai"):
                feed = source_feed_label(ev.get("actual_source_title"))
                fact += f" (по {feed})" if feed else " (по новостям)"
            elif ev.get("actual_source") == "manual":
                fact += " (вручную)"
            parts.append(fact)
        if ev["forecast"]:
            parts.append(f"Прогноз {ev['forecast']}")
        if ev["previous"]:
            parts.append(f"Пред. {ev['previous']}")
        surprise_text = _format_surprise_ru(ev.get("surprise"))
        if surprise_text:
            parts.append(surprise_text)
        if parts:
            lines.append("   " + " · ".join(parts))
        if ev.get("member_facts_line"):
            lines.append("   " + ev["member_facts_line"])
        if not ev["available"]:
            lines.append(f"   ⚪ {ev['verdict_text']}")
        else:
            verdict_prefix = {"🔴": "плохо для золота", "🟢": "хорошо для золота", "⚪": ev["verdict_text"]}
            text = f"   {emoji} {verdict_prefix.get(emoji, ev['verdict_text'])}"
            if ev.get("mechanism"):
                text += f": {ev['mechanism']}"
            lines.append(text)
    else:
        parts = []
        if ev["forecast"]:
            parts.append(f"Прогноз {ev['forecast']}")
        if ev["previous"]:
            parts.append(f"Пред. {ev['previous']}")
        if parts:
            lines.append("   " + " · ".join(parts))
        for expectation_line in ev.get("expectation_lines") or []:
            lines.append("   " + expectation_line)
        if ev.get("pre_hint"):
            lines.append("   " + ev["pre_hint"])
        crowd_line = format_crowd_line_ru(ev.get("crowd_sentiment"))
        if crowd_line:
            lines.append("   " + crowd_line)
        lines.extend(f"   {html.escape(line)}" for line in ev.get("news_preview_lines") or [])
    return lines


def _outlook_lines(ev: dict) -> list[str]:
    """«🎯 Все ждут» (Telegram HTML), right under an upcoming event's header."""
    outlook = ev.get("outlook")
    if not outlook:
        return []
    return [f"   <b>{html.escape(outlook['head'])}</b>"
            + (f" {html.escape(outlook['text'])}" if outlook["text"] else "")]


def _format_calendar_group_trailer_lines(group: list[dict]) -> list[str]:
    """The shared reaction (printed ONCE, not once per member) and the
    combined verdict for a simultaneous-release group, both printed AFTER
    every member's own line — never interleaved between members. The
    combined-verdict line is shown only when it adds information beyond
    what each member's own verdict already says: when all participants
    agree, repeating that single emoji is pure duplication; it's worth
    showing only when verdicts genuinely differ (or a neutral ⚪ numeric
    verdict mixes with a directional 🔴/🟢 one) -- group_verdict["emoji"]
    is already None for exactly that mixed case (see
    _group_simultaneous_events)."""
    lines: list[str] = []
    anchor = next((e for e in group if e.get("reaction")), group[0])
    reaction_line = _format_calendar_reaction_line(anchor.get("reaction"), anchor.get("verdict_emoji") or "⚪")
    if reaction_line:
        lines.append("   " + reaction_line)
    group_verdict = next((e.get("group_verdict") for e in group if e.get("group_verdict")), None)
    if group_verdict and group_verdict["emoji"] is None:
        lines.append(
            f"   📌 Общий вердикт для {_plural_events_ru(group_verdict['size'])}: ⚪ неоднозначно"
        )
    return lines


def _format_calendar_impact_ru(block: dict | None, now_utc: datetime | None = None) -> list[str]:
    if block and block.get("week_start_local") and block.get("week_end_local"):
        header = f"📅 <b>События недели</b> ({block['week_start_local']} – {block['week_end_local']})"
    else:
        header = "📅 <b>События недели</b>"
    if block and block.get("feed_stale") and block.get("feed_as_of_local"):
        header += f" (календарь от {block['feed_as_of_local']}, по Казахстану)"
    manual = (block or {}).get("manual_events") or []
    if not block or (not block.get("events") and not manual):
        if block and not block.get("feed_has_week_data", True):
            return [header, "календарь этой недели ещё не загружен"]
        return [header, "Важных событий на этой неделе нет"]
    now_utc = now_utc or datetime.now(timezone.utc)
    lines = [header]
    for kind, item in _calendar_display_items(block.get("events") or [], manual):
        if kind == "manual":
            lines.extend(_format_manual_event_lines(item))
            continue
        for member in item:
            if member.get("preview_lines") is not None:
                lines.extend(_format_preview_event_lines(member, now_utc))
            else:
                lines.extend(_format_calendar_event_line(member, now_utc))
        lines.extend(_format_calendar_group_trailer_lines(item))
    return lines


def _preview_event_head(ev: dict) -> str:
    """"12.11 18:30 ⭐⭐⭐ Core CPI m/m + CPI m/m (США)" — plain text.
    Mirrored by previewEventHeadJs in analysis.js."""
    # ❗ instead of Jarvis stars: important by ForexFactory, no gold rule of ours.
    mark = "❗" if ev.get("unknown_high") else _STAR_EMOJI.get(ev.get("stars"))
    parts = [f"{ev['date_local']} {ev['time_local']}"]
    if mark:
        parts.append(mark)
    parts.append(f"{ev['title']} ({ev['country']})")
    return " ".join(parts)


UNKNOWN_HIGH_LABEL = "важное по ForexFactory"
FOREXFACTORY_CALENDAR_URL = "https://www.forexfactory.com/calendar"
RELEASED_TEXT = "✅ вышло, факт смотри на"


def _format_preview_event_lines(ev: dict, now_utc: datetime) -> list[str]:
    """Event in the preview-only calendar (Telegram HTML). Released: one
    line with a ForexFactory link; upcoming: header + preview lines."""
    if ev["released"]:
        return [f'{html.escape(_preview_event_head(ev))} — {RELEASED_TEXT} '
                f'<a href="{FOREXFACTORY_CALENDAR_URL}">ForexFactory</a>']
    delta = (datetime.fromisoformat(ev["time_utc"]) - now_utc).total_seconds()
    head = f"<b>{html.escape(_preview_event_head(ev))}</b>"
    if ev.get("unknown_high"):
        head += f" · {UNKNOWN_HIGH_LABEL}"
    head += f" · {_format_countdown_ru(max(0.0, delta))}"
    return [head] + _outlook_lines(ev) + [f"   {html.escape(line)}" for line in ev.get("preview_lines") or []]


def _calendar_display_items(events: list[dict], manual: list[dict]) -> list[tuple[str, object]]:
    """Display order for the "События недели" block: feed events in their
    own (unchanged) order, released simultaneous releases grouped; manual
    (display-only) events go into the upcoming part by date — before the
    first upcoming feed event with a LATER date, after every feed event of
    the same date (they never push a feed event down). A manual event
    whose date is already past (`past`, "итоги подводятся") goes into the
    RELEASED part instead: after every released feed event of the same or
    an earlier date, before any later-dated or upcoming one. Mirrored by
    calendarDisplayItemsJs in app/static/js/screens/analysis.js."""
    items: list[tuple[str, object]] = []
    ordered = sorted(manual, key=lambda m: m.get("date_key") or "")
    past = [m for m in ordered if m.get("past")]
    pending = [m for m in ordered if not m.get("past")]
    i, n = 0, len(events)
    while i < n:
        ev = events[i]
        j = i
        if ev["released"]:
            while past and (past[0].get("date_key") or "") < (ev.get("date_key") or ""):
                items.append(("manual", past.pop(0)))
            while j + 1 < n and events[j + 1]["released"] and events[j + 1]["time_utc"] == ev["time_utc"]:
                j += 1
        else:
            while past:
                items.append(("manual", past.pop(0)))
            while pending and (pending[0].get("date_key") or "") < (ev.get("date_key") or ""):
                items.append(("manual", pending.pop(0)))
        items.append(("group", events[i:j + 1]))
        i = j + 1
    items.extend(("manual", m) for m in past)
    items.extend(("manual", m) for m in pending)
    return items


def _format_manual_event_lines(ev: dict) -> list[str]:
    """A display-only manual event (app/manual_events.py): stars, title and
    date — no time of day, no countdown, no forecast/previous/actual, no
    expectation, no verdict direction, no reaction, no "Толпа ждёт"."""
    star_prefix = _STAR_EMOJI.get(ev.get("stars"))
    header = f"{star_prefix} " if star_prefix else ""
    if ev.get("past"):
        header += f"⚪ {ev['title']} — {ev['date_local']} · {ev.get('status_label') or 'итоги подводятся'}"
    else:
        header += f"⏳ ⚪ {ev['title']} — {ev['date_local']}"
    lines = [header]
    if ev.get("note"):
        lines.append(f"   {ev['note']}")
    lines.append(f"   ⚪ {ev['verdict_label']}")
    return lines




def false_breakout_risk_note(calendar_block: dict | None, now_utc: datetime | None = None) -> str | None:
    """Code-only (no AI, no extra network — reads calendar_block["events"],
    already computed by build_calendar_impact_block()): one Russian
    sentence flagging elevated false-breakout risk when a high-impact
    USD/ECB/BOJ/PBOC event is less than 6 hours away. None otherwise.

    Deliberately NOT asked of the AI model: the calendar verdict/timing is
    code-computed (see app/calendar_impact.py), so the risk note is too —
    appended to the technical ai_summary rather than folded into its prompt,
    which keeps the technical-only AI call (and its tests) unaffected.
    """
    if not calendar_block or not calendar_block.get("events"):
        return None
    now_utc = now_utc or datetime.now(timezone.utc)
    upcoming = [
        ev for ev in calendar_block["events"]
        if not ev["released"] and (datetime.fromisoformat(ev["time_utc"]) - now_utc) < timedelta(hours=6)
    ]
    if not upcoming:
        return None
    nearest = min(upcoming, key=lambda ev: ev["time_utc"])
    hours_left = (datetime.fromisoformat(nearest["time_utc"]) - now_utc).total_seconds() / 3600
    return (
        f"⚠️ Менее {max(hours_left, 0):.1f}ч до выхода {nearest['title']} ({nearest['country']}) — "
        f"повышен риск ложного пробоя до публикации данных."
    )


# ---------------------------------------------------------------------------
# Main entry point
# ---------------------------------------------------------------------------


def get_premium_discount_zone(high: float, low: float, price: float) -> dict:
    """Classify the current impulse range; equilibrium is strictly within 45-55%."""
    import math
    if not all(math.isfinite(value) for value in (high, low, price)) or high <= low:
        return {"zone": "equilibrium", "percent": None, "invalid_range": True}
    percent = (price - low) / (high - low) * 100
    zone = "equilibrium" if 45 < percent < 55 else "premium" if percent >= 55 else "discount"
    return {"zone": zone, "percent": percent, "invalid_range": False}


def build_market_analysis() -> dict:
    """Main entry point used by telegram_handlers.py and the web API.

    Single-flight: the web dashboard and the Telegram bot (and, within
    the web dashboard, a double navigation click or a nav+popstate pair)
    can all trigger this concurrently. Without coalescing, N concurrent
    callers each redo the full 5-timeframe Twelve Data fetch — exactly
    what blew the 8-requests-per-minute quota in production (2 concurrent
    web requests => 10 requests instead of 5). Only the first caller
    actually runs the body; everyone else just waits for its result.
    """
    return single_flight("market_analysis:XAUUSD", _build_market_analysis_impl)


# A little slack over the AI limit for thread hand-off before the
# fallback text is used anyway.
_AI_JOIN_SLACK_SECONDS = 2.0


def _run_ai_steps(steps: dict[str, tuple]) -> dict[str, tuple[str, float, bool]]:
    """Run independent AI steps {name: (fn, *args, fallback)} in parallel.
    Returns {name: (text, seconds, timed_out)}; waits no longer than the AI
    limit (+ slack) — a step still running then gets its fallback."""
    def timed(fn, args):
        _AI_STEP_STATE.timed_out = False
        started = time.monotonic()
        text = fn(*args)
        return text, time.monotonic() - started, bool(getattr(_AI_STEP_STATE, "timed_out", False))

    limit = settings.MARKET_ANALYSIS_AI_DEADLINE_SECONDS + _AI_JOIN_SLACK_SECONDS
    pool = ThreadPoolExecutor(max_workers=max(1, len(steps)), thread_name_prefix="ai-step")
    futures = {name: pool.submit(timed, fn, args) for name, (fn, *args) in steps.items()}
    wait_futures(list(futures.values()), timeout=limit)
    pool.shutdown(wait=False)
    results = {}
    for name, future in futures.items():
        fallback = steps[name][-1]
        if future.done() and future.exception() is None:
            results[name] = future.result()
        elif future.done():
            logger.warning("market_analysis: AI step %s failed: %s - fallback text", name, future.exception())
            results[name] = (fallback, 0.0, False)
        else:
            logger.warning("market_analysis: AI step %s still running after %.0fs - fallback text", name, limit)
            results[name] = (fallback, limit, True)
    return results


_TIMINGS_LABELS = (
    ("quotes", "котировки"), ("quota_wait", "ожидание квоты"), ("ai_summary", "AI-резюме"),
    ("ai_scenarios", "AI-сценарии"), ("calendar", "календарь"), ("cot", "COT"), ("charts", "графики"),
)
AI_TIMED_OUT_NOTE = "AI-разбор не успел, показан базовый текст"


def timings_text(timings: dict) -> str:
    """"Анализ собран за 12.3 с: котировки 4.1 с (1w 0.0 · 1d 0.0 · …), …" —
    the same line for the log and the web «Подробности»."""
    parts = []
    for key, label in _TIMINGS_LABELS:
        if key not in timings:
            continue
        if key == "quotes":
            per_tf = timings["quotes"] or {}
            total = max(per_tf.values(), default=0.0)
            detail = " · ".join(f"{tf} {sec:.1f}" for tf, sec in per_tf.items())
            parts.append(f"{label} {total:.1f} с ({detail})" if detail else f"{label} {total:.1f} с")
        else:
            parts.append(f"{label} {timings[key]:.1f} с")
    line = f"Анализ собран за {timings.get('total', 0.0):.1f} с: " + ", ".join(parts)
    if timings.get("ai_timed_out"):
        line += f". {AI_TIMED_OUT_NOTE}"
    return line


def finish_timings(analysis: dict, **steps: float) -> None:
    """Add the last steps (charts) + the total to analysis["timings"], set
    the display line and log it once (INFO). The start is the moment
    build_market_analysis_async began (its private "_started_monotonic")."""
    timings = analysis.setdefault("timings", {})
    timings.update(steps)
    started = analysis.pop("_started_monotonic", None)
    if started is not None:
        timings["total"] = time.monotonic() - started
    analysis["timings_text"] = timings_text(timings)
    logger.info("market_analysis timings: %s", analysis["timings_text"])


def _build_market_analysis_impl() -> dict:
    asset = "XAUUSD"
    cfg = get_asset(asset)
    started = time.monotonic()
    timings: dict = {}

    raw = _fetch_all_timeframes(asset, timings)
    weekly, weekly_source = raw["Weekly"]
    daily, daily_source = raw["Daily"]
    h4, h4_source = raw["4H"]
    h1, h1_source = raw["1H"]
    m15, m15_source = raw["15M"]

    # Weekend/closed-market filter FIRST, before anything (including the
    # "current price" cascade below) reads these frames — a still-forming
    # candle is a valid quote on a trading day, but a candle a feed keeps
    # emitting through Friday 17:00-Sunday 17:00 America/New_York isn't
    # real price action at all (see _drop_closed_market_candles).
    weekly_w = _drop_closed_market_candles(weekly, "1w")
    # Daily: a boundary-crossing Sunday fragment survives the drop (its
    # span isn't FULLY closed) but must never stand alone as its own
    # "trading day" -- merge it into Monday instead of discarding it.
    daily_w = _merge_sunday_fragment_into_next_bar(_drop_closed_market_candles(daily, "1d"))
    h4_w = _drop_closed_market_candles(h4, "4h")
    h1_w = _drop_closed_market_candles(h1, "1h")
    m15_w = _drop_closed_market_candles(m15, "15m")

    # Current price always comes from the freshest WEEKEND-FILTERED candle
    # — a still-forming candle is a perfectly valid price quote on a
    # trading day, but a weekend filler row never is. The SAME candle's
    # timestamp is kept alongside it (item: single current price) so the
    # report can show exactly which candle the price (and every distance
    # computed from it) is as of.
    if not m15_w.empty:
        current_price, price_time = float(m15_w["Close"].iloc[-1]), m15_w.index[-1]
    elif not h1_w.empty:
        current_price, price_time = float(h1_w["Close"].iloc[-1]), h1_w.index[-1]
    elif not h4_w.empty:
        current_price, price_time = float(h4_w["Close"].iloc[-1]), h4_w.index[-1]
    elif not daily_w.empty:
        current_price, price_time = float(daily_w["Close"].iloc[-1]), daily_w.index[-1]
    elif not weekly_w.empty:
        current_price, price_time = float(weekly_w["Close"].iloc[-1]), weekly_w.index[-1]
    else:
        current_price, price_time = 0.0, None

    offset_hours = settings.USER_TIMEZONE_OFFSET_HOURS
    price_time_utc = None
    if price_time is not None:
        price_time_utc = pd.Timestamp(price_time)
        price_time_utc = (
            price_time_utc.tz_localize("UTC") if price_time_utc.tzinfo is None
            else price_time_utc.tz_convert("UTC")
        )
        local_dt = price_time_utc.tz_convert(timezone(timedelta(hours=offset_hours)))
        price_time_str = f"{local_dt.strftime('%d.%m %H:%M')} (GMT+{offset_hours})"
    else:
        price_time_str = "—"

    market_closed_banner = _market_closed_banner(
        pd.Timestamp.now(tz="UTC"), current_price, price_time_utc, offset_hours,
    )

    weekly_c = _closed_candles(weekly_w, "1w")
    daily_c = _closed_candles(daily_w, "1d")
    h4_c = _closed_candles(h4_w, "4h")
    h1_c = _closed_candles(h1_w, "1h")
    m15_c = _closed_candles(m15_w, "15m")

    # --- per-timeframe structure + recency ---
    tf_frames = {"Weekly": weekly_c, "Daily": daily_c, "4H": h4_c, "1H": h1_c, "15M": m15_c}
    structures: dict[str, str] = {}
    recency: dict[str, int] = {}
    for tf_name, tf_df in tf_frames.items():
        label, ago = _detect_structure_with_recency(tf_df)
        structures[tf_name] = label
        recency[tf_name] = ago

    agree_count, total_tf, overall_bias, alignment_desc = _alignment_score(structures)
    alignment_text = f"{agree_count}/{total_tf} {overall_bias.capitalize()} — {alignment_desc}"

    # --- swing levels / liquidity ---
    swing_source = h1_c if not h1_c.empty else h4_c
    swing_df = _find_swing_points(swing_source, left=3, right=3)
    resistances = _levels_near_price(swing_df, current_price, n=2, direction="resistance")
    supports = _levels_near_price(swing_df, current_price, n=2, direction="support")
    buy_liq, sell_liq = _find_liquidity(swing_df, current_price)

    # --- order blocks + FVG ---
    ob_source = h4_c if not h4_c.empty else h1_c
    bull_ob, bear_ob = _find_order_blocks(ob_source)
    bull_fvg, bear_fvg = _find_fvg(ob_source)

    # --- premium / discount ---
    pd_source_tf = "1H" if not h1_c.empty else "4H"
    pd_source = h1_c if not h1_c.empty else h4_c
    high, low = _find_impulse_leg_range(pd_source, current_price, lookback=100)
    zone = get_premium_discount_zone(high, low, current_price)
    premium_discount = {"equilibrium": "Equilibrium", "premium": "Premium Zone", "discount": "Discount Zone"}[zone["zone"]]

    # --- momentum + divergence ---
    momentum_source = h1_c if not h1_c.empty else h4_c
    momentum_label, rsi_value = _momentum_label(momentum_source)
    divergence_text = _detect_divergence(momentum_source)

    # --- confluence ---
    confluence_text = _find_confluence(bull_ob, bear_ob, bull_fvg, bear_fvg, current_price)

    # --- verdict ---
    verdict_label, verdict_reason = _build_verdict(
        agree_count, overall_bias, confluence_text, divergence_text,
        premium_discount, momentum_label, total_tf=total_tf,
    )

    # --- zones & scenarios ---
    zones_data = _build_zones(
        {"Weekly": weekly_c, "Daily": daily_c, "4H": h4_c},
        current_price, bull_ob, bear_ob, bull_fvg, bear_fvg, overall_bias,
    )
    scenarios = _build_scenarios(
        zones_data["zones"], zones_data["reversal_zones"],
        overall_bias, structures, agree_count, total_tf, current_price, zones_data["atr"],
    )

    news_text = _news_risk_block()

    data_source = (
        m15_source if not m15.empty else
        h1_source if not h1.empty else
        h4_source if not h4.empty else
        daily_source if not daily.empty else
        weekly_source if not weekly.empty else
        "unknown"
    )
    ai_payload = {
        # Keys (not just values) are Russian too, except the SMC/ICT
        # terms the prompt explicitly allows in English (OB, FVG,
        # confluence, premium/discount) — a plain descriptive English
        # key like "alignment" has no SMC exemption and the model WILL
        # echo it verbatim into otherwise-Russian prose.
        "цена": round(current_price, 2),
        "структуры_по_тф": {
            tf: f"{_structure_label_ru(structures[tf])} ({_recency_ru(recency[tf])})" for tf in structures
        },
        "согласованность ТФ": _alignment_text_ru(alignment_text),
        "premium_discount": _PREMIUM_DISCOUNT_RU.get(premium_discount, premium_discount),
        "импульс": _MOMENTUM_RU.get(momentum_label, momentum_label),
        "дивергенция": _divergence_label_ru(divergence_text) if divergence_text else "дивергенция не обнаружена",
        "confluence": confluence_text or "confluence не обнаружен",
        # "position" is computed by code — "выше цены"/"ниже цены"/"цена
        # внутри" — so the model never has to (and can't get backwards).
        "bullish_ob": _ob_fvg_for_ai(bull_ob, current_price),
        "bearish_ob": _ob_fvg_for_ai(bear_ob, current_price),
        "bullish_fvg": _ob_fvg_for_ai(bull_fvg, current_price),
        "bearish_fvg": _ob_fvg_for_ai(bear_fvg, current_price),
        # Keyed in Russian (not "buy_liquidity"/"sell_liquidity") so the
        # model has no "buy"/"sell" words in the prompt to pick up and
        # echo back as if they were a trading instruction.
        "ликвидность сверху": buy_liq,
        "ликвидность снизу": sell_liq,
        "вердикт": _verdict_label_ru(verdict_label),
        "источник_данных": data_source,
        # Without these the model never sees the zones/scenarios at all —
        # it can only restate structure/momentum/confluence and stays
        # silent about the actual nearby levels (follow-up item 1).
        "зоны": _nearest_zones_for_ai(zones_data["zones"], current_price, zones_data["atr"]),
        "сценарии": _scenarios_for_ai(scenarios),
    }
    fallback_summary = (
        "Недостаточно данных для развёрнутого технического заключения — "
        "ориентируйтесь на структуру и confluence-зоны выше."
    )
    scenarios_payload = _scenarios_ai_payload(
        scenarios, zones_data["zones"], zones_data["vulnerable_zones"], zones_data["reversal_zones"], current_price,
    )
    fallback_scenarios_summary = _main_scenario_summary_ru(scenarios)
    # The summary and the scenarios line are independent -> in parallel.
    ai_steps: dict[str, tuple] = {"ai_summary": (_ai_summarize, ai_payload, fallback_summary)}
    if scenarios:
        ai_steps["ai_scenarios"] = (
            _ai_describe_scenarios, scenarios_payload, current_price, fallback_scenarios_summary,
        )
    ai_results = _run_ai_steps(ai_steps)
    ai_summary = ai_results["ai_summary"][0]
    scenarios_ai_summary = ai_results["ai_scenarios"][0] if scenarios else fallback_scenarios_summary
    for step, (_, seconds, _) in ai_results.items():
        timings[step] = seconds
    timings["ai_timed_out"] = any(timed_out for _, _, timed_out in ai_results.values())
    timings["total"] = time.monotonic() - started

    return {
        "asset": asset,
        "emoji": cfg["emoji"] if cfg else "🥇",
        "name": cfg["name"] if cfg else "Gold",
        "price": round(current_price, 2),
        "price_time_utc": price_time_str,
        "market_closed_banner": market_closed_banner,
        "verdict_label": verdict_label,
        "verdict_reason": verdict_reason,
        "structures": structures,
        "recency": recency,
        "alignment_text": alignment_text,
        "buy_liquidity": buy_liq,
        "sell_liquidity": sell_liq,
        "bullish_ob": bull_ob,
        "bearish_ob": bear_ob,
        "bullish_fvg": bull_fvg,
        "bearish_fvg": bear_fvg,
        "confluence_text": confluence_text,
        "premium_discount": premium_discount,
        "premium_discount_source_tf": pd_source_tf,
        "momentum_label": momentum_label,
        "divergence_text": divergence_text,
        "data_source": data_source,
        "news_risk": news_text,
        "ai_summary": ai_summary,
        # --- new keys (Zones & Scenarios) ---
        "zones": zones_data["zones"],
        "vulnerable_zones": zones_data["vulnerable_zones"],
        "reversal_zones": zones_data["reversal_zones"],
        "atr": zones_data["atr"],
        "scenarios": scenarios,
        "scenarios_ai_summary": scenarios_ai_summary,
        # Per-step seconds; app/async_helpers.py and app/api/service.py add
        # calendar/COT/charts and the total (finish_timings).
        "timings": timings,
        "timings_text": timings_text(timings),
        # --- internal only: raw OHLC for chart rendering, reused by
        # generate_market_analysis_chart() so it never re-downloads data.
        # MUST be stripped before the dict is serialized to JSON (see
        # app/api/service.py:get_market_analysis_service).
        "_charts_data": {
            "4h_df": h4 if not h4.empty else h1,
            "4h_label": "4H" if not h4.empty else "1H",
            "daily_df": daily,
            # Reused by build_market_analysis_async() (app/async_helpers.py)
            # to measure gold's reaction to calendar events on the SAME
            # candles already fetched here — zero extra Twelve Data calls.
            "m15_df": m15,
            "h1_df": h1,
        },
    }


_PREMIUM_DISCOUNT_RU = {"Discount Zone": "дисконт", "Premium Zone": "премиум", "Equilibrium": "равновесие"}
_MOMENTUM_RU = {
    "Strong Bullish": "бычий (сильный)",
    "Weak Bullish": "бычий (слабый)",
    "Strong Bearish": "медвежий (сильный)",
    "Weak Bearish": "медвежий (слабый)",
    "Neutral": "нейтральный",
}


def _divergence_label_ru(text: str) -> str:
    labels = []
    if "Bearish" in text:
        labels.append("медвежья")
    if "Bullish" in text:
        labels.append("бычья")
    return "дивергенция (" + "/".join(labels) + ")" if labels else "дивергенция"


_VERDICT_LABEL_RU = {
    "✅ Conditions Favorable": "✅ Условия благоприятны",
    "⚠️ Favorable Bias, Wait for Confirmation": "⚠️ Смещение благоприятно, ждём подтверждения",
    "⏳ Better to Wait": "⏳ Лучше подождать",
}


def _verdict_label_ru(label: str) -> str:
    return _VERDICT_LABEL_RU.get(label, label)


_ALIGNMENT_BIAS_RU = {"Neutral": "нейтрально", "Bullish": "бычье", "Bearish": "медвежье"}
_ALIGNMENT_DESC_RU = {
    "strong agreement": "сильное согласие",
    "mixed, transitional phase": "смешанная, переходная фаза",
    "weak / divergent": "слабое / разнонаправленное",
}


def _alignment_text_ru(text: str) -> str:
    """Display-only translation of alignment_text's bias word AND
    description phrase ("3/5 Bullish — strong agreement" -> "3/5 бычье —
    сильное согласие"); agree_count/total_tf pass through unchanged."""
    for en, ru in _ALIGNMENT_BIAS_RU.items():
        text = text.replace(en, ru)
    for en, ru in _ALIGNMENT_DESC_RU.items():
        text = text.replace(en, ru)
    return text


def _alignment_breakdown_suffix_ru(structures: dict[str, str], overall_bias: str) -> str:
    """"(N из них без подтверждения EMA)" when some of the AGREEING
    timeframes are a "Pullback" variant (swing bias matches the overall
    direction, but EMA20/50 doesn't confirm it) rather than a clean
    "Trend". The agreement count itself already includes pullbacks (see
    _structure_bias) — this only DISCLOSES how many of them are
    pullbacks, so "3/5 медвежье" doesn't read as stronger than it is."""
    if overall_bias not in ("bullish", "bearish"):
        return ""
    pullback_label = "Bullish Pullback" if overall_bias == "bullish" else "Bearish Pullback"
    n = sum(1 for lbl in structures.values() if lbl == pullback_label)
    if n == 0:
        return ""
    return f" ({n} из них без подтверждения EMA)"


def _news_risk_ru(text: str) -> str:
    return "Важных новостей нет" if text == "No High Impact News" else text


def _context_line_ru(ma: dict) -> str:
    """Display-only (item: simplification) — collapses Premium/Discount,
    Momentum, Confluence and Divergence into one line under the Verdict,
    instead of four separate blocks. Pure formatting; none of the
    underlying computed values change.

    Premium/discount is labelled with its source timeframe ("1H"/"4H",
    see premium_discount_source_tf) so it's never read as being based on
    the same Weekly/Daily/4H zone-clustering range the "боковик" scenario
    uses — they're deliberately independent constructs and can disagree."""
    pd_ru = _PREMIUM_DISCOUNT_RU.get(ma["premium_discount"], ma["premium_discount"])
    pd_source_tf = ma.get("premium_discount_source_tf")
    if pd_source_tf:
        pd_ru = f"{pd_ru} ({pd_source_tf}, от последнего импульса)"
    momentum_ru = _MOMENTUM_RU.get(ma["momentum_label"], ma["momentum_label"])
    confluence_ru = "есть" if ma["confluence_text"] else "нет"
    line = f"📊 Контекст: {pd_ru} · импульс {momentum_ru} · confluence {confluence_ru}"
    if ma["divergence_text"]:
        line += f" · {_divergence_label_ru(ma['divergence_text'])}"
    return line


def _format_core_report(ma: dict) -> str:
    source_label = {
        "twelvedata": "🛰 Источник: Twelve Data (реальные котировки)",
        "yfinance": "⚠️ Источник: Yahoo Finance (фьючерсы GC=F, НЕ брокерские цены)",
        "unknown": "⚠️ Источник данных недоступен",
    }.get(ma.get("data_source", "unknown"), "⚠️ Источник данных неизвестен")

    lines = [
        "═══════════════════════════════",
        "        🔍 <b>Анализ рынка</b>",
        "═══════════════════════════════",
        source_label,
    ]
    # One line, never two: while the market is closed, "Рынок закрыт"
    # REPLACES the normal price line (it already states the last real
    # candle's own price/time) instead of sitting alongside it.
    if ma.get("market_closed_banner"):
        lines.append(ma["market_closed_banner"])
    else:
        lines.append(f"💲 Цена: {ma.get('price', 0.0):.2f} · {ma.get('price_time_utc', '—')}")
    lines += [
        "",
        "🎯 <b>Вердикт</b>",
        f"{_verdict_label_ru(ma['verdict_label'])} — {ma['verdict_reason']}",
        _context_line_ru(ma),
        "",
        "────────────────────────",
        "📈 <b>Структура рынка</b>",
    ]
    for tf in ("Weekly", "Daily", "4H", "1H", "15M"):
        label = ma["structures"].get(tf, "Range")
        ago = ma["recency"].get(tf, 0)
        lines.append(f"{_tf_label_ru(tf)}: {_structure_label_ru(label)} ({_recency_ru(ago)})")
    _, _, _overall_bias_for_breakdown, _ = _alignment_score(ma["structures"])
    breakdown_suffix = _alignment_breakdown_suffix_ru(ma["structures"], _overall_bias_for_breakdown)
    lines += [
        "",
        f"Согласованность ТФ: {_alignment_text_ru(ma['alignment_text'])}{breakdown_suffix}",
        "────────────────────────",
    ]
    if "calendar_impact" in ma:
        lines.extend(_format_calendar_impact_ru(ma.get("calendar_impact")))
        cot_line = format_cot_line_ru(ma.get("cot_summary"))
        if cot_line:
            lines.append(cot_line)
    else:
        # Fallback for callers that still pass a bare build_market_analysis()
        # dict without the async calendar/COT enrichment.
        lines.append("⚠ <b>Новостной риск</b>")
        for nl in (ma["news_risk"] or "").split("\n"):
            lines.append(_news_risk_ru(nl))
    lines += [
        "────────────────────────",
        "🧠 <b>AI-резюме</b>",
        ma["ai_summary"],
    ]
    return "\n".join(lines)


_DISCLAIMER = "⚠️ Эвристический структурный анализ, не торговый сигнал."


_STRENGTH_ICON = {"сильная": "🟢", "средняя": "🟡", "слабая": "⚪"}


def _zone_key(z: dict) -> tuple[float, float]:
    return (round(z["low"], 2), round(z["high"], 2))


def _zone_near_edge(z: dict, current_price: float) -> float:
    """The edge of the zone closest to current price — the HIGH for a
    zone below price, the LOW for a zone above it. Distance must be
    measured from here, not from the zone's midpoint (item 2): the
    midpoint overstates how far price actually has to travel."""
    return z["low"] if z["mid"] >= current_price else z["high"]


def _zone_distance(z: dict, current_price: float) -> float:
    return _zone_near_edge(z, current_price) - current_price


def _format_distance_segment(delta: float, current_price: float, atr: float | None, inside: bool = False) -> str:
    """$/% distance segment. "📍 цена в зоне" when price is literally
    inside the zone's [low, high] range; "📍 цена у зоны" when price is
    outside but within 0.3xATR(D1) of the near edge — a $/% figure that
    small is noise, not a useful distance. Percentages under 0.1% get 2
    decimal places instead of 1, so they don't all collapse to a
    meaningless "0.0%"."""
    if inside:
        return "📍 цена в зоне"
    at_zone_threshold = 0.3 * atr if atr else current_price * 0.0008
    if abs(delta) < at_zone_threshold:
        return "📍 цена у зоны"
    pct = (delta / current_price * 100) if current_price else 0.0
    sign = "+" if delta >= 0 else "-"
    pct_str = f"{sign}{abs(pct):.2f}%" if abs(pct) < 0.1 else f"{sign}{abs(pct):.1f}%"
    return f"{sign}${abs(delta):.1f} ({pct_str})"


def _format_zone_line(
    z: dict, current_price: float, is_reversal: bool, tags: list[str] | None = None, atr: float | None = None,
) -> str:
    """One line per zone (item 9): strength icon, range, timeframe, touch
    count (correct Russian plural), flip tag, OB/FVG/liquidity tags (if
    they fall inside/near this zone), distance from price in $/% measured
    from the near edge (item 2). Reversal zones get an inline 🔄 instead
    of a separate section (item 8)."""
    icon = _STRENGTH_ICON.get(z["strength"], "⚪")
    parts = [f"{icon} {z['low']:.2f}–{z['high']:.2f}", _tf_label_ru(z["timeframe"]), _touches_ru(z["touches"])]
    tf_confirmations = z.get("tf_confirmations", 1)
    if tf_confirmations >= 2:
        parts.append(f"{tf_confirmations} ТФ")
    if z.get("retested"):
        parts.append("flip")
    if tags:
        parts.extend(tags)

    delta = _zone_distance(z, current_price)
    inside = z["low"] <= current_price <= z["high"]
    parts.append(_format_distance_segment(delta, current_price, atr, inside=inside))

    line = "• " + " · ".join(parts)
    if is_reversal:
        line += " 🔄"
    return line


def _format_extra_line(item: dict, current_price: float, atr: float | None = None) -> str:
    """One line for an OB/FVG/liquidity level that didn't land inside or
    near any real zone — shown standalone, same shape as a zone line, so
    it sorts and reads consistently alongside them."""
    rng = f"{item['low']:.2f}" if item["low"] == item["high"] else f"{item['low']:.2f}–{item['high']:.2f}"
    parts = [f"{item['icon']} {item['label']} {rng}"]
    if item.get("timeframe"):
        parts.append(_tf_label_ru(item["timeframe"]))

    delta = _zone_distance(item, current_price)
    inside = item["low"] <= current_price <= item["high"]
    parts.append(_format_distance_segment(delta, current_price, atr, inside=inside))
    return "• " + " · ".join(parts)


def _range_near_zone(zone: dict, rng: str | None, atr: float | None) -> bool:
    r = _parse_range(rng)
    if not r:
        return False
    lo, hi = min(r), max(r)
    pad = 0.3 * atr if atr else 0.0
    return not (zone["high"] + pad < lo or zone["low"] - pad > hi)


def _point_near_zone(zone: dict, point: float | None, atr: float | None) -> bool:
    if point is None:
        return False
    pad = 0.3 * atr if atr else 0.0
    return zone["low"] - pad <= point <= zone["high"] + pad


def _match_ob_fvg_liquidity(
    zones: list[dict], ma: dict, atr: float | None,
) -> tuple[dict[tuple[float, float], list[str]], list[dict]]:
    """Tags OB/FVG/liquidity onto any zone they fall inside or within
    0.3xATR of; whatever doesn't match any zone becomes a standalone
    display item instead. Pure display-side matching — doesn't touch any
    computed value, just decides how to render levels that already exist
    in `ma`."""
    tag_map: dict[tuple[float, float], list[str]] = {}
    extra_items: list[dict] = []

    def _add_tag(zone: dict, tag: str) -> None:
        bucket = tag_map.setdefault(_zone_key(zone), [])
        if tag not in bucket:
            bucket.append(tag)

    def _match_range(rng: str | None, icon: str, inline_label: str, extra_label: str, tf_label: str) -> None:
        r = _parse_range(rng)
        if not r:
            return
        lo, hi = min(r), max(r)
        matched = False
        for z in zones:
            if _range_near_zone(z, rng, atr):
                _add_tag(z, f"{icon}{inline_label}")
                matched = True
        if not matched:
            extra_items.append({
                "low": lo, "high": hi, "mid": (lo + hi) / 2,
                "icon": icon, "label": extra_label, "timeframe": tf_label,
            })

    def _match_point(point_str: str | None, icon: str, inline_label: str, extra_label: str, tf_label: str) -> None:
        if not point_str or point_str == "—":
            return
        try:
            point = float(point_str)
        except ValueError:
            return
        matched = False
        for z in zones:
            if _point_near_zone(z, point, atr):
                _add_tag(z, f"{icon}{inline_label}")
                matched = True
        if not matched:
            extra_items.append({
                "low": point, "high": point, "mid": point,
                "icon": icon, "label": extra_label, "timeframe": tf_label,
            })

    _match_range(ma.get("bullish_ob"), "🏦", "OB", "OB", "4H")
    _match_range(ma.get("bearish_ob"), "🏦", "OB", "OB", "4H")
    _match_range(ma.get("bullish_fvg"), "⚡", "FVG", "FVG", "4H")
    _match_range(ma.get("bearish_fvg"), "⚡", "FVG", "FVG", "4H")
    _match_point(ma.get("buy_liquidity"), "💧", "ликвидность", "Ликвидность", "1H")
    _match_point(ma.get("sell_liquidity"), "💧", "ликвидность", "Ликвидность", "1H")

    return tag_map, extra_items


def _fmt_target(v: float | None, by_atr: bool = False) -> str:
    if not isinstance(v, (int, float)):
        return "следующая цель не определена"
    return f"{v:.2f} (по ATR)" if by_atr else f"{v:.2f}"


def _format_scenario_line(s: dict) -> str:
    header = f"• {s['name']} — {s['probability']}%"
    body = [f"   Триггер: {s['trigger']}"]
    if s["bias"] == "range":
        # No "targets" for a range scenario (item 2) — only its boundaries,
        # and the current price is never shown as if it were a target.
        body.append(f"   Границы: {s['range_low']:.2f}–{s['range_high']:.2f}")
        body.append(
            f"   Отмена сценария: закрытие ниже {s['range_low']:.2f} "
            f"или выше {s['range_high']:.2f}"
        )
    else:
        t1 = _fmt_target(s["target1"], s.get("target1_by_atr", False))
        t2 = _fmt_target(s["target2"], s.get("target2_by_atr", False))
        body.append(f"   Цель 1: {t1} | Цель 2: {t2}")
        inv = s["invalidation"]
        inv_str = f"{inv:.2f}" if isinstance(inv, (int, float)) else str(inv)
        body.append(f"   Отмена сценария: {inv_str}")
    return "\n".join([header] + body)


def _format_zones_scenarios_block(ma: dict) -> str:
    zones = ma.get("zones") or []
    scenarios = ma.get("scenarios") or []
    if not zones and not scenarios:
        return ""

    current_price = ma.get("price", 0.0)
    atr = ma.get("atr")
    reversal_keys = {_zone_key(z) for z in (ma.get("reversal_zones") or [])}
    vulnerable_keys = {_zone_key(z) for z in (ma.get("vulnerable_zones") or [])}

    lines = ["────────────────────────", "🗺 <b>Зоны и сценарии</b>", ""]

    # Only show zones within 5xATR(D1) of price (item 3) — a handful of
    # nearby levels beats a wall of distant, practically-irrelevant ones.
    max_list_dist = 5 * atr if atr else current_price * 0.05
    nearby = [z for z in zones if abs(_zone_distance(z, current_price)) <= max_list_dist]

    # OB/FVG/liquidity that land inside/near a zone become inline tags on
    # it; whatever doesn't match becomes its own line, pooled with the
    # zones for sorting + the same 4/side cap and distance filter.
    tag_map, extra_items = _match_ob_fvg_liquidity(nearby, ma, atr)
    extra_items = [e for e in extra_items if abs(_zone_distance(e, current_price)) <= max_list_dist]

    pool = [("zone", z) for z in nearby] + [("extra", e) for e in extra_items]

    # Split above/below current price (item 10), nearest-edge first, max 4/side.
    above = sorted(
        (item for item in pool if item[1]["mid"] > current_price),
        key=lambda item: abs(_zone_distance(item[1], current_price)),
    )[:4]
    below = sorted(
        (item for item in pool if item[1]["mid"] < current_price),
        key=lambda item: abs(_zone_distance(item[1], current_price)),
    )[:4]

    def _render(kind: str, item: dict) -> str:
        if kind == "zone":
            tags = list(tag_map.get(_zone_key(item)) or [])
            # Inline "⚠️уязвимая" tag instead of a separate section (item 3).
            if _zone_key(item) in vulnerable_keys:
                tags.append("⚠️уязвимая")
            return _format_zone_line(item, current_price, _zone_key(item) in reversal_keys, tags, atr)
        return _format_extra_line(item, current_price, atr)

    if above:
        lines.append("📍 <b>Сопротивление выше</b>")
        for kind, item in above:
            lines.append(_render(kind, item))

    if below:
        lines += ["", "📍 <b>Поддержка ниже</b>"]
        for kind, item in below:
            lines.append(_render(kind, item))

    if scenarios:
        lines += ["", "🎭 <b>Сценарии</b> (оценка веса сценария, не статистическая вероятность)"]
        for s in scenarios:
            lines.append(_format_scenario_line(s))
        lines += ["", f"🧠 {ma.get('scenarios_ai_summary', '')}"]

    return "\n".join(lines)


def format_market_analysis(ma: dict) -> str:
    """
    Render the analysis dict into the Telegram message format.

    If the core report + Zones & Scenarios block together fit within the
    Telegram length limit, they're returned as one string. Otherwise the
    Zones & Scenarios block is appended after `_TG_SPLIT_MARKER` so the
    caller (app/bot/handlers/market.py) can send it as a SECOND message
    instead of truncating it away — the AI Technical Summary always lives
    in the first (core) part, so it's never lost either way.
    """
    core = _format_core_report(ma)
    zones_block = _format_zones_scenarios_block(ma)
    if not zones_block:
        return _truncate(core + "\n\n" + _DISCLAIMER, _TG_MESSAGE_LIMIT)

    zones_block_with_disclaimer = zones_block + "\n\n" + _DISCLAIMER
    combined = core + "\n" + zones_block_with_disclaimer
    if len(combined) <= _TG_MESSAGE_LIMIT:
        return combined

    return (
        _truncate(core, _TG_MESSAGE_LIMIT)
        + _TG_SPLIT_MARKER
        + _truncate(zones_block_with_disclaimer, _TG_MESSAGE_LIMIT)
    )


# ---------------------------------------------------------------------------
# Chart rendering (4H/1H-fallback + Daily), reusing the OHLC already
# fetched by build_market_analysis() — never re-downloads data. Drawn with
# plain matplotlib (not mplfinance) so zones/OB/FVG rectangles and
# right-edge labels can be placed precisely; colors are chosen to stay
# legible against both light and dark Telegram/web themes (white chart
# background, saturated candle/zone colors, dark-grey text/axes).
# ---------------------------------------------------------------------------

_CHART_BULL_COLOR = "#16a34a"
_CHART_BEAR_COLOR = "#dc2626"
_CHART_ZONE_COLORS = {"resistance": "#dc2626", "support": "#16a34a", "mixed": "#d97706"}
_CHART_REVERSAL_COLOR = "#7c3aed"
_CHART_ZONE_ALPHA = {"сильная": 0.24, "средняя": 0.14, "слабая": 0.07}
_CHART_OB_BULL_COLOR = "#2563eb"
_CHART_OB_BEAR_COLOR = "#be123c"
_CHART_FVG_BULL_COLOR = "#ca8a04"
_CHART_FVG_BEAR_COLOR = "#9333ea"
_CHART_EMA_SPANS = (
    (50, "#2563eb", "EMA50"),
    (200, "#9333ea", "EMA200"),
)
_CHART_SOURCE_LABELS = {"twelvedata": "Twelve Data", "yfinance": "Yahoo Finance (GC=F)"}


def _chart_order_blocks(df: pd.DataFrame, left: int = 3, right: int = 3, impulse_window: int = 10) -> list[dict]:
    """Every UNMITIGATED order block visible in `df`, with the candle
    INDEX it formed at (so it can be drawn from that candle to the right
    edge) — unlike `_find_order_blocks`, which only returns price-range
    strings for the single nearest-to-price OB of each kind."""
    if df is None or len(df) < left + right + 5:
        return []
    data = df.reset_index(drop=True)
    swing = _find_swing_points(data, left=left, right=right)
    swing_highs = swing[swing["is_swing_high"]]
    swing_lows = swing[swing["is_swing_low"]]

    boxes: list[dict] = []
    for kind, swing_rows, col in (("bullish", swing_highs, "High"), ("bearish", swing_lows, "Low")):
        candidates = _collect_order_block_candidates(
            data, swing_rows.index.tolist(), swing_rows[col], kind, impulse_window,
        )
        for ob in candidates:
            if not _ob_mitigated(ob, data, kind):
                lo, hi, idx, _break_idx = ob
                boxes.append({"low": lo, "high": hi, "idx": idx, "kind": kind})
    return boxes


def _chart_fvg(df: pd.DataFrame) -> list[dict]:
    """Every UNFILLED FVG visible in `df`, with the candle INDEX it formed
    at (the middle/impulse candle of the 3-candle pattern)."""
    if df is None or len(df) < 10:
        return []
    data = df.reset_index(drop=True)
    n = len(data)
    boxes: list[dict] = []
    for i in range(1, n - 1):
        prev_high = float(data["High"].iloc[i - 1])
        prev_low = float(data["Low"].iloc[i - 1])
        next_high = float(data["High"].iloc[i + 1])
        next_low = float(data["Low"].iloc[i + 1])

        if prev_high < next_low:
            gap_low, gap_high = prev_high, next_low
            later = data.iloc[i + 2 :]
            if not (later["Low"] <= gap_high).any():
                boxes.append({"low": gap_low, "high": gap_high, "idx": i, "kind": "bullish"})

        if prev_low > next_high:
            gap_low, gap_high = next_high, prev_low
            later = data.iloc[i + 2 :]
            if not (later["High"] >= gap_low).any():
                boxes.append({"low": gap_low, "high": gap_high, "idx": i, "kind": "bearish"})
    return boxes


def _cap_boxes_near_price(boxes: list[dict], current_price: float, max_per_kind: int = 2) -> list[dict]:
    """
    Keep only the `max_per_kind` OB/FVG boxes of each kind NEAREST to the
    current price. Without this, a long one-directional trend leaves dozens
    of never-mitigated boxes (every minor pullback candle qualifies) that
    each span candle-to-chart-end — the chart becomes an unreadable wall of
    overlapping stripes.
    """
    by_kind: dict[str, list[dict]] = {}
    for b in boxes:
        by_kind.setdefault(b["kind"], []).append(b)
    capped: list[dict] = []
    for items in by_kind.values():
        items.sort(key=lambda b: abs((b["low"] + b["high"]) / 2 - current_price))
        capped.extend(items[:max_per_kind])
    return capped


def _draw_candles(ax, df: pd.DataFrame) -> None:
    opens = df["Open"].values
    highs = df["High"].values
    lows = df["Low"].values
    closes = df["Close"].values
    n = len(df)
    width = 0.6

    for i in range(n):
        up = closes[i] >= opens[i]
        color = _CHART_BULL_COLOR if up else _CHART_BEAR_COLOR
        ax.add_line(Line2D([i, i], [lows[i], highs[i]], color=color, linewidth=0.9, zorder=3))
        lo_body, hi_body = min(opens[i], closes[i]), max(opens[i], closes[i])
        height = hi_body - lo_body
        if height <= 0:
            height = max((highs[i] - lows[i]) * 0.02, 1e-6)
        ax.add_patch(Rectangle(
            (i - width / 2, lo_body), width, height,
            facecolor=color, edgecolor=color, linewidth=0.4, zorder=4,
        ))
    ax.set_xlim(-1, n)


def _zone_overlaps_range(zone: dict, y_lo: float, y_hi: float) -> bool:
    return zone["high"] >= y_lo and zone["low"] <= y_hi


def _draw_zones(ax, zones: list[dict], vulnerable_keys: set, reversal_keys: set, y_lo: float, y_hi: float) -> list[tuple[float, str, str]]:
    labels: list[tuple[float, str, str]] = []
    for z in zones:
        if not _zone_overlaps_range(z, y_lo, y_hi):
            continue
        key = (round(z["low"], 2), round(z["high"], 2))
        is_reversal = key in reversal_keys
        is_vulnerable = key in vulnerable_keys
        color = _CHART_REVERSAL_COLOR if is_reversal else _CHART_ZONE_COLORS.get(z["type"], "#2563eb")
        alpha = _CHART_ZONE_ALPHA.get(z["strength"], 0.1)
        ax.axhspan(
            z["low"], z["high"], facecolor=color, alpha=alpha, zorder=1,
            edgecolor=color, linewidth=1.0,
            linestyle="dashed" if is_vulnerable else "solid",
        )
        tag = " [vulnerable]" if is_vulnerable else " [reversal]" if is_reversal else ""
        labels.append((
            z["low"] + (z["high"] - z["low"]) / 2,
            f"{z['low']:.1f}-{z['high']:.1f} {z['strength']}{tag}",
            color,
        ))
    return labels


def _draw_boxes(ax, boxes: list[dict], n: int, bull_color: str, bear_color: str, alpha: float = 0.16) -> None:
    for b in boxes:
        color = bull_color if b["kind"] == "bullish" else bear_color
        width = max(n - b["idx"], 1)
        ax.add_patch(Rectangle(
            (b["idx"], b["low"]), width, b["high"] - b["low"],
            facecolor=color, edgecolor=color, alpha=alpha,
            linewidth=0.8, linestyle="dotted", zorder=2,
        ))


def _place_right_labels(ax, labels: list[tuple[float, str, str]]) -> None:
    """Right-edge labels, pushed apart vertically so they never overlap."""
    if not labels:
        return
    y_lo, y_hi = ax.get_ylim()
    min_gap = (y_hi - y_lo) * 0.035

    ordered = sorted(labels, key=lambda t: t[0])
    adjusted: list[tuple[float, str, str]] = []
    last_y: float | None = None
    for y, text, color in ordered:
        y2 = y if last_y is None else max(y, last_y + min_gap)
        adjusted.append((y2, text, color))
        last_y = y2

    if adjusted and adjusted[-1][0] > y_hi:
        overflow = adjusted[-1][0] - y_hi
        adjusted = [(y - overflow, t, c) for y, t, c in adjusted]

    trans = ax.get_yaxis_transform()
    for y, text, color in adjusted:
        ax.text(1.01, y, text, transform=trans, va="center", fontsize=6.5, color=color, clip_on=False)


def _render_analysis_chart(
    df: pd.DataFrame,
    zones: list[dict],
    vulnerable_zones: list[dict],
    reversal_zones: list[dict],
    current_price: float,
    scenarios: list[dict],
    title: str,
) -> bytes:
    n = len(df)
    fig = Figure(figsize=(11, 6.5), dpi=130, facecolor="white")
    canvas = FigureCanvasAgg(fig)
    ax = fig.add_subplot(111, facecolor="white")

    _draw_candles(ax, df)

    y_lo = float(df["Low"].min())
    y_hi = float(df["High"].max())
    pad = (y_hi - y_lo) * 0.08 or max(current_price * 0.01, 1.0)
    ax.set_ylim(y_lo - pad, y_hi + pad)

    vulnerable_keys = {(round(z["low"], 2), round(z["high"], 2)) for z in vulnerable_zones}
    reversal_keys = {(round(z["low"], 2), round(z["high"], 2)) for z in reversal_zones}
    labels = _draw_zones(ax, zones, vulnerable_keys, reversal_keys, y_lo - pad, y_hi + pad)

    ob_boxes = _cap_boxes_near_price(_chart_order_blocks(df), current_price, max_per_kind=2)
    _draw_boxes(ax, [b for b in ob_boxes if b["kind"] == "bullish"], n, _CHART_OB_BULL_COLOR, _CHART_OB_BULL_COLOR)
    _draw_boxes(ax, [b for b in ob_boxes if b["kind"] == "bearish"], n, _CHART_OB_BEAR_COLOR, _CHART_OB_BEAR_COLOR)

    fvg_boxes = _cap_boxes_near_price(_chart_fvg(df), current_price, max_per_kind=2)
    _draw_boxes(ax, fvg_boxes, n, _CHART_FVG_BULL_COLOR, _CHART_FVG_BEAR_COLOR)

    for span, color, name in _CHART_EMA_SPANS:
        if len(df) >= span:
            ema = df["Close"].ewm(span=span, adjust=False).mean()
            ax.plot(range(n), ema.values, color=color, linewidth=1.1, alpha=0.85, zorder=5)
            labels.append((float(ema.iloc[-1]), name, color))

    ax.axhline(current_price, color="#111827", linewidth=1.2, zorder=6)
    labels.append((current_price, f"Price {current_price:.2f}", "#111827"))

    main_scenario = max(scenarios, key=lambda s: s.get("probability", 0)) if scenarios else None
    if main_scenario:
        for key, style_label, color in (
            ("target1", "T1", "#16a34a"),
            ("target2", "T2", "#16a34a"),
            ("invalidation", "Invalidate", "#dc2626"),
        ):
            v = main_scenario.get(key)
            if isinstance(v, (int, float)):
                ax.axhline(v, color=color, linewidth=0.9, linestyle="dashed", zorder=5)
                labels.append((float(v), f"{style_label} {v:.2f}", color))

    _place_right_labels(ax, labels)

    ax.set_title(title, fontsize=10, fontweight="bold", color="#111827")
    ax.tick_params(colors="#374151", labelsize=7)
    for spine in ax.spines.values():
        spine.set_color("#cbd5e1")
    ax.grid(True, color="#e5e7eb", linewidth=0.5, alpha=0.6)

    fig.subplots_adjust(left=0.07, right=0.84, top=0.92, bottom=0.08)
    buf = BytesIO()
    canvas.print_png(buf)
    buf.seek(0)
    return buf.getvalue()


def generate_market_analysis_chart(analysis: dict) -> tuple[bytes, bytes]:
    """
    Render the two Market Analysis charts:
      - 4H (or 1H if 4H has no data), last ~120 candles
      - Daily, last ~150 candles
    using ONLY the OHLC already fetched by build_market_analysis() (under
    `analysis["_charts_data"]`) — never re-downloads.

    Returns (chart_4h_png_bytes, chart_d1_png_bytes); either can be b""
    if that timeframe had no data at all.
    """
    charts = analysis.get("_charts_data") or {}
    h4_df = charts.get("4h_df")
    h4_label = charts.get("4h_label", "4H")
    daily_df = charts.get("daily_df")

    source = analysis.get("data_source", "unknown")
    source_label = _CHART_SOURCE_LABELS.get(source, source)
    current_price = float(analysis.get("price", 0.0))
    zones = analysis.get("zones") or []
    vulnerable_zones = analysis.get("vulnerable_zones") or []
    reversal_zones = analysis.get("reversal_zones") or []
    scenarios = analysis.get("scenarios") or []
    now_label = pd.Timestamp.now(tz="UTC").strftime("%Y-%m-%d %H:%M UTC")

    chart_4h = b""
    if h4_df is not None and not h4_df.empty:
        window = h4_df.tail(120)
        title = f"XAUUSD — {h4_label} — {source_label} — {now_label}"
        chart_4h = _render_analysis_chart(
            window, zones, vulnerable_zones, reversal_zones, current_price, scenarios, title,
        )

    chart_d1 = b""
    if daily_df is not None and not daily_df.empty:
        window = daily_df.tail(150)
        title = f"XAUUSD — D1 — {source_label} — {now_label}"
        chart_d1 = _render_analysis_chart(
            window, zones, vulnerable_zones, reversal_zones, current_price, scenarios, title,
        )

    return chart_4h, chart_d1
