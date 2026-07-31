"""
Tests for app/voice_helpers.py — OpenRouter voice transcription.
"""
from __future__ import annotations

from unittest.mock import AsyncMock

import pytest

from app import voice_helpers
from app.voice_helpers import _transcribe_sync, transcribe_voice_message


# ---------------------------------------------------------------------------
# _transcribe_sync — the blocking OpenRouter call (mocked HTTP)
# ---------------------------------------------------------------------------


class _FakeResponse:
    """Minimal requests.Response stand-in."""

    def __init__(self, payload: dict | None, status_code: int = 200):
        self._payload = payload
        self.status_code = status_code

    def raise_for_status(self) -> None:
        if self.status_code >= 400:
            raise _FakeHTTPError(f"HTTP {self.status_code}")

    def json(self) -> dict:
        return self._payload


class _FakeHTTPError(Exception):
    pass


def test_transcribe_sync_success(monkeypatch):
    """A 200 with a text field returns the trimmed text."""
    calls: list[dict] = []

    def fake_post(url, **kwargs):
        calls.append({"url": url, **kwargs})
        return _FakeResponse({"text": "  Пробой уровня сопротивления  "})

    monkeypatch.setattr(voice_helpers.requests, "post", fake_post)

    result = _transcribe_sync(b"fake-ogg-bytes", model="openai/whisper-large-v3")

    assert result == "Пробой уровня сопротивления"
    assert len(calls) == 1
    body = calls[0]["json"]
    assert calls[0]["url"] == "https://openrouter.ai/api/v1/audio/transcriptions"
    assert body["model"] == "openai/whisper-large-v3"
    # Telegram voice is OGG/Opus; hint is always Russian.
    assert body["input_audio"]["format"] == "ogg"
    assert body["language"] == "ru"
    assert body["input_audio"]["data"] == "ZmFrZS1vZ2ctYnl0ZXM="  # base64(b"fake-ogg-bytes")
    assert "Authorization" in calls[0]["headers"]


def test_transcribe_sync_api_error_returns_none(monkeypatch):
    """A non-2xx response must yield None, not an exception."""
    def fake_post(url, **kwargs):
        return _FakeResponse({"error": "boom"}, status_code=500)

    monkeypatch.setattr(voice_helpers.requests, "post", fake_post)

    assert _transcribe_sync(b"x", model="m") is None


def test_transcribe_sync_network_error_returns_none(monkeypatch):
    """A connection error must also yield None (never raise)."""
    def fake_post(url, **kwargs):
        raise _FakeHTTPError("connection reset")

    monkeypatch.setattr(voice_helpers.requests, "post", fake_post)

    assert _transcribe_sync(b"x", model="m") is None


def test_transcribe_sync_empty_text_returns_none(monkeypatch):
    """A 200 with empty/missing text is treated as a failure."""
    monkeypatch.setattr(
        voice_helpers.requests, "post", lambda url, **kw: _FakeResponse({})
    )
    assert _transcribe_sync(b"x", model="m") is None


# ---------------------------------------------------------------------------
# transcribe_voice_message — download + delegate through run_blocking
# ---------------------------------------------------------------------------


def _make_update_with_voice():
    voice = AsyncMock()
    voice.file_id = "VOICE_FILE_ID"
    message = AsyncMock()
    message.voice = voice
    update = AsyncMock()
    update.message = message
    return update


def _make_context():
    file = AsyncMock()
    file.download_as_bytearray = AsyncMock(return_value=b"fake-ogg-bytes")
    bot = AsyncMock()
    bot.get_file = AsyncMock(return_value=file)
    context = AsyncMock()
    context.bot = bot
    return context


@pytest.mark.asyncio
async def test_transcribe_voice_message_success(monkeypatch):
    """Downloads the voice, transcribes via _transcribe_sync, returns text."""
    update = _make_update_with_voice()
    context = _make_context()

    monkeypatch.setattr(voice_helpers, "_transcribe_sync", lambda audio, *, model: "Пробой уровня")

    result = await transcribe_voice_message(update, context)

    assert result == "Пробой уровня"
    # Voice file downloaded through the bot API.
    context.bot.get_file.assert_awaited_once_with("VOICE_FILE_ID")
    update.message.voice.file_id == "VOICE_FILE_ID"


@pytest.mark.asyncio
async def test_transcribe_voice_message_failure_returns_none(monkeypatch):
    """When the STT call fails, the helper returns None and does not raise."""
    update = _make_update_with_voice()
    context = _make_context()

    monkeypatch.setattr(voice_helpers, "_transcribe_sync", lambda audio, *, model: None)

    assert await transcribe_voice_message(update, context) is None


@pytest.mark.asyncio
async def test_transcribe_voice_message_no_voice_returns_none():
    """A non-voice message yields None without calling the API."""
    update = AsyncMock()
    update.message.voice = None
    context = AsyncMock()

    assert await transcribe_voice_message(update, context) is None


@pytest.mark.asyncio
async def test_transcribe_voice_message_download_error_returns_none(monkeypatch):
    """A download failure must not propagate out of the helper."""
    update = _make_update_with_voice()
    context = _make_context()
    context.bot.get_file = AsyncMock(side_effect=RuntimeError("download failed"))

    assert await transcribe_voice_message(update, context) is None


# ---------------------------------------------------------------------------
# route_voice_message — transcription feeds the SAME path as typed text
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_route_voice_message_delegates_with_transcribed_text(monkeypatch):
    """A successful transcription is injected into update.message.text and
    the normal text dispatcher runs with it (voice == alternate text input)."""
    from app.bot import bot as bot_mod

    # Status message that gets edited after transcription.
    status = AsyncMock()
    update = AsyncMock()
    update.message.voice = AsyncMock(file_id="V1")
    update.message.reply_text = AsyncMock(return_value=status)
    update.message.text = None

    context = AsyncMock()
    context.user_data = {"nav": "ai_chat"}

    monkeypatch.setattr(bot_mod, "_is_authorized", AsyncMock(return_value=True))
    monkeypatch.setattr(bot_mod, "transcribe_voice_message", AsyncMock(return_value="Купил золото"))
    route_message_called: list[str] = []

    async def fake_route_message(update, context):
        route_message_called.append(update.message.text)

    monkeypatch.setattr(bot_mod, "route_message", fake_route_message)

    await bot_mod.route_voice_message(update, context)

    # Transcribed text reached the shared dispatcher via update.message.text.
    assert route_message_called == ["Купил золото"]
    # Status edited to the recognized text, so the user sees what was heard.
    status.edit_text.assert_awaited_once_with("🎙 Купил золото")


@pytest.mark.asyncio
async def test_route_voice_message_transcription_failure_informs_user(monkeypatch):
    """On transcription failure the user gets the Russian error, no dispatch."""
    from app.bot import bot as bot_mod

    status = AsyncMock()
    update = AsyncMock()
    update.message.voice = AsyncMock(file_id="V1")
    update.message.reply_text = AsyncMock(return_value=status)

    context = AsyncMock()
    context.user_data = {"nav": "ai_chat"}

    monkeypatch.setattr(bot_mod, "_is_authorized", AsyncMock(return_value=True))
    monkeypatch.setattr(bot_mod, "transcribe_voice_message", AsyncMock(return_value=None))
    monkeypatch.setattr(bot_mod, "route_message", AsyncMock())

    await bot_mod.route_voice_message(update, context)

    status.edit_text.assert_awaited_once()
    assert "Не удалось распознать" in status.edit_text.await_args.args[0]
    bot_mod.route_message.assert_not_awaited()


@pytest.mark.asyncio
async def test_route_voice_message_ignored_outside_enabled_flows(monkeypatch):
    """Voice outside ai_chat / similar_situations / log_trade is ignored."""
    from app.bot import bot as bot_mod

    update = AsyncMock()
    update.message.voice = AsyncMock(file_id="V1")

    context = AsyncMock()
    context.user_data = {"nav": "dashboard"}

    monkeypatch.setattr(bot_mod, "_is_authorized", AsyncMock(return_value=True))
    monkeypatch.setattr(bot_mod, "transcribe_voice_message", AsyncMock())
    monkeypatch.setattr(bot_mod, "route_message", AsyncMock())

    await bot_mod.route_voice_message(update, context)

    update.message.reply_text.assert_not_called()
    bot_mod.transcribe_voice_message.assert_not_awaited()
    bot_mod.route_message.assert_not_awaited()


if __name__ == "__main__":
    pytest.main([__file__, "-v"])
