"""
Tests for app/voice_assistant.py — the local JARVIS voice pipeline.

Everything external (OpenRouter STT/LLM, edge-tts) is mocked: no real AI
calls, no network. We exercise the function-calling loop with fake LLM
responses (tool_calls → tool → content) and fake TTS.
"""
from __future__ import annotations

import json
from unittest.mock import AsyncMock

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app import voice_assistant as va
from app.models import Base
from app.voice_assistant import TOOLS, handle_voice_audio


def _tool_msg(name: str, args: dict, call_id: str = "call_1") -> dict:
    """Build a fake ChatCompletion message carrying one tool call."""
    function = type("Function", (), {"name": name, "arguments": json.dumps(args)})()
    tool_call = type(
        "ToolCall", (), {"id": call_id, "type": "function", "function": function}
    )()
    return type("Msg", (), {"content": None, "tool_calls": [tool_call]})()


def _content_msg(text: str) -> dict:
    return type("Msg", (), {"content": text, "tool_calls": None})()


class _FakeResponse:
    def __init__(self, message):
        class _Choice:
            pass

        choice = _Choice()
        choice.message = message
        self.choices = [choice]


# ---------------------------------------------------------------------------
# Fixtures: clean session store + mocked externals
# ---------------------------------------------------------------------------


@pytest.fixture()
def db_session():
    """In-memory SQLite shared across threads (StaticPool).

    run_blocking executes engine calls (log_trade, get_trades_count) in a
    thread-pool worker, so a per-thread :memory: DB (conftest default) would be
    a fresh empty database for writes. StaticPool pins one connection for the
    whole session lifetime — exactly what the voice pipeline needs.
    """
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(bind=engine)
    session = sessionmaker(bind=engine)()
    try:
        yield session
    finally:
        session.close()
        engine.dispose()


@pytest.fixture()
def clean_sessions():
    with va._sessions_lock:
        va._sessions.clear()
    yield
    with va._sessions_lock:
        va._sessions.clear()


def _monkeypatch_tts(monkeypatch, bytes_out=b"fake-mp3"):
    # run_blocking calls the sync function in a thread and awaits the result —
    # the mock must be a plain sync function, not a coroutine.
    def fake_tts(text: str) -> bytes:
        return bytes_out

    monkeypatch.setattr(va, "_tts_sync", fake_tts)


def _install_llm_script(monkeypatch, script):
    """`script` — list of messages (fake model responses) consumed in order."""
    calls = {"n": 0}

    def fake_create(**kwargs):
        # Never forward to the real client: the messages history is captured
        # here so tests can assert what was sent to the model.
        calls["last_kwargs"] = kwargs
        msg = script[min(calls["n"], len(script) - 1)]
        calls["n"] += 1
        return _FakeResponse(msg)

    monkeypatch.setattr(va.client, "chat", AsyncMock())  # not used
    monkeypatch.setattr(va.client.chat.completions, "create", fake_create)
    return calls


# ---------------------------------------------------------------------------
# Basic single-tool flow
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_single_tool_get_asset_report(monkeypatch, clean_sessions, db_session):
    """«как дела с золотом сегодня» → get_asset_report is called, then an answer."""
    _monkeypatch_tts(monkeypatch, b"<mp3>")
    async def fake_asset_report(db, asset, news_window=50):
        assert asset == "XAUUSD"
        return {
            "ticker": "XAUUSD", "direction": "UP", "confidence": 80.0,
            "news_summary": ["Пробой"], "reasoning": "Импульс.",
            "recommendation": "BUY", "risk_level": "MEDIUM",
            "technical": None, "news_count": 3,
            "generated_at": "2026-08-02T10:00:00", "ai_synthesized": True,
            "report": None,
        }
    monkeypatch.setattr(va.api_service, "get_asset_report_service", fake_asset_report)

    script = [
        _tool_msg("get_asset_report", {"asset": "XAUUSD"}, call_id="c1"),
        _content_msg("По золоту бычий настрой: уверенность 80%, рекомендация BUY."),
    ]
    calls = _install_llm_script(monkeypatch, script)

    result = await handle_voice_audio(db_session, audio_bytes=None, transcript="как золото", session_id="s1")

    assert result["error"] is None
    assert result["transcript"] == "fake" or result["transcript"]  # STT mocked below
    assert "бычий" in result["answer"].lower()
    assert result["tool_calls"] == ["get_asset_report"]
    assert result["audio_b64"] is not None
    assert result["audio_format"] == "mp3"

    # The model was given the tool definitions + Russian system prompt.
    msgs = calls["last_kwargs"]["messages"]
    assert msgs[0]["role"] == "system"
    assert "JARVIS" in msgs[0]["content"]
    assert calls["last_kwargs"]["tools"] == TOOLS


@pytest.mark.asyncio
async def test_stt_path_used_when_no_transcript(monkeypatch, clean_sessions, db_session):
    """audio_bytes + transcript=None → _transcribe_sync runs, text flows through."""
    _monkeypatch_tts(monkeypatch, b"<mp3>")
    monkeypatch.setattr(va, "_transcribe_sync", lambda audio, *, model: "как золото")

    async def fake_asset_report(db, asset, news_window=50):
        return {
            "ticker": "XAUUSD", "direction": "NEUTRAL", "confidence": 50.0,
            "news_summary": [], "reasoning": "Без ярких сигналов.",
            "recommendation": "HOLD", "risk_level": "LOW",
            "technical": None, "news_count": 0,
            "generated_at": "2026-08-02T10:00:00", "ai_synthesized": True,
            "report": None,
        }
    monkeypatch.setattr(va.api_service, "get_asset_report_service", fake_asset_report)

    script = [
        _tool_msg("get_asset_report", {"asset": "XAUUSD"}, call_id="c1"),
        _content_msg("По золоту нейтрально."),
    ]
    _install_llm_script(monkeypatch, script)

    result = await handle_voice_audio(db_session, audio_bytes=b"fake", transcript=None, session_id="s1")

    assert result["transcript"] == "как золото"
    assert result["error"] is None


# ---------------------------------------------------------------------------
# Multiple tools in one assistant turn
# ---------------------------------------------------------------------------


def _tool_msgs(*pairs):
    """pairs: (name, args) → fake assistant message with N parallel tool calls."""

    def _make(i, name, args):
        function = type(
            "Function", (), {"name": name, "arguments": json.dumps(args)}
        )()
        return type(
            "ToolCall", (), {"id": f"call_{i}", "type": "function", "function": function}
        )()

    tool_calls = [_make(i, n, a) for i, (n, a) in enumerate(pairs)]
    return type("Msg", (), {"tool_calls": tool_calls, "content": None})()


@pytest.mark.asyncio
async def test_multiple_tools_in_one_turn(monkeypatch, clean_sessions, db_session):
    """«как золото и что по новостям» → 2 tool calls in a single assistant msg."""
    _monkeypatch_tts(monkeypatch, b"<mp3>")

    async def fake_report(db, asset, news_window=50):
        return {"ticker": asset, "direction": "UP", "confidence": 70.0,
                "news_summary": [], "reasoning": "Импульс вверх.",
                "recommendation": "BUY", "risk_level": "MEDIUM",
                "technical": None, "news_count": 1,
                "generated_at": "2026-08-02T10:00:00", "ai_synthesized": True,
                "report": None}
    async def fake_news(db, asset, hours):
        return {"empty": False, "report": {"direction": "UP", "confidence": 60,
                "news_summary": ["Хорошие новости"], "reasoning": "Позитив.",
                "recommendation": "BUY", "risk_level": "LOW",
                "generated_at": "2026-08-02T10:00:00"},
                "selected_count": 1, "selected_news": [], "message": None}
    monkeypatch.setattr(va.api_service, "get_asset_report_service", fake_report)
    monkeypatch.setattr(va.api_service, "get_news_period_service", fake_news)

    script = [
        _tool_msgs(("get_asset_report", {"asset": "XAUUSD"}),
                   ("get_news_analysis", {"asset": "XAUUSD", "hours": 24})),
        _content_msg("И золото, и новости — вверх."),
    ]
    _install_llm_script(monkeypatch, script)

    result = await handle_voice_audio(db_session, audio_bytes=None, transcript="как золото и новости", session_id="s1")

    assert sorted(result["tool_calls"]) == ["get_asset_report", "get_news_analysis"]
    assert result["answer"] == "И золото, и новости — вверх."


# ---------------------------------------------------------------------------
# propose_new_trade: preview → confirmation → create
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_trade_preview_requires_confirmation(monkeypatch, clean_sessions, db_session):
    """confirmed=false → preview, pending_confirmation=True, nothing written to DB."""
    _monkeypatch_tts(monkeypatch, b"<mp3>")

    script = [
        _tool_msg("propose_new_trade", {
            "ticker": "XAUUSD", "direction": "BUY",
            "entry_price": 2500.0, "stop_loss": 2490.0, "take_profit": 2520.0,
            "lot_size": 0.1, "confirmed": False,
        }, call_id="c1"),
        _content_msg("Предлагаю BUY XAUUSD по 2500. Подтверждаете?"),
    ]
    _install_llm_script(monkeypatch, script)

    result = await handle_voice_audio(db_session, audio_bytes=None, transcript="открой BUY золото", session_id="s1")

    assert result["error"] is None
    assert result["pending_confirmation"] is True
    assert result["tool_calls"] == ["propose_new_trade"]
    # The preview surfaced to the model inside the tool result; nothing was written.
    tr = result["tool_results"][0]["data"]
    assert tr["status"] == "preview"

    from app.journal_engine import get_trades_count
    assert get_trades_count(db_session) == 0


@pytest.mark.asyncio
async def test_trade_confirmation_creates(monkeypatch, clean_sessions, db_session):
    """«да» with the same session → confirmed=true → trade created with real id."""
    _monkeypatch_tts(monkeypatch, b"<mp3>")

    # Turn 1: propose with confirmed=false (as if the user asked to open a trade).
    script1 = [
        _tool_msg("propose_new_trade", {
            "ticker": "XAUUSD", "direction": "BUY",
            "entry_price": 2500.0, "stop_loss": 2490.0, "take_profit": 2520.0,
            "lot_size": 0.1, "confirmed": False,
        }, call_id="c1"),
        _content_msg("Подтверждаете BUY XAUUSD по 2500?"),
    ]
    _install_llm_script(monkeypatch, script1)
    r1 = await handle_voice_audio(db_session, audio_bytes=None, transcript="открой BUY золото по 2500", session_id="s-conf")
    assert r1["pending_confirmation"] is True

    # Turn 2: user confirms; the model calls propose_new_trade with confirmed=true
    # (no args — the pending payload is reused from the session).
    script2 = [
        _tool_msg("propose_new_trade", {"confirmed": True}, call_id="c2"),
        _content_msg("Сделка открыта: BUY XAUUSD по 2500."),
    ]
    _install_llm_script(monkeypatch, script2)
    r2 = await handle_voice_audio(db_session, audio_bytes=None, transcript="да", session_id="s-conf")

    assert r2["error"] is None
    assert r2["pending_confirmation"] is False
    created = r2["tool_results"][0]["data"]
    assert created["status"] == "created"
    assert created["trade"]["asset"] == "XAUUSD"
    assert created["trade"]["id"] == 1

    from app.journal_engine import get_trades_count
    assert get_trades_count(db_session) == 1


@pytest.mark.asyncio
async def test_confirmation_without_pending_is_stale(monkeypatch, clean_sessions, db_session):
    """confirmed=true with no pending (e.g. after --reload) → stale, no create."""
    _monkeypatch_tts(monkeypatch, b"<mp3>")

    script = [
        _tool_msg("propose_new_trade", {"confirmed": True}, call_id="c1"),
        _content_msg("Заявка не найдена — повторите параметры."),
    ]
    _install_llm_script(monkeypatch, script)

    result = await handle_voice_audio(db_session, audio_bytes=None, transcript="да", session_id="s-new")

    tr = result["tool_results"][0]["data"]
    assert tr["status"] == "stale"
    assert "найдена" in tr["message"]

    from app.journal_engine import get_trades_count
    assert get_trades_count(db_session) == 0


@pytest.mark.asyncio
async def test_stale_pending_trade_expires(monkeypatch, clean_sessions, db_session):
    """TTL on pending_trade: old request → stale, user must repeat params."""
    import time
    _monkeypatch_tts(monkeypatch, b"<mp3>")

    # Plant an expired pending trade directly.
    with va._sessions_lock:
        va._sessions["s-old"] = {
            "history": [],
            "pending_trade": {
                "payload": {"asset": "XAUUSD", "direction": "BUY", "entry_price": 2500.0},
                "created_at": time.time() - 99999,
            },
            "id": "s-old",
        }

    script = [
        _tool_msg("propose_new_trade", {"confirmed": True}, call_id="c1"),
        _content_msg("Заявка устарела."),
    ]
    _install_llm_script(monkeypatch, script)

    result = await handle_voice_audio(db_session, audio_bytes=None, transcript="да", session_id="s-old")

    tr = result["tool_results"][0]["data"]
    assert tr["status"] == "stale"
    assert "устарела" in tr["message"]

    from app.journal_engine import get_trades_count
    assert get_trades_count(db_session) == 0


@pytest.mark.asyncio
async def test_trade_missing_params_asks_user(monkeypatch, clean_sessions, db_session):
    """propose without entry/stop/take → need_more_info, no pending stored."""
    _monkeypatch_tts(monkeypatch, b"<mp3>")

    script = [
        _tool_msg("propose_new_trade", {"ticker": "XAUUSD", "direction": "BUY", "confirmed": False}, call_id="c1"),
        _content_msg("Сколько по цене входа, стоп и тейку?"),
    ]
    _install_llm_script(monkeypatch, script)

    result = await handle_voice_audio(db_session, audio_bytes=None, transcript="открой BUY золото", session_id="s1")

    tr = result["tool_results"][0]["data"]
    assert tr["status"] == "need_more_info"
    assert "цена входа" in tr["message"]
    assert result["pending_confirmation"] is False

    from app.journal_engine import get_trades_count
    assert get_trades_count(db_session) == 0


# ---------------------------------------------------------------------------
# TTS failures and tool-loop cap
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_tts_failure_returns_text_only(monkeypatch, clean_sessions, db_session):
    """TTS error → no audio, but the textual answer is still returned."""
    def fake_tts(text: str) -> bytes:
        raise RuntimeError("edge-tts down")

    monkeypatch.setattr(va, "_tts_sync", fake_tts)
    script = [_content_msg("Привет!")]
    _install_llm_script(monkeypatch, script)

    result = await handle_voice_audio(db_session, audio_bytes=None, transcript="привет", session_id="s1")

    assert result["error"] is None
    assert result["answer"] == "Привет!"
    assert result["audio_b64"] is None
    assert result["audio_format"] is None


@pytest.mark.asyncio
async def test_tool_loop_is_capped(monkeypatch, clean_sessions, db_session):
    """Model that never returns content → capped at VOICE_MAX_TOOL_ROUNDS."""
    _monkeypatch_tts(monkeypatch, b"<mp3>")

    async def fake_news(db, asset, hours):
        return {"empty": True, "report": None, "selected_count": 0, "selected_news": [], "message": "Пусто"}
    monkeypatch.setattr(va.api_service, "get_news_period_service", fake_news)

    script = [
        _tool_msg("get_news_analysis", {"asset": "XAUUSD", "hours": 24}, call_id=f"c{i}")
        for i in range(va.settings.VOICE_MAX_TOOL_ROUNDS + 2)
    ]
    calls = _install_llm_script(monkeypatch, script)

    result = await handle_voice_audio(db_session, audio_bytes=None, transcript="что по новостям", session_id="s1")

    # The loop gave the model (MAX_ROUNDS + 1) attempts, then gave up.
    assert calls["n"] == va.settings.VOICE_MAX_TOOL_ROUNDS + 1
    assert "слишком много шагов" in result["answer"]


@pytest.mark.asyncio
async def test_llm_failure_returns_fallback(monkeypatch, clean_sessions, db_session):
    """LLM network error → graceful Russian fallback, no audio."""
    _monkeypatch_tts(monkeypatch, b"<mp3>")

    def fake_create(**kwargs):
        raise RuntimeError("api down")

    monkeypatch.setattr(va.client.chat.completions, "create", fake_create)

    result = await handle_voice_audio(db_session, audio_bytes=None, transcript="привет", session_id="s1")

    assert result["error"] is None
    assert "Не удалось связаться с моделью" in result["answer"]
