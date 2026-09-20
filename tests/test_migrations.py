from sqlalchemy import create_engine, text
from app.migrate import upgrade_database, check_database
from app.worker_lock import single_worker
import pytest


def test_empty_database_upgrades_idempotently():
    engine = create_engine("sqlite:///:memory:")
    upgrade_database(engine)
    upgrade_database(engine)
    check_database(engine)
    engine.dispose()


def test_legacy_cash_close_date_preserved():
    engine = create_engine("sqlite:///:memory:")
    with engine.begin() as conn:
        conn.execute(text("CREATE TABLE trades (id INTEGER PRIMARY KEY, asset VARCHAR(50), direction VARCHAR(10), entry_price FLOAT, status VARCHAR(20), opened_at DATETIME, closed_at DATETIME)"))
        conn.execute(text("INSERT INTO trades VALUES (1, 'XAUUSD', 'BUY', 100, 'CLOSED', '2024-01-02 12:00:00', NULL)"))
    upgrade_database(engine)
    with engine.connect() as conn:
        assert conn.execute(text("SELECT closed_at FROM trades WHERE id=1")).scalar() == "2024-01-02 12:00:00"
    engine.dispose()


def test_worker_singleton(tmp_path):
    path = tmp_path / "worker.lock"
    with single_worker(path):
        with pytest.raises(RuntimeError, match="already running"):
            with single_worker(path):
                pass
    with single_worker(path):
        pass
