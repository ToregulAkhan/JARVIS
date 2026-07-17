from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from sqlalchemy.orm import Session

from app.assets import normalize_ticker
from app.models import Outcome, Signal


def _utc_now() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def evaluate_outcome(
    *,
    price_at_signal: float | None,
    price_after_1h: float | None,
    price_after_4h: float | None,
    price_after_24h: float | None,
    direction: str,
) -> dict[str, Any]:
    normalized_direction = (direction or "").strip().upper()
    if normalized_direction not in {"UP", "DOWN", "NEUTRAL"}:
        normalized_direction = "NEUTRAL"

    price_now = None
    if price_after_24h is not None:
        price_now = price_after_24h
    elif price_after_4h is not None:
        price_now = price_after_4h
    elif price_after_1h is not None:
        price_now = price_after_1h

    if price_at_signal is None or price_now is None:
        return {
            "price_at_signal": price_at_signal,
            "price_after_1h": price_after_1h,
            "price_after_4h": price_after_4h,
            "price_after_24h": price_after_24h,
            "was_correct": None,
            "outcome_direction": "NEUTRAL",
        }

    if price_after_1h is not None:
        reference_price = price_after_1h
    elif price_after_4h is not None:
        reference_price = price_after_4h
    elif price_after_24h is not None:
        reference_price = price_after_24h
    else:
        reference_price = price_at_signal

    if normalized_direction == "UP":
        was_correct = reference_price >= price_at_signal
    elif normalized_direction == "DOWN":
        was_correct = reference_price <= price_at_signal
    else:
        was_correct = None

    if reference_price > price_at_signal:
        outcome_direction = "UP"
    elif reference_price < price_at_signal:
        outcome_direction = "DOWN"
    else:
        outcome_direction = "NEUTRAL"

    return {
        "price_at_signal": price_at_signal,
        "price_after_1h": price_after_1h,
        "price_after_4h": price_after_4h,
        "price_after_24h": price_after_24h,
        "was_correct": was_correct,
        "outcome_direction": outcome_direction,
    }


def create_outcome_for_signal(db: Session, signal: Signal) -> Outcome | None:
    if not signal.asset:
        return None

    existing = (
        db.query(Outcome)
        .filter(Outcome.signal_id == signal.id)
        .first()
    )
    if existing:
        return existing

    price_at_signal = None
    price_after_1h = None
    price_after_4h = None
    price_after_24h = None

    try:
        from app.technical_analysis import _download_close

        ticker = normalize_ticker(signal.asset)
        close = _download_close(ticker, period="3d", interval="1h")
        if not close.empty:
            price_at_signal = float(close.iloc[-1])
            if len(close) >= 2:
                price_after_1h = float(close.iloc[-2])
            if len(close) >= 3:
                price_after_4h = float(close.iloc[-3])
            if len(close) >= 4:
                price_after_24h = float(close.iloc[-4])
    except Exception:
        return None

    result = evaluate_outcome(
        price_at_signal=price_at_signal,
        price_after_1h=price_after_1h,
        price_after_4h=price_after_4h,
        price_after_24h=price_after_24h,
        direction=signal.direction,
    )

    outcome = Outcome(
        signal_id=signal.id,
        price_at_signal=result["price_at_signal"],
        price_after_1h=result["price_after_1h"],
        price_after_4h=result["price_after_4h"],
        price_after_24h=result["price_after_24h"],
        was_correct=result["was_correct"],
        checked_at=_utc_now(),
    )
    db.add(outcome)
    db.flush()
    return outcome


def get_outcome_stats(db: Session) -> dict[str, Any]:
    outcomes = db.query(Outcome).filter(Outcome.was_correct.is_not(None)).all()
    if not outcomes:
        return {
            "accuracy": 0.0,
            "accuracy_by_asset": {},
            "average_confidence": 0.0,
            "total_outcomes": 0,
        }

    total = len(outcomes)
    correct = sum(1 for outcome in outcomes if outcome.was_correct)
    accuracy = round(correct / total * 100, 2)

    rows = (
        db.query(Outcome, Signal)
        .join(Signal, Signal.id == Outcome.signal_id)
        .filter(Outcome.was_correct.is_not(None))
        .all()
    )

    accuracy_by_asset: dict[str, float] = {}
    asset_counts: dict[str, int] = {}
    asset_correct: dict[str, int] = {}
    confidence_total = 0.0
    for outcome, signal in rows:
        asset = signal.asset or "UNKNOWN"
        asset_counts[asset] = asset_counts.get(asset, 0) + 1
        if outcome.was_correct:
            asset_correct[asset] = asset_correct.get(asset, 0) + 1
        confidence_total += float(signal.confidence or 0.0)

    for asset, count in asset_counts.items():
        accuracy_by_asset[asset] = round(asset_correct.get(asset, 0) / count * 100, 2)

    average_confidence = round(confidence_total / total, 2) if total else 0.0

    return {
        "accuracy": accuracy,
        "accuracy_by_asset": accuracy_by_asset,
        "average_confidence": average_confidence,
        "total_outcomes": total,
    }
