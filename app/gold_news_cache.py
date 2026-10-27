"""Shared classification cache; independent of HTTP and Telegram handlers."""
from app.models import GoldNewsCache


def _check_gold_cache(db, news_id: int) -> GoldNewsCache | None:
    """Look up cached AI result for a news item in the Gold News pipeline."""
    return (
        db.query(GoldNewsCache)
        .filter(GoldNewsCache.news_id == news_id)
        .first()
    )


def _save_gold_cache(
    db, news_id: int, relevant: bool, severity: str, translated_title: str | None,
    expected_direction: str | None = None,
) -> None:
    """Persist AI result so the same headline is never sent to the AI twice."""
    from app.models import _utc_now as _model_utc_now
    existing = _check_gold_cache(db, news_id)
    if existing:
        existing.relevant_to_gold = relevant
        existing.severity = severity
        existing.translated_title = translated_title
        if expected_direction in {"UP", "DOWN", "NEUTRAL"}:
            existing.expected_direction = expected_direction
        existing.processed_at = _model_utc_now()
    else:
        db.add(GoldNewsCache(
            news_id=news_id,
            relevant_to_gold=relevant,
            severity=severity,
            translated_title=translated_title,
            expected_direction=expected_direction if expected_direction in {"UP", "DOWN", "NEUTRAL"} else None,
        ))
    db.commit()


