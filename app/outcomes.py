from __future__ import annotations

from datetime import datetime, timezone, timedelta
from typing import Any
import logging
import math
import json

logger = logging.getLogger(__name__)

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

    # Evaluate the longest available horizon, not an earlier contradictory move.
    reference_price = price_now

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
    """Create an empty outcome record for a signal. Prices will be filled later by update_outcome_prices()."""
    if not signal.asset:
        return None

    existing = (
        db.query(Outcome)
        .filter(Outcome.signal_id == signal.id)
        .first()
    )
    if existing:
        return existing

    # Creating a signal is DB-only; historical prices are fetched by the worker.
    price_at_signal = None

    outcome = Outcome(
        signal_id=signal.id,
        price_at_signal=price_at_signal,
        price_after_1h=None,
        price_after_4h=None,
        price_after_24h=None,
        was_correct=None,
        checked_at=None,
    )
    db.add(outcome)
    db.flush()
    return outcome


def historical_closes(asset: str, start: datetime, end: datetime):
    import pandas as pd
    import yfinance as yf
    from app.assets import get_asset
    frame = yf.download(get_asset(asset)["yfinance"], start=start.replace(tzinfo=timezone.utc),
                        end=end.replace(tzinfo=timezone.utc), interval="1h", progress=False, auto_adjust=True)
    if frame.empty:
        return pd.Series(dtype=float)
    values = frame["Close"]
    if isinstance(values, pd.DataFrame):
        values = values.squeeze(axis=1)
    # Yahoo labels the start of each bar; its close is only known one hour later.
    values.index = pd.to_datetime(values.index, utc=True) + pd.Timedelta(hours=1)
    return values.sort_index()


def price_at_or_before(closes, target):
    import pandas as pd
    if closes is None or closes.empty:
        return None, None
    target = pd.Timestamp(target, tz="UTC") if target.tzinfo is None else pd.Timestamp(target).tz_convert("UTC")
    candidates = closes.loc[(closes.index <= target) & (closes.index > target - pd.Timedelta(hours=1))].dropna()
    if candidates.empty:
        return None, None
    value = float(candidates.iloc[-1])
    return (value, candidates.index[-1].isoformat()) if math.isfinite(value) and value > 0 else (None, None)


def update_outcome_prices(db: Session) -> int:
    """Use completed historical hourly bars; unavailable horizons remain retryable."""
    pending = db.query(Outcome).filter(Outcome.checked_at.is_(None)).all()
    updated = 0
    for outcome in pending:
        signal = db.get(Signal, outcome.signal_id)
        if signal is None:
            continue
        now = _utc_now()
        try:
            closes = historical_closes(normalize_ticker(signal.asset), signal.created_at - timedelta(hours=2),
                                       min(now, signal.created_at + timedelta(hours=26)))
            observations = {}
            for field, hours in (("price_at_signal", 0), ("price_after_1h", 1),
                                 ("price_after_4h", 4), ("price_after_24h", 24)):
                target = signal.created_at + timedelta(hours=hours)
                if target > now:
                    continue
                price, timestamp = price_at_or_before(closes, target)
                if price is not None:
                    setattr(outcome, field, price)
                    observations[field] = {"timestamp": timestamp, "source": "yfinance", "resolution": "1h"}
            outcome.price_observations = json.dumps(observations)
            outcome.evaluation_status = "insufficient_data"
            if outcome.price_at_signal is not None and outcome.price_after_24h is not None:
                result = evaluate_outcome(price_at_signal=outcome.price_at_signal,
                    price_after_1h=outcome.price_after_1h, price_after_4h=outcome.price_after_4h,
                    price_after_24h=outcome.price_after_24h, direction=signal.direction)
                outcome.was_correct = result["was_correct"]
                outcome.checked_at = now
                outcome.evaluation_status = "evaluated"
            updated += 1
        except Exception:
            outcome.evaluation_status = "insufficient_data"
            logger.warning("Historical outcome data unavailable for signal %s", signal.id)
    db.commit()
    return updated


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
