import sqlite3
from contextlib import asynccontextmanager
from unittest.mock import Mock

import pytest
from sqlalchemy import create_engine

from app.prepare_startup import prepare_database
from app.migrate import check_database


def test_startup_preserves_legacy_database_before_upgrade(tmp_path):
    path = tmp_path / "journal.db"
    with sqlite3.connect(path) as db:
        db.execute("CREATE TABLE sentinel (value TEXT)")
        db.execute("INSERT INTO sentinel VALUES ('preserved')")
    engine = create_engine(f"sqlite:///{path.as_posix()}")
    try:
        backup = prepare_database(engine)
        with sqlite3.connect(backup) as db:
            assert db.execute("SELECT value FROM sentinel").fetchone() == ("preserved",)
            assert not db.execute("SELECT name FROM sqlite_master WHERE name='alembic_version'").fetchone()
        check_database(engine)
        assert prepare_database(engine) is None
        assert len(list((tmp_path / "backups").glob("*.db"))) == 1
    finally:
        engine.dispose()


@pytest.mark.asyncio
async def test_windows_main_starts_and_stops_embedded_worker(monkeypatch, tmp_path):
    import app.main as main
    import app.worker as worker
    import app.worker_lock as locks
    import app.api.auth as auth
    events = []

    @asynccontextmanager
    async def background():
        events.append("start")
        try:
            yield
        finally:
            events.append("stop")

    original_lock = locks.single_worker
    monkeypatch.setattr(locks, "single_worker", lambda: original_lock(tmp_path / "worker.lock"))
    monkeypatch.setattr(main, "init_db", Mock())
    monkeypatch.setattr(auth, "warn_auth_configuration", Mock())
    monkeypatch.setattr(worker, "background_lifespan", background)
    monkeypatch.setenv("JARVIS_EMBED_WORKER", "1")
    async with main.lifespan(main.app):
        assert events == ["start"]
    assert events == ["start", "stop"]

    events.clear()
    monkeypatch.delenv("JARVIS_EMBED_WORKER")
    async with main.lifespan(main.app):
        assert events == []
