"""
app/async_helpers.py

Async wrappers around this project's blocking (synchronous) I/O, so it can
be used inside asyncio Tasks that need to stay cancellable: RSS fetching
(requests), AI analysis (OpenAI SDK + time.sleep retries), market data
download + charting (yfinance, matplotlib), and the requests-based
Telegram senders in telegram_bot.py.

Design: every unit of blocking work runs via `run_blocking` (a thin
wrapper over `loop.run_in_executor`), and multi-item loops (per RSS feed,
per news item x asset) `await` between units instead of doing the whole
batch inside one executor call. That gives `asyncio.Task.cancel()` a
cancellation point roughly once per unit, so switching screens in the bot
interrupts within a fraction of a second instead of waiting for the whole
operation to finish.

These functions intentionally reuse the existing private helpers in
app/signal_engine.py and app/news_fetcher.py rather than re-implementing
their logic, so the actual business rules (relevance filtering, dedup,
signal-strength calculation, ...) stay in exactly one place.
"""

from __future__ import annotations

import asyncio
import functools
import logging
from datetime import datetime, timezone
from typing import Callable, TypeVar

import feedparser
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.ai_analyzer import analyze_news, synthesize_asset_report
from app.assets import all_tickers, get_asset, is_relevant_to_asset, normalize_ticker
from app.config import settings
from app.models import News, Signal
from app.news_fetcher import _fetch_feed_bytes, title_hash
from app.signal_engine import (
    _create_signal_from_ai,
    _is_processed_for,
    _mark_processed,
    normalize_direction,
)
from app.morning_briefing import build_morning_briefing as _sync_build_morning_briefing
from app.technical_analysis import generate_rsi_chart as _sync_generate_rsi_chart
from app.technical_analysis import get_technical_summary as _sync_get_technical_summary
from app.telegram_bot import send_signals_to_telegram as _sync_send_signals_to_telegram

logger = logging.getLogger(__name__)

T = TypeVar("T")


async def run_blocking(func: Callable[..., T], *args, **kwargs) -> T:
    """Run a synchronous function in the default thread-pool executor.

    Awaiting the returned future IS a cancellation point: if the enclosing
    asyncio.Task is cancelled while this is pending, CancelledError is
    raised here immediately (the underlying thread keeps running to
    completion in the background, but its result is discarded).
    """
    loop = asyncio.get_running_loop()
    return await loop.run_in_executor(None, functools.partial(func, *args, **kwargs))


def _utc_now() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


# ---------------------------------------------------------------------------
# RSS fetching — one executor call per feed, cancellable between feeds
# ---------------------------------------------------------------------------


async def async_fetch_all_feeds(db: Session) -> list[News]:
    """Cancellable equivalent of news_fetcher.fetch_all_feeds."""
    new_items: list[News] = []

    for feed_url in settings.RSS_FEEDS:
        raw = await run_blocking(_fetch_feed_bytes, feed_url)  # <- cancel point
        if raw is None:
            continue

        parsed = await run_blocking(feedparser.parse, raw)  # <- cancel point
        if parsed.bozo and not parsed.entries:
            logger.warning(f"Feed did not parse cleanly (bozo): {feed_url}")
            continue

        source_name = parsed.feed.get("title", feed_url)
        feed_added: list[News] = []

        for entry in parsed.entries:
            link = entry.get("link")
            title = (entry.get("title") or "").strip()
            if not link or not title:
                continue
            if (
                db.query(News)
                .filter((News.link == link) | (News.normalized_title_hash == title_hash(title)))
                .first()
            ):
                continue

            published_at = _utc_now()
            if entry.get("published_parsed"):
                try:
                    published_at = datetime(*entry.published_parsed[:6])
                except (TypeError, ValueError):
                    published_at = _utc_now()

            news_item = News(
                source=source_name,
                title=title,
                link=link,
                published_at=published_at,
                normalized_title_hash=title_hash(title),
            )
            db.add(news_item)
            feed_added.append(news_item)

        try:
            db.commit()
            new_items.extend(feed_added)
        except IntegrityError:
            db.rollback()
            logger.warning(f"Unique constraint conflict saving feed {feed_url}")

        await asyncio.sleep(0)  # yield control between feeds even on the happy path

    for item in new_items:
        try:
            db.refresh(item)
        except Exception:
            pass

    logger.info(f"Added {len(new_items)} new news item(s)")
    return new_items


# ---------------------------------------------------------------------------
# AI analysis pipeline — one executor call per (news item x asset)
# ---------------------------------------------------------------------------


async def async_process_unprocessed_news(
    db: Session, asset: str | None = None
) -> list[Signal]:
    """Cancellable equivalent of signal_engine.process_unprocessed_news.

    Still used by refresh_asset (background signal generation / alerting).
    The AI Analysis button uses async_generate_asset_report below instead.
    """
    targets = [normalize_ticker(asset)] if asset else all_tickers()

    recent_news = db.query(News).order_by(News.fetched_at.desc()).limit(200).all()

    fresh_signals: list[Signal] = []

    for news_item in recent_news:
        for ticker in targets:
            if _is_processed_for(db, news_item.id, ticker):
                continue
            if not get_asset(ticker):
                continue

            title = news_item.title or ""
            if not is_relevant_to_asset(title, ticker):
                _mark_processed(db, news_item.id, ticker)
                continue

            ai_result = await run_blocking(analyze_news, title, ticker)  # <- cancel point

            if ai_result is None:
                logger.warning(f"AI unavailable for '{title}' / {ticker} — left unprocessed")
                continue

            for asset_data in ai_result:
                signal = _create_signal_from_ai(db, news_item, asset_data, ticker)
                if signal:
                    fresh_signals.append(signal)

            _mark_processed(db, news_item.id, ticker)

    db.commit()
    for signal in fresh_signals:
        db.refresh(signal)

    logger.info(f"Created {len(fresh_signals)} signal(s)")
    return fresh_signals


# ---------------------------------------------------------------------------
# Market data — RSI chart / technical summary / signal push
# ---------------------------------------------------------------------------


async def async_generate_rsi_chart(asset: str, force_refresh: bool = False):
    return await run_blocking(_sync_generate_rsi_chart, asset, force_refresh)


async def async_get_technical_summary(asset: str):
    return await run_blocking(_sync_get_technical_summary, asset)


async def async_send_signals_to_telegram(signals: list, db, asset: str | None = None) -> None:
    """send_signals_to_telegram does synchronous `requests.post` calls (Telegram
    HTTP API) plus, for each strong signal, a synchronous RSI chart render —
    push the whole thing to the executor so it can't freeze the event loop."""
    await run_blocking(_sync_send_signals_to_telegram, signals, db, asset)


async def async_build_morning_briefing(db, asset: str = "XAUUSD") -> dict:
    """Cancellable wrapper around build_morning_briefing."""
    return await run_blocking(_sync_build_morning_briefing, db, asset)


async def async_portfolio_summary(db, asset: str = "XAUUSD") -> dict:
    """Cancellable wrapper around portfolio_engine + mentor_engine.

    Returns
    -------
    dict with keys "portfolio" and "mentor".
    """
    from app.portfolio_engine import get_portfolio_stats
    from app.mentor_engine import get_discipline_check

    portfolio = await run_blocking(get_portfolio_stats, db, asset, 30)
    mentor = await run_blocking(get_discipline_check, db, asset)
    return {"portfolio": portfolio, "mentor": mentor}


# ---------------------------------------------------------------------------
# Single consolidated market report (the "AI Analysis" button)
# ---------------------------------------------------------------------------
#
# Collects every relevant news item for the asset, analyzes anything not
# yet analyzed (reusing the stored Signal for anything already processed —
# NEVER re-calls the AI for the same news item), then makes exactly ONE
# extra AI call to synthesize everything + the technical picture into a
# single professional report. If that synthesis call fails, a non-AI
# weighted-aggregation fallback is used instead so the user still gets a
# report rather than an error.


def _aggregate_fallback(items: list[dict]) -> dict:
    """Used only if the AI synthesis call fails. Confidence-weighted vote
    across the individually-analyzed news items."""
    score = 0.0
    weight_total = 0.0

    for it in items:
        d = normalize_direction(it.get("direction") or "")
        c = float(it.get("confidence") or 0)
        weight_total += c
        if d == "UP":
            score += c
        elif d == "DOWN":
            score -= c

    if weight_total == 0:
        direction, confidence = "NEUTRAL", 0.0
    else:
        ratio = score / weight_total  # -1..1
        confidence = round(abs(ratio) * (weight_total / len(items)), 1)
        if ratio > 0.15:
            direction = "UP"
        elif ratio < -0.15:
            direction = "DOWN"
        else:
            direction = "NEUTRAL"

    directions = {normalize_direction(it.get("direction") or "") for it in items}
    risk_level = "HIGH" if len(directions) > 1 else "MEDIUM"
    recommendation = {"UP": "BUY", "DOWN": "SELL", "NEUTRAL": "HOLD"}[direction]

    return {
        "direction": direction,
        "confidence": confidence,
        "news_summary": [str(it["title"]) for it in items[:8]],
        "reasoning": (
            f"Aggregated from {len(items)} analyzed news item(s) using a "
            "confidence-weighted vote; the AI narrative synthesis step was "
            "unavailable for this report."
        ),
        "recommendation": recommendation,
        "risk_level": risk_level,
    }


def _finalize_report(
    ticker: str,
    items: list[dict],
    technical: dict | None,
    synthesis: dict | None,
) -> dict:
    data = synthesis if synthesis else _aggregate_fallback(items)

    direction = normalize_direction(str(data.get("direction") or "NEUTRAL"))
    if direction not in {"UP", "DOWN", "NEUTRAL"}:
        direction = "NEUTRAL"

    try:
        confidence = max(0.0, min(100.0, float(data.get("confidence") or 0)))
    except (TypeError, ValueError):
        confidence = 0.0

    news_summary = data.get("news_summary") or []
    if not isinstance(news_summary, list):
        news_summary = [str(news_summary)]
    news_summary = [str(b).strip() for b in news_summary if str(b).strip()][:8]

    recommendation = str(data.get("recommendation") or "").upper()
    if recommendation not in {"BUY", "SELL", "HOLD"}:
        recommendation = {"UP": "BUY", "DOWN": "SELL", "NEUTRAL": "HOLD"}[direction]

    risk_level = str(data.get("risk_level") or "").upper()
    if risk_level not in {"LOW", "MEDIUM", "HIGH"}:
        risk_level = "MEDIUM"

    reasoning = str(data.get("reasoning") or "").strip()

    return {
        "ticker": ticker,
        "direction": direction,
        "confidence": round(confidence, 1),
        "news_summary": news_summary,
        "reasoning": reasoning,
        "recommendation": recommendation,
        "risk_level": risk_level,
        "technical": technical,
        "news_count": len(items),
        "generated_at": _utc_now(),
        "ai_synthesized": synthesis is not None,
    }


async def async_generate_asset_report(
    db: Session, asset: str, news_window: int = 50
) -> dict | None:
    """
    Build ONE consolidated market report for `asset`.

    Steps:
    1. Pull the most recent `news_window` news items and keep the ones
       relevant to this asset.
    2. For each relevant item: if it was already analyzed for this asset,
       reuse the stored Signal (no AI call). Otherwise analyze it now.
    3. If nothing relevant / no signals resulted -> return None (caller
       should tell the user there's nothing to report).
    4. Fetch a technical snapshot (best-effort; report still works without it).
    5. Make ONE synthesis AI call combining every item + the technicals into
       a single analyst-style report. Falls back to a non-AI aggregation if
       that call fails.

    Every `await` below is a cancellation point, so switching screens while
    this runs still interrupts promptly.
    """
    ticker = normalize_ticker(asset)

    recent_news = (
        db.query(News).order_by(News.fetched_at.desc()).limit(news_window).all()
    )
    relevant_news = [n for n in recent_news if is_relevant_to_asset(n.title or "", ticker)]

    if not relevant_news:
        return None

    items: list[dict] = []  # feeds the synthesis prompt
    signals_touched: list[Signal] = []

    for news_item in relevant_news:
        if _is_processed_for(db, news_item.id, ticker):
            # Already analyzed in a previous run — reuse it, don't re-call the AI.
            existing = (
                db.query(Signal)
                .filter(Signal.news_id == news_item.id, Signal.asset == ticker)
                .order_by(Signal.created_at.desc())
                .first()
            )
            if existing:
                signals_touched.append(existing)
                items.append(
                    {
                        "title": news_item.title,
                        "direction": existing.direction,
                        "confidence": existing.confidence,
                        "reasoning": existing.reasoning,
                    }
                )
            continue

        title = news_item.title or ""
        ai_result = await run_blocking(analyze_news, title, ticker)  # <- cancel point

        if ai_result is None:
            logger.warning(f"AI unavailable for '{title}' / {ticker} — left unprocessed")
            continue

        for asset_data in ai_result:
            signal = _create_signal_from_ai(db, news_item, asset_data, ticker)
            if signal:
                signals_touched.append(signal)
                items.append(
                    {
                        "title": news_item.title,
                        "direction": signal.direction,
                        "confidence": signal.confidence,
                        "reasoning": signal.reasoning,
                    }
                )

        _mark_processed(db, news_item.id, ticker)

    db.commit()
    for s in signals_touched:
        db.refresh(s)

    if not items:
        return None

    technical: dict | None = None
    try:
        technical = await async_get_technical_summary(ticker)  # <- cancel point
    except asyncio.CancelledError:
        raise
    except Exception as e:
        logger.warning(f"Technical summary unavailable for {ticker}: {e}")

    synthesis = await run_blocking(synthesize_asset_report, ticker, items, technical)  # <- cancel point

    return _finalize_report(ticker, items, technical, synthesis)