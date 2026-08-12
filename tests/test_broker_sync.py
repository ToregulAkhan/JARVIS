from contextlib import contextmanager
from types import SimpleNamespace

from app import broker_sync
from app.models import Trade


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

    def history_deals_get(self, *args):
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


def _deal(ticket=42):
    return SimpleNamespace(ticket=ticket, price=2005.0, profit=12.5, time=1700000300)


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
