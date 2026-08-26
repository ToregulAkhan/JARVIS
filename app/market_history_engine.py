"""Market history CRUD helpers and pre-filtering for similarity search."""

import json
import logging
from typing import Optional

from sqlalchemy.orm import Session

from app.models import Outcome, ScreenshotAnalysis, Trade

logger = logging.getLogger(__name__)

# Minimum number of completed situations (closed trades + checked signals)
# required before "Similar situations" search makes sense.
MIN_SIMILAR_SITUATIONS = 5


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


def count_completed_situations(db: Session) -> int:
    """Number of closed trades plus signals with a checked outcome.

    This is the dataset available for the "Similar situations" search — a
    situation is only useful if we know how it ended.
    """
    closed_trades = db.query(Trade).filter(Trade.status == "CLOSED").count()
    checked_outcomes = db.query(Outcome).filter(Outcome.was_correct.isnot(None)).count()
    return closed_trades + checked_outcomes


def insufficient_history_message(count: int) -> str | None:
    """Return an explanatory message when the history is too small to search,
    or None when there is enough data (>= MIN_SIMILAR_SITUATIONS)."""
    if count >= MIN_SIMILAR_SITUATIONS:
        return None
    return (
        "🧠 <b>Похожие ситуации</b>\n\n"
        "⚠️ Пока недостаточно данных для поиска похожих ситуаций.\n\n"
        f"В базе всего <b>{count}</b> завершённых сделок/сигналов, "
        f"а нужно минимум <b>{MIN_SIMILAR_SITUATIONS}</b>.\n\n"
        "Продолжайте вести журнал сделок — поиск заработает автоматически, "
        "когда истории накопится больше."
    )


def build_history_candidates(db: Session, limit: int = 20) -> list[dict]:
    """Build the candidate payload for rank_similar_market_situations() from
    the Trade/Signal/Outcome history.

    Trade ids are encoded as positive integers and signal ids as negative ones
    so the LLM's echoed ids can be mapped back to the right table via
    merge_ranked_candidates(). Each candidate carries a short summary of what
    happened and a trade_context block with the outcome (result_pct for trades,
    was_correct for signals) and notes.

    Когда у сделки нет текстового reason/notes — summary формируется
    из направления, результата и тегов, чтобы ранкеру было на что
    опереться при поиске сходства.
    """
    candidates: list[dict] = []

    closed_trades = (
        db.query(Trade)
        .filter(Trade.status == "CLOSED")
        .order_by(Trade.closed_at.desc())
        .limit(limit)
        .all()
    )
    for trade in closed_trades:
        tags: list[str] = []
        if trade.screenshot_analysis is not None and trade.screenshot_analysis.pattern_tags:
            try:
                tags = json.loads(trade.screenshot_analysis.pattern_tags)
            except json.JSONDecodeError:
                tags = []
        summary = (trade.reason or trade.notes or "").strip()
        if not summary and trade.screenshot_analysis is not None:
            # У сделки нет своего reason/notes, но есть привязанный AI-анализ
            # скриншота — там куда более содержательное описание рыночной
            # логики (уровни, ордер-блоки, FVG, структура), чем голый список
            # тегов. Ранкер сравнивает "по логике, а не по формулировке", и
            # ему нужен именно такой текст, а не "BUY XAUUSD; паттерн: ...".
            summary = (trade.screenshot_analysis.pattern_summary or "").strip()
        if not summary:
            # Последний fallback, когда нет вообще ничего текстового —
            # собираем summary из направления, результата и тегов, чтобы
            # ранкеру было на чём искать сходство.
            parts = [f"{trade.direction} {trade.asset}"]
            if trade.result_pct is not None:
                prefix = "+" if trade.result_pct >= 0 else ""
                parts.append(f"результат {prefix}{trade.result_pct:.2f}%")
            if tags:
                parts.append(f"паттерн: {', '.join(tags)}")
            summary = "; ".join(parts)
        date_field = trade.closed_at or trade.opened_at
        candidates.append({
            "id": trade.id,
            "kind": "trade",
            "summary": summary,
            "tags": tags,
            "trade_context": {
                "date": date_field.strftime("%Y-%m-%d") if date_field else None,
                "kind": "trade",
                "direction": trade.direction,
                "result_pct": trade.result_pct,
                "is_profit": trade.is_profit,
                "notes": trade.notes,
            },
        })

    checked_outcomes = (
        db.query(Outcome)
        .filter(Outcome.was_correct.isnot(None))
        .order_by(Outcome.checked_at.desc())
        .limit(limit)
        .all()
    )
    signal_candidates: list[dict] = []
    for outcome in checked_outcomes:
        signal = outcome.signal
        if signal is None:
            continue
        summary = (signal.reasoning or "").strip()
        if not summary:
            summary = f"Signal {signal.asset} {signal.direction}"
        date_field = outcome.checked_at or signal.created_at
        signal_candidates.append({
            "id": -signal.id,
            "kind": "signal",
            "summary": summary,
            "tags": [],
            "trade_context": {
                "date": date_field.strftime("%Y-%m-%d") if date_field else None,
                "kind": "signal",
                "direction": signal.direction,
                "was_correct": outcome.was_correct,
                "notes": None,
            },
        })

    # Раньше сделки и сигналы просто конкатенировались, а потом резались
    # срезом [:limit] — при >= `limit` закрытых сделках сигналы вообще не
    # попадали в кандидатов, даже если они новее. Теперь сортируем
    # объединённый пул по дате и берём самые свежие `limit` штук, независимо
    # от типа (trade/signal).
    for c in candidates:
        c["_sort_date"] = c["trade_context"].get("date")
    combined = candidates + signal_candidates
    combined.sort(key=lambda c: c.get("_sort_date") or "", reverse=True)
    for c in combined:
        c.pop("_sort_date", None)

    return combined[:limit]


def merge_ranked_candidates(ranked: list[dict], candidates: list[dict]) -> list[dict]:
    """Map the LLM's ranked ids back to the candidate payloads, preserving the
    LLM's similarity order (most similar first)."""
    by_id = {c["id"]: c for c in candidates}
    merged: list[dict] = []
    for item in ranked:
        candidate = by_id.get(item["id"])
        if candidate is None:
            continue
        merged.append({
            **candidate,
            "similarity_reason": item.get("similarity_reason", ""),
        })
    return merged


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
