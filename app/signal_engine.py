"""
News processing → signal creation → signal strength calculation.

All functions are asset-aware. Asset metadata lives in app/assets.py.
"""

from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone

from sqlalchemy import and_
from sqlalchemy.orm import Session

from app.ai_analyzer import analyze_news
from app.assets import (
    all_tickers,
    get_asset,
    is_relevant_to_asset,
    normalize_ticker,
)
from app.models import News, NewsAssetProcessing, Signal
from app.outcomes import create_outcome_for_signal

logger = logging.getLogger(__name__)


def _utc_now() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def normalize_direction(direction: str) -> str:
    d = (direction or "").strip().upper()
    if d in {"UP", "LONG", "BUY", "BULLISH"}:
        return "UP"
    if d in {"DOWN", "SHORT", "SELL", "BEARISH"}:
        return "DOWN"
    if d in {"NEUTRAL", "FLAT", "HOLD"}:
        return "NEUTRAL"
    return d


def _is_processed_for(db: Session, news_id: int, asset: str) -> bool:
    ticker = normalize_ticker(asset)
    return (
        db.query(NewsAssetProcessing)
        .filter(
            NewsAssetProcessing.news_id == news_id,
            NewsAssetProcessing.asset == ticker,
        )
        .first()
        is not None
    )


def _mark_processed(db: Session, news_id: int, asset: str) -> None:
    ticker = normalize_ticker(asset)
    if _is_processed_for(db, news_id, ticker):
        return
    db.add(NewsAssetProcessing(news_id=news_id, asset=ticker, processed_at=_utc_now()))


def _create_signal_from_ai(
    db: Session,
    news_item: News,
    asset_data: dict,
    expected_asset: str,
) -> Signal | None:
    ticker = normalize_ticker(asset_data.get("ticker") or expected_asset)
    if ticker != normalize_ticker(expected_asset):
        return None

    direction = normalize_direction(asset_data.get("direction") or "")
    confidence = asset_data.get("confidence")
    reasoning = asset_data.get("reasoning", "")

    if not direction or confidence is None:
        logger.warning(
            f"Incomplete AI response for '{news_item.title}' / {ticker}: {asset_data!r}"
        )
        return None

    try:
        confidence = float(confidence)
    except (TypeError, ValueError):
        logger.warning(f"Invalid confidence for '{news_item.title}': {confidence!r}")
        return None

    confidence = max(0.0, min(100.0, confidence))

    signal = Signal(
        news_id=news_item.id,
        asset=ticker,
        direction=direction,
        confidence=confidence,
        reasoning=reasoning,
    )
    db.add(signal)
    db.flush()
    signal.signal_strength = _calculate_signal_strength(db, signal)
    create_outcome_for_signal(db, signal)
    return signal


def process_news_for_asset(db: Session, news_item: News, asset: str) -> list[Signal]:
    """Analyze a single news item for one asset. Returns new signals."""
    ticker = normalize_ticker(asset)
    if not get_asset(ticker):
        raise ValueError(f"Unknown asset: {asset}")

    if _is_processed_for(db, news_item.id, ticker):
        return []

    title = news_item.title or ""

    if not is_relevant_to_asset(title, ticker):
        _mark_processed(db, news_item.id, ticker)
        return []

    logger.info(f"Analyzing [{ticker}]: {title}")

    ai_result = analyze_news(title, ticker)

    if ai_result is None:
        logger.warning(
            f"AI unavailable for '{title}' / {ticker} — leaving unprocessed"
        )
        return []

    signals: list[Signal] = []
    for asset_data in ai_result:
        signal = _create_signal_from_ai(db, news_item, asset_data, ticker)
        if signal:
            signals.append(signal)

    _mark_processed(db, news_item.id, ticker)
    return signals


def process_unprocessed_news(
    db: Session,
    asset: str | None = None,
) -> list[Signal]:
    """
    Process news items not yet analyzed for the given asset(s).

    asset=None → process all supported tickers.
    asset='EURUSD' → only EURUSD.
    """
    targets = [normalize_ticker(asset)] if asset else all_tickers()

    recent_news = (
        db.query(News).filter(News.archived_at.is_(None))
        .order_by(News.fetched_at.desc())
        .limit(200)
        .all()
    )

    fresh_signals: list[Signal] = []

    for news_item in recent_news:
        for ticker in targets:
            if _is_processed_for(db, news_item.id, ticker):
                continue
            signals = process_news_for_asset(db, news_item, ticker)
            fresh_signals.extend(signals)

    db.commit()

    for signal in fresh_signals:
        db.refresh(signal)

    logger.info(f"Created {len(fresh_signals)} signal(s)")
    return fresh_signals


def filter_news_for_asset(db: Session, asset: str, limit: int = 10) -> list[News]:
    """Return recent news headlines relevant to the given asset."""
    ticker = normalize_ticker(asset)
    recent = (
        db.query(News).filter(News.archived_at.is_(None))
        .order_by(News.fetched_at.desc())
        .limit(150)
        .all()
    )
    matched = [n for n in recent if is_relevant_to_asset(n.title or "", ticker)]
    return matched[:limit]


def get_latest_signal(db: Session, asset: str) -> Signal | None:
    ticker = normalize_ticker(asset)
    return (
        db.query(Signal)
        .filter(Signal.asset == ticker)
        .order_by(Signal.created_at.desc())
        .first()
    )


def get_signal_history(db: Session, asset: str, limit: int = 10) -> list[Signal]:
    ticker = normalize_ticker(asset)
    return (
        db.query(Signal)
        .filter(Signal.asset == ticker)
        .order_by(Signal.created_at.desc())
        .limit(limit)
        .all()
    )


def _calculate_signal_strength(db: Session, signal: Signal) -> float:
    one_hour_ago = _utc_now() - timedelta(hours=1)

    similar_count = (
        db.query(Signal)
        .filter(
            and_(
                Signal.asset == signal.asset,
                Signal.direction == signal.direction,
                Signal.created_at >= one_hour_ago,
            )
        )
        .count()
    )

    bonus = min((similar_count - 1) * 5, 25)
    bonus = max(bonus, 0)
    strength = min(signal.confidence + bonus, 100)
    return round(strength, 1)
