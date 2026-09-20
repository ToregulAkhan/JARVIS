"""Market history CRUD helpers and pre-filtering for similarity search."""

import json
import hashlib
from pathlib import Path
import logging
from typing import Optional

from sqlalchemy.orm import Session

from app.trade_result import result_kind
from app.models import Outcome, ScreenshotAnalysis, Trade, Signal
from app.ai_analyzer import _normalize_pattern_tags

_TAG_CATEGORY_WEIGHT = {
    "trend": 1, "structure": 2, "liquidity": 2, "ob": 2,
    "fvg": 1, "setup": 2, "zone": 1, "risk": 1,
}


def score_tag_overlap(query_tags: list[str], candidate_tags: list[str]) -> tuple[int, list[str]]:
    """Weighted overlap of canonical tags; unknown tags are not evidence."""
    query_set = set(_normalize_pattern_tags(query_tags)) - {"other"}
    candidate_set = set(_normalize_pattern_tags(candidate_tags)) - {"other"}
    matched = query_set & candidate_set
    query_categories = {tag.split(":", 1)[0] for tag in query_set}
    if query_categories & {"trend", "structure"}:
        has_core_match = any(
            tag.split(":", 1)[0] in ("trend", "structure") for tag in matched
        )
        if not has_core_match:
            return 0, []
    score = sum(_TAG_CATEGORY_WEIGHT.get(tag.split(":", 1)[0], 1) for tag in matched)
    return score, sorted(matched)

def similarity_percent(
    query_tags: list[str], candidate_tags: list[str],
    query_direction: str | None = None,
    candidate_direction: str | None = None,
) -> int:
    """Weighted Jaccard of canonical tags, with a penalty for opposing directions."""
    score, _ = score_tag_overlap(query_tags, candidate_tags)
    if score == 0 or not query_tags or score_tag_overlap(candidate_tags, query_tags)[0] == 0:
        return 0
    # The symmetric union uses canonical, deduplicated tags, including legacy aliases.
    normalized_query = (set(_normalize_pattern_tags(query_tags)) | set(_normalize_pattern_tags(candidate_tags))) - {"other"}
    max_possible = sum(
        _TAG_CATEGORY_WEIGHT.get(tag.split(":", 1)[0], 1) for tag in normalized_query
    )
    if max_possible == 0:
        return 0
    pct = score / max_possible * 100
    # Checked signals use UP/DOWN, while journal trades use BUY/SELL.
    directions = {"BUY": "BUY", "UP": "BUY", "SELL": "SELL", "DOWN": "SELL"}
    query_direction = directions.get(str(query_direction or "").strip().upper())
    candidate_direction = directions.get(str(candidate_direction or "").strip().upper())
    if query_direction and candidate_direction and query_direction != candidate_direction:
        pct *= 0.4
    return min(round(pct), 100)


logger = logging.getLogger(__name__)

# Minimum number of completed situations (closed trades + checked signals)
# required before "Similar situations" search makes sense.
MIN_SIMILAR_SITUATIONS = 5


def compute_image_hash(image_bytes: bytes) -> str:
    return hashlib.sha256(image_bytes).hexdigest()


def cached_screenshot_analysis(db: Session, image_bytes: bytes):
    """Read a reusable analysis and signature, hashing accessible legacy files lazily."""
    from app.file_storage import normalize_stored_path
    from app.config import settings
    digest = compute_image_hash(image_bytes)
    records = db.query(ScreenshotAnalysis).filter(ScreenshotAnalysis.image_hash == digest).order_by(ScreenshotAnalysis.id).all()
    if not records:
        project = Path(__file__).resolve().parent.parent
        root = Path(settings.SCREENSHOTS_DIR)
        root = (root if root.is_absolute() else project / root).resolve()
        for row in db.query(ScreenshotAnalysis).filter(ScreenshotAnalysis.image_hash.is_(None)).all():
            path = normalize_stored_path(row.image_path)
            path = (path if path.is_absolute() else project / path).resolve()
            if root not in path.parents:
                continue
            try:
                row.image_hash = compute_image_hash(path.read_bytes())
            except OSError:
                continue
            if row.image_hash == digest:
                records.append(row)
        db.flush()
    for row in records:
        try:
            raw = json.loads(row.raw_analysis_json)
            tags = json.loads(row.pattern_tags or "[]")
        except (ValueError, TypeError):
            continue
        if not isinstance(raw, dict) or not raw:
            continue
        signature = None
        if isinstance(tags, list) and row.pattern_summary:
            signature = {"tags": _normalize_pattern_tags(tags), "summary": row.pattern_summary,
                         "direction": row.pattern_direction}
        return raw, signature, row
    return None


def save_screenshot_analysis(
    db: Session,
    image_path: str,
    raw_analysis: dict,
    asset: Optional[str] = None,
    source: str = "analyze_screenshot",
    trade_id: Optional[int] = None,
    pattern_tags: Optional[list[str]] = None,
    pattern_summary: Optional[str] = None,
    image_hash: Optional[str] = None,
    pattern_direction: Optional[str] = None,
) -> ScreenshotAnalysis:
    """Create a ScreenshotAnalysis record from OCR/AI analysis data."""
    screenshot = ScreenshotAnalysis(
        asset=asset,
        image_path=image_path,
        image_hash=image_hash,
        pattern_direction=pattern_direction,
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
        score, _ = score_tag_overlap(list(query_tag_set), list(normalized_tags))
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
                "result_amount": candidate.trade.result_amount,
                "result_kind": result_kind(candidate.trade),
            }

        payload.append(
            {
                "id": candidate.id,
                "summary": candidate.pattern_summary or "",
                "tags": _normalize_pattern_tags(tags),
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

    query_tag_set = set(_normalize_pattern_tags(tags)) - {"other"}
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
        normalized_tags = set(_normalize_pattern_tags(candidate_tags)) - {"other"}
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
        if result_kind(trade) == "win":
            wins += 1
        elif result_kind(trade) == "loss":
            losses += 1

    win_rate_pct = round((wins / total) * 100.0, 2)
    return {
        "total": total,
        "wins": wins,
        "losses": losses,
        "win_rate_pct": win_rate_pct,
    }


def count_completed_situations(db: Session, asset: str | None = None) -> int:
    """Number of closed trades plus signals with a checked outcome.

    This is the dataset available for the "Similar situations" search — a
    situation is only useful if we know how it ended.
    """
    closed_trades = db.query(Trade).filter(Trade.status == "CLOSED", Trade.asset == asset if asset else True).count()
    checked_outcomes = db.query(Outcome).filter(Outcome.was_correct.isnot(None), Outcome.signal.has(Signal.asset == asset) if asset else True).count()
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


def build_history_candidates(db: Session, limit: int = 20, asset: str | None = None) -> list[dict]:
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
    # Filter before LIMIT so other instruments cannot displace matching history.
    candidates: list[dict] = []

    closed_trades = (
        db.query(Trade)
        .filter(Trade.status == "CLOSED", Trade.asset == asset if asset else True)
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
        tags = _normalize_pattern_tags(tags) if tags else []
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
                "result_amount": trade.result_amount,
                "result_kind": result_kind(trade),
                "notes": trade.notes,
            },
        })

    checked_outcomes = (
        db.query(Outcome)
        .filter(Outcome.was_correct.isnot(None), Outcome.signal.has(Signal.asset == asset) if asset else True)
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
    combined = candidates + signal_candidates
    for c in combined:
        c["_sort_date"] = c["trade_context"].get("date")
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
            tag_counter.update(set(_normalize_pattern_tags(tags)) - {"other"})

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
