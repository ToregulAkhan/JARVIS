"""
Session engine — analyse price action within a specific trading session
(Asian, London, or New York).
"""

from __future__ import annotations

import logging
from datetime import datetime, timezone

import pandas as pd
import yfinance as yf

from app.assets import get_asset

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Session time ranges (UTC)
# ---------------------------------------------------------------------------

SESSION_TIMES: dict[str, tuple[int, int]] = {
    "asian": (0, 8),
    "london": (7, 16),
    "newyork": (12, 21),
}

# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------


def get_session_summary(asset: str, session: str) -> dict:
    """
    Return a summary of the most recently completed trading session for *asset*.

    Parameters
    ----------
    asset : str
        Canonical or alias ticker (resolved via ``get_asset()``).
    session : str
        One of ``"asian"``, ``"london"``, ``"newyork"``.

    Returns
    -------
    dict
        On success::

            {
                "session": ...,
                "range_high": ...,
                "range_low": ...,
                "direction": "up" | "down" | "flat",
                "volatility_level": "low" | "medium" | "high",
            }

        On error::

            {"session": ..., "error": "..."}
    """
    # --- Validate session ---------------------------------------------------
    if session not in SESSION_TIMES:
        return {"session": session, "error": f"Unknown session: {session}"}

    # --- Resolve asset ------------------------------------------------------
    cfg = get_asset(asset)
    if not cfg:
        return {"session": session, "error": f"Unknown asset: {asset}"}

    yfinance_symbol = cfg["yfinance"]

    # --- Download 1-hour candles --------------------------------------------
    try:
        df = yf.download(
            yfinance_symbol,
            period="5d",
            interval="1h",
            progress=False,
            auto_adjust=True,
        )
    except Exception as exc:
        logger.exception("yfinance download failed for %s", asset)
        return {"session": session, "error": str(exc)}

    if df.empty:
        return {"session": session, "error": "No data returned from yfinance"}

    # --- Normalise columns (handle MultiIndex if present) -------------------
    # With auto_adjust=True and a single ticker, columns are flat strings,
    # but we guard against the MultiIndex case anyway.
    if isinstance(df.columns, pd.MultiIndex):
        # Single ticker — take the first (and only) level-1 value
        ticker_col = df.columns.get_level_values(1).unique()
        if len(ticker_col) == 1:
            df = df.xs(key=ticker_col[0], axis=1, level=1)
        else:
            return {
                "session": session,
                "error": "Multi-ticker dataframe returned — expected single asset",
            }

    # --- Ensure timezone-aware UTC index ------------------------------------
    if df.index.tz is None:
        df.index = df.index.tz_localize("UTC")
    else:
        df.index = df.index.tz_convert("UTC")

    # --- Filter candles that belong to the requested session ----------------
    session_start_hour, session_end_hour = SESSION_TIMES[session]
    # Candles at hour H belong to the session when:
    #   session_start_hour <= H < session_end_hour
    mask = (df.index.hour >= session_start_hour) & (
        df.index.hour < session_end_hour
    )
    session_candles = df[mask].copy()

    if session_candles.empty:
        return {
            "session": session,
            "error": f"No candles found for {session} session in date range",
        }

    # --- Group by calendar date to identify individual sessions -------------
    session_candles["_date"] = session_candles.index.date

    now_utc = datetime.now(timezone.utc)
    unique_dates = sorted(session_candles["_date"].unique(), reverse=True)

    completed_date = None
    for d in unique_dates:
        # The session is considered complete when its end hour has passed
        session_end = pd.Timestamp(d).tz_localize(
            "UTC"
        ) + pd.Timedelta(hours=session_end_hour)
        if session_end <= now_utc:
            completed_date = d
            break

    if completed_date is None:
        return {
            "session": session,
            "error": "No completed session found in available data",
        }

    session_data = session_candles[
        session_candles["_date"] == completed_date
    ].drop(columns="_date")

    if session_data.empty:
        return {
            "session": session,
            "error": f"Empty data slice for completed session {completed_date}",
        }

    # --- Compute summary metrics --------------------------------------------
    range_high = float(session_data["High"].max())
    range_low = float(session_data["Low"].min())

    session_open = float(session_data["Open"].iloc[0])
    session_close = float(session_data["Close"].iloc[-1])

    # Direction — 0.1 % threshold to avoid noise
    threshold = session_open * 0.001
    if session_close > session_open + threshold:
        direction = "up"
    elif session_close < session_open - threshold:
        direction = "down"
    else:
        direction = "flat"

    # Volatility — range as percentage of mid-price
    avg_price = (range_high + range_low) / 2.0
    range_pct = ((range_high - range_low) / avg_price * 100.0) if avg_price > 0 else 0.0

    if range_pct < 0.3:
        volatility_level = "low"
    elif range_pct < 0.8:
        volatility_level = "medium"
    else:
        volatility_level = "high"

    return {
        "session": session,
        "range_high": range_high,
        "range_low": range_low,
        "direction": direction,
        "volatility_level": volatility_level,
    }