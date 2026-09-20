"""
Market Analysis service for XAUUSD (Gold).

Unlike Market Overview (a quick snapshot), Market Analysis answers a
specific question the trader asks BEFORE considering an entry: "are
current structural conditions favorable, or is it better to wait?"

It reuses the data-fetching and heuristic building blocks already defined
in app/market_overview.py (trend/structure detection, swing points,
liquidity, order blocks, AI call pattern) and adds:

  - per-timeframe structure WITH recency (how many candles ago it shifted)
  - Fair Value Gap detection (new)
  - Premium/Discount zone (reuses the same logic as market_overview)
  - Momentum via RSI (reuses technical_analysis.calculate_rsi)
  - Momentum/price divergence detection (new)
  - Multi-timeframe alignment score (new)
  - Confluence detection between Order Blocks / FVG / Liquidity (new)
  - An explicit qualitative Verdict: "Conditions Favorable" vs "Better to
    Wait" — NOT a trading signal (no Entry/SL/TP/Buy/Sell/Confidence).

⚠️  DISCLAIMER: same as market_overview.py — these are heuristics based on
simple swing-point/EMA/RSI detection, not professional SMC/ICT-grade
analysis, and must not be treated as a trading signal.
"""

from __future__ import annotations

import json
import logging

import pandas as pd

from app.assets import get_asset
from app.config import settings
from app.market_overview import (
    _detect_structure,
    _download_ohlc,
    _find_liquidity,
    _find_order_blocks,
    _find_swing_points,
    _levels_near_price,
    _news_risk_block,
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


# ---------------------------------------------------------------------------
# Per-timeframe structure + recency
# ---------------------------------------------------------------------------

def _detect_structure_with_recency(df: pd.DataFrame) -> tuple[str, int]:
    """
    Reuse market_overview._detect_structure() as the classifier, but also
    figure out HOW MANY CANDLES AGO the label last changed, by re-running
    the same classifier on progressively shorter trailing windows.
    """
    if df is None or df.empty or len(df) < 51:
        return "Range", 0

    current_label = _detect_structure(df)
    max_steps = min(_STRUCTURE_RECENCY_MAX_LOOKBACK, len(df) - 51)

    candles_ago = max_steps
    for i in range(1, max_steps + 1):
        sub = df.iloc[: len(df) - i]
        if len(sub) < 51:
            candles_ago = i - 1
            break
        prior_label = _detect_structure(sub)
        if prior_label != current_label:
            candles_ago = i - 1
            break
        candles_ago = i

    return current_label, candles_ago


def _structure_bias(label: str) -> str:
    """Classify a structure label as bullish-aligned / bearish-aligned / neutral."""
    if label in ("Bullish Trend", "Bullish Pullback"):
        return "bullish"
    if label in ("Bearish Trend", "Bearish Pullback"):
        return "bearish"
    return "neutral"


def _alignment_score(structures: dict[str, str]) -> tuple[int, int, str, str]:
    """
    Count how many of the 4 timeframes agree on the same directional bias.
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

    if agree_count >= 3:
        desc = "strong agreement"
    elif agree_count == 2:
        desc = "mixed, transitional phase"
    else:
        desc = "weak / divergent"

    return agree_count, total, overall_bias, desc


# ---------------------------------------------------------------------------
# Premium/Discount range — last significant impulse leg (new, replaces the
# "2 nearest swing points" approach which could mix highs/lows from
# unrelated legs and misframe the range)
# ---------------------------------------------------------------------------

def _find_impulse_leg_range(
    df: pd.DataFrame, current_price: float, lookback: int = 100
) -> tuple[float, float]:
    """
    Frame the Premium/Discount range using the most recent significant
    swing high and the most recent significant swing low (the actual last
    impulse leg), instead of just the 2 nearest swing points in each
    direction — which can pair a resistance and a support from two
    completely different legs and produce a range that doesn't reflect
    any real move.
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

    # Fallback: no clean two-sided leg found — use the high/low of the
    # lookback window itself rather than an arbitrary +-1% padding.
    window = df.tail(lookback) if len(df) >= lookback else df
    return float(window["High"].max()), float(window["Low"].min())


# ---------------------------------------------------------------------------
# Fair Value Gap detection (new — does not exist in market_overview.py)
# ---------------------------------------------------------------------------

def _find_fvg(df: pd.DataFrame) -> tuple[str | None, str | None]:
    """
    Heuristic 3-candle Fair Value Gap detection on the last ~60 candles:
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

        # Bullish FVG: gap between prev high and next low
        if prev_high < next_low:
            gap_low = prev_high
            gap_high = next_low
            # "unfilled" check: a single later candle whose Low has already
            # dipped back down into the gap (Low <= gap_high) counts as filled.
            # (Previously this checked two independent .any() conditions that
            # could each be satisfied by a *different* candle, which could
            # mark an already-filled gap as still open.)
            later = data.iloc[i + 2 :]
            filled = (later["Low"] <= gap_high).any()
            if not filled:
                bullish_fvg = f"{gap_low:.2f}-{gap_high:.2f}"

        # Bearish FVG: gap between prev low and next high
        if prev_low > next_high:
            gap_low = next_high
            gap_high = prev_low
            # Same single-candle fix: any later candle whose High has already
            # traded back up into the gap (High >= gap_low) counts as filled.
            later = data.iloc[i + 2 :]
            filled = (later["High"] >= gap_low).any()
            if not filled:
                bearish_fvg = f"{gap_low:.2f}-{gap_high:.2f}"

    return bullish_fvg, bearish_fvg


# ---------------------------------------------------------------------------
# Momentum (RSI-based, reusing technical_analysis.calculate_rsi)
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


def _detect_divergence(df: pd.DataFrame) -> str | None:
    """
    Compare the last two swing highs (or lows) in price vs RSI at those
    same points to flag classic bullish/bearish divergence.
    """
    if df is None or len(df) < 60:
        return None

    swing = _find_swing_points(df, lookback=40)
    if len(swing) < 2:
        return None

    rsi = calculate_rsi(df["Close"])
    swing = swing.copy()
    swing["rsi"] = rsi.reindex(swing.index)
    swing = swing.dropna(subset=["rsi"])
    if len(swing) < 2:
        return None

    last_two = swing.tail(2)
    p1, p2 = last_two.iloc[0], last_two.iloc[1]

    # Bearish divergence: higher high in price, not confirmed by RSI
    if p2["High"] > p1["High"] and p2["rsi"] < p1["rsi"]:
        return "⚠ Bearish Divergence: Price made a higher high, momentum did not"

    # Bullish divergence: lower low in price, not confirmed by RSI
    if p2["Low"] < p1["Low"] and p2["rsi"] > p1["rsi"]:
        return "⚠ Bullish Divergence: Price made a lower low, momentum did not"

    return None


# ---------------------------------------------------------------------------
# Confluence detection (new)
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
    # overlap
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
) -> tuple[str, str]:
    """
    Rule (documented, easy to tune later):
      Favorable if:
        - alignment >= 3/4 timeframes agree on a direction, AND
        - a confluence zone matching that same direction was found, AND
        - no divergence contradicts that direction, AND
        - momentum and premium/discount zone do not contradict the bias.
      If everything aligns except momentum/zone → "Favorable Bias, Wait for Confirmation".
      Otherwise: Wait.
    """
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
                f"{agree_count}/4 timeframes aligned {overall_bias}, but price sits in "
                f"{premium_discount} with {momentum_label} momentum — "
                f"wait for pullback/confirmation before treating this as favorable"
            )
            return "⚠️ Favorable Bias, Wait for Confirmation", reason

        reason = (
            f"{agree_count}/4 timeframes aligned {overall_bias} and price is at a confluence zone"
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
# Main entry point
# ---------------------------------------------------------------------------

def get_premium_discount_zone(high: float, low: float, price: float) -> dict:
    """Classify the current impulse range; equilibrium is strictly within 45-55%."""
    import math
    if not all(math.isfinite(value) for value in (high, low, price)) or high <= low:
        return {"zone": "equilibrium", "percent": None, "invalid_range": True}
    percent = (price - low) / (high - low) * 100
    # Extract the existing rule so boundaries and invalid ranges are testable.
    zone = "equilibrium" if 45 < percent < 55 else "premium" if percent >= 55 else "discount"
    return {"zone": zone, "percent": percent, "invalid_range": False}


def build_market_analysis() -> dict:
    """Main entry point used by telegram_handlers.py."""
    asset = "XAUUSD"
    cfg = get_asset(asset)

    try:
        daily, daily_source = _download_ohlc(asset, period="6mo", interval="1d")
    except Exception as exc:
        logger.warning("market_analysis: daily tf fetch failed: %s", exc)
        daily, daily_source = pd.DataFrame(), "unknown"

    try:
        h4, h4_source = _download_ohlc(asset, period="60d", interval="4h")
    except Exception as exc:
        logger.warning("market_analysis: 4h tf fetch failed: %s", exc)
        h4, h4_source = pd.DataFrame(), "unknown"

    try:
        h1, h1_source = _download_ohlc(asset, period="60d", interval="1h")
    except Exception as exc:
        logger.warning("market_analysis: 1h tf fetch failed: %s", exc)
        h1, h1_source = pd.DataFrame(), "unknown"

    try:
        m15, m15_source = _download_ohlc(asset, period="60d", interval="15m")
    except Exception as exc:
        logger.warning("market_analysis: 15m tf fetch failed: %s", exc)
        m15, m15_source = pd.DataFrame(), "unknown"

    current_price = (
        float(m15["Close"].iloc[-1]) if not m15.empty else
        float(h1["Close"].iloc[-1]) if not h1.empty else
        float(h4["Close"].iloc[-1]) if not h4.empty else
        float(daily["Close"].iloc[-1]) if not daily.empty else
        0.0
    )

    # --- per-timeframe structure + recency ---
    tf_frames = {"Daily": daily, "4H": h4, "1H": h1, "15M": m15}
    structures: dict[str, str] = {}
    recency: dict[str, int] = {}
    for tf_name, tf_df in tf_frames.items():
        label, ago = _detect_structure_with_recency(tf_df)
        structures[tf_name] = label
        recency[tf_name] = ago

    agree_count, total_tf, overall_bias, alignment_desc = _alignment_score(structures)
    alignment_text = f"{agree_count}/{total_tf} {overall_bias.capitalize()} — {alignment_desc}"

    # --- swing levels / liquidity (reused from market_overview) ---
    swing_df = _find_swing_points(h1 if not h1.empty else h4, lookback=100)
    resistances = _levels_near_price(swing_df, current_price, n=2, direction="resistance")
    supports = _levels_near_price(swing_df, current_price, n=2, direction="support")
    buy_liq, sell_liq = _find_liquidity(swing_df, current_price)

    # --- order blocks + FVG (OB reused, FVG new) ---
    ob_source = h4 if not h4.empty else h1
    bull_ob, bear_ob = _find_order_blocks(ob_source)
    bull_fvg, bear_fvg = _find_fvg(ob_source)

    # --- premium / discount (framed by the last real impulse leg, not
    # just the 2 nearest swing points) ---
    high, low = _find_impulse_leg_range(
        h1 if not h1.empty else h4, current_price, lookback=100
    )
    zone = get_premium_discount_zone(high, low, current_price)
    premium_discount = {"equilibrium": "Equilibrium", "premium": "Premium Zone", "discount": "Discount Zone"}[zone["zone"]]

    # --- momentum + divergence (new) ---
    momentum_source = h1 if not h1.empty else h4
    momentum_label, rsi_value = _momentum_label(momentum_source)
    divergence_text = _detect_divergence(momentum_source)

    # --- confluence (new) ---
    confluence_text = _find_confluence(bull_ob, bear_ob, bull_fvg, bear_fvg, current_price)

    # --- verdict (new) ---
    verdict_label, verdict_reason = _build_verdict(
        agree_count, overall_bias, confluence_text, divergence_text,
        premium_discount, momentum_label,
    )

    news_text = _news_risk_block()

    data_source = (
        m15_source if not m15.empty else
        h1_source if not h1.empty else
        h4_source if not h4.empty else
        daily_source if not daily.empty else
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
    }


def format_market_analysis(ma: dict) -> str:
    """Render the analysis dict into the exact Telegram message format."""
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
    for tf in ("Daily", "4H", "1H", "15M"):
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
    return _truncate("\n".join(lines))