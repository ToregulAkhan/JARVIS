"""Pytest configuration and shared fixtures."""

from __future__ import annotations

import pytest
import os
from unittest.mock import patch
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

# Never load a developer's credentials/database while collecting tests.
os.environ.update(DATABASE_URL="sqlite:///:memory:", OPENROUTER_API_KEY="test-key", LOG_FILE_PATH="",
                  TELEGRAM_BOT_TOKEN="123456:test", TELEGRAM_CHAT_ID="123456",
                  JARVIS_API_KEY="test-local-key", ADMIN_API_KEY="test-admin-key")
with patch("dotenv.load_dotenv", return_value=False):
    from app.models import Base


@pytest.fixture(autouse=True)
def offline_transports(monkeypatch):
    """Unexpected provider calls fail locally; explicit per-test mocks still win."""
    def blocked(*args, **kwargs):
        raise OSError("External network disabled in tests")
    monkeypatch.setattr("requests.sessions.Session.request", blocked)
    monkeypatch.setattr("curl_cffi.requests.Session.request", blocked)
    monkeypatch.setattr("httpx.HTTPTransport.handle_request", blocked)


@pytest.fixture(autouse=True)
def calendar_actuals_enabled(monkeypatch):
    """Pre-existing tests cover the facts/verdict/reaction pipeline, which is
    off by default now (CALENDAR_ACTUALS_ENABLED=false). They run with it on;
    preview-only tests switch it off explicitly."""
    from app.config import settings
    monkeypatch.setattr(settings, "CALENDAR_ACTUALS_ENABLED", True, raising=False)


@pytest.fixture()
def db_session():
    """In-memory SQLite session for unit tests."""
    engine = create_engine("sqlite:///:memory:", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(bind=engine)
    Session = sessionmaker(bind=engine)
    session = Session()
    try:
        yield session
    finally:
        session.close()
        engine.dispose()
