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

import json
import logging
import re
from datetime import timedelta
from io import BytesIO

import matplotlib

matplotlib.use("Agg")
from matplotlib.backends.backend_agg import FigureCanvasAgg
from matplotlib.figure import Figure
from matplotlib.lines import Line2D
from matplotlib.patches import Rectangle
import pandas as pd

from app.assets import get_asset
from app.config import settings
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

logger = logging.getLogger(__name__)

# Words that must NEVER appear in the Verdict or AI summary — this feature
# is explicitly not a trading signal (that's what AI Analysis is for).
_FORBIDDEN_SIGNAL_WORDS = [
    "entry", "stop loss", "stop-loss", "take profit", "take-profit",
    "buy ", "buy.", "buy,", " sell ", "sell.", "sell,",
    "signal", "confidence",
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


def _fetch_all_timeframes(asset: str) -> dict[str, tuple[pd.DataFrame, str]]:
    """
    Fetch every timeframe needed for Market Analysis, guaranteeing a SINGLE
    data source across the whole report. Spot XAU/USD (Twelve Data) and
    GC=F futures (yfinance) can differ by $10-40 — mixing them within one
    analysis would make levels/zones inconsistent with each other.

    Strategy: try Twelve Data for all timeframes first. If ANY of them came
    back empty or had to fall back to yfinance internally, redo ALL
    timeframes forced through yfinance instead.
    """
    results: dict[str, tuple[pd.DataFrame, str]] = {}
    all_from_td = True
    for name, (period, interval) in _TF_SPECS.items():
        try:
            df, src = _download_ohlc(asset, period=period, interval=interval, source="auto")
        except Exception as exc:
            logger.warning("market_analysis: %s tf fetch failed: %s", name, exc)
            df, src = pd.DataFrame(), "unknown"
        if df.empty or src != "twelvedata":
            all_from_td = False
        results[name] = (df, src)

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
    """
    biases = [_structure_bias(lbl) for lbl in structures.values()]
    total = len(biases)
    bullish_count = biases.count("bullish")
    bearish_count = biases.count("bearish")

    if bullish_count >= bearish_count:
        overall_bias = "bullish" if bullish_count > 0 else "neutral"
        agree_count = bullish_count
    else:
        overall_bias = "bearish"
        agree_count = bearish_count

    if agree_count >= total - 1 and total > 0:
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
        window_high = highs[i - half : i + half + 1]
        window_low = lows[i - half : i + half + 1]
        if highs[i] == window_high.max():
            last_high_idx = i
        if lows[i] == window_low.min():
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

    if agree_count >= 3 and confluence_matches_bias and not divergence_contradicts:
        if momentum_contradicts or zone_contradicts:
            reason = (
                f"{agree_count}/{total_tf} timeframes aligned {overall_bias}, but price sits in "
                f"{premium_discount} with {momentum_label} momentum — "
                f"wait for pullback/confirmation before treating this as favorable"
            )
            return "⚠️ Favorable Bias, Wait for Confirmation", reason

        reason = (
            f"{agree_count}/{total_tf} timeframes aligned {overall_bias} and price is at a confluence zone"
        )
        return "✅ Conditions Favorable", reason

    if divergence_contradicts:
        reason = "momentum divergence contradicts the higher-timeframe bias"
        return "⏳ Better to Wait", reason

    if not confluence_matches_bias:
        reason = "price is not yet at a confluence zone supporting the current bias"
        return "⏳ Better to Wait", reason

    reason = "timeframes are not sufficiently aligned yet"
    return "⏳ Better to Wait", reason


# ---------------------------------------------------------------------------
# Zones & Scenarios — all numbers computed in Python; AI only narrates.
# ---------------------------------------------------------------------------

_ZONE_TF_WEIGHT = {"Weekly": 3, "Daily": 2, "4H": 1, "1H": 1}
_STRENGTH_WEIGHT = {"сильная": 3, "средняя": 2, "слабая": 1}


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


def _collect_zone_points(frames: dict[str, pd.DataFrame]) -> list[dict]:
    points: list[dict] = []
    for tf, df in frames.items():
        if df is None or df.empty or len(df) < 11:
            continue
        swing = _find_swing_points(df, left=3, right=3)
        for ts, row in swing.iterrows():
            if bool(row.get("is_swing_high")):
                points.append({"price": float(row["High"]), "type": "high", "tf": tf, "time": ts})
            if bool(row.get("is_swing_low")):
                points.append({"price": float(row["Low"]), "type": "low", "tf": tf, "time": ts})
    return points


def _cluster_zones(points: list[dict], current_price: float, atr: float | None, tolerance_pct: float = 0.003) -> list[dict]:
    """Merge nearby swings (within ~0.3% of price or 0.5xATR, whichever is
    larger) into ranged S/R zones."""
    if not points:
        return []
    tol_pct = current_price * tolerance_pct
    tol_atr = 0.5 * atr if atr else 0.0
    tol = max(tol_pct, tol_atr)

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

    zones: list[dict] = []
    for cluster in clusters:
        prices = [c["price"] for c in cluster]
        lo, hi = min(prices), max(prices)
        tfs = sorted({c["tf"] for c in cluster}, key=lambda t: -_ZONE_TF_WEIGHT.get(t, 0))
        best_tf = tfs[0] if tfs else "1H"
        types = {c["type"] for c in cluster}
        zone_type = "resistance" if types == {"high"} else "support" if types == {"low"} else "mixed"
        zones.append({
            "low": lo, "high": hi, "mid": (lo + hi) / 2,
            "touches": len(cluster), "timeframe": best_tf, "timeframes": tfs,
            "type": zone_type,
        })
    return zones


def _zone_retested(zone: dict, df: pd.DataFrame | None) -> bool:
    """True if price closed through the zone and later came back to
    retest it — a support/resistance role flip."""
    if df is None or df.empty:
        return False
    closes = df["Close"].values
    lo, hi = zone["low"], zone["high"]
    broke = False
    for i, c in enumerate(closes):
        if i == 0:
            continue
        if c > hi or c < lo:
            broke = True
            continue
        if broke and lo <= c <= hi:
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
    score = 0
    reasons: list[str] = []

    if zone["touches"] >= 3:
        score += 2
        reasons.append(f"{zone['touches']} касания")
    elif zone["touches"] == 2:
        score += 1
        reasons.append("2 касания")
    else:
        reasons.append("1 касание")

    weight = _ZONE_TF_WEIGHT.get(zone["timeframe"], 1)
    if weight >= 3:
        score += 2
        reasons.append("недельный уровень")
    elif weight == 2:
        score += 1
        reasons.append("дневной уровень")

    if zone.get("retested"):
        score += 1
        reasons.append("пробой+ретест (flip)")

    if confluences:
        score += 1
        reasons.append("совпадение с " + ", ".join(confluences))

    if score >= 4:
        strength = "сильная"
    elif score >= 2:
        strength = "средняя"
    else:
        strength = "слабая"

    return strength, ", ".join(reasons)


def _tag_vulnerable_and_reversal(zones: list[dict], overall_bias: str) -> tuple[list[dict], list[dict]]:
    vulnerable = [z for z in zones if z["strength"] == "слабая"]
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

    points = _collect_zone_points({k: v for k, v in frames.items() if k in ("Weekly", "Daily", "4H")})
    zones = _cluster_zones(points, current_price, atr)

    for z in zones:
        z["retested"] = _zone_retested(z, daily_df)
        confluences = _zone_confluences(z, bull_ob, bear_ob, bull_fvg, bear_fvg, ema50, ema200)
        z["confluences"] = confluences
        strength, reason = _classify_zone_strength(z, confluences)
        z["strength"] = strength
        z["reason"] = reason

    zones.sort(key=lambda z: abs(z["mid"] - current_price))
    vulnerable, reversal = _tag_vulnerable_and_reversal(zones, overall_bias)

    return {
        "zones": zones[:8],
        "vulnerable_zones": vulnerable[:3],
        "reversal_zones": reversal[:3],
    }


def _nearest_zone(zones: list[dict], current_price: float, side: str) -> dict | None:
    if side == "above":
        candidates = [z for z in zones if z["mid"] > current_price]
        return min(candidates, key=lambda z: z["mid"]) if candidates else None
    candidates = [z for z in zones if z["mid"] < current_price]
    return max(candidates, key=lambda z: z["mid"]) if candidates else None


def _beyond_zone(zones: list[dict], reference: dict, side: str) -> dict | None:
    if side == "above":
        candidates = [z for z in zones if z["mid"] > reference["mid"]]
        return min(candidates, key=lambda z: z["mid"]) if candidates else None
    candidates = [z for z in zones if z["mid"] < reference["mid"]]
    return max(candidates, key=lambda z: z["mid"]) if candidates else None


def _scenario_probabilities(
    scenarios: list[dict], overall_bias: str, agree_count: int, total_tf: int,
) -> list[int]:
    """Deterministic probability weighting, normalized to sum EXACTLY 100
    via the largest-remainder method."""
    weights: list[float] = []
    for sc in scenarios:
        w = _STRENGTH_WEIGHT.get(sc.get("zone_strength", "средняя"), 2) * 10.0
        if sc["bias"] == overall_bias and overall_bias in ("bullish", "bearish"):
            w += agree_count * 5
        if sc["bias"] == "range":
            w += max(total_tf - agree_count, 0) * 3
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
    agree_count: int,
    total_tf: int,
    current_price: float,
) -> list[dict]:
    """2-4 deterministic scenarios. ALL numbers (targets/invalidation) come
    from already-computed zones/price — nothing is invented here, and
    nothing downstream (the AI step) is allowed to add new ones."""
    scenarios: list[dict] = []

    zone_above = _nearest_zone(zones, current_price, "above")
    zone_below = _nearest_zone(zones, current_price, "below")

    if zone_above:
        target2_zone = _beyond_zone(zones, zone_above, "above")
        target2 = target2_zone["high"] if target2_zone else round(zone_above["high"] * 1.01, 2)
        invalidation = zone_below["low"] if zone_below else round(current_price * 0.98, 2)
        scenarios.append({
            "name": "Бычий сценарий",
            "trigger": f"закрытие 4H/D1 выше {zone_above['high']:.2f}",
            "target1": round(zone_above["high"], 2),
            "target2": round(target2, 2),
            "invalidation": round(invalidation, 2),
            "bias": "bullish",
            "zone_strength": zone_above["strength"],
        })

    if zone_below:
        target2_zone = _beyond_zone(zones, zone_below, "below")
        target2 = target2_zone["low"] if target2_zone else round(zone_below["low"] * 0.99, 2)
        invalidation = zone_above["high"] if zone_above else round(current_price * 1.02, 2)
        scenarios.append({
            "name": "Медвежий сценарий",
            "trigger": f"закрытие 4H/D1 ниже {zone_below['low']:.2f}",
            "target1": round(zone_below["low"], 2),
            "target2": round(target2, 2),
            "invalidation": round(invalidation, 2),
            "bias": "bearish",
            "zone_strength": zone_below["strength"],
        })

    if zone_above and zone_below:
        scenarios.append({
            "name": "Боковик (диапазон)",
            "trigger": f"удержание диапазона {zone_below['low']:.2f}-{zone_above['high']:.2f}",
            "target1": round((zone_above["low"] + zone_below["high"]) / 2, 2),
            "target2": round(current_price, 2),
            "invalidation": f"{zone_below['low']:.2f} / {zone_above['high']:.2f}",
            "bias": "range",
            "zone_strength": "средняя",
        })
    elif not scenarios:
        # No zones at all (very short history) — minimal ATR-free fallback
        # so the block is never completely empty.
        scenarios.append({
            "name": "Боковик (диапазон)",
            "trigger": "недостаточно данных для чётких уровней",
            "target1": round(current_price * 1.01, 2),
            "target2": round(current_price * 0.99, 2),
            "invalidation": f"{current_price * 0.98:.2f} / {current_price * 1.02:.2f}",
            "bias": "range",
            "zone_strength": "слабая",
        })

    if reversal_zones:
        rz = reversal_zones[0]
        direction = "bullish" if overall_bias == "bearish" else "bearish" if overall_bias == "bullish" else None
        if direction and len(scenarios) < 4:
            # target2 must be the zone BEYOND `rz`, not `zone_above`/`zone_below`
            # itself — `rz` (the reversal zone) often IS the same zone as
            # zone_above/zone_below, which would make target1 == target2.
            if direction == "bullish":
                target1 = round(rz["high"], 2)
                beyond = _beyond_zone(zones, rz, "above")
                target2 = round(beyond["high"], 2) if beyond else round(rz["high"] * 1.01, 2)
                invalidation = round(rz["low"], 2)
                trigger = f"отказ от зоны {rz['low']:.2f}-{rz['high']:.2f} ({rz['timeframe']}) и закрытие выше неё"
            else:
                target1 = round(rz["low"], 2)
                beyond = _beyond_zone(zones, rz, "below")
                target2 = round(beyond["low"], 2) if beyond else round(rz["low"] * 0.99, 2)
                invalidation = round(rz["high"], 2)
                trigger = f"отказ от зоны {rz['low']:.2f}-{rz['high']:.2f} ({rz['timeframe']}) и закрытие ниже неё"
            scenarios.append({
                "name": "Альтернативный сценарий (разворот от HTF-зоны)",
                "trigger": trigger,
                "target1": target1,
                "target2": target2,
                "invalidation": invalidation,
                "bias": "reversal",
                "zone_strength": rz["strength"],
            })

    probs = _scenario_probabilities(scenarios, overall_bias, agree_count, total_tf)
    for sc, p in zip(scenarios, probs):
        sc["probability"] = p
        sc["reasoning"] = _scenario_reasoning(sc, overall_bias, agree_count, total_tf)

    return scenarios


# ---------------------------------------------------------------------------
# AI Technical Summary (reasoning about relationships, not restating facts)
# ---------------------------------------------------------------------------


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
- Do NOT mention: Entry, Stop Loss, Take Profit, Buy, Sell, Signal, Confidence.
- This is a structural/technical read only, NOT a trading signal.
- Max 5 sentences.

Return exactly:
{{
  "summary": "<=5 sentences in Russian, reasoning about relationships between factors>"
}}

Do not add anything else."""


def _sanitize_summary(summary: str, fallback: str) -> str:
    """Safety net: strip/replace the summary if forbidden signal words slip in."""
    lowered = summary.lower()
    for word in _FORBIDDEN_SIGNAL_WORDS:
        if word.strip() in lowered:
            logger.warning(
                "AI market_analysis summary contained forbidden word '%s' — using fallback",
                word.strip(),
            )
            return fallback
    return summary


def _ai_summarize(data: dict, fallback: str) -> str:
    from app.ai_analyzer import _call_completion

    if not settings.OPENROUTER_API_KEY:
        return fallback

    prompt = _build_ai_prompt(data)
    text = _call_completion(prompt, prompt, label="market_analysis_ai")
    if not text:
        return fallback

    try:
        obj = json.loads(text.replace("```json", "").replace("```", "").strip())
        summary = obj.get("summary", "") or fallback
        return _sanitize_summary(summary, fallback)
    except Exception:
        return fallback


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

Write a short explanation in Russian (max 6 sentences) of what these
scenarios mean and why, in plain language a trader would understand. You
MAY use the words "бычий сценарий", "медвежий сценарий", "пробой", "цель",
"отмена сценария".

STRICT RULES:
- Do NOT mention: Entry, Stop Loss, Take Profit, Buy, Sell, Signal, Confidence.
- Every number you mention MUST be copied from the JSON above.
- Max 6 sentences.

Return exactly:
{{
  "summary": "<=6 sentences in Russian>"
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
        for key in ("target1", "target2", "invalidation"):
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


def _ai_describe_scenarios(payload: dict, current_price: float, fallback: str) -> str:
    from app.ai_analyzer import _call_completion

    if not settings.OPENROUTER_API_KEY:
        return fallback

    prompt = _build_scenarios_prompt(payload)
    text = _call_completion(prompt, prompt, label="market_analysis_scenarios_ai")
    if not text:
        return fallback

    try:
        obj = json.loads(text.replace("```json", "").replace("```", "").strip())
        summary = obj.get("summary", "") or fallback
    except Exception:
        return fallback

    summary = _sanitize_summary(summary, fallback)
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
    """Main entry point used by telegram_handlers.py."""
    asset = "XAUUSD"
    cfg = get_asset(asset)

    raw = _fetch_all_timeframes(asset)
    weekly, weekly_source = raw["Weekly"]
    daily, daily_source = raw["Daily"]
    h4, h4_source = raw["4H"]
    h1, h1_source = raw["1H"]
    m15, m15_source = raw["15M"]

    # Current price always comes from the freshest RAW (not closed-filtered)
    # candle — a still-forming candle is a perfectly valid price quote.
    current_price = (
        float(m15["Close"].iloc[-1]) if not m15.empty else
        float(h1["Close"].iloc[-1]) if not h1.empty else
        float(h4["Close"].iloc[-1]) if not h4.empty else
        float(daily["Close"].iloc[-1]) if not daily.empty else
        float(weekly["Close"].iloc[-1]) if not weekly.empty else
        0.0
    )

    weekly_c = _closed_candles(weekly, "1w")
    daily_c = _closed_candles(daily, "1d")
    h4_c = _closed_candles(h4, "4h")
    h1_c = _closed_candles(h1, "1h")
    m15_c = _closed_candles(m15, "15m")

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
        overall_bias, agree_count, total_tf, current_price,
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
        "price": round(current_price, 2),
        "structures_with_recency": {
            tf: f"{structures[tf]} (shifted {recency[tf]} candles ago)" for tf in structures
        },
        "alignment": alignment_text,
        "premium_discount": premium_discount,
        "momentum": momentum_label,
        "divergence": divergence_text or "No divergence detected",
        "confluence": confluence_text or "No significant confluence detected",
        "bullish_ob": bull_ob,
        "bearish_ob": bear_ob,
        "bullish_fvg": bull_fvg,
        "bearish_fvg": bear_fvg,
        "buy_liquidity": buy_liq,
        "sell_liquidity": sell_liq,
        "verdict": verdict_label,
        "data_source": data_source,
    }
    fallback_summary = (
        "Недостаточно данных для развёрнутого технического заключения — "
        "ориентируйтесь на структуру и confluence-зоны выше."
    )
    ai_summary = _ai_summarize(ai_payload, fallback_summary)

    scenarios_payload = _scenarios_ai_payload(
        scenarios, zones_data["zones"], zones_data["vulnerable_zones"], zones_data["reversal_zones"], current_price,
    )
    fallback_scenarios_summary = (
        "Авто-сводка сценариев недоступна — ориентируйтесь на зоны, цели "
        "и условия отмены сценариев, указанные выше."
    )
    scenarios_ai_summary = (
        _ai_describe_scenarios(scenarios_payload, current_price, fallback_scenarios_summary)
        if scenarios else fallback_scenarios_summary
    )

    return {
        "asset": asset,
        "emoji": cfg["emoji"] if cfg else "🥇",
        "name": cfg["name"] if cfg else "Gold",
        "price": round(current_price, 2),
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
        "momentum_label": momentum_label,
        "divergence_text": divergence_text,
        "data_source": data_source,
        "news_risk": news_text,
        "ai_summary": ai_summary,
        # --- new keys (Zones & Scenarios) ---
        "zones": zones_data["zones"],
        "vulnerable_zones": zones_data["vulnerable_zones"],
        "reversal_zones": zones_data["reversal_zones"],
        "scenarios": scenarios,
        "scenarios_ai_summary": scenarios_ai_summary,
        # --- internal only: raw OHLC for chart rendering, reused by
        # generate_market_analysis_chart() so it never re-downloads data.
        # MUST be stripped before the dict is serialized to JSON (see
        # app/api/service.py:get_market_analysis_service).
        "_charts_data": {
            "4h_df": h4 if not h4.empty else h1,
            "4h_label": "4H" if not h4.empty else "1H",
            "daily_df": daily,
        },
    }


def _format_core_report(ma: dict) -> str:
    source_label = {
        "twelvedata": "🛰 Data source: Twelve Data (real market feed)",
        "yfinance": "⚠️ Data source: Yahoo Finance fallback (GC=F futures, NOT broker prices)",
        "unknown": "⚠️ Data source: unavailable",
    }.get(ma.get("data_source", "unknown"), "⚠️ Data source: unknown")

    lines = [
        "═══════════════════════════════",
        "        🔍 <b>Market Analysis</b>",
        "═══════════════════════════════",
        source_label,
        "",
        "🎯 <b>Verdict</b>",
        f"{ma['verdict_label']} — {ma['verdict_reason']}",
        "",
        "────────────────────────",
        "📈 <b>Market Structure</b>",
    ]
    for tf in ("Weekly", "Daily", "4H", "1H", "15M"):
        label = ma["structures"].get(tf, "Range")
        ago = ma["recency"].get(tf, 0)
        lines.append(f"{tf}: {label} (structure shifted {ago} candles ago)")
    lines += [
        "",
        f"Timeframe Alignment: {ma['alignment_text']}",
        "────────────────────────",
        "📍 <b>Liquidity</b>",
        f"Buy Side Liquidity: {ma['buy_liquidity']}",
        f"Sell Side Liquidity: {ma['sell_liquidity']}",
        "────────────────────────",
        "🏦 <b>Order Blocks</b>",
        f"Bullish Order Block: {ma['bullish_ob'] or '—'}",
        f"Bearish Order Block: {ma['bearish_ob'] or '—'}",
        "────────────────────────",
        "⚡ <b>Fair Value Gap</b>",
        f"Bullish FVG: {ma['bullish_fvg'] or '—'}",
        f"Bearish FVG: {ma['bearish_fvg'] or '—'}",
        "────────────────────────",
        "⭐ <b>Confluence</b>",
        ma["confluence_text"] or "No significant confluence detected",
        "────────────────────────",
        "💰 <b>Premium / Discount</b>",
        f"Current Price: {ma['premium_discount']}",
        "────────────────────────",
        "📈 <b>Momentum</b>",
        ma["momentum_label"],
    ]
    if ma["divergence_text"]:
        lines.append(ma["divergence_text"])
    lines += [
        "────────────────────────",
        "⚠ <b>News Risk</b>",
    ]
    for nl in (ma["news_risk"] or "").split("\n"):
        lines.append(nl)
    lines += [
        "────────────────────────",
        "🧠 <b>AI Technical Summary</b>",
        ma["ai_summary"],
        "",
        "⚠️ Heuristic structural analysis, not a trading signal.",
    ]
    return "\n".join(lines)


def _format_zones_scenarios_block(ma: dict) -> str:
    zones = ma.get("zones") or []
    scenarios = ma.get("scenarios") or []
    if not zones and not scenarios:
        return ""

    lines = ["────────────────────────", "🗺 <b>Zones & Scenarios</b>", ""]

    if zones:
        lines.append("📍 <b>Key Zones</b>")
        for z in zones[:6]:
            conf = f" | confluence: {', '.join(z['confluences'])}" if z.get("confluences") else ""
            retest = " | пробой+ретест" if z.get("retested") else ""
            lines.append(
                f"• {z['low']:.2f}-{z['high']:.2f} ({z['timeframe']}, {z['touches']} touch) "
                f"— {z['strength']} ({z['reason']}){retest}{conf}"
            )

    vulnerable = ma.get("vulnerable_zones") or []
    if vulnerable:
        lines += ["", "⚠️ <b>Vulnerable Zones</b>"]
        for z in vulnerable:
            lines.append(f"• {z['low']:.2f}-{z['high']:.2f} ({z['timeframe']}) — {z['reason']}")

    reversal = ma.get("reversal_zones") or []
    if reversal:
        lines += ["", "🔄 <b>Possible Trend-Reversal Zones</b>"]
        for z in reversal:
            lines.append(f"• {z['low']:.2f}-{z['high']:.2f} ({z['timeframe']}) — {z['reason']}")

    if scenarios:
        lines += ["", "🎭 <b>Scenarios</b>"]
        for s in scenarios:
            inv = s["invalidation"]
            inv_str = f"{inv:.2f}" if isinstance(inv, (int, float)) else str(inv)
            lines.append(
                f"• {s['name']} — {s['probability']}%\n"
                f"   Триггер: {s['trigger']}\n"
                f"   Цель 1: {s['target1']:.2f} | Цель 2: {s['target2']:.2f}\n"
                f"   Отмена сценария: {inv_str}"
            )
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
        return _truncate(core, _TG_MESSAGE_LIMIT)

    combined = core + "\n" + zones_block
    if len(combined) <= _TG_MESSAGE_LIMIT:
        return combined

    return _truncate(core, _TG_MESSAGE_LIMIT) + _TG_SPLIT_MARKER + _truncate(zones_block, _TG_MESSAGE_LIMIT)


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
