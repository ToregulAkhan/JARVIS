"""
Sentiment aggregation engine.

Computes a weighted sentiment summary for a given asset
based on Signal records in the database.
"""

from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone

from sqlalchemy.orm import Session

from app.models import Signal

logger = logging.getLogger(__name__)


def _utc_now() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def get_sentiment_summary(db: Session, asset: str, hours: int = 24) -> dict:
    """
    Compute weighted sentiment for *asset* over the last *hours*.

    Returns
    -------
    dict with keys:
        sentiment       – "Bullish" | "Bearish" | "Neutral"
        bullish_pct     – float
        bearish_pct     – float
        neutral_pct     – float
        based_on_signals – int
    """
    cutoff = _utc_now() - timedelta(hours=hours)

    signals = (
        db.query(Signal)
        .filter(
            Signal.asset == asset,
            Signal.created_at >= cutoff,
        )
        .all()
    )

    if not signals:
        return {
            "sentiment": "Neutral",
            "bullish_pct": 0.0,
            "bearish_pct": 0.0,
            "neutral_pct": 0.0,
            "based_on_signals": 0,
        }

    up_weight = 0.0
    down_weight = 0.0
    neutral_weight = 0.0

    for s in signals:
        conf = s.confidence or 0.0
        direction = (s.direction or "").strip().upper()
        if direction == "UP":
            up_weight += conf
        elif direction == "DOWN":
            down_weight += conf
        else:
            neutral_weight += conf

    total = up_weight + down_weight + neutral_weight

    if total > 0:
        bullish_pct = round((up_weight / total) * 100, 1)
        bearish_pct = round((down_weight / total) * 100, 1)
        neutral_pct = round((neutral_weight / total) * 100, 1)
    else:
        bullish_pct = bearish_pct = neutral_pct = 0.0

    # Determine sentiment – "clearly dominates" means > 50 %
    if bullish_pct > 50:
        sentiment = "Bullish"
    elif bearish_pct > 50:
        sentiment = "Bearish"
    else:
        sentiment = "Neutral"

    return {
        "sentiment": sentiment,
        "bullish_pct": bullish_pct,
        "bearish_pct": bearish_pct,
        "neutral_pct": neutral_pct,
        "based_on_signals": len(signals),
    }