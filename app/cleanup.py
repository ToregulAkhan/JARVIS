from __future__ import annotations

import logging
import os
import shutil
import threading
import time
from datetime import datetime, timedelta, timezone

from sqlalchemy.orm import Session

from app.config import settings
from app.models import News, Outcome

logger = logging.getLogger(__name__)


def _utc_now() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def cleanup_expired_data(db: Session) -> dict[str, int]:
    if not settings.CLEANUP_ENABLED:
        return {"news_removed": 0, "outcomes_removed": 0, "cache_files_removed": 0, "temp_files_removed": 0}

    cutoff_news = _utc_now() - timedelta(days=settings.NEWS_RETENTION_DAYS)
    cutoff_outcomes = _utc_now() - timedelta(days=settings.OUTCOME_RETENTION_DAYS)

    news_to_remove = db.query(News).filter(News.fetched_at < cutoff_news).all()
    outcomes_to_remove = db.query(Outcome).filter(Outcome.checked_at < cutoff_outcomes).all()

    removed_news = len(news_to_remove)
    removed_outcomes = len(outcomes_to_remove)

    for item in news_to_remove:
        db.delete(item)
    for item in outcomes_to_remove:
        db.delete(item)

    db.commit()

    cache_files_removed = 0
    temp_files_removed = 0
    for directory in ["logs", "tmp"]:
        if not os.path.exists(directory):
            continue
        for root, _, files in os.walk(directory):
            for filename in files:
                path = os.path.join(root, filename)
                try:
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
        "cache_files_removed": cache_files_removed,
        "temp_files_removed": temp_files_removed,
    }


def run_cleanup_loop(stop_event: threading.Event | None = None) -> None:
    from app.models import get_db

    while stop_event is None or not stop_event.is_set():
        db_gen = get_db()
        db = next(db_gen)
        try:
            cleanup_expired_data(db)
        finally:
            db.close()
            db_gen.close()
        if stop_event is not None:
            stop_event.wait(settings.CLEANUP_INTERVAL_HOURS * 3600)
            continue
        time.sleep(settings.CLEANUP_INTERVAL_HOURS * 3600)
