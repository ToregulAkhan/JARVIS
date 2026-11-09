"""Bug 5: ai_unavailable_message claimed "daily quota exhausted" whenever a
key was configured, even if no quota error had ever happened."""
from datetime import datetime, timedelta, timezone
from unittest.mock import MagicMock

import pytest

from app import ai_analyzer
from app.config import settings


def _response(text):
    resp = MagicMock()
    resp.choices = [MagicMock()]
    resp.choices[0].message.content = text
    return resp


@pytest.fixture
def openrouter(monkeypatch):
    client = MagicMock()
    monkeypatch.setattr(ai_analyzer, "client", client)
    monkeypatch.setattr(settings, "OPENROUTER_API_KEY", "test-key")
    monkeypatch.setattr(settings, "OPENROUTER_TEXT_MODEL", "model-a")
    monkeypatch.setattr(ai_analyzer, "_daily_quota_exhausted_at", None, raising=False)
    return client


def test_no_quota_message_without_quota_error(openrouter):
    openrouter.chat.completions.create.return_value = _response("ok")
    assert ai_analyzer._call_completion("s", "u", label="t") == "ok"
    assert ai_analyzer.ai_unavailable_message() is None


def test_quota_message_after_real_quota_error_today(openrouter):
    openrouter.chat.completions.create.side_effect = Exception(
        "Error code: 429 - Rate limit exceeded: free-models-per-day")
    assert ai_analyzer._call_completion("s", "u", label="t") is None
    msg = ai_analyzer.ai_unavailable_message()
    assert msg is not None and "quota" in msg


def test_quota_error_from_yesterday_is_ignored(openrouter, monkeypatch):
    monkeypatch.setattr(ai_analyzer, "_daily_quota_exhausted_at",
                        datetime.now(timezone.utc) - timedelta(days=1))
    assert ai_analyzer.ai_unavailable_message() is None


def test_success_clears_quota_flag(openrouter):
    openrouter.chat.completions.create.side_effect = [
        Exception("free-models-per-day"), _response("ok")]
    ai_analyzer._call_completion("s", "u", label="t")
    assert ai_analyzer.ai_unavailable_message() is not None
    ai_analyzer._call_completion("s", "u", label="t")
    assert ai_analyzer.ai_unavailable_message() is None
