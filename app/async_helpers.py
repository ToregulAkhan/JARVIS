"""
app/async_helpers.py

Async wrappers around this project's blocking (synchronous) I/O, so it can
be used inside asyncio Tasks that need to stay cancellable: RSS fetching
(requests), AI analysis (OpenAI SDK + time.sleep retries), market data
download + charting (yfinance, matplotlib), and the requests-based
Telegram senders in telegram_bot.py.

Design: blocking calls run in executors. Database pipelines own a session in
one worker; network calls and ORM stages remain separate. Cancellation waits
for the current unit to release its resources before propagating.

These functions intentionally reuse the existing private helpers in
app/signal_engine.py and app/news_fetcher.py rather than re-implementing
their logic, so the actual business rules (relevance filtering, dedup,
signal-strength calculation, ...) stay in exactly one place.
"""

from __future__ import annotations

import asyncio
import functools
import logging
import threading
import time
from datetime import datetime, timedelta, timezone
from typing import Callable, TypeVar

import feedparser
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.ai_analyzer import (
    analyze_news,
    synthesize_asset_report,
    synthesize_news_period_report,
    classify_gold_news_item,
    classify_gold_news_direction,
    _looks_russian,
    _translate_text_to_russian_if_english,
)
from app.news_market_context import get_news_market_context, format_local_time
from app.news_sources import source_tier
from app.gold_news_cache import _check_gold_cache, _save_gold_cache
from app.article_fetcher import fetch_article_text
from app.assets import all_tickers, get_asset, is_relevant_to_asset, normalize_ticker
from app.config import settings
from app.models import News, Signal
from app.news_fetcher import _fetch_feed_bytes, extract_entry_summary, title_hash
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
    """Run blocking work with worker-owned sessions and cancellation-safe cleanup.

    Only committed ORM identities cross the thread boundary. Callers must commit
    changes before asking another unit of work to observe them.
    """
    from contextlib import ExitStack
    from sqlalchemy import inspect as sa_inspect
    from sqlalchemy.engine import Engine
    from sqlalchemy.orm import sessionmaker

    binds = []
    def snapshot(value):
        if isinstance(value, Session):
            bind = value.get_bind()
            # A Connection belongs to its transaction; never share it with a worker.
            if not isinstance(bind, Engine):
                raise ValueError("Background DB work requires an Engine-bound Session")
            index = len(binds)
            binds.append(bind)
            return ("__session__", index)
        state = sa_inspect(value, raiseerr=False)
        if state is not None and hasattr(state, "mapper"):
            if state.identity is None:
                raise ValueError("Commit ORM records before background work")
            return ("__record__", state.mapper.class_, state.identity)
        if isinstance(value, list):
            return [snapshot(item) for item in value]
        if isinstance(value, dict):
            return {key: snapshot(item) for key, item in value.items()}
        return value

    saved_args = [snapshot(value) for value in args]
    saved_kwargs = {key: snapshot(value) for key, value in kwargs.items()}
    def work():
        with ExitStack() as stack:
            sessions = [stack.enter_context(sessionmaker(bind=bind, expire_on_commit=False)()) for bind in binds]
            def restore(value):
                if isinstance(value, tuple) and value and value[0] == "__session__":
                    return sessions[value[1]]
                if isinstance(value, tuple) and value and value[0] == "__record__":
                    if not sessions:
                        raise ValueError("ORM arguments require an explicit DB session")
                    return sessions[0].get(value[1], value[2])
                if isinstance(value, list):
                    return [restore(item) for item in value]
                if isinstance(value, dict):
                    return {key: restore(item) for key, item in value.items()}
                return value
            return func(*(restore(value) for value in saved_args), **{key: restore(value) for key, value in saved_kwargs.items()})

    future = asyncio.get_running_loop().run_in_executor(None, work)
    try:
        return await asyncio.shield(future)
    except asyncio.CancelledError:
        # A thread cannot be cancelled. Drain it before releasing caller resources.
        while not future.done():
            try:
                await asyncio.shield(future)
            except asyncio.CancelledError:
                continue
            except Exception:
                break
        if not future.cancelled():
            future.exception()  # retrieve any error while preserving cancellation
        raise


from contextvars import ContextVar
_db_worker = ContextVar("jarvis_db_worker", default=False)


def database_unit(func):
    """Keep synchronous ORM stages off the server loop in one owned unit of work."""
    @functools.wraps(func)
    async def wrapped(db, *args, **kwargs):
        if _db_worker.get() or not isinstance(db, Session):
            return await func(db, *args, **kwargs)
        def execute(owned_db):
            token = _db_worker.set(True)
            try:
                return asyncio.run(func(owned_db, *args, **kwargs))
            finally:
                _db_worker.reset(token)
        return await run_blocking(execute, db)
    return wrapped


def _utc_now() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


# ---------------------------------------------------------------------------
# RSS fetching — one executor call per feed, cancellable between feeds
# ---------------------------------------------------------------------------


@database_unit
async def async_fetch_all_feeds(db: Session) -> list[News]:
    """Cancellable equivalent of news_fetcher.fetch_all_feeds."""
    new_items: list[News] = []
    seen_links, seen_titles = set(), set()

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
            signature = title_hash(title)
            # Avoid duplicates even when autoflush is disabled.
            if link in seen_links or signature in seen_titles:
                continue
            seen_links.add(link)
            seen_titles.add(signature)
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
                summary=extract_entry_summary(entry),
            )
            try:
                # A race on one unique key must not roll back unrelated headlines.
                with db.begin_nested():
                    db.add(news_item)
                    db.flush()
                feed_added.append(news_item)
            except IntegrityError:
                logger.info("Duplicate headline skipped during RSS insert")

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


@database_unit
async def async_process_unprocessed_news(
    db: Session, asset: str | None = None
) -> list[Signal]:
    """Cancellable equivalent of signal_engine.process_unprocessed_news.

    Still used by refresh_asset (background signal generation / alerting).
    The AI Analysis button uses async_generate_asset_report below instead.
    """
    targets = [normalize_ticker(asset)] if asset else all_tickers()

    recent_news = db.query(News).filter(News.archived_at.is_(None)).order_by(News.fetched_at.desc()).limit(200).all()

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


async def _backfill_selected_directions(db, selected):
    """Query only missing directions for the selected CRITICAL/HIGH headlines."""
    for item in selected:
        if item.get("severity") not in {"CRITICAL", "HIGH"} or item.get("expected_direction") in {"UP", "DOWN", "NEUTRAL"}:
            continue
        try:
            direction = await run_blocking(classify_gold_news_direction, item.get("title") or "")
            if direction in {"UP", "DOWN", "NEUTRAL"}:
                item["expected_direction"] = direction
                cached = _check_gold_cache(db, item["news_id"])
                if cached is not None:
                    cached.expected_direction = direction
                    db.commit()
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            db.rollback()
            logger.warning("Direction backfill unavailable: %s", type(exc).__name__)


async def _backfill_selected_translations(db, selected):
    """Re-translate selected CRITICAL/HIGH headlines whose cached translated_title
    was never actually translated (the fast model echoed the English title back)."""
    for item in selected:
        if item.get("severity") not in {"CRITICAL", "HIGH"} or _looks_russian(item.get("translated_title")):
            continue
        source_title = item.get("title") or item.get("translated_title") or ""
        if not source_title:
            continue
        try:
            translated = await run_blocking(
                _translate_text_to_russian_if_english, source_title,
                label="gold_news_translation_backfill",
            )
            if translated and _looks_russian(translated):
                item["translated_title"] = translated
                cached = _check_gold_cache(db, item["news_id"])
                if cached is not None:
                    cached.translated_title = translated
                    db.commit()
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            db.rollback()
            logger.warning("Translation backfill unavailable: %s", type(exc).__name__)


async def async_send_signals_to_telegram(signals: list, db, asset: str | None = None) -> None:
    """send_signals_to_telegram does synchronous `requests.post` calls (Telegram
    HTTP API) plus, for each strong signal, a synchronous RSI chart render —
    push the whole thing to the executor so it can't freeze the event loop."""
    await run_blocking(_sync_send_signals_to_telegram, signals, db, asset)


async def async_build_morning_briefing(db, asset: str = "XAUUSD") -> dict:
    """Cancellable wrapper around build_morning_briefing."""
    return await run_blocking(_sync_build_morning_briefing, db, asset)


async def async_portfolio_summary(db, asset: str = "XAUUSD", days: int = 30) -> dict:
    """Cancellable wrapper around portfolio_engine + mentor_engine.

    Returns
    -------
    dict with keys "portfolio", "balance", and "mentor".
    """
    from app.portfolio_engine import get_balance_stats, get_portfolio_stats
    from app.mentor_engine import get_discipline_check

    portfolio = await run_blocking(get_portfolio_stats, db, asset, days)
    balance = await run_blocking(get_balance_stats, db, asset)
    mentor = await run_blocking(get_discipline_check, db, asset)
    return {"portfolio": portfolio, "balance": balance, "mentor": mentor}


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


def _entry_source(entry):
    item = entry[2]
    source = item.get("source") if isinstance(item, dict) else getattr(item, "source", None)
    return source or ""


def _cap_source_share(pool):
    """One RSS feed covering the same event from 5 angles should not crowd out
    everything else. Caps the most frequent source at <=50% of the final
    (already time-sorted) selection — but only when a different source of the
    same importance is actually present; with one source there is no
    alternative to diversify into, so nothing is dropped. The cap is the count
    of every OTHER source combined (not a fixed share of the original pool),
    since capping against the original size can still leave the dominant
    source above 50% once its own excess is removed."""
    sources = [_entry_source(e) for e in pool]
    distinct = set(sources)
    if len(pool) < 2 or len(distinct) < 2:
        return pool
    counts = {s: sources.count(s) for s in distinct}
    dominant = max(counts, key=counts.get)
    limit = len(pool) - counts[dominant]  # everyone else, combined
    capped, seen = [], 0
    for entry, source in zip(pool, sources):
        if source == dominant:
            seen += 1
            if seen > limit:
                continue
        capped.append(entry)
    return capped


def select_news_for_period(items: list[dict], hours: int) -> list[dict]:
    """Select the most relevant Gold news items for a given time window."""
    cutoff = datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(hours=hours)

    def _normalize_item(item):
        published_at = getattr(item, "published_at", None)
        if published_at is None and isinstance(item, dict):
            published_at = item.get("published_at")
        if published_at is None:
            return None
        if published_at.tzinfo is not None:
            published_at = published_at.astimezone(timezone.utc).replace(tzinfo=None)

        relevant_to_gold = (item.get("relevant_to_gold", True) if isinstance(item, dict)
                            else getattr(item, "relevant_to_gold", True))
        if not relevant_to_gold:
            return None

        severity = (item.get("severity", "HIGH") if isinstance(item, dict)
                    else getattr(item, "severity", "HIGH"))
        severity = severity or "HIGH"
        if severity not in {"CRITICAL", "HIGH", "MEDIUM"}:
            severity = "HIGH"
        if severity == "LOW":
            return None
        return published_at, severity, item

    normalized = [entry for entry in (_normalize_item(item) for item in items) if entry is not None]
    if not normalized:
        return []

    within_window = [
        (published_at, severity, item)
        for published_at, severity, item in normalized
        if published_at >= cutoff
    ]

    if hours <= 24:
        # 24 часа: HIGH + MEDIUM (CRITICAL тоже оставляем — они всегда важны)
        pool = [entry for entry in within_window if entry[1] in {"HIGH", "MEDIUM", "CRITICAL"}]
        if not pool:
            pool = [entry for entry in normalized if entry[1] in {"HIGH", "MEDIUM", "CRITICAL"}]
        pool.sort(key=lambda entry: entry[0], reverse=True)
        return [item for _, _, item in _cap_source_share(pool)]

    critical = [entry for entry in within_window if entry[1] == "CRITICAL"]
    if not critical:
        critical = [entry for entry in normalized if entry[1] == "CRITICAL"]
    if critical:
        critical.sort(key=lambda entry: entry[0], reverse=True)
        return [item for _, _, item in _cap_source_share(critical)]

    # Нет ни одной CRITICAL — fallback на HIGH, чтобы не возвращать пусто
    high = [entry for entry in within_window if entry[1] == "HIGH"]
    if not high:
        high = [entry for entry in normalized if entry[1] == "HIGH"]
    high.sort(key=lambda entry: entry[0], reverse=True)
    return [item for _, _, item in _cap_source_share(high)]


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


# How many per-news AI classifications run concurrently inside
# async_generate_news_period_report. Each classification is a cheap flash-model
# call on a PAID model (deepseek-v4-flash / gpt-4o-mini), which OpenRouter does
# not rate-limit at the platform level (only :free variants have a 20 RPM cap).
# 10 concurrent requests are comfortably safe; any provider-side 429 is already
# retried with backoff by _call_completion.


async def _enrich_selected_with_article_text(db: Session, selected: list[dict]) -> list[dict]:
    """Дотягивает полный текст статей для отобранных новостей (best-effort).

    Зачем: без тела статьи модели нечего разворачивать — сколько ни требуй
    глубины в промпте, из одной строки RSS получится разбавленная вода.

    Гарантии:
    * только первые NEWS_FULLTEXT_MAX_ITEMS новостей (отбор уже прошёл по
      severity), параллельность ограничена семафором — скорость не умирает;
    * результат кэшируется в news.full_text, провал — в news.full_text_failed,
      чтобы не ходить на ту же страницу каждый раз;
    * любая ошибка = тихий fallback на summary/заголовок, т.е. ровно то поведение,
      которое было до этих изменений;
    * NEWS_FULLTEXT_ENABLED=false полностью выключает шаг.

    Сетевые вызовы идут в пул потоков (run_blocking), а все чтения/записи в SQLite
    остаются на потоке event loop — сессия SQLAlchemy не thread-safe.
    """
    if not selected or not getattr(settings, "NEWS_FULLTEXT_ENABLED", True):
        return selected

    targets = [entry for entry in selected if isinstance(entry, dict)]
    targets = targets[: max(0, settings.NEWS_FULLTEXT_MAX_ITEMS)]
    if not targets:
        return selected

    semaphore = asyncio.Semaphore(max(1, settings.NEWS_FULLTEXT_CONCURRENCY))
    stats = {"cache": 0, "fetched": 0, "failed": 0}

    def _load_row(news_id) -> News | None:
        if not news_id:
            return None
        try:
            return db.query(News).filter(News.id == news_id).first()
        except Exception as exc:
            logger.debug("full-text: не смог прочитать news_id=%s: %s", news_id, exc)
            return None

    async def _enrich(entry: dict) -> None:
        row = _load_row(entry.get("news_id"))

        cached_text = getattr(row, "full_text", None) if row is not None else None
        if cached_text:
            entry["article_text"] = cached_text
            entry["article_text_source"] = "cache"
            stats["cache"] += 1
            return

        if row is not None and getattr(row, "full_text_failed", None):
            # Уже пробовали и не смогли (paywall/JS/403) — не долбим сайт снова.
            stats["failed"] += 1
            return

        link = entry.get("link")
        try:
            async with semaphore:
                article_text = await run_blocking(fetch_article_text, link)  # <- cancel point
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.info("full-text fetch упал для %s: %s", link, exc)
            article_text = None

        if article_text:
            entry["article_text"] = article_text
            entry["article_text_source"] = "fetch"
            stats["fetched"] += 1
        else:
            stats["failed"] += 1

        if row is None:
            return
        try:
            row.full_text = article_text or None
            row.full_text_failed = article_text is None
            row.full_text_fetched_at = datetime.now(timezone.utc).replace(tzinfo=None)
            db.commit()
        except Exception as exc:
            # Кэш — оптимизация, а не условие работы отчёта.
            try:
                db.rollback()
            except Exception:
                pass
            logger.warning("full-text: не смог сохранить текст в БД: %s", exc)

    results = await asyncio.gather(
        *(_enrich(entry) for entry in targets), return_exceptions=True
    )
    for result in results:
        if isinstance(result, asyncio.CancelledError):
            raise result
        if isinstance(result, Exception):
            logger.info("full-text enrichment error (проигнорирована): %s", result)

    logger.info(
        "full-text для period-отчёта: из кэша=%s, скачано=%s, без текста=%s (всего %s)",
        stats["cache"], stats["fetched"], stats["failed"], len(targets),
    )
    return selected


def _stratify_by_published_day(news_items):
    """Round-robin across calendar days (oldest day first, newest-within-day
    first as the tiebreak) instead of a flat chronological list — see the
    comment at its call site in async_generate_news_period_report."""
    buckets: dict = {}
    for item in news_items:
        published = getattr(item, "published_at", None)
        day = published.date() if published else None
        buckets.setdefault(day, []).append(item)
    columns = [buckets[day] for day in sorted(buckets, key=lambda d: (d is None, d))]
    result = []
    for row in range(max(len(column) for column in columns)):
        for column in columns:
            if row < len(column):
                result.append(column[row])
    return result


@database_unit
async def async_generate_news_period_report(db: Session, hours: int = 24) -> dict:
    """Generate a single Gold-news summary for a selected period."""
    try:
        await async_fetch_all_feeds(db)
    except Exception as exc:
        logger.warning("async_generate_news_period_report feed fetch failed: %s", exc)

    # Period-dependent query limit: longer periods need more candidates so that
    # select_news_for_period (which filters by severity) doesn't degenerate into
    # the same top-80 set regardless of window.  At ~60 news/day, 30 days would
    # be ~1800 candidates; we cap at 900 to avoid overloading the AI classifier
    # while still giving the severity filter enough material to work with.
    _PERIOD_QUERY_LIMITS: dict[int, int] = {
        24: 100,
        120: 300,
        360: 600,
        720: 900,
    }
    cutoff = datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(hours=hours)
    limit = _PERIOD_QUERY_LIMITS.get(hours, 300)
    base_filter = (News.archived_at.is_(None), News.published_at >= cutoff)
    total_count = db.query(News).filter(*base_filter).count()
    if total_count <= limit:
        news_items = db.query(News).filter(*base_filter).order_by(News.published_at.desc()).all()
    else:
        # A flat "ORDER BY published_at DESC LIMIT N" silently drops the OLDER
        # half of a long period once candidates exceed the cap — a 30-day
        # window with >900 candidates would only ever see its newest ~15 days.
        # Fetch a proportional share per calendar day instead, so every day in
        # the window gets representation in the candidate pool regardless of
        # how article-heavy the most recent days were.
        days = max(1, hours // 24)
        per_day = max(1, limit // days)
        news_items = []
        for day in range(days):
            day_start = cutoff + timedelta(days=day)
            day_end = day_start + timedelta(days=1)
            news_items.extend(
                db.query(News)
                .filter(News.archived_at.is_(None), News.published_at >= day_start, News.published_at < day_end)
                .order_by(News.published_at.desc())
                .limit(per_day)
                .all()
            )

    if not news_items:
        return {"empty": True, "message": "Новостей за выбранный период не найдено."}

    # Classify in a round-robin across calendar days (not strictly newest-first):
    # if an AI classification budget runs out partway through, it should have
    # touched every day in the window by then, not exhausted itself on the
    # single most recent day first.
    news_items = _stratify_by_published_day(news_items)

    # Network classification is offloaded; the AI adapter shares a process-wide
    # limit. Cache operations run on the DB-owning worker, not the server loop.

    async def _classify_item(item: News) -> dict | None:
        cached = _check_gold_cache(db, item.id)
        if cached is not None:
            if cached.relevant_to_gold and cached.translated_title:
                logger.info("reused cached classification for news_id=%s", item.id)
                return {
                    "news_id": item.id,
                    "title": item.title,
                    "translated_title": cached.translated_title,
                    "source": item.source,
                    "link": item.link,
                    "severity": cached.severity or "HIGH",
                    "expected_direction": getattr(cached, "expected_direction", None),
                    "published_at": item.published_at,
                    # RSS-описание: первый уровень fallback’а, если полный текст
                    # статьи вытянуть не удалось.
                    "summary": getattr(item, "summary", None),
                }
            return None

        # The AI adapter enforces one shared budget across concurrent reports.
        result = await run_blocking(classify_gold_news_item, item.title or "")
        if result.get("translated_title") is not None:
            _save_gold_cache(
                db,
                item.id,
                result.get("relevant_to_gold", False),
                result.get("severity") or "HIGH",
                result.get("translated_title"),
                expected_direction=result.get("expected_direction"),
            )
        if not result.get("relevant_to_gold"):
            return None
        return {
            "news_id": item.id,
            "title": item.title,
            "translated_title": result.get("translated_title") or item.title,
            "source": item.source,
            "link": item.link,
            "severity": result.get("severity") or "HIGH",
            "expected_direction": result.get("expected_direction"),
            "published_at": item.published_at,
            "summary": getattr(item, "summary", None),
        }

    results = await asyncio.gather(*(_classify_item(item) for item in news_items))
    classified: list[dict] = [r for r in results if r is not None]

    if not classified:
        return {"empty": True, "message": "Новостей за выбранный период не найдено."}

    selected = select_news_for_period(classified, hours)
    if not selected:
        return {"empty": True, "message": "Новостей за выбранный период не найдено."}

    await _backfill_selected_directions(db, selected)
    await _backfill_selected_translations(db, selected)
    for item in selected:
        item["source_tier"] = source_tier(item.get("link"), item.get("source"))

    # For long periods (15d/30d), also fetch calendar events from the archive
    calendar_events = None
    if hours >= 360:  # 15 days or more
        try:
            from app.models import EconomicEvent
            
            # Fetch calendar events for the same period
            calendar_query = db.query(EconomicEvent).filter(
                EconomicEvent.event_date >= cutoff
            ).order_by(EconomicEvent.event_date.desc())
            
            calendar_items = calendar_query.all()
            
            if calendar_items:
                calendar_events = []
                for event in calendar_items:
                    calendar_events.append({
                        "date": event.event_date.isoformat() if event.event_date else "",
                        "currency": event.currency,
                        "country": event.country_ru,
                        "event": event.title,
                        "importance": event.importance,
                        "forecast": event.forecast or "",
                        "previous": event.previous or "",
                        "actual": event.actual or "",
                    })
                logger.info(f"Added {len(calendar_events)} calendar events to period report")
        except Exception as exc:
            logger.warning(f"Failed to fetch calendar events for period report: {exc}")

    # ГЛУБИНА ОТЧЁТА: до этого момента в каждой новости есть только
    # заголовок (+ RSS-описание). Дотягиваем тело статьи только для
    # итогового отобранного списка (десятки, а не сотни кандидатов).
    selected = await _enrich_selected_with_article_text(db, selected)

    # One shared hourly history per ticker; the dashboard summary stays separate.
    technical = {"status": "unavailable", "hours": hours}
    cross_asset = {}
    try:
        context = await run_blocking(get_news_market_context, selected, hours)
        selected = context["news_items"]
        technical = context["technical"]
        cross_asset = context["cross_asset"]
    except asyncio.CancelledError:
        raise
    except Exception as exc:
        logger.warning("Market context unavailable for period report: %s", type(exc).__name__)

    report = await run_blocking(
        synthesize_news_period_report,
        selected, asset="XAUUSD", calendar_events=calendar_events, technical=technical,
        cross_asset=cross_asset,
    )
    return {
        "empty": False,
        "report": report,
        "selected_count": len(selected),
        "selected_news": selected,
    }


@database_unit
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

    Cancellation waits for the owning DB unit to finish and close its session.
    """
    ticker = normalize_ticker(asset)

    recent_news = (
        db.query(News).filter(News.archived_at.is_(None)).order_by(News.fetched_at.desc()).limit(news_window).all()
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


# ---------------------------------------------------------------------------
# Market Analysis — "📅 Важные события и настроение рынка"
#
# Calendar verdicts (app/calendar_impact.py) and the technical engine
# (app/market_analysis.build_market_analysis) are pure/sync. News sentiment
# needs a fresh RSS pull + AI classification, which is why this whole
# section lives here (async) rather than in market_analysis.py.
# ---------------------------------------------------------------------------

_RSS_REFRESH_MIN_INTERVAL = 5 * 60  # don't hit every RSS feed more than once per 5 minutes
_rss_last_refresh_ts = 0.0

_SENTIMENT_CLASSIFY_LIMIT = 15
_SENTIMENT_CLASSIFY_TIMEOUT_SECONDS = 20
_SENTIMENT_SEVERITY_WEIGHT = {"CRITICAL": 3, "HIGH": 2, "MEDIUM": 1}
_SENTIMENT_QUERY_LIMIT = 200  # candidate pool before cache/classification

_FED_KEYWORDS = ("fed", "fomc", "powell", "warsh", "rate cut", "rate hike", "federal reserve")
_GEOPOLITICS_KEYWORDS = ("war", "iran", "israel", "russia", "sanction", "tariff", "strike", "attack")


def _sentiment_tag_for_title(title: str) -> str | None:
    title_lower = (title or "").lower()
    if any(keyword in title_lower for keyword in _FED_KEYWORDS):
        return "🏛 ФРС"
    if any(keyword in title_lower for keyword in _GEOPOLITICS_KEYWORDS):
        return "🌍 геополитика"
    return None


async def _maybe_refresh_rss_for_sentiment(db: Session) -> None:
    """Pull fresh RSS at most once every _RSS_REFRESH_MIN_INTERVAL — the
    Market Analysis "Обновить" button can be clicked far more often than
    that, and every feed is a real HTTP request."""
    global _rss_last_refresh_ts
    now = time.monotonic()
    if now - _rss_last_refresh_ts < _RSS_REFRESH_MIN_INTERVAL:
        return
    _rss_last_refresh_ts = now
    try:
        await async_fetch_all_feeds(db)
    except asyncio.CancelledError:
        raise
    except Exception as exc:
        logger.warning("Gold-news sentiment: RSS refresh failed: %s", exc)


@database_unit
async def build_news_sentiment_block(db: Session, now: datetime | None = None) -> dict:
    """"Как думает толпа" over the last 24h of RSS headlines: severity-
    weighted UP/DOWN/NEUTRAL vote for gold, top 2-3 headlines (with gold's
    measured reaction where available), Fed/geopolitics tags, and the
    timestamp of the latest headline seen.

    Classification is cache-first (app/models.GoldNewsCache) — only
    headlines never classified before are sent to the AI, newest first,
    capped at _SENTIMENT_CLASSIFY_LIMIT per call. If classification runs
    past _SENTIMENT_CLASSIFY_TIMEOUT_SECONDS, whatever was classified so
    far (already committed to the cache) is used and `partial` is set —
    the rest will simply be picked up from cache on the next call.
    """
    now = now or datetime.now(timezone.utc)
    await _maybe_refresh_rss_for_sentiment(db)

    cutoff = (now - timedelta(hours=24)).replace(tzinfo=None)
    candidates = (
        db.query(News)
        .filter(News.archived_at.is_(None), News.published_at >= cutoff)
        .order_by(News.published_at.desc())
        .limit(_SENTIMENT_QUERY_LIMIT)
        .all()
    )

    if not candidates:
        return {
            "overall_emoji": "⚪", "overall_text": "нет новостей за 24ч",
            "counts": {"UP": 0, "DOWN": 0, "NEUTRAL": 0},
            "top_news": [], "last_news_time": None, "partial": False,
        }

    last_news_time = format_local_time(candidates[0].published_at)

    relevant: list[dict] = []
    to_classify: list[News] = []
    for item in candidates:
        cached = _check_gold_cache(db, item.id)
        if cached is None:
            to_classify.append(item)
            continue
        if cached.relevant_to_gold:
            relevant.append({
                "news_id": item.id, "title": item.title,
                "translated_title": cached.translated_title or item.title,
                "severity": cached.severity or "HIGH",
                "expected_direction": getattr(cached, "expected_direction", None),
                "published_at": item.published_at, "source": item.source, "link": item.link,
            })

    to_classify = to_classify[:_SENTIMENT_CLASSIFY_LIMIT]
    partial = False

    async def _classify_all() -> None:
        for item in to_classify:
            result = await run_blocking(classify_gold_news_item, item.title or "")
            if result.get("translated_title") is not None:
                _save_gold_cache(
                    db, item.id, result.get("relevant_to_gold", False),
                    result.get("severity") or "HIGH", result.get("translated_title"),
                    expected_direction=result.get("expected_direction"),
                )
            if result.get("relevant_to_gold"):
                relevant.append({
                    "news_id": item.id, "title": item.title,
                    "translated_title": result.get("translated_title") or item.title,
                    "severity": result.get("severity") or "HIGH",
                    "expected_direction": result.get("expected_direction"),
                    "published_at": item.published_at, "source": item.source, "link": item.link,
                })

    if to_classify:
        try:
            await asyncio.wait_for(_classify_all(), timeout=_SENTIMENT_CLASSIFY_TIMEOUT_SECONDS)
        except asyncio.TimeoutError:
            partial = True

    counts = {"UP": 0, "DOWN": 0, "NEUTRAL": 0}
    weighted_sum = 0.0
    for news in relevant:
        weight = _SENTIMENT_SEVERITY_WEIGHT.get(news.get("severity"), 1)
        direction = news.get("expected_direction")
        if direction == "UP":
            counts["UP"] += 1
            weighted_sum += weight
        elif direction == "DOWN":
            counts["DOWN"] += 1
            weighted_sum -= weight
        else:
            counts["NEUTRAL"] += 1

    if weighted_sum > 0:
        overall_emoji, overall_text = "🟢", "преобладает позитив для золота"
    elif weighted_sum < 0:
        overall_emoji, overall_text = "🔴", "преобладает негатив для золота"
    else:
        overall_emoji, overall_text = "⚪", "смешанно для золота"

    ranked = sorted(
        relevant,
        key=lambda n: (_SENTIMENT_SEVERITY_WEIGHT.get(n.get("severity"), 1), n["published_at"]),
        reverse=True,
    )
    top = ranked[:3]
    top_with_reaction = get_news_market_context(top, hours=24, now=now)["news_items"] if top else []
    top_news = [
        {
            "title": item.get("title"),
            "translated_title": item.get("translated_title"),
            "expected_direction": item.get("expected_direction"),
            "tag": _sentiment_tag_for_title(item.get("title")),
            "market_reaction": item.get("market_reaction"),
        }
        for item in top_with_reaction
    ]

    return {
        "overall_emoji": overall_emoji, "overall_text": overall_text,
        "counts": counts, "top_news": top_news,
        "last_news_time": last_news_time, "partial": partial,
        "classified_count": len(relevant),
    }


_CALENDAR_ACTUALS_TIMEOUT_SECONDS = 10
_CALENDAR_ACTUALS_MAX_AI_CALLS = 6
_CALENDAR_ACTUALS_NEWS_LOOKBACK_HOURS = 30


async def _fill_calendar_actuals_from_news(
    db: Session, calendar_block: dict, m15_frame, h1_frame, now: datetime,
) -> None:
    """The free ForexFactory feed never populates "actual" (confirmed
    2026-10-29 — even events released hours earlier still show it empty).
    For each released event still missing it, try extracting it from
    already-fetched RSS headlines (app/calendar_actuals.py): regex first,
    one AI call per event only if regex finds nothing, capped at
    _CALENDAR_ACTUALS_MAX_AI_CALLS for the whole run and an overall
    _CALENDAR_ACTUALS_TIMEOUT_SECONDS. Mutates calendar_block["events"] in
    place — build_calendar_impact_block() already computed a "факт ещё не
    доступен" verdict for these with no reaction; both are recomputed here
    once (if) a fact is found.
    """
    from app.calendar_actuals import ai_extract_actual, extract_actual_from_news, filter_candidate_news, persist_actual
    from app.market_analysis import _VERDICT_EMOJI_TO_DIRECTION, _reaction_for_event, verdict_for_event

    pending = [ev for ev in calendar_block.get("events", []) if ev["released"] and not ev.get("actual")]
    if not pending:
        return

    cutoff = (now - timedelta(hours=_CALENDAR_ACTUALS_NEWS_LOOKBACK_HOURS)).replace(tzinfo=None)
    news_rows = (
        db.query(News)
        .filter(News.archived_at.is_(None), News.published_at >= cutoff)
        .order_by(News.published_at.desc())
        .limit(300)
        .all()
    )
    if not news_rows:
        return
    news_items = [{"title": n.title, "source": n.source} for n in news_rows]

    ai_calls_used = 0

    async def _work() -> None:
        nonlocal ai_calls_used
        for ev in pending:
            # The REAL ForexFactory title (e.g. "Core CPI m/m"), never the
            # combo's display label ("CPI m/m + Core CPI m/m") — see the
            # "event_title" comment in build_calendar_impact_block().
            real_title = ev.get("event_title", ev["title"])
            result = await run_blocking(
                extract_actual_from_news, real_title, ev["currency"], ev["forecast"], ev["previous"], news_items,
            )
            if result is None and ai_calls_used < _CALENDAR_ACTUALS_MAX_AI_CALLS:
                candidates = await run_blocking(filter_candidate_news, real_title, ev["currency"], news_items)
                if candidates:
                    ai_calls_used += 1
                    result = await run_blocking(
                        ai_extract_actual, real_title, ev["currency"], ev["forecast"], ev["previous"], candidates,
                    )
            if result is None:
                continue

            ev["actual"] = result["actual"]
            ev["actual_source"] = result["source"]
            ev["actual_source_title"] = result["source_title"]

            event_time_utc = datetime.fromisoformat(ev["time_utc"])
            await run_blocking(
                persist_actual, db, ev["currency"], real_title, event_time_utc, "High",
                ev["forecast"], ev["previous"], ev["country"], result["actual"], result["source"],
                result["source_title"],
            )

            verdict = verdict_for_event(real_title, result["actual"], ev["forecast"], ev["previous"], ev["currency"])
            ev["verdict_emoji"] = verdict["emoji"]
            ev["verdict_text"] = verdict["text"]
            ev["mechanism"] = verdict["mechanism"]
            ev["surprise"] = verdict["surprise"]
            ev["available"] = verdict["available"]
            ev["polarity"] = verdict["polarity"]
            ev["reaction"] = None
            if verdict["available"]:
                direction = _VERDICT_EMOJI_TO_DIRECTION.get(verdict["emoji"], "NEUTRAL")
                ev["reaction"] = await run_blocking(
                    _reaction_for_event, event_time_utc, direction, m15_frame, h1_frame, now,
                )

    try:
        await asyncio.wait_for(_work(), timeout=_CALENDAR_ACTUALS_TIMEOUT_SECONDS)
    except asyncio.TimeoutError:
        logger.info(
            "Calendar actuals extraction hit the %ss timeout — remaining events stay "
            "unresolved this run, next run (or the periodic archive job) picks them up",
            _CALENDAR_ACTUALS_TIMEOUT_SECONDS,
        )


_CROWD_SENTIMENT_TIMEOUT_SECONDS = 15
_CROWD_SENTIMENT_MAX_EVENTS = 3
_CROWD_SENTIMENT_CACHE_TTL_SECONDS = 3 * 3600
_CROWD_SENTIMENT_NEWS_LOOKBACK_HOURS = 5 * 24

# Per-event cache: key -> {"ts": monotonic, "materials_count": int, "result": dict}.
# Reset (treated as a miss) whenever NEW materials show up for that event —
# not just on a plain TTL expiry — since a fresh headline can flip the
# crowd's own read before 3h are up.
_crowd_sentiment_cache: dict[str, dict] = {}


async def _build_crowd_sentiment_for_upcoming_events(
    db: Session, calendar_block: dict, now: datetime,
) -> None:
    """"Толпа ждёт" — what already-fetched RSS preview/expectation
    coverage thinks gold will do after each of up to
    _CROWD_SENTIMENT_MAX_EVENTS upcoming ⭐⭐⭐ events this week. Mutates
    matching entries in calendar_block["events"] in place
    (ev["crowd_sentiment"] = result or left unset). One AI call per event,
    skipped entirely under MIN_MATERIALS, cached per event for
    _CROWD_SENTIMENT_CACHE_TTL_SECONDS (invalidated early if new materials
    appear), under an overall _CROWD_SENTIMENT_TIMEOUT_SECONDS.
    """
    from app.calendar_crowd_sentiment import MIN_MATERIALS, ai_crowd_sentiment, gather_crowd_materials

    upcoming = [ev for ev in calendar_block.get("events", []) if not ev["released"] and ev.get("stars") == 3]
    upcoming.sort(key=lambda ev: ev["time_utc"])
    selected = upcoming[:_CROWD_SENTIMENT_MAX_EVENTS]
    if not selected:
        return

    cutoff = (now - timedelta(hours=_CROWD_SENTIMENT_NEWS_LOOKBACK_HOURS)).replace(tzinfo=None)
    news_rows = (
        db.query(News)
        .filter(News.archived_at.is_(None), News.published_at >= cutoff)
        .order_by(News.published_at.desc())
        .limit(500)
        .all()
    )
    if not news_rows:
        return
    news_items = [{"title": n.title} for n in news_rows]

    async def _work() -> None:
        now_mono = time.monotonic()
        for ev in selected:
            event_title = ev.get("event_title", ev["title"])
            materials = await run_blocking(gather_crowd_materials, event_title, ev["currency"], news_items)
            if len(materials) < MIN_MATERIALS:
                continue

            cache_key = f"{ev['currency']}|{event_title}"
            cached = _crowd_sentiment_cache.get(cache_key)
            if (
                cached
                and (now_mono - cached["ts"]) < _CROWD_SENTIMENT_CACHE_TTL_SECONDS
                and cached["materials_count"] == len(materials)
            ):
                ev["crowd_sentiment"] = cached["result"]
                continue

            result = await run_blocking(ai_crowd_sentiment, event_title, materials)
            if result is None:
                continue
            _crowd_sentiment_cache[cache_key] = {
                "ts": now_mono, "materials_count": len(materials), "result": result,
            }
            ev["crowd_sentiment"] = result

    try:
        await asyncio.wait_for(_work(), timeout=_CROWD_SENTIMENT_TIMEOUT_SECONDS)
    except asyncio.TimeoutError:
        logger.info(
            "Crowd sentiment hit the %ss timeout — remaining events show cached (or no) sentiment this run",
            _CROWD_SENTIMENT_TIMEOUT_SECONDS,
        )


_market_analysis_full_lock = threading.Lock()
_market_analysis_full_pending = None


async def build_market_analysis_async(db: Session) -> dict:
    """Full Market Analysis: the existing sync technical engine
    (app/market_analysis.build_market_analysis) plus the new "📅 Важные
    события и настроение рынка" enrichment (calendar verdicts, news
    sentiment, COT) — computed concurrently once the technical engine's
    15M/1H candles are available, since the calendar-impact block reuses
    those candles instead of fetching its own.

    Single-flight across the WHOLE async collection (not just the
    technical engine): Telegram and the web dashboard asking at the same
    moment share one run, including AI news classification — it is never
    done twice for the same headline in parallel. Unlike single_flight.py
    (thread-blocking), this is asyncio-native so it works correctly when
    called from the server's own event loop.
    """
    from concurrent.futures import Future
    from app.market_analysis import build_market_analysis, build_calendar_impact_block, false_breakout_risk_note
    from app.cot_service import latest_cot_summary

    with _market_analysis_full_lock:
        global _market_analysis_full_pending
        flight = _market_analysis_full_pending
        leader = flight is None
        if leader:
            flight = _market_analysis_full_pending = Future()

    if not leader:
        return await asyncio.shield(asyncio.wrap_future(flight))

    try:
        analysis = await run_blocking(build_market_analysis)
        charts = analysis.get("_charts_data") or {}
        m15_frame, h1_frame = charts.get("m15_df"), charts.get("h1_df")
        now = datetime.now(timezone.utc)

        calendar_block, sentiment_block = await asyncio.gather(
            run_blocking(build_calendar_impact_block, db, m15_frame, h1_frame, now),
            build_news_sentiment_block(db, now),
        )
        # Runs AFTER the gather above: needs the same freshly-fetched RSS
        # headlines build_news_sentiment_block() just pulled, and only
        # needs to touch events build_calendar_impact_block() left with
        # "факт ещё не доступен" — never duplicates that fetch itself.
        _, _, cot_block = await asyncio.gather(
            _fill_calendar_actuals_from_news(db, calendar_block, m15_frame, h1_frame, now),
            _build_crowd_sentiment_for_upcoming_events(db, calendar_block, now),
            run_blocking(latest_cot_summary, db),
        )
        analysis["calendar_impact"] = calendar_block
        analysis["news_sentiment"] = sentiment_block
        analysis["cot_summary"] = cot_block

        risk_note = false_breakout_risk_note(calendar_block, now)
        if risk_note:
            analysis["ai_summary"] = f"{analysis['ai_summary']} {risk_note}"
    except BaseException as exc:
        flight.set_exception(exc)
        with _market_analysis_full_lock:
            _market_analysis_full_pending = None
        raise
    else:
        flight.set_result(analysis)
        with _market_analysis_full_lock:
            _market_analysis_full_pending = None
        return analysis
