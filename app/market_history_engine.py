"""Market history CRUD helpers and pre-filtering for similarity search."""

import json
import logging
from typing import Optional

from sqlalchemy.orm import Session

from app.models import ScreenshotAnalysis, Trade

logger = logging.getLogger(__name__)


def save_screenshot_analysis(
    db: Session,
    image_path: str,
    raw_analysis: dict,
    asset: Optional[str] = None,
    source: str = "analyze_screenshot",
    trade_id: Optional[int] = None,
    pattern_tags: Optional[list[str]] = None,
    pattern_summary: Optional[str] = None,
) -> ScreenshotAnalysis:
    """Create a ScreenshotAnalysis record from OCR/AI analysis data."""
    screenshot = ScreenshotAnalysis(
        asset=asset,
        image_path=image_path,
        raw_analysis_json=json.dumps(raw_analysis, ensure_ascii=False),
        pattern_tags=json.dumps(pattern_tags, ensure_ascii=False) if pattern_tags is not None else None,
        pattern_summary=pattern_summary,
        source=source,
        trade_id=trade_id,
    )
    db.add(screenshot)
    db.commit()
    db.refresh(screenshot)
    return screenshot


def find_candidate_situations(
    db: Session,
    query_tags: list[str],
    exclude_id: Optional[int] = None,
    limit: int = 20,
) -> list[ScreenshotAnalysis]:
    """Return candidate screenshot analyses pre-filtered by overlapping pattern tags."""
    query = db.query(ScreenshotAnalysis)
    if exclude_id is not None:
        query = query.filter(ScreenshotAnalysis.id != exclude_id)

    candidates = query.order_by(ScreenshotAnalysis.created_at.desc()).all()

    if not query_tags:
        return candidates[:limit]

    query_tag_set = set(query_tags)
    scored = []

    for candidate in candidates:
        if not candidate.pattern_tags:
            continue
        try:
            tags = json.loads(candidate.pattern_tags)
        except json.JSONDecodeError:
            continue
        if not isinstance(tags, list):
            continue
        normalized_tags = {t for t in tags if isinstance(t, str)}
        score = len(query_tag_set & normalized_tags)
        if score > 0:
            scored.append((score, candidate))

    scored.sort(key=lambda item: (item[0], item[1].created_at), reverse=True)
    return [item[1] for item in scored[:limit]]


def build_candidate_payload(candidates: list[ScreenshotAnalysis]) -> list[dict]:
    """Build the payload passed to rank_similar_market_situations."""
    payload = []
    for candidate in candidates:
        try:
            tags = json.loads(candidate.pattern_tags or "[]")
        except json.JSONDecodeError:
            tags = []

        trade_context = None
        if candidate.trade_id and candidate.trade:
            trade_context = {
                "reason": candidate.trade.reason,
                "notes": candidate.trade.notes,
                "result_pct": candidate.trade.result_pct,
                "is_profit": candidate.trade.is_profit,
            }

        payload.append(
            {
                "id": candidate.id,
                "summary": candidate.pattern_summary or "",
                "tags": tags,
                "trade_context": trade_context,
            }
        )
    return payload


def get_trading_pattern_stats(db: Session, tags: list[str]) -> dict:
    """Compute simple winning statistics for similar tagged trades."""
    if not tags:
        return {
            "total": 0,
            "wins": 0,
            "losses": 0,
            "win_rate_pct": None,
        }

    query_tag_set = set(tags)
    candidates = db.query(ScreenshotAnalysis).filter(ScreenshotAnalysis.trade_id.isnot(None)).all()

    trades = []
    seen_trade_ids = set()
    for candidate in candidates:
        if not candidate.pattern_tags:
            continue
        try:
            candidate_tags = json.loads(candidate.pattern_tags)
        except json.JSONDecodeError:
            continue
        if not isinstance(candidate_tags, list):
            continue
        normalized_tags = {t for t in candidate_tags if isinstance(t, str)}
        if query_tag_set & normalized_tags:
            if candidate.trade_id and candidate.trade_id not in seen_trade_ids and candidate.trade:
                trades.append(candidate.trade)
                seen_trade_ids.add(candidate.trade_id)

    total = len(trades)
    if total == 0:
        return {
            "total": 0,
            "wins": 0,
            "losses": 0,
            "win_rate_pct": None,
        }

    wins = 0
    losses = 0
    for trade in trades:
        if trade.is_profit is True or (trade.is_profit is None and trade.result_pct is not None and trade.result_pct > 0):
            wins += 1
        elif trade.is_profit is False or (trade.is_profit is None and trade.result_pct is not None and trade.result_pct <= 0):
            losses += 1

    win_rate_pct = round((wins / total) * 100.0, 2)
    return {
        "total": total,
        "wins": wins,
        "losses": losses,
        "win_rate_pct": win_rate_pct,
    }


def get_overall_pattern_stats_summary(db: Session, top_n: int = 5) -> list[dict]:
    """Return win-rate stats for the most common pattern tags across all
    ScreenshotAnalysis records — a lightweight, always-available summary
    for AI JARVIS context (not tied to any specific query)."""
    from collections import Counter

    all_analyses = db.query(ScreenshotAnalysis).filter(ScreenshotAnalysis.pattern_tags.isnot(None)).all()
    tag_counter: Counter[str] = Counter()
    for analysis in all_analyses:
        try:
            tags = json.loads(analysis.pattern_tags or "[]")
        except json.JSONDecodeError:
            continue
        if isinstance(tags, list):
            tag_counter.update(t for t in tags if isinstance(t, str))

    top_tags = [tag for tag, _ in tag_counter.most_common(top_n)]
    summary: list[dict] = []
    for tag in top_tags:
        stats = get_trading_pattern_stats(db, [tag])
        if stats.get("total", 0) > 0:
            summary.append({
                "tag": tag,
                "total": stats["total"],
                "win_rate": stats.get("win_rate_pct"),
            })
    return summary
