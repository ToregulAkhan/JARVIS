from datetime import datetime, timedelta
import pandas as pd
from app import outcomes
from app.models import Signal, Outcome


def test_25_hour_old_signal_uses_distinct_historical_prices(db_session, monkeypatch):
    start = datetime(2026, 9, 1, 10)
    monkeypatch.setattr(outcomes, "_utc_now", lambda: start + timedelta(hours=25))
    series = pd.Series([100., 101., 104., 124., 999.], index=pd.to_datetime([
        start + timedelta(hours=h) for h in (0, 1, 4, 24, 25)], utc=True))
    monkeypatch.setattr(outcomes, "historical_closes", lambda *a: series)
    signal = Signal(asset="XAUUSD", direction="UP", created_at=start)
    db_session.add(signal)
    db_session.flush()
    row = outcomes.create_outcome_for_signal(db_session, signal)
    db_session.commit()
    outcomes.update_outcome_prices(db_session)
    assert (row.price_at_signal, row.price_after_1h, row.price_after_4h, row.price_after_24h) == (100, 101, 104, 124)
    assert row.checked_at is not None


def test_missing_horizon_remains_retryable(db_session, monkeypatch):
    start = datetime(2026, 9, 1, 10)
    monkeypatch.setattr(outcomes, "_utc_now", lambda: start + timedelta(hours=25))
    monkeypatch.setattr(outcomes, "historical_closes", lambda *a: pd.Series(dtype=float))
    signal = Signal(asset="XAUUSD", direction="UP", created_at=start)
    db_session.add(signal); db_session.flush()
    row = outcomes.create_outcome_for_signal(db_session, signal)
    db_session.commit()
    outcomes.update_outcome_prices(db_session)
    assert row.checked_at is None
    assert row.evaluation_status == "insufficient_data"


def test_daily_horizon_takes_precedence():
    result = outcomes.evaluate_outcome(price_at_signal=100, price_after_1h=105,
        price_after_4h=102, price_after_24h=98, direction="UP")
    assert result["was_correct"] is False
