"""Explicit schema upgrades: python -m app.migrate (back up the DB first)."""
from pathlib import Path
from alembic import command
from alembic.config import Config
from alembic.migration import MigrationContext
from alembic.script import ScriptDirectory


def configuration():
    return Config(str(Path(__file__).resolve().parents[1] / "alembic.ini"))


def upgrade_database(engine):
    config = configuration()
    with engine.begin() as connection:
        config.attributes["connection"] = connection
        command.upgrade(config, "head")


def check_database(engine):
    # Web workers only check; concurrent startup must never compete over DDL.
    expected = ScriptDirectory.from_config(configuration()).get_current_head()
    with engine.connect() as connection:
        actual = MigrationContext.configure(connection).get_current_revision()
    if actual != expected:
        raise RuntimeError("Database migration required. Back up the DB, then run: python -m app.migrate")


if __name__ == "__main__":
    from app.models import engine
    upgrade_database(engine)
