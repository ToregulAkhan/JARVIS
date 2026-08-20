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


# Drop-in helper so we don't need to import technical_analysis directly.
def _download_ohlc(
    asset: str,
    period: str = "60d",
    interval: str = "1h",
) -> tuple[pd.DataFrame, str]:
    """Download OHLCV via priority: Twelve Data → yfinance.
    Returns (DataFrame, source) where source is 'twelvedata' or 'yfinance'.
    """
    cfg = get_asset(asset)
    if not cfg:
        raise ValueError(f"Unknown asset: {asset}")

    # Try Twelve Data first
    if is_twelvedata_available():
        df = get_twelvedata_ohlc(symbol=asset, timeframe=interval, count=300)
        if df is not None and not df.empty:
            logger.info(f"Using Twelve Data for {asset}/{interval}")
            return _normalize_ohlc(df), "twelvedata"
        else:
            logger.info(f"Twelve Data unavailable/exhausted for {asset}, falling back to yfinance")

    # Fallback to yfinance
    df = yf.download(
        cfg["yfinance"],
        period=period,
        interval=interval,
        progress=False,
        auto_adjust=True,
    )
    if df is None or df.empty:
        raise RuntimeError(
            f"Could not fetch market data for {asset} ({cfg['yfinance']})."
        )
    return _normalize_ohlc(df), "yfinance"

def _detect_trend(df: pd.DataFrame) -> str:
    """Heuristic trend detection using EMA50 vs close (🟢/🔴)."""
    if len(df) < 51:
        return "⚪"
    ema50 = df["Close"].ewm(span=50, adjust=False).mean()
    last_close = float(df["Close"].iloc[-1])
    last_ema = float(ema50.iloc[-1])
    return "🟢" if last_close > last_ema else "🔴"


def _detect_structure(hourly: pd.DataFrame) -> str:
    """
    Heuristic market structure classification for XAUUSD:
    Bullish Trend / Bearish Trend / Bullish Pullback / Bearish Pullback / Range.

    Senior TF (4H/1H) gives primary trend, junior TF (1H/15M) gives micro.
    """
    if len(hourly) < 30:
        return "Range"

    ema20 = hourly["Close"].ewm(span=20, adjust=False).mean()
    ema50 = hourly["Close"].ewm(span=50, adjust=False).mean()

    senior = hourly.iloc[-50:] if len(hourly) >= 50 else hourly
    senior_ema = senior["Close"].ewm(span=20, adjust=False).mean()

    last = float(hourly["Close"].iloc[-1])
    last_ema20 = float(ema20.iloc[-1])
    last_ema50 = float(ema50.iloc[-1])
    last_senior = float(senior_ema.iloc[-1])

    bull_senior = last_senior > float(
        senior["Close"].ewm(span=50, adjust=False).mean().iloc[-1]
    )
    bull_junior = last > last_ema20 > last_ema50
    bear_junior = last < last_ema20 < last_ema50

    if bull_senior and bull_junior:
        return "Bullish Trend"
    if (not bull_senior) and bear_junior:
        return "Bearish Trend"
    if bull_senior and not bull_junior:
        return "Bullish Pullback"
    if (not bull_senior) and not bear_junior:
        return "Bearish Pullback"
    return "Range"


def _find_swing_points(df: pd.DataFrame, lookback: int = 100) -> pd.DataFrame:
    """
    Very simple swing-point detector on the HIGH / LOW series.
    Returns the subset of `df` where each row is either a swing high or swing low.
    """
    if len(df) < 5:
        return df.iloc[:0]

    highs = df["High"].values
    lows = df["Low"].values
    n = len(df)

    is_swing = np.zeros(n, dtype=bool)
    half = lookback // 2 if lookback else 25

    for i in range(half, n - half):
        # swing high
        if highs[i] == max(highs[i - half : i + half + 1]):
            is_swing[i] = True
        # swing low
        elif lows[i] == min(lows[i - half : i + half + 1]):
            is_swing[i] = True

    return df[is_swing].copy()


def _levels_near_price(
    swing: pd.DataFrame,
    current_price: float,
    n: int = 2,
    direction: str = "resistance",
) -> list[float]:
    """
    Return up to `n` swing points above (resistance) or below (support)
    the current price, sorted by proximity.
    """
    if swing.empty or n <= 0:
        return []

    prices = swing["High"].values if direction == "resistance" else swing["Low"].values
    if direction == "resistance":
        candidates = sorted({float(p) for p in prices if p > current_price})
    else:
        candidates = sorted({float(p) for p in prices if p < current_price}, reverse=True)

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


def _find_order_blocks(df: pd.DataFrame) -> tuple[str | None, str | None]:
    """
    Heuristic order block detection on the last ~60 candles:
      Bullish OB = last down candle before a 3-candle up impulse breakout.
      Bearish OB = last up candle before a 3-candle down impulse breakdown.
    Returns first active (untaken) OB of each type in "HHH:LLL" string format.
    """
    if len(df) < 30:
        return None, None

    data = df.tail(60).copy()
    data["body"] = (data["Close"] - data["Open"]).abs()

    bullish_ob: str | None = None
    bearish_ob: str | None = None

    # Start from 1 so we can catch OB at index 0 too
    for i in range(1, len(data) - 3):
        # Bullish impulse
        if (
            data["Close"].iloc[i + 1] > data["High"].iloc[i]
            and data["Close"].iloc[i + 2] > data["Close"].iloc[i + 1]
            and data["Close"].iloc[i + 3] > data["Close"].iloc[i + 2]
        ):
            ob_low = float(data["Low"].iloc[i])
            ob_high = float(data["High"].iloc[i])
            bullish_ob = f"{ob_low:.2f}-{ob_high:.2f}"

        # Bearish impulse
        if (
            data["Close"].iloc[i + 1] < data["Low"].iloc[i]
            and data["Close"].iloc[i + 2] < data["Close"].iloc[i + 1]
            and data["Close"].iloc[i + 3] < data["Close"].iloc[i + 2]
        ):
            ob_low = float(data["Low"].iloc[i])
            ob_high = float(data["High"].iloc[i])
            bearish_ob = f"{ob_low:.2f}-{ob_high:.2f}"

    return bullish_ob, bearish_ob


def _news_risk_block() -> str:
    """Return formatted news risk string using calendar_engine cache."""
    try:
        events = get_today_events(min_importance="high", allowed_currencies={"USD"})
        if not events:
            return "No High Impact News"

        now = pd.Timestamp.now(tz="UTC")
        lines: list[str] = []
        for e in events:
            evt_time = e.get("time", "")
            if not evt_time:
                continue
            try:
                evt_dt = pd.Timestamp.now(tz="UTC").replace(
                    hour=int(evt_time.split(":")[0]),
                    minute=int(evt_time.split(":")[1]),
                )
            except Exception:
                continue

            delta = (evt_dt - now).total_seconds()
            if delta < 0:
                lines.append(f"🔴 {e['event']} ({e['country']}) — started")
            else:
                hours = int(delta // 3600)
                minutes = int((delta % 3600) // 60)
                # Only show if in the next 12 hours
                if hours < 12:
                    lines.append(
                        f"🔴 {e['event']} ({e['country']}) — in {hours}h {minutes}m"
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
    try:
        daily, _ = _download_ohlc(asset, period="6mo", interval="1d")
    except Exception as exc:
        logger.warning("daily tf fetch failed: %s", exc)
        daily = pd.DataFrame()

    try:
        h4, _ = _download_ohlc(asset, period="60d", interval="4h")
    except Exception as exc:
        logger.warning("4h tf fetch failed: %s", exc)
        h4 = pd.DataFrame()

    try:
        h1, _ = _download_ohlc(asset, period="60d", interval="1h")
    except Exception as exc:
        logger.warning("1h tf fetch failed: %s", exc)
        h1 = pd.DataFrame()

    try:
        m15, _ = _download_ohlc(asset, period="60d", interval="15m")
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
    swing_df = _find_swing_points(h1 if not h1.empty else h4, lookback=100)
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

    m5, _ = _download_ohlc(asset, period="5d", interval="5m")
    if m5 is None or m5.empty:
        raise RuntimeError(f"Could not fetch 5M chart data for {asset}")

    # _download_ohlc already normalizes MultiIndex columns via _normalize_ohlc.
    ohlc = m5[["Open", "High", "Low", "Close"]].copy()

    fig, _ = mpf.plot(
        ohlc,
        type="candle",
        style="charles",
        title=f"{cfg['name']} ({asset}) - 5M",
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


