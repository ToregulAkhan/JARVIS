from app.journal_engine import log_trade
import pytest


@pytest.mark.parametrize("amount,pct,flag,expected", [
    (10, -1, False, "win"), (-10, 1, True, "loss"),
    (0, 1, True, "breakeven"), (None, -1, True, "loss"),
    (None, 0, False, "breakeven"), (None, None, True, "win"),
    (None, None, None, "unknown"),
])
def test_canonical_result(amount, pct, flag, expected):
    from app.trade_result import result_kind
    assert result_kind(dict(status="CLOSED", result_amount=amount, result_pct=pct, is_profit=flag)) == expected


def test_cash_only_close_has_date(db_session):
    trade = log_trade(db_session, "XAUUSD", "BUY", 2000, status="CLOSED", result_amount=25)
    assert trade.closed_at is not None
    assert trade.exit_price is None
    assert trade.result_pct is None


def test_confirmation_is_single_use_and_owner_bound(db_session):
    import pytest
    from fastapi import HTTPException
    from app.trade_proposals import create_proposal, authorize, confirm
    from app.models import Trade
    draft = create_proposal(db_session, {"asset": "XAUUSD", "direction": "BUY", "entry_price": 2000}, "owner")
    with pytest.raises(HTTPException):
        authorize(db_session, draft, "someone-else")
    token = authorize(db_session, draft, "owner")
    assert confirm(db_session, draft, token, "owner")["status"] == "created"
    with pytest.raises(HTTPException):
        confirm(db_session, draft, token, "owner")
    assert db_session.query(Trade).count() == 1


def test_concurrent_creation_claims_only_one_operation(tmp_path):
    from concurrent.futures import ThreadPoolExecutor
    import threading
    from sqlalchemy import create_engine
    from sqlalchemy.orm import Session
    from app.models import Base, Trade
    from app.idempotency import execute
    from app.api.service import prepare_or_create_trade
    engine = create_engine("sqlite:///" + str(tmp_path / "concurrent.db"))
    Base.metadata.create_all(engine)
    barrier = threading.Barrier(2)
    payload = {"asset": "XAUUSD", "direction": "BUY", "entry_price": 2000, "confirmed": True}
    def create():
        with Session(engine) as db:
            barrier.wait(timeout=5)
            return execute(db, "same-key", "owner", "create", payload,
                           lambda commit: prepare_or_create_trade(db, payload, commit=commit))
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda _: create(), range(2)))
    assert results[0]["trade"]["id"] == results[1]["trade"]["id"]
    with Session(engine) as db:
        assert db.query(Trade).count() == 1
    engine.dispose()


def test_stale_closer_cannot_overwrite_first_close(db_session):
    from sqlalchemy.orm import Session
    from app.models import Trade
    from app.journal_engine import close_trade
    trade = log_trade(db_session, "XAUUSD", "BUY", 2000)
    with Session(db_session.get_bind(), expire_on_commit=False) as stale:
        original = stale.get(Trade, trade.id)
        assert original.status == "OPEN"
        assert close_trade(db_session, trade.id, 2100) is not None
        assert close_trade(stale, trade.id, 1900) is None
    db_session.refresh(trade)
    assert trade.exit_price == 2100
