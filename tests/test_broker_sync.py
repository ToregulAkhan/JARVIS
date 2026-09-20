from contextlib import contextmanager
from datetime import timedelta
from types import SimpleNamespace

from app import broker_sync
from app.models import BrokerConnectionStatus, Trade


class FakeMT5:
    def __init__(self, positions=None, deals=None, initialize=True):
        self.positions = positions or []
        self.deals = deals or []
        self.initialize_result = initialize

    def initialize(self):
        return self.initialize_result

    def login(self, *args, **kwargs):
        return True

    def positions_get(self):
        return self.positions

    def history_deals_get(self, *args, **kwargs):
        return self.deals

    def shutdown(self):
        pass

    def last_error(self):
        return "terminal unavailable"


def _position(ticket=42):
    return SimpleNamespace(
        ticket=ticket, symbol="GOLD", type=0, price_open=2000.5,
        volume=0.2, time=1700000000,
    )


def _deal(position_id=42, ticket=9001, entry=1):
    return SimpleNamespace(ticket=ticket, position_id=position_id, entry=entry,
                           price=2005.0, profit=12.5, time=1700000300)


def _run(monkeypatch, db_session, mt5):
    @contextmanager
    def session():
        yield db_session

    monkeypatch.setattr(broker_sync, "db_session", session)
    monkeypatch.setattr(broker_sync, "mt5", mt5)
    broker_sync._state.update(
        status="disconnected", last_sync_at=None, last_error=None,
        open_tickets=set(), history_from=None,
    )
    broker_sync.sync_trades_from_broker()


def test_first_live_position_creates_mt5_trade(db_session, monkeypatch):
    _run(monkeypatch, db_session, FakeMT5(positions=[_position(42)]))
    trade = db_session.query(Trade).one()
    assert trade.source == "mt5_auto"
    assert trade.status == "OPEN"
    assert trade.broker_ticket_id == 42
    assert trade.asset == "XAUUSD"


def test_known_position_is_not_created_twice(db_session, monkeypatch):
    _run(monkeypatch, db_session, FakeMT5(positions=[_position(42)]))
    _run(monkeypatch, db_session, FakeMT5(positions=[_position(42)]))
    assert db_session.query(Trade).count() == 1


def test_unknown_closed_deal_is_ignored(db_session, monkeypatch):
    _run(monkeypatch, db_session, FakeMT5(deals=[_deal(999)]))
    assert db_session.query(Trade).count() == 0


def test_known_live_trade_is_closed_from_deal(db_session, monkeypatch):
    _run(monkeypatch, db_session, FakeMT5(positions=[_position(42)]))
    _run(monkeypatch, db_session, FakeMT5(deals=[_deal(42)]))
    trade = db_session.query(Trade).one()
    assert trade.status == "CLOSED"
    assert trade.exit_price == 2005.0
    assert trade.result_amount == 12.5
    assert trade.is_profit is True


def test_deal_ticket_does_not_match_another_position(db_session, monkeypatch):
    _run(monkeypatch, db_session, FakeMT5(positions=[_position(42)]))
    _run(monkeypatch, db_session, FakeMT5(deals=[_deal(999, ticket=42)]))
    assert db_session.query(Trade).one().status == "OPEN"


def test_entry_deal_does_not_close_position(db_session, monkeypatch):
    _run(monkeypatch, db_session, FakeMT5(positions=[_position(42)]))
    _run(monkeypatch, db_session, FakeMT5(deals=[_deal(42, entry=0)]))
    assert db_session.query(Trade).one().status == "OPEN"


def test_partial_exit_does_not_close_live_position(db_session, monkeypatch):
    _run(monkeypatch, db_session, FakeMT5(positions=[_position(42)], deals=[_deal(42)]))
    assert db_session.query(Trade).one().status == "OPEN"


def test_unavailable_mt5_does_not_touch_existing_trades(db_session, monkeypatch):
    existing = Trade(asset="XAUUSD", direction="BUY", entry_price=2000, status="OPEN")
    db_session.add(existing)
    db_session.commit()
    _run(monkeypatch, db_session, FakeMT5(initialize=False))
    assert db_session.query(Trade).one().status == "OPEN"
    assert broker_sync.get_broker_status()["connected"] is False
    assert "initialize" in broker_sync.get_broker_status()["last_error"]


def test_manual_trade_is_never_read_or_changed(db_session, monkeypatch):
    manual = Trade(
        asset="XAUUSD", direction="BUY", entry_price=2000,
        status="OPEN", source="manual", broker_ticket_id=None,
    )
    db_session.add(manual)
    db_session.commit()
    _run(monkeypatch, db_session, FakeMT5(deals=[_deal(manual.id)]))
    refreshed = db_session.query(Trade).one()
    assert refreshed.source == "manual"
    assert refreshed.status == "OPEN"


def test_status_is_read_from_shared_database(db_session, monkeypatch):
    from sqlalchemy.orm import Session
    _run(monkeypatch, db_session, FakeMT5())
    monkeypatch.setitem(broker_sync._state, "status", "disconnected")
    # An independent reader session, like the web process, ignores local state.
    with Session(db_session.get_bind()) as reader:
        status = broker_sync.get_broker_status(reader)
    assert status["connected"] is True
    assert status["stale"] is False
    assert status["status_updated_at"] is not None


def test_stale_heartbeat_is_not_connected(db_session, monkeypatch):
    _run(monkeypatch, db_session, FakeMT5())
    row = db_session.get(BrokerConnectionStatus, 1)
    row.status_updated_at -= timedelta(days=1)
    db_session.commit()
    status = broker_sync.get_broker_status(db_session)
    assert status["connected"] is False
    assert status["stale"] is True
    assert status["last_sync_at"] is not None


def test_status_without_heartbeat_is_disconnected(db_session):
    status = broker_sync.get_broker_status(db_session)
    assert status["connected"] is False
    assert status["stale"] is True
    assert status["status_updated_at"] is None


def test_history_error_does_not_advance_cursor(db_session, monkeypatch):
    _run(monkeypatch, db_session, FakeMT5(positions=[_position()]))
    before = db_session.get(BrokerConnectionStatus, 1).last_sync_at
    failed = FakeMT5()
    failed.history_deals_get = lambda *a, **kw: None
    _run(monkeypatch, db_session, failed)
    row = db_session.get(BrokerConnectionStatus, 1)
    assert row.last_sync_at == before
    assert row.connected is False
    assert db_session.query(Trade).one().status == "OPEN"


def test_empty_history_is_success(db_session, monkeypatch):
    _run(monkeypatch, db_session, FakeMT5())
    assert db_session.get(BrokerConnectionStatus, 1).connected is True


def test_partial_exits_include_all_fees_after_restart(db_session, monkeypatch):
    _run(monkeypatch, db_session, FakeMT5(positions=[_position()]))
    first, last = _deal(), _deal(ticket=9002)
    first.profit, last.profit = 20, -5
    first.commission, last.swap, last.fee = -2, -1, -0.5
    # _run clears the process-local state, simulating a restart.
    _run(monkeypatch, db_session, FakeMT5(deals=[first, last]))
    assert db_session.query(Trade).one().result_amount == 11.5


def test_restart_uses_persisted_history_cursor(db_session, monkeypatch):
    _run(monkeypatch, db_session, FakeMT5())
    row = db_session.get(BrokerConnectionStatus, 1)
    row.last_sync_at -= timedelta(days=3)
    before = row.last_sync_at
    db_session.commit()
    calls = []
    fake = FakeMT5()
    def history(*args, **kwargs):
        calls.append(args)
        return []
    fake.history_deals_get = history
    _run(monkeypatch, db_session, fake)
    assert calls[0][0] == before - timedelta(seconds=1)
