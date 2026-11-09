"""Prepare the local Windows installation before either HTTP process starts."""
from datetime import datetime, timezone
from pathlib import Path
import sqlite3
import uuid

from app.migrate import check_database, upgrade_database


def prepare_database(engine):
    try:
        check_database(engine)
        return None
    except RuntimeError:
        pass
    # Automatic upgrades are local-only and must preserve a consistent SQLite backup.
    if engine.dialect.name != "sqlite" or not engine.url.database:
        raise RuntimeError("Run python -m app.migrate after backing up this database manually")
    source = Path(engine.url.database).resolve()
    backup = None
    if source.exists():
        folder = source.parent / "backups"
        folder.mkdir(exist_ok=True)
        stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        backup = folder / f"{source.stem}-{stamp}-{uuid.uuid4().hex[:8]}.db"
        with sqlite3.connect(source.as_uri() + "?mode=ro", uri=True) as reader:
            with sqlite3.connect(backup) as writer:
                reader.backup(writer)
        print(f"Database backup: {backup}", flush=True)
    upgrade_database(engine)
    check_database(engine)
    return backup


if __name__ == "__main__":
    from app.logging_utils import rotate_startup_logs
    # Before either uvicorn opens its stdout log (start_bot.bat).
    rotate_startup_logs("logs")
    from app.models import engine
    from app.worker_lock import single_worker
    # Refuse upgrades while a background worker owns the installation.
    with single_worker():
        prepare_database(engine)
