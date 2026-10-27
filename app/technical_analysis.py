"""
Universal technical analysis module.

All functions accept an asset ticker and resolve Yahoo Finance symbols
via app/assets.py — no hardcoded instruments.
"""

from __future__ import annotations

import logging
import time
from io import BytesIO

import threading

import matplotlib

matplotlib.use("Agg")
from matplotlib.figure import Figure
from matplotlib.backends.backend_agg import FigureCanvasAgg
import pandas as pd

from app.assets import get_asset, normalize_ticker
from app.config import settings
from app.market_overview import _download_ohlc

logger = logging.getLogger(__name__)

# Per-asset in-memory cache {ticker: {image_bytes, rsi_value, status, ts}}
_rsi_cache: dict[str, dict] = {}
_RSI_LOCK = threading.RLock()


def calculate_rsi(series: pd.Series, period: int = 14) -> pd.Series:
    delta = series.diff()
    gain = delta.where(delta > 0, 0.0)
    loss = -delta.where(delta < 0, 0.0)

    avg_gain = gain.rolling(period).mean()
    avg_loss = loss.rolling(period).mean()

    rs = avg_gain / avg_loss.replace(0, pd.NA)
    rsi = 100 - (100 / (1 + rs))
    rsi = rsi.mask(avg_loss == 0, 100.0)
    rsi = rsi.mask((avg_gain == 0) & (avg_loss == 0), 50.0)
    return rsi.astype(float)


def _rsi_status(value: float) -> str:
    if value >= 70:
        return "🔴 Overbought"
    if value <= 30:
        return "🟢 Oversold"
    return "🟡 Neutral"


def _download_close(asset: str, period: str = "30d", interval: str = "4h") -> pd.Series:
    cfg = get_asset(asset)
    if not cfg:
        raise ValueError(f"Unknown asset: {asset}")

    # Shared downloader, forced to yfinance only — Twelve Data's free-tier
    # quota (800/day) is reserved for Market Analysis (app/market_analysis.py),
    # which is the only feature worth spending it on. This path backs the
    # RSI chart, technical summary, and the asset-report endpoint that
    # trades.js polls every 60s — all fine on yfinance's unlimited feed.
    # yfinance itself does NOT support interval="4h" either; _download_ohlc
    # builds it by resampling 1h bars.
    df, _source = _download_ohlc(asset, period=period, interval=interval, source="yfinance")

    if df.empty:
        raise RuntimeError(
            f"Could not fetch market data for {asset} ({cfg['yfinance']})."
        )

    close = df["Close"]
    if isinstance(close, pd.DataFrame):
        close = close.squeeze(axis=1)
    return close


def generate_rsi_chart(asset: str, force_refresh: bool = False) -> tuple[bytes, float, str]:
    """
    Build price + RSI(14) chart for any supported asset.

    Returns: (image_bytes, rsi_value, status_text)
    """
    ticker = normalize_ticker(asset)
    cfg = get_asset(ticker)
    if not cfg:
        raise ValueError(f"Unknown asset: {asset}")

    now = time.time()
    with _RSI_LOCK:
        cached = _rsi_cache.get(ticker, {})
        cache_age = now - cached.get("ts", 0)

        if (
            not force_refresh
            and cached.get("image_bytes") is not None
            and cache_age < settings.RSI_CACHE_TTL_SECONDS
        ):
            logger.debug(f"RSI cache hit for {ticker} (age {cache_age:.0f}s)")
            return cached["image_bytes"], cached["rsi_value"], cached["status"]

    close = _download_close(ticker)
    rsi = calculate_rsi(close)

    last_rsi = rsi.iloc[-1]
    if isinstance(last_rsi, pd.Series):
        last_rsi = last_rsi.iloc[0]

    if pd.isna(last_rsi):
        raise RuntimeError(
            f"Insufficient data to calculate RSI for {ticker} (need ≥14 bars)."
        )

    last_rsi = float(last_rsi)
    status = _rsi_status(last_rsi)
    display = f"{cfg['emoji']} {cfg['name']} ({ticker})"

    fig = Figure(figsize=(10, 6), dpi=120)
    canvas = FigureCanvasAgg(fig)
    ax_price = fig.add_subplot(211)
    ax_rsi = fig.add_subplot(212)

    ax_price.plot(close.index, close.values)
    ax_price.set_title(display)
    ax_price.grid(True)

    ax_rsi.plot(rsi.index, rsi.values)
    ax_rsi.axhline(70, linestyle="--", color="red", alpha=0.5)
    ax_rsi.axhline(30, linestyle="--", color="green", alpha=0.5)
    ax_rsi.set_ylim(0, 100)
    ax_rsi.set_title("RSI (14) — 4H")
    ax_rsi.grid(True)

    fig.tight_layout()
    buffer = BytesIO()
    canvas.print_png(buffer)

    buffer.seek(0)
    image_bytes = buffer.getvalue()

    with _RSI_LOCK:
        _rsi_cache[ticker] = {
            "image_bytes": image_bytes,
            "rsi_value": last_rsi,
            "status": status,
            "ts": now,
        }

    return image_bytes, last_rsi, status


def get_technical_summary(asset: str) -> dict:
    """
    Lightweight technical snapshot for the dashboard «Technical Analysis» button.
    """
    ticker = normalize_ticker(asset)
    cfg = get_asset(ticker)
    if not cfg:
        raise ValueError(f"Unknown asset: {asset}")

    close = _download_close(ticker, period="60d", interval="1d")
    rsi_daily = calculate_rsi(close)

    last_close = float(close.iloc[-1])
    prev_close = float(close.iloc[-2]) if len(close) >= 2 else last_close
    change_pct = ((last_close - prev_close) / prev_close * 100) if prev_close else 0.0

    rsi_val = rsi_daily.iloc[-1]
    if isinstance(rsi_val, pd.Series):
        rsi_val = rsi_val.iloc[0]
    rsi_val = float(rsi_val) if not pd.isna(rsi_val) else None

    sma20 = close.rolling(20).mean().iloc[-1]
    sma50 = close.rolling(50).mean().iloc[-1]
    sma20 = float(sma20) if not pd.isna(sma20) else None
    sma50 = float(sma50) if not pd.isna(sma50) else None

    trend = "—"
    if sma20 is not None and sma50 is not None:
        if last_close > sma20 > sma50:
            trend = "🟢 Bullish (price > SMA20 > SMA50)"
        elif last_close < sma20 < sma50:
            trend = "🔴 Bearish (price < SMA20 < SMA50)"
        else:
            trend = "🟡 Mixed / consolidating"

    return {
        "ticker": ticker,
        "name": cfg["name"],
        "emoji": cfg["emoji"],
        "last_price": last_close,
        "change_pct": round(change_pct, 2),
        "rsi_daily": round(rsi_val, 1) if rsi_val is not None else None,
        "rsi_status": _rsi_status(rsi_val) if rsi_val is not None else "—",
        "sma20": round(sma20, 4) if sma20 is not None else None,
        "sma50": round(sma50, 4) if sma50 is not None else None,
        "trend": trend,
    }
