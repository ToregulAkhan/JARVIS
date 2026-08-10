from __future__ import annotations

import logging
import os
import shutil
import threading
import time
from datetime import datetime, timedelta, timezone

from sqlalchemy import and_, or_
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.config import settings
from app.models import News, Outcome, Signal, NewsAssetProcessing, GoldNewsCache, EconomicEvent

logger = logging.getLogger(__name__)


def _utc_now() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def cleanup_expired_data(db: Session) -> dict[str, int]:
    """
    Severity-aware news retention policy:

    - CRITICAL news (classified in GoldNewsCache.severity == "CRITICAL")
      are kept for NEWS_RETENTION_DAYS_CRITICAL days (default 90).
    - Non-CRITICAL classified news (severity HIGH, MEDIUM, etc.)
      are kept for NEWS_RETENTION_DAYS_NON_CRITICAL days (default 3).
    - Unclassified news (no GoldNewsCache record at all) are kept for
      NEWS_RETENTION_DAYS days (default 30) as a safety net — they must
      not be deleted before the lazy classifier has had a chance to run.
    """
    if not settings.CLEANUP_ENABLED:
        return {"news_removed": 0, "outcomes_removed": 0, "cache_files_removed": 0, "temp_files_removed": 0}

    cutoff_critical = _utc_now() - timedelta(days=settings.NEWS_RETENTION_DAYS_CRITICAL)
    cutoff_non_critical = _utc_now() - timedelta(days=settings.NEWS_RETENTION_DAYS_NON_CRITICAL)
    cutoff_unclassified = _utc_now() - timedelta(days=settings.NEWS_RETENTION_DAYS)
    cutoff_outcomes = _utc_now() - timedelta(days=settings.OUTCOME_RETENTION_DAYS)
    cutoff_economic_events = _utc_now() - timedelta(days=settings.ECONOMIC_EVENT_RETENTION_DAYS)

    # Build a subquery of classified news IDs with their severity
    classified_ids_subq = (
        db.query(GoldNewsCache.news_id, GoldNewsCache.severity).subquery()
    )

    news_to_remove = (
        db.query(News)
        .outerjoin(classified_ids_subq, News.id == classified_ids_subq.c.news_id)
        .filter(
            or_(
                # Classified as CRITICAL — long retention
                and_(
                    classified_ids_subq.c.severity == "CRITICAL",
                    News.fetched_at < cutoff_critical,
                ),
                # Classified, but NOT CRITICAL — short retention
                and_(
                    classified_ids_subq.c.severity.isnot(None),
                    classified_ids_subq.c.severity != "CRITICAL",
                    News.fetched_at < cutoff_non_critical,
                ),
                # Not classified at all — absolute ceiling (safety net)
                and_(
                    classified_ids_subq.c.severity.is_(None),
                    News.fetched_at < cutoff_unclassified,
                ),
            )
        )
        .all()
    )

    outcomes_to_remove = db.query(Outcome).filter(Outcome.checked_at < cutoff_outcomes).all()

    removed_news = len(news_to_remove)
    removed_outcomes = len(outcomes_to_remove)

    # Explicitly delete dependent records before News to avoid foreign key constraint errors
    # This ensures cleanup works even on existing databases without CASCADE constraints
    for news_item in news_to_remove:
        # Delete Outcomes referencing the Signals being removed (pre-emptive,
        # because the database-level CASCADE may not be present on existing schemas)
        signal_ids = [
            row[0] for row in
            db.query(Signal.id).filter(Signal.news_id == news_item.id).all()
        ]
        if signal_ids:
            db.query(Outcome).filter(Outcome.signal_id.in_(signal_ids)).delete(
                synchronize_session=False
            )
        db.query(Signal).filter(Signal.news_id == news_item.id).delete(synchronize_session=False)
        db.query(NewsAssetProcessing).filter(NewsAssetProcessing.news_id == news_item.id).delete(synchronize_session=False)
        db.query(GoldNewsCache).filter(GoldNewsCache.news_id == news_item.id).delete(synchronize_session=False)

    for outcome in outcomes_to_remove:
        db.delete(outcome)

    for news_item in news_to_remove:
        db.delete(news_item)

    # Clean up old economic events (keep for 180 days by default)
    economic_events_to_remove = db.query(EconomicEvent).filter(
        EconomicEvent.fetched_at < cutoff_economic_events
    ).all()
    removed_economic_events = len(economic_events_to_remove)
    for event in economic_events_to_remove:
        db.delete(event)

    try:
        db.commit()
    except IntegrityError as e:
        logger.error(f"Integrity error during cleanup: {e}")
        db.rollback()

    cache_files_removed = 0
    temp_files_removed = 0
    for directory in ["logs", "tmp"]:
        if not os.path.exists(directory):
            continue
        for root, _, files in os.walk(directory):
            for filename in files:
                path = os.path.join(root, filename)
                # Never delete the active log file
                if path == settings.LOG_FILE_PATH:
                    continue
                # Only delete files older than NEWS_RETENTION_DAYS
                try:
                    file_mtime = os.path.getmtime(path)
                    file_age_days = (time.time() - file_mtime) / 86400
                    if file_age_days >= settings.NEWS_RETENTION_DAYS:
                        os.remove(path)
                        temp_files_removed += 1
                except Exception:
                    pass

    if os.path.exists(".pytest_cache"):
        shutil.rmtree(".pytest_cache", ignore_errors=True)

    logger.info(
        "Cleanup completed",
        extra={
            "execution_time": "0.0s",
            "asset": "system",
        },
    )
    return {
        "news_removed": removed_news,
        "outcomes_removed": removed_outcomes,
        "economic_events_removed": removed_economic_events,
        "cache_files_removed": cache_files_removed,
        "temp_files_removed": temp_files_removed,
    }


def run_cleanup_loop(stop_event: threading.Event | None = None) -> None:
    from app.models import db_session

    while stop_event is None or not stop_event.is_set():
        try:
            with db_session() as db:
                try:
                    cleanup_expired_data(db)
                except Exception:
                    logger.exception("Error during cleanup_expired_data")
        except Exception:
            logger.exception("Error in cleanup loop iteration")
        if stop_event is not None:
            stop_event.wait(settings.CLEANUP_INTERVAL_HOURS * 3600)
            continue
        time.sleep(settings.CLEANUP_INTERVAL_HOURS * 3600)