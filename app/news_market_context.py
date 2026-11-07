"""Observed news context. Yahoo futures are a proxy, never spot XAUUSD prices.

Hourly bars approximate publication-time prices. Only completed bars are used;
timestamps accompany every measurement. Period-wide breadth is context, not
evidence that one headline caused movement in other markets.
"""
from __future__ import annotations

from copy import deepcopy
from datetime import datetime, timezone
from zoneinfo import ZoneInfo
import logging
import math
import threading
import time

import pandas as pd
import yfinance as yf

from app.config import settings
from app.news_report_validation import tokens

logger = logging.getLogger(__name__)
TICKERS = {"gold": "GC=F", "DXY": "DX-Y.NYB", "US10Y": "^TNX", "oil": "CL=F",
           "silver": "SI=F", "VIX": "^VIX", "SP500": "^GSPC"}
GLD_TICKER = "GLD"  # spot-gold ETF, no futures contract to roll - corroborates real GC=F moves
CACHE_SECONDS = 900
_cache: dict = {}
_locks = {ticker: threading.Lock() for ticker in {*TICKERS.values(), GLD_TICKER}}
HORIZONS = {"regime_change": 1.5, "trend_confirmation": 1.25, "isolated": 1.0, "contrary": .75}
REACTION_LABELS = {"consistent": "совпало", "amplified": "усилилось",
                   "dampened": "ослабло (уже в цене)", "inverse": "обратная реакция",
                   "unknown": "нет ожидаемого направления", "neutral": "нейтральное ожидание"}

# Minimum observed change (over the selected period) for a market to count as
# "moved" in breadth(). Below this a change is noise, not a signal that the
# wider market shifted. Scaled up for longer lookbacks (see BREADTH_PERIOD_SCALE)
# since a 30-day period accumulates drift that a 24h period never would.
BREADTH_THRESHOLDS = {"DXY": 0.3, "US10Y": 5, "VIX": 5, "oil": 1, "silver": 1, "SP500": 0.5}
BREADTH_PERIOD_SCALE = {24: 1.0, 120: 1.5, 360: 2.0, 720: 2.5}


def plural_news(count):
    count = int(count)
    mod100 = count % 100
    mod10 = count % 10
    if 11 <= mod100 <= 14:
        word = "новостей"
    elif mod10 == 1:
        word = "новость"
    elif 2 <= mod10 <= 4:
        word = "новости"
    else:
        word = "новостей"
    return f"{count} {word}"


def format_local_time(value):
    if not value:
        return "нет данных"
    ts = utc(value).tz_convert(ZoneInfo(settings.PORTFOLIO_TIMEZONE))
    offset_hours = int(ts.utcoffset().total_seconds() // 3600)
    sign = "+" if offset_hours >= 0 else ""
    return f"{ts.strftime('%d.%m %H:%M')} (GMT{sign}{offset_hours})"


def reaction_text(reaction):
    if not reaction or reaction.get("status") != "ok":
        return "📊 Реакция: нет данных"
    changes = " / ".join(f"{w['change_pct']:+.2f}% за {w['hours']}ч" for w in reaction["windows"])
    label = REACTION_LABELS.get(reaction.get("reaction_type"), "нет данных")
    line = f"📊 Реакция: {changes} · {label}"
    if reaction.get("from_market_open"):
        line += " · от открытия рынка"
    if reaction.get("shared_news_count", 1) > 1:
        line += f" · реакция общая для {plural_news(reaction['shared_news_count'])}"
    if any(w.get("possible_contract_roll") for w in reaction.get("windows", [])):
        line += " · возможное искажение из-за смены контракта GC=F"
    return line


def cross_asset_text(cross_asset):
    labels = {"DXY": "DXY", "US10Y": "US10Y", "VIX": "VIX", "oil": "нефть", "silver": "серебро", "SP500": "S&P 500"}
    parts = []
    for name, label in labels.items():
        value = (cross_asset or {}).get(name) or {}
        change = value.get("change")
        parts.append(f"{label} {change:+.2f}{' б.п.' if name == 'US10Y' else '%'}"
                     if value.get("status") == "ok" and change is not None else f"{label}: нет данных")
    return " · ".join(parts)


def utc(value=None):
    stamp = pd.Timestamp(value if value is not None else datetime.now(timezone.utc))
    return stamp.tz_localize("UTC") if stamp.tzinfo is None else stamp.tz_convert("UTC")


def normalize_history(frame):
    if frame is None or frame.empty:
        return pd.DataFrame()
    frame = frame.copy()
    if isinstance(frame.columns, pd.MultiIndex):
        level = next((i for i in range(frame.columns.nlevels)
                      if "Close" in frame.columns.get_level_values(i)), 0)
        frame.columns = frame.columns.get_level_values(level)
    if not {"Open", "High", "Low", "Close"}.issubset(frame.columns):
        return pd.DataFrame()
    frame = frame[["Open", "High", "Low", "Close"]].apply(pd.to_numeric, errors="coerce")
    frame.index = pd.to_datetime(frame.index, utc=True)
    frame = frame.replace([float("inf"), -float("inf")], float("nan")).dropna()
    frame = frame[(frame > 0).all(axis=1)]
    return frame[~frame.index.duplicated(keep="last")].sort_index()


def history(ticker):
    # Per-symbol lock also coalesces overlapping 24h/5d requests. Failed downloads
    # are cached too, avoiding seven retries per headline/report during outages.
    with _locks[ticker]:
        cached = _cache.get(ticker)
        if cached and time.monotonic() - cached[0] < CACHE_SECONDS:
            return cached[1].copy()
        try:
            frame = normalize_history(yf.download(ticker, period="60d", interval="1h",
                auto_adjust=False, progress=False, threads=False, timeout=12))
        except Exception as exc:
            logger.warning("News history unavailable for %s: %s", ticker, type(exc).__name__)
            frame = pd.DataFrame()
        _cache[ticker] = (time.monotonic(), frame)
        return frame.copy()


def magnitude(change):
    if change is None or not math.isfinite(change):
        return "unavailable", 1
    value = abs(change)
    if value >= 3:
        return "extreme", 10
    if value >= 1.5:
        return "strong", 7
    if value >= .5:
        return "moderate", 4
    return "minor", 2


# Calendar-event reaction (Market Analysis). Separate from the News period
# report's reaction_type/REACTION_LABELS above, which keep their own rules.
CALENDAR_REACTION_LABELS = {
    "matched": "совпало", "matched_weak": "совпало, слабо",
    "against": "против ожидания", "against_weak": "против ожидания, слабо",
    "faded": "откатилось", "flat": "нейтрально",
    "neutral": "нейтральное ожидание", "unknown": "нет ожидаемого направления",
}
# Window length (hours) -> |change| % from which the move counts as notable.
CALENDAR_NOTABLE_PCT = ((0.25, 0.15), (1.0, 0.25), (4.0, 0.5))


def _calendar_notable_pct(hours):
    for max_hours, threshold in CALENDAR_NOTABLE_PCT:
        if hours <= max_hours:
            return threshold
    return CALENDAR_NOTABLE_PCT[-1][1]


def calendar_reaction_type(windows, expected):
    """Direction (with/against the expectation, by sign of the last window),
    strength (last window vs its threshold) and "faded": the largest window
    was notable but the last one is under half of it."""
    if expected not in {"UP", "DOWN", "NEUTRAL"}:
        return "unknown"
    if expected == "NEUTRAL":
        return "neutral"
    moves = [w for w in windows or [] if w.get("change_pct") is not None and math.isfinite(w["change_pct"])]
    if not moves:
        return "unknown"
    peak = max(moves, key=lambda w: abs(w["change_pct"]))
    last = moves[-1]
    if (abs(peak["change_pct"]) >= _calendar_notable_pct(peak["hours"])
            and abs(last["change_pct"]) < abs(peak["change_pct"]) / 2):
        return "faded"
    if last["change_pct"] == 0:
        return "flat"
    along = (last["change_pct"] > 0) == (expected == "UP")
    weak = abs(last["change_pct"]) < _calendar_notable_pct(last["hours"])
    return ("matched" if along else "against") + ("_weak" if weak else "")


def reaction_type(change, expected):
    if expected not in {"UP", "DOWN", "NEUTRAL"}:
        return "unknown"
    if expected == "NEUTRAL":
        return "neutral"
    size, _ = magnitude(change)
    if size == "unavailable":
        return "unknown"
    if size == "minor":
        return "dampened"
    if (change > 0) != (expected == "UP"):
        return "inverse"
    return "amplified" if size in {"strong", "extreme"} else "consistent"


ROLL_GAP_THRESHOLD_PCT = 1.0
# COMEX GC delivery months are Feb/Apr/Jun/Aug/Oct/Dec; the front-month roll
# happens in the final ~week of the PRECEDING month (Jan/Mar/May/Jul/Sep/Nov).
ROLL_WINDOW_MONTHS = {1, 3, 5, 7, 9, 11}
ROLL_WINDOW_DAYS = 7


def _in_roll_window(ts, days=ROLL_WINDOW_DAYS):
    if ts.month not in ROLL_WINDOW_MONTHS:
        return False
    month_end = ts.normalize() + pd.offsets.MonthEnd(0)
    return ts.normalize() >= month_end - pd.Timedelta(days=days - 1)


def detect_contract_rolls(frame, *, gap_threshold_pct=ROLL_GAP_THRESHOLD_PCT, gld_frame=None):
    """A GC=F front-month roll shows up as a GAP between one bar's close and
    the next bar's open — not a smooth intra-hour move — and only a real
    2%+ swing during the actual roll window (FOMC/CPI can easily produce
    that). Flagged only when ALL hold:
      (a) the bar falls in the ~7-day roll window before a delivery month;
      (b) the jump is an open-vs-previous-close GAP, not an intra-bar move;
      (c) GLD (the spot-gold ETF, no contract to roll) shows no comparable
          gap at the same time — if GLD moved too, it's a real market move.
    GLD is skipped (condition not applied) when unavailable.
    """
    if frame.empty or len(frame) < 2:
        return pd.DatetimeIndex([])
    prev_close = frame["Close"].shift(1)
    gap_pct = ((frame["Open"] - prev_close) / prev_close).abs().fillna(0) * 100
    candidates = [ts for ts in frame.index[gap_pct > gap_threshold_pct] if _in_roll_window(ts)]
    if not candidates:
        return pd.DatetimeIndex([])
    if gld_frame is not None and not gld_frame.empty:
        gld_prev_close = gld_frame["Close"].shift(1)
        gld_gap_pct = ((gld_frame["Open"] - gld_prev_close) / gld_prev_close).abs() * 100
        candidates = [ts for ts in candidates
                      if not (ts in gld_gap_pct.index and gld_gap_pct.loc[ts] >= gap_threshold_pct)]
    return pd.DatetimeIndex(candidates)


def _crosses_roll(rolls, start, end):
    return any(start <= (ts + pd.Timedelta(hours=1)) <= end for ts in rolls)


def period_snapshot(frame, hours, now, *, yield_quote=False, check_roll=False, gld_frame=None):
    now = utc(now)
    cutoff = now - pd.Timedelta(hours=hours)
    missing = {"status": "unavailable", "hours": hours, "requested_start": cutoff.isoformat(),
               "requested_end": now.isoformat(), "unit": "bp" if yield_quote else "%"}
    if frame.empty:
        return missing
    ends = frame.index + pd.Timedelta(hours=1)
    closed = frame.loc[ends <= now]
    baseline = closed.loc[closed.index + pd.Timedelta(hours=1) <= cutoff]
    inside = closed.loc[(closed.index >= cutoff) & (closed.index + pd.Timedelta(hours=1) <= now)]
    if baseline.empty or inside.empty:
        return missing
    # At weekends use the last close before the boundary, with the actual time
    # visible. Do not silently accept weeks-old/missing observations.
    first, last = baseline.iloc[-1], inside.iloc[-1]
    start_at = baseline.index[-1] + pd.Timedelta(hours=1)
    end_at = inside.index[-1] + pd.Timedelta(hours=1)
    if cutoff - start_at > pd.Timedelta(days=4) or now - end_at > pd.Timedelta(days=4):
        return missing
    start, end = float(first.Close), float(last.Close)
    change = (end - start) * 100 if yield_quote else (end / start - 1) * 100
    high, low = float(inside.High.max()), float(inside.Low.min())
    result = {**missing, "status": "ok", "start_at": start_at.isoformat(), "end_at": end_at.isoformat(),
              "start_price": start, "last_price": end, "change": round(change, 4),
              "high": high, "low": low,
              "range_position_pct": round((end - low) / (high - low) * 100, 2) if high > low else 50.0}
    if check_roll:
        result["possible_contract_roll"] = _crosses_roll(
            detect_contract_rolls(frame, gld_frame=gld_frame), start_at, end_at)
    return result


def measure_reaction(item, frame, now, *, gld_frame=None, bar_width_hours=1.0,
                      windows=(1, 4, 24), detect_rolls=True):
    """Price reaction to `item["published_at"]`, read off `frame`'s closed
    candles. Defaults (1h bars, 1/4/24h windows, contract-roll detection)
    match the original GC=F/period-report use; the calendar-impact block
    in market_analysis.py passes `bar_width_hours=0.25` with already-loaded
    15M/1H Twelve-Data/yfinance frames instead (no extra network calls, no
    futures-roll concept for a spot-style continuous series — hence
    `detect_rolls=False` there).
    """
    result = {"status": "unavailable", "ticker": "GC=F", "windows": [], "shared_news_count": 1,
              "approximation": "Часовые свечи GC=F; движение после публикации, не доказанная причинность."}
    if frame.empty or not item.get("published_at"):
        return result
    published, now = utc(item["published_at"]), utc(now)
    if published > now:
        return result
    # No candles before the event at all = the frame simply doesn't reach back
    # that far; that is missing data, not a closed market.
    if published < frame.index[0]:
        return result
    bar_width = pd.Timedelta(hours=bar_width_hours)
    ends = frame.index + bar_width
    covering = frame.loc[(frame.index <= published) & (ends > published)]
    previous = frame.loc[ends <= published]
    off_session = covering.empty
    if off_session:
        following = frame.loc[frame.index >= published]
        if following.empty or following.index[0] > now:
            return result
        anchor = price_at = following.index[0]
        price = float(following.iloc[0].Open)
    elif not previous.empty and published - (previous.index[-1] + bar_width) <= bar_width:
        anchor = published
        price_at = previous.index[-1] + bar_width
        price = float(previous.iloc[-1].Close)
    else:
        # First bar after an overnight gap: use that bar's open, not its future close.
        anchor = published
        price_at = covering.index[-1]
        price = float(covering.iloc[-1].Open)
    result.update(anchor_at=anchor.isoformat(), base_price_at=price_at.isoformat(), base_price=price,
                  from_market_open=off_session, window_key=anchor.floor("h").isoformat())
    rolls = detect_contract_rolls(frame, gld_frame=gld_frame) if detect_rolls else pd.DatetimeIndex([])
    for hours in windows:
        target = anchor + pd.Timedelta(hours=hours)
        if target > now:
            continue
        eligible = frame.loc[(ends <= target) & (ends > anchor) & (ends > target - bar_width)]
        if eligible.empty:
            continue
        end_at = eligible.index[-1] + bar_width
        end_price = float(eligible.iloc[-1].Close)
        change = round((end_price / price - 1) * 100, 8)
        size, points = magnitude(change)
        kind = reaction_type(change, item.get("expected_direction"))
        possible_roll = _crosses_roll(rolls, anchor, end_at)
        result["windows"].append({"hours": hours, "change_pct": round(change, 4), "magnitude": size,
            "possible_contract_roll": possible_roll,
            "reaction_points": points, "reaction_type": kind, "end_price": end_price,
            "end_at": end_at.isoformat(), "elapsed_hours": round((end_at - anchor).total_seconds() / 3600, 3)})
    if result["windows"]:
        result.update(status="ok", **result["windows"][-1])
    return result


def is_significant_move(name, quote, hours=24):
    # Below BREADTH_THRESHOLDS (scaled for the period) a change is noise, not
    # a signal the market actually moved — e.g. US10Y -0.2bp over 24h is not
    # a driver. Gold is never in BREADTH_THRESHOLDS, so it's never "significant"
    # by this test (its own move is the subject, not a cross-asset confirmation).
    if name not in BREADTH_THRESHOLDS or quote.get("status") != "ok" or quote.get("change") is None:
        return False
    scale = BREADTH_PERIOD_SCALE.get(hours, 1.0)
    return abs(quote["change"]) >= BREADTH_THRESHOLDS[name] * scale


def get_news_market_context(news_items, hours=24, now=None):
    now = utc(now)
    frames = {name: history(ticker) for name, ticker in TICKERS.items()}
    gld_frame = history(GLD_TICKER)  # spot-gold ETF, no contract to roll — corroborates real GC=F moves
    cross_asset = {name: {"ticker": TICKERS[name],
                           **period_snapshot(frame, hours, now, yield_quote=name == "US10Y",
                                              check_roll=name == "gold", gld_frame=gld_frame)}
                   for name, frame in frames.items()}
    for name, quote in cross_asset.items():
        if name != "gold":
            quote["significant"] = is_significant_move(name, quote, hours)
    technical = {**cross_asset["gold"], "ticker": "GC=F", "proxy_for": "XAUUSD",
                 "change_pct": cross_asset["gold"].get("change")}
    enriched = deepcopy(news_items)
    groups = {}
    for item in enriched:
        if item.get("severity") in {"CRITICAL", "HIGH"}:
            item["market_reaction"] = measure_reaction(item, frames["gold"], now, gld_frame=gld_frame)
            key = item["market_reaction"].get("window_key")
            if key:
                groups.setdefault(key, []).append(item)
    for group in groups.values():
        for item in group:
            item["market_reaction"]["shared_news_count"] = len(group)
    return {"news_items": enriched, "cross_asset": cross_asset, "technical": technical}


def breadth(cross_asset):
    # Count other markets with a SIGNIFICANT observed change, not any non-zero
    # wiggle — a 0.01% DXY tick is noise, not evidence the market moved.
    # Gold is excluded, missing quotes are not treated as unchanged observations.
    cross_asset = cross_asset or {}
    hours = next((q.get("hours") for q in cross_asset.values() if q.get("hours")), 24)
    moved = sum(1 for name, quote in cross_asset.items() if is_significant_move(name, quote, hours))
    return 3 if moved >= 3 else 2 if moved else 1


def _factor_numbers(text):
    return {round(number, 2) for _, number, _, _ in tokens(text or "")}


def _dedup_same_story_factors(ranked):
    # AI sometimes splits one driver into two factors ("geopolitics" +
    # "oil shock") that cite the same headlines and the same figures — same
    # news_ids plus 2+ shared numbers means it is the same claim restated,
    # not two independent factors. Ranked is already sorted by score desc,
    # so the first (best-scoring) copy of each duplicate group wins.
    deduped = []
    for factor in ranked:
        numbers = _factor_numbers(factor.get("text"))
        if factor["news_ids"] and any(
            set(factor["news_ids"]) == set(kept["news_ids"])
            and len(numbers & _factor_numbers(kept.get("text"))) >= 2
            for kept in deduped
        ):
            continue
        deduped.append(factor)
    return deduped


def score_factors(factors, news_items, cross_asset):
    by_id = {n.get("news_id"): n for n in news_items if n.get("news_id") is not None}
    output = []
    for factor in factors:
        ids = list(dict.fromkeys(i for i in factor.get("news_ids", []) if i in by_id))
        if not ids:
            continue  # Untraceable AI factors cannot acquire a measured score.
        reactions = [by_id[i].get("market_reaction") or {} for i in ids]
        observed = [r for r in reactions if r.get("status") == "ok"]
        strongest = max(observed, key=lambda r: r.get("reaction_points", 1), default={})
        points = strongest.get("reaction_points", 1)
        width = breadth(cross_asset)
        raw_horizon = factor.get("horizon")
        horizon_from_ai = raw_horizon in HORIZONS
        horizon = raw_horizon if horizon_from_ai else "isolated"
        output.append({**factor, "news_ids": ids, "horizon": horizon, "horizon_from_ai": horizon_from_ai,
            "reaction_type": strongest.get("reaction_type", "unknown"),
            "reaction_points": points, "breadth": width, "breadth_scope": "selected_period",
            "score": round(points * width * HORIZONS[horizon], 2)})
    ranked = sorted(output, key=lambda f: -f["score"])
    return _dedup_same_story_factors(ranked)
