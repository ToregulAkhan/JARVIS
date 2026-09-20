"""
Tests for app/voice_assistant.py -- the local JARVIS voice pipeline.

Everything external (OpenRouter STT/LLM, edge-tts) is mocked: no real AI
calls, no network. We exercise the function-calling loop with fake LLM
responses (tool_calls -> tool -> content) and fake TTS.
"""
from __future__ import annotations

import base64
import json
from unittest.mock import AsyncMock

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app import voice_assistant as va
from app.models import Base
from app.voice_assistant import (
    TOOLS,
    _RESPONSE_FORMAT_SCHEMA,
    _parse_structured_response,
    handle_voice_audio,
)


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
    """In-memory SQLite shared across threads (StaticPool)."""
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
    def fake_tts(text: str) -> bytes:
        return bytes_out

    monkeypatch.setattr(va, "_tts_sync", fake_tts)


def _install_llm_script(monkeypatch, script):
    """`script` -- list of messages (fake model responses) consumed in order."""
    calls = {"n": 0}

    def fake_create(**kwargs):
        calls["last_kwargs"] = kwargs
        msg = script[min(calls["n"], len(script) - 1)]
        calls["n"] += 1
        return _FakeResponse(msg)

    monkeypatch.setattr(va.client, "chat", AsyncMock())  # not used
    monkeypatch.setattr(va.client.chat.completions, "create", fake_create)
    return calls


def _install_llm_log(monkeypatch, script):
    """Как _install_llm_script, но дополнительно пишет сообщения
    каждого вызова в `log` (list[list[dict]]) — для проверки, что между
    раундами вставлялись системные сообщения (например, при retry визуала)."""
    calls = {"n": 0}
    log = []

    def fake_create(**kwargs):
        calls["last_kwargs"] = kwargs
        log.append(list(kwargs.get("messages", [])))
        msg = script[min(calls["n"], len(script) - 1)]
        calls["n"] += 1
        return _FakeResponse(msg)

    monkeypatch.setattr(va.client, "chat", AsyncMock())
    monkeypatch.setattr(va.client.chat.completions, "create", fake_create)
    return calls, log


# ---------------------------------------------------------------------------
# _parse_structured_response: JSON-based speech/detail split
# ---------------------------------------------------------------------------


def test_parse_structured_response_valid_json():
    """Valid JSON with speech + detail -> both fields extracted."""
    content = json.dumps({
        "speech": "Gold is rising. Recommendation: BUY.",
        "detail": "# Gold Analysis\n\n| RSI | 62 |\n| Trend | UP |",
    }, ensure_ascii=False)
    speech, detail = _parse_structured_response(content)
    assert speech == "Gold is rising. Recommendation: BUY."
    assert "# Gold Analysis" in detail
    assert "RSI" in detail


def test_parse_structured_response_invalid_json_fallback():
    """Non-JSON content -> fallback to (content, content), no crash."""
    raw = "Just a plain text answer without any JSON."
    speech, detail = _parse_structured_response(raw)
    assert speech is raw
    assert detail is raw


def test_parse_structured_response_empty_fields_fallback():
    """JSON with empty speech/detail -> fallback to (content, content)."""
    content = json.dumps({"speech": "", "detail": ""})
    speech, detail = _parse_structured_response(content)
    assert speech is content
    assert detail is content


def test_parse_structured_response_missing_fields_fallback():
    """JSON missing required fields -> fallback to (content, content)."""
    content = json.dumps({"speech": "ok"})
    speech, detail = _parse_structured_response(content)
    assert speech is content
    assert detail is content


# ---------------------------------------------------------------------------
# Server-side guard: _is_meaningless_transcript skips LLM
# ---------------------------------------------------------------------------

# Unit-тести для _is_meaningless_transcript напрямую (без сервера)
parametrize = pytest.mark.parametrize


@parametrize("text", [
    "Мммм...",   # большая М, маленькие, точки
    "Ааа!",      # разный регистр, восклицание
    "мм",        # коротко, 1 уникальная буква
    "Ммм",       # смешанный регистр
    "мммм",      # все маленькие
    "ааа",       # одна буква, повтор
    "э",         # один символ
    "!",         # только пунктуация
    "...",       # только точки
])
def test_is_meaningless_transcript_catches_mumbling(text):
    """Мягкое бормотание/тишина — считаем бессмысленным."""
    assert va._is_meaningless_transcript(text) is True


@parametrize("text", [
    "что по золоту",
    "привет",
    "сколько стоит нефть",
    "ммм, думаю открыть позицию",  # "ммм" в начале + осмысленный текст
])
def test_is_meaningless_transcript_allows_real_questions(text):
    """Осмысленные вопросы — не бессмысленны."""
    assert va._is_meaningless_transcript(text) is False


@pytest.mark.asyncio
async def test_empty_transcript_skips_llm_call(monkeypatch, clean_sessions, db_session):
    """Empty/whitespace transcript -> _run_tool_loop NOT called, returns error."""
    _monkeypatch_tts(monkeypatch, b"<mp3>")

    tool_loop_calls = {"n": 0}
    original_handle_text = va._handle_text

    async def counting_handle_text(db, text, session_id):
        tool_loop_calls["n"] += 1
        return await original_handle_text(db, text, session_id)

    monkeypatch.setattr(va, "_handle_text", counting_handle_text)

    # Empty transcript — hits early "not transcript" check
    result = await handle_voice_audio(
        db_session, audio_bytes=None, transcript="", session_id="s_empty"
    )
    assert result["error"] is not None  # "Не удалось распознать речь"
    assert tool_loop_calls["n"] == 0  # _handle_text never called

    # Whitespace-only transcript
    tool_loop_calls["n"] = 0
    result = await handle_voice_audio(
        db_session, audio_bytes=None, transcript="   ", session_id="s_ws"
    )
    assert result["error"] is not None
    assert tool_loop_calls["n"] == 0


@pytest.mark.asyncio
async def test_short_meaningless_transcript_skips_llm(monkeypatch, clean_sessions, db_session):
    """Short meaningless transcript (Whisper artifacts) -> skips LLM."""
    _monkeypatch_tts(monkeypatch, b"<mp3>")

    tool_loop_calls = {"n": 0}
    original_handle_text = va._handle_text

    async def counting_handle_text(db, text, session_id):
        tool_loop_calls["n"] += 1
        return await original_handle_text(db, text, session_id)

    monkeypatch.setattr(va, "_handle_text", counting_handle_text)

    # Whisper artifacts: single char, punctuation only, humming sounds,
    # including mixed-case mumbling with trailing punctuation ("Мммм...")
    meaningless = ["э", "ммм", "а", "!", "...", "???", "Мммм...", "Ааа!"]
    for t in meaningless:
        tool_loop_calls["n"] = 0
        result = await handle_voice_audio(
            db_session, audio_bytes=None, transcript=t, session_id=f"s_{t}"
        )
        assert result["speech"] == "Не расслышал, скажи ещё раз."
        assert tool_loop_calls["n"] == 0, f"tool loop called for transcript: {t!r}"


@pytest.mark.asyncio
async def test_normal_transcript_proceeds_to_llm(monkeypatch, clean_sessions, db_session):
    """Normal meaningful transcript -> LLM called as usual."""
    _monkeypatch_tts(monkeypatch, b"<mp3>")

    tool_loop_calls = {"n": 0}
    original_handle_text = va._handle_text

    async def counting_handle_text(db, text, session_id):
        tool_loop_calls["n"] += 1
        return await original_handle_text(db, text, session_id)

    monkeypatch.setattr(va, "_handle_text", counting_handle_text)

    final_answer = json.dumps({
        "speech": "Gold is up.",
        "detail": "Gold is up.",
    }, ensure_ascii=False)
    _install_llm_script(monkeypatch, [_content_msg(final_answer)])

    result = await handle_voice_audio(
        db_session, audio_bytes=None, transcript="что по золоту", session_id="s_normal"
    )

    assert result["error"] is None
    assert "gold" in result["answer"].lower()
    assert tool_loop_calls["n"] == 1  # tool loop executed once


def test_system_prompt_contains_relevance_guard():
    """SYSTEM_PROMPT должен содержать инструкцию: вызывать торговые инструменты
    ТОЛЬКО для вопросов про торговлю/рынок, а не подменять нерелевантные
    запросы ответом про золото."""
    prompt = va.SYSTEM_PROMPT
    # Инструкция о релевантности
    assert "ТОЛЬКО когда вопрос" in prompt
    assert "про торговлю" in prompt
    # Явно запрещено подменять вопросы про другое ответом про золото
    assert "не подменяй непонятный" in prompt
    assert "про золото" in prompt


# ---------------------------------------------------------------------------
# response_format inclusion in LLM kwargs
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_response_format_included_in_final_round(monkeypatch, clean_sessions, db_session):
    """The final LLM call (tool loop exit) must include response_format
    with the expected json_schema."""
    _monkeypatch_tts(monkeypatch, b"<mp3>")

    monkeypatch.setattr(va, "_execute_tool", AsyncMock(return_value={"total": 0}))
    script = [_tool_msg("get_trade_stats", {}), _content_msg(json.dumps({
        "speech": "Short answer.",
        "detail": "Detailed answer.",
    }))]
    calls = _install_llm_script(monkeypatch, script)

    await handle_voice_audio(
        db_session, audio_bytes=None, transcript="privet", session_id="s_fmt"
    )

    kwargs = calls["last_kwargs"]
    assert "response_format" in kwargs
    assert kwargs["response_format"] == _RESPONSE_FORMAT_SCHEMA
    assert kwargs["response_format"]["json_schema"]["name"] == "jarvis_response"
    assert "speech" in kwargs["response_format"]["json_schema"]["schema"]["properties"]
    assert "detail" in kwargs["response_format"]["json_schema"]["schema"]["properties"]


# ---------------------------------------------------------------------------
# Basic single-tool flow
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_single_tool_get_asset_report(monkeypatch, clean_sessions, db_session):
    """Single tool call -> get_asset_report is called, then an answer."""
    _monkeypatch_tts(monkeypatch, b"<mp3>")

    async def fake_asset_report(db, asset, news_window=50):
        assert asset == "XAUUSD"
        return {
            "ticker": "XAUUSD", "direction": "UP", "confidence": 80.0,
            "news_summary": ["Test"], "reasoning": "Test.",
            "recommendation": "BUY", "risk_level": "MEDIUM",
            "technical": None, "news_count": 3,
            "generated_at": "2026-08-02T10:00:00", "ai_synthesized": True,
            "report": None,
        }

    monkeypatch.setattr(va.api_service, "get_asset_report_service", fake_asset_report)

    final_answer = json.dumps({
        "speech": "Gold is strong. BUY recommended.",
        "detail": "## Asset Report\n\nRecommendation: BUY, confidence 80%.",
    }, ensure_ascii=False)
    script = [
        _tool_msg("get_asset_report", {"asset": "XAUUSD"}, call_id="c1"),
        _content_msg(final_answer),
    ]
    calls = _install_llm_script(monkeypatch, script)

    result = await handle_voice_audio(
        db_session, audio_bytes=None, transcript="test", session_id="s1"
    )

    assert result["error"] is None
    assert result["transcript"] == "fake" or result["transcript"]
    assert "buy" in result["answer"].lower()
    assert result["tool_calls"] == ["get_asset_report"]
    assert result["audio_b64"] is not None
    assert result["audio_format"] == "mp3"

    msgs = calls["last_kwargs"]["messages"]
    assert msgs[0]["role"] == "system"
    assert "JARVIS" in msgs[0]["content"]
    assert calls["last_kwargs"]["tools"] == TOOLS
    assert calls["last_kwargs"]["tool_choice"] == "auto"


@pytest.mark.asyncio
async def test_no_tool_direct_answer(monkeypatch, clean_sessions, db_session):
    """No tools called -> direct text answer with TTS."""
    _monkeypatch_tts(monkeypatch, b"<mp3>")

    final_answer = json.dumps({
        "speech": "Hello! How can I help?",
        "detail": "Hello! How can I help you today?",
    }, ensure_ascii=False)
    script = [_content_msg(final_answer)]
    calls = _install_llm_script(monkeypatch, script)

    result = await handle_voice_audio(
        db_session, audio_bytes=None, transcript="privet", session_id="s2"
    )

    assert result["error"] is None
    assert result["answer"] == "Hello! How can I help you today?"
    assert result["tool_calls"] == []
    assert result["tool_results"] == []
    assert result["audio_b64"] is not None
    assert calls["n"] == 1


@pytest.mark.asyncio
async def test_multiple_tools_in_one_turn(monkeypatch, clean_sessions, db_session):
    """Model requests two tools in one turn -> both executed, then answer."""
    _monkeypatch_tts(monkeypatch, b"<mp3>")

    async def fake_report(db, asset, news_window=50):
        return {"ticker": "XAUUSD", "recommendation": "BUY"}

    async def fake_news(db, asset, hours):
        return {"empty": False, "report": {"sentiment": "BULLISH"}}

    monkeypatch.setattr(va.api_service, "get_asset_report_service", fake_report)
    monkeypatch.setattr(va.api_service, "get_news_period_service", fake_news)

    final_answer = json.dumps({
        "speech": "Gold is bullish, news confirms upward momentum.",
        "detail": "## Combined Analysis\n\n- Asset: BUY\n- News: BULLISH",
    }, ensure_ascii=False)
    script = [
        type("Msg", (), {
            "content": None,
            "tool_calls": [
                type("TC", (), {"id": "c1", "type": "function", "function": type("F", (), {"name": "get_asset_report", "arguments": json.dumps({"asset": "XAUUSD"})})()})(),
                type("TC", (), {"id": "c2", "type": "function", "function": type("F", (), {"name": "get_news_analysis", "arguments": json.dumps({"asset": "XAUUSD", "hours": 24})})()})(),
            ]
        })(),
        _content_msg(final_answer),
    ]
    _install_llm_script(monkeypatch, script)

    result = await handle_voice_audio(
        db_session, audio_bytes=None, transcript="kak zoloto i chto po novostyam", session_id="s3"
    )

    assert result["error"] is None
    assert set(result["tool_calls"]) == {"get_asset_report", "get_news_analysis"}
    assert len(result["tool_results"]) == 2
    assert result["audio_b64"] is not None


# ---------------------------------------------------------------------------
# Trade proposal flow (pending_confirmation)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_propose_trade_without_confirmation(monkeypatch, clean_sessions, db_session):
    """propose_new_trade with confirmed=false -> preview, no trade created."""
    _monkeypatch_tts(monkeypatch, b"<mp3>")

    def fake_propose(db, payload):
        assert payload["confirmed"] is False
        return {
            "status": "preview",
            "preview": {"asset": payload["asset"], "direction": payload["direction"],
                        "entry_price": payload["entry_price"]},
        }

    monkeypatch.setattr(va.api_service, "prepare_or_create_trade", fake_propose)

    final_answer = json.dumps({
        "speech": "I propose BUY XAUUSD at 4000. Do you confirm?",
        "detail": "Trade proposal: BUY XAUUSD @ 4000, SL 3980, TP 4040.",
    }, ensure_ascii=False)
    script = [
        _tool_msg("propose_new_trade", {
            "ticker": "XAUUSD", "direction": "BUY",
            "entry_price": 4000, "stop_loss": 3980, "take_profit": 4040,
            "confirmed": False
        }, call_id="c1"),
        _content_msg(final_answer),
    ]
    _install_llm_script(monkeypatch, script)

    result = await handle_voice_audio(
        db_session, audio_bytes=None, transcript="otkroy buy zoloto", session_id="s4"
    )

    assert result["error"] is None
    assert result["pending_confirmation"] is True
    assert result["tool_calls"] == ["propose_new_trade"]
    assert result["audio_b64"] is not None


@pytest.mark.asyncio
async def test_model_confirmation_cannot_create_trade(monkeypatch, clean_sessions, db_session):
    """Even a later model call cannot bypass explicit server consent."""
    _monkeypatch_tts(monkeypatch, b"<mp3>")

    def fake_propose(db, payload):
        if not payload.get("confirmed"):
            return {
                "status": "preview",
                "preview": {"asset": payload["asset"], "direction": payload["direction"]},
            }
        return {
            "status": "created",
            "trade": {"id": 1, "asset": payload["asset"], "direction": payload["direction"]},
        }

    monkeypatch.setattr(va.api_service, "prepare_or_create_trade", fake_propose)

    # First call: propose
    script1 = [
        _tool_msg("propose_new_trade", {
            "ticker": "XAUUSD", "direction": "BUY",
            "entry_price": 4000, "stop_loss": 3980, "take_profit": 4040,
            "confirmed": False
        }, call_id="c1"),
        _content_msg(json.dumps({
            "speech": "Do you confirm BUY XAUUSD?",
            "detail": "Trade proposal: BUY XAUUSD.",
        }, ensure_ascii=False)),
    ]
    _install_llm_script(monkeypatch, script1)

    r1 = await handle_voice_audio(
        db_session, audio_bytes=None, transcript="buy gold", session_id="s5"
    )
    assert r1["pending_confirmation"] is True

    # Second call: confirm
    script2 = [
        _tool_msg("propose_new_trade", {
            "ticker": "XAUUSD", "direction": "BUY", "confirmed": True
        }, call_id="c2"),
        _content_msg(json.dumps({
            "speech": "Trade created, id=1.",
            "detail": "Trade created: id=1, BUY XAUUSD.",
        }, ensure_ascii=False)),
    ]
    _install_llm_script(monkeypatch, script2)

    r2 = await handle_voice_audio(
        db_session, audio_bytes=None, transcript="da podtverzhdayu", session_id="s5"
    )
    assert r2["pending_confirmation"] is True
    assert r2["error"] is None
    from app.models import Trade
    assert db_session.query(Trade).count() == 0
    assert r2["tool_results"][0]["data"]["status"] == "confirmation_required"


# ---------------------------------------------------------------------------
# TTS failure -> answer without audio
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_tts_failure_returns_text_only(monkeypatch, clean_sessions, db_session):
    """TTS throws -> answer still returned, audio_b64 is None."""
    def failing_tts(text):
        raise RuntimeError("TTS service unavailable")

    monkeypatch.setattr(va, "_tts_sync", failing_tts)

    final_answer = json.dumps({
        "speech": "Text without audio.",
        "detail": "Text without audio.",
    }, ensure_ascii=False)
    script = [_content_msg(final_answer)]
    _install_llm_script(monkeypatch, script)

    result = await handle_voice_audio(
        db_session, audio_bytes=None, transcript="test", session_id="s6"
    )

    assert result["error"] is None
    assert result["audio_b64"] is None
    assert result["audio_format"] is None


# ---------------------------------------------------------------------------
# Tool loop cap
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_tool_loop_is_capped(monkeypatch, clean_sessions, db_session):
    """Model that never returns content -> capped at VOICE_MAX_TOOL_ROUNDS."""
    _monkeypatch_tts(monkeypatch, b"<mp3>")

    async def fake_news(db, asset, hours):
        return {"empty": True, "report": None, "selected_count": 0, "selected_news": [], "message": "Net"}

    monkeypatch.setattr(va.api_service, "get_news_period_service", fake_news)

    script = [
        _tool_msg("get_news_analysis", {"asset": "XAUUSD", "hours": 24}, call_id=f"c{i}")
        for i in range(va.settings.VOICE_MAX_TOOL_ROUNDS + 2)
    ]
    calls = _install_llm_script(monkeypatch, script)

    result = await handle_voice_audio(
        db_session, audio_bytes=None, transcript="news", session_id="s7"
    )

    assert "too many" in result["answer"].lower() or "steps" in result["answer"].lower() or "слишком" in result["answer"].lower()
    assert calls["n"] == va.settings.VOICE_MAX_TOOL_ROUNDS + 1


# ---------------------------------------------------------------------------
# Session history trimming
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_session_history_is_trimmed(monkeypatch, clean_sessions, db_session):
    """After many turns, old history is trimmed to VOICE_SESSION_HISTORY_TURNS."""
    _monkeypatch_tts(monkeypatch, b"<mp3>")

    for i in range(va.settings.VOICE_SESSION_HISTORY_TURNS + 5):
        answer = json.dumps({
            "speech": f"Answer {i}",
            "detail": f"Answer {i}",
        }, ensure_ascii=False)
        script = [_content_msg(answer)]
        _install_llm_script(monkeypatch, script)
        await handle_voice_audio(
            db_session, audio_bytes=None, transcript=f"status update number {i}", session_id="trim_test"
        )

    with va._sessions_lock:
        session = va._sessions.get("trim_test")
    assert session is not None
    max_msgs = va.settings.VOICE_SESSION_HISTORY_TURNS * 6
    assert len(session["history"]) <= max_msgs


# ---------------------------------------------------------------------------
# get_price_chart: PNG for frontend, status for model
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_get_price_chart_tool(monkeypatch, clean_sessions, db_session):
    """get_price_chart -> chart_b64 at top level, tool result for model
    shows only confirmation, no image bytes."""
    _monkeypatch_tts(monkeypatch, b"<mp3>")

    def fake_chart(asset, timeframe, candles):
        assert asset == "XAUUSD"
        return b"\x89PNG-fake-chart-bytes"

    monkeypatch.setattr(va.api_service, "get_price_chart_service", fake_chart)

    final_answer = json.dumps({
        "speech": "Chart built.",
        "detail": "Chart built for XAUUSD 1h.",
    }, ensure_ascii=False)
    script = [
        _tool_msg("get_price_chart", {"asset": "XAUUSD", "timeframe": "1h", "candles": 100}, call_id="c1"),
        _content_msg(final_answer),
    ]
    calls = _install_llm_script(monkeypatch, script)

    result = await handle_voice_audio(
        db_session, audio_bytes=None, transcript="pokazhi grafik zolota", session_id="s1"
    )

    assert result["error"] is None
    assert result["tool_calls"] == ["get_price_chart"]
    assert result["chart_b64"] == base64.b64encode(b"\x89PNG-fake-chart-bytes").decode("ascii")
    assert result["audio_b64"] is not None

    tool_msgs = [m for m in calls["last_kwargs"]["messages"] if m.get("role") == "tool"]
    content = json.loads(tool_msgs[0]["content"])
    assert "chart_b64" not in content
    assert "chart" in content.get("status", "").lower() or "png" in content.get("status", "").lower()


# ---------------------------------------------------------------------------
# get_similar_situations
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_get_similar_situations_with_screenshots(monkeypatch, clean_sessions, db_session, tmp_path):
    """get_similar_situations returns situations with screenshot_path."""
    _monkeypatch_tts(monkeypatch, b"<mp3>")

    ss_file = tmp_path / "ss1.png"
    ss_file.write_bytes(b"\x89PNG-fake-screenshot")

    async def fake_similar(db, asset, description):
        return {
            "status": "ok",
            "count": 1,
            "min_required": 5,
            "situations": [
                {
                    "date": "2026-07-01", "direction": "BUY", "outcome": "Win",
                    "result_pct": 2.5, "is_profit": True, "was_correct": True,
                    "notes": "test", "summary": "Situation 1",
                    "similarity_reason": "similar pattern",
                    "has_screenshot": True,
                    "_screenshot_path": str(ss_file),
                }
            ],
        }

    monkeypatch.setattr(va.api_service, "get_similar_situations_service", fake_similar)

    final_answer = json.dumps({
        "speech": "Found similar situation.",
        "detail": "Found 1 similar situation.",
    }, ensure_ascii=False)
    script = [
        _tool_msg("get_similar_situations", {"asset": "XAUUSD", "description": "consolidation"}, call_id="c1"),
        _content_msg(final_answer),
    ]
    _install_llm_script(monkeypatch, script)

    result = await handle_voice_audio(
        db_session, audio_bytes=None, transcript="naydi pohozhee", session_id="s1"
    )

    assert result["error"] is None
    assert result["tool_calls"] == ["get_similar_situations"]
    assert len(result["similar_situations_images"]) == 1
    img = result["similar_situations_images"][0]
    assert img["date"] == "2026-07-01"
    assert img["index"] == 0
    assert img["image_b64"] == base64.b64encode(b"\x89PNG-fake-screenshot").decode("ascii")


@pytest.mark.asyncio
async def test_get_similar_situations_no_screenshots(monkeypatch, clean_sessions, db_session):
    """get_similar_situations without screenshots -> empty images list."""
    _monkeypatch_tts(monkeypatch, b"<mp3>")

    async def fake_similar(db, asset, description):
        return {
            "status": "ok",
            "count": 1,
            "min_required": 5,
            "situations": [
                {
                    "date": "2026-07-01", "direction": "SELL", "outcome": "Loss",
                    "result_pct": -1.0, "is_profit": False, "was_correct": False,
                    "notes": "test", "summary": "Situation 2",
                    "similarity_reason": "similar pattern",
                    "has_screenshot": False,
                    "_screenshot_path": None,
                }
            ],
        }

    monkeypatch.setattr(va.api_service, "get_similar_situations_service", fake_similar)

    final_answer = json.dumps({
        "speech": "No similar found.",
        "detail": "No similar situations found.",
    }, ensure_ascii=False)
    script = [
        _tool_msg("get_similar_situations", {"asset": "XAUUSD", "description": "breakdown"}, call_id="c1"),
        _content_msg(final_answer),
    ]
    _install_llm_script(monkeypatch, script)

    result = await handle_voice_audio(
        db_session, audio_bytes=None, transcript="naydi pohozhee", session_id="s1"
    )

    assert result["error"] is None
    assert result["tool_calls"] == ["get_similar_situations"]
    assert result["similar_situations_images"] == []


# ---------------------------------------------------------------------------
# get_sentiment
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_get_sentiment_tool(monkeypatch, clean_sessions, db_session):
    """get_sentiment -> sentiment data in tool_results."""
    _monkeypatch_tts(monkeypatch, b"<mp3>")

    def fake_sentiment(db, asset, hours):
        return {"sentiment": "Bullish", "bullish_pct": 62.5, "bearish_pct": 25.0, "neutral_pct": 12.5, "based_on_signals": 8}

    monkeypatch.setattr(va.api_service, "get_sentiment_service", fake_sentiment)

    final_answer = json.dumps({
        "speech": "Sentiment is bullish at 62.5%.",
        "detail": "Sentiment: Bullish 62.5%, Bearish 25%, Neutral 12.5%.",
    }, ensure_ascii=False)
    script = [
        _tool_msg("get_sentiment", {"asset": "XAUUSD", "hours": 24}, call_id="c1"),
        _content_msg(final_answer),
    ]
    _install_llm_script(monkeypatch, script)

    result = await handle_voice_audio(
        db_session, audio_bytes=None, transcript="kakoe nastroenie", session_id="s1"
    )

    assert result["error"] is None
    assert result["tool_calls"] == ["get_sentiment"]
    assert len(result["tool_results"]) == 1
    assert result["tool_results"][0]["data"]["sentiment"] == "Bullish"
    assert result["audio_b64"] is not None


# ---------------------------------------------------------------------------
# get_trade_stats
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_get_trade_stats_tool(monkeypatch, clean_sessions, db_session):
    """get_trade_stats -> trade stats in tool_results."""
    _monkeypatch_tts(monkeypatch, b"<mp3>")

    def fake_stats(db, asset):
        return {
            "overall": {"total_trades": 10, "wins": 6, "losses": 4, "win_rate_pct": 60.0},
            "by_strategy": {"win_rate": [], "avg_rr": []},
            "drawdown": {"max_drawdown_pct": -5.0},
        }

    monkeypatch.setattr(va.api_service, "get_trade_stats_service", fake_stats)

    final_answer = json.dumps({
        "speech": "Win rate is 60%.",
        "detail": "Win rate: 60%, max drawdown: -5%.",
    }, ensure_ascii=False)
    script = [
        _tool_msg("get_trade_stats", {"asset": "XAUUSD"}, call_id="c1"),
        _content_msg(final_answer),
    ]
    _install_llm_script(monkeypatch, script)

    result = await handle_voice_audio(
        db_session, audio_bytes=None, transcript="statistika", session_id="s1"
    )

    assert result["error"] is None
    assert result["tool_calls"] == ["get_trade_stats"]
    assert result["tool_results"][0]["data"]["overall"]["win_rate_pct"] == 60.0
    assert result["audio_b64"] is not None


# ---------------------------------------------------------------------------
# get_portfolio
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_get_portfolio_tool(monkeypatch, clean_sessions, db_session):
    """get_portfolio -> portfolio data in tool_results."""
    _monkeypatch_tts(monkeypatch, b"<mp3>")

    async def fake_portfolio(db, asset, days):
        return {
            "portfolio": {"total_trades": 5, "win_rate_pct": 80.0},
            "balance": {"current_balance": 1000.0},
            "mentor": {"message": "Good"},
        }

    monkeypatch.setattr(va.api_service, "get_portfolio_service", fake_portfolio)

    final_answer = json.dumps({
        "speech": "Portfolio is good, 80% win rate.",
        "detail": "Portfolio: 5 trades, 80% WR, balance 1000.",
    }, ensure_ascii=False)
    script = [
        _tool_msg("get_portfolio", {"asset": "XAUUSD"}, call_id="c1"),
        _content_msg(final_answer),
    ]
    _install_llm_script(monkeypatch, script)

    result = await handle_voice_audio(
        db_session, audio_bytes=None, transcript="kak dela s portfelem", session_id="s1"
    )

    assert result["error"] is None
    assert result["tool_calls"] == ["get_portfolio"]
    assert result["tool_results"][0]["data"]["portfolio"]["win_rate_pct"] == 80.0
    assert result["audio_b64"] is not None


# ---------------------------------------------------------------------------
# Variant transcripts: all should produce valid answers
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_variant_transcripts(monkeypatch, clean_sessions, db_session):
    """Various transcript forms all produce valid responses."""
    _monkeypatch_tts(monkeypatch, b"<mp3>")
    tts_calls = {"n": 0}

    def counting_tts(text):
        tts_calls["n"] += 1
        return b"<mp3>"

    monkeypatch.setattr(va, "_tts_sync", counting_tts)

    variants = [
        ("rasskazhi pro zoloto", "Gold is rising today."),
        ("kak dela s zolotom", "All calm with gold."),
    ]
    for transcript, answer in variants:
        final_answer = json.dumps({
            "speech": answer,
            "detail": answer,
        }, ensure_ascii=False)
        _install_llm_script(monkeypatch, [_content_msg(final_answer)])
        result = await handle_voice_audio(
            db_session, audio_bytes=None, transcript=transcript, session_id="s1"
        )
        assert result["error"] is None
        assert result["answer"] == answer
        assert result["audio_b64"] is not None
        assert result["audio_format"] == "mp3"
        assert tts_calls["n"] >= 1


# ---------------------------------------------------------------------------
# Визуальный запрос без вызова инструмента: принудительный retry / честная ошибка
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_show_request_without_tool_call_triggers_retry(monkeypatch, clean_sessions, db_session):
    """«покажи график», но первый round модели — текст без tool_calls.

    Код должен сделать принудительный повторный раунд с напоминанием
    вызвать визуальный инструмент, и в итоге получить картинку.
    """
    _monkeypatch_tts(monkeypatch, b"<mp3>")

    def fake_chart(asset, timeframe, candles):
        return b"\x89PNG-fake-chart-bytes"

    monkeypatch.setattr(va.api_service, "get_price_chart_service", fake_chart)

    placeholder = json.dumps({
        "speech": "Сейчас генерирую и показываю график, жди ниже 👇",
        "detail": "Сейчас генерирую и показываю график, жди ниже 👇",
    }, ensure_ascii=False)
    final_answer = json.dumps({
        "speech": "График готов.",
        "detail": "График золота XAUUSD 1h.",
    }, ensure_ascii=False)
    script = [
        _content_msg(placeholder),  # round 0: placeholder без tool_calls
        _tool_msg("get_price_chart", {"asset": "XAUUSD", "timeframe": "1h", "candles": 100}, call_id="c1"),  # round 1: retry вызывает tool
        _content_msg(final_answer),  # round 2: финальный ответ
    ]
    calls, log = _install_llm_log(monkeypatch, script)

    result = await handle_voice_audio(
        db_session, audio_bytes=None, transcript="покажи график золота", session_id="s1"
    )

    assert result["error"] is None
    assert result["tool_calls"] == ["get_price_chart"]
    assert result["chart_b64"]  # картинка реально появилась
    # Было 3 вызова модели: placeholder → retry (tool) → final
    assert calls["n"] == 3
    # Во втором вызове (retry) должно быть системное напоминание вызвать tool
    retry_sys = [
        m for m in log[1] if m.get("role") == "system"
    ]
    assert any("не вызвала ни одного инструмента" in m.get("content", "") for m in retry_sys)
    assert any("get_price_chart" in m.get("content", "") for m in retry_sys)


@pytest.mark.asyncio
async def test_show_request_retry_still_fails_returns_honest_error(monkeypatch, clean_sessions, db_session):
    """«покажи график», и первый, и повторный раунд — текст без tool_calls.

    После безуспешного retry пользователь получает ЧЕСТНУЮ ошибку
    («не получилось показать»), а не лживое обещание «жду изображение ниже».
    """
    _monkeypatch_tts(monkeypatch, b"<mp3>")

    placeholder1 = json.dumps({
        "speech": "Сейчас покажу график, жди ниже",
        "detail": "Сейчас покажу график, жди ниже",
    }, ensure_ascii=False)
    placeholder2 = json.dumps({
        "speech": "Извини, сгенерирую ещё раз, подожди",
        "detail": "Извини, сгенерирую ещё раз, подожди",
    }, ensure_ascii=False)
    script = [
        _content_msg(placeholder1),  # round 0: placeholder
        _content_msg(placeholder2),  # round 1: retry тоже без tool_calls
    ]
    calls, _log = _install_llm_log(monkeypatch, script)

    result = await handle_voice_audio(
        db_session, audio_bytes=None, transcript="покажи график", session_id="s2"
    )

    assert result["error"] is None
    assert result["tool_calls"] == []
    assert result["chart_b64"] is None
    # Честная ошибка, а не обещание "жду изображение ниже"
    assert "не получилось" in result["answer"].lower()
    assert "жду" not in result["answer"].lower()
    assert calls["n"] == 2  # placeholder + retry, оба без tool_calls


@pytest.mark.asyncio
async def test_normal_request_without_show_marker_no_retry(monkeypatch, clean_sessions, db_session):
    """Обычный вопрос БЕЗ «покажи» в транскрипте + ответ без tool_calls.

    Это нормально (не всякий ответ требует инструмента) — принудительного
    повтора НЕ делаем, отдаём ответ модели как есть.
    """
    _monkeypatch_tts(monkeypatch, b"<mp3>")

    plain_answer = json.dumps({
        "speech": "Привет, чем могу помочь?",
        "detail": "Привет, чем могу помочь?",
    }, ensure_ascii=False)
    script = [_content_msg(plain_answer)]
    calls, _log = _install_llm_log(monkeypatch, script)

    result = await handle_voice_audio(
        db_session, audio_bytes=None, transcript="привет", session_id="s3"
    )

    assert result["error"] is None
    assert result["tool_calls"] == []
    assert calls["n"] == 1  # только один вызов, без retry
    assert "привет" in result["answer"].lower()


# ---------------------------------------------------------------------------
# General retry for substantive requests without tool call
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_find_similar_situation_triggers_retry_and_shows_screenshots(
    monkeypatch, clean_sessions, db_session, tmp_path
):
    """«найди похожую ситуацию» — первый round модели placeholder без
    tool_calls. Новый general retry должен заметить, что запрос содержательный
    (не small-talk), напомнить о всех инструментах, и модель вызовет
    get_similar_situations, после чего появятся скриншоты."""
    _monkeypatch_tts(monkeypatch, b"<mp3>")

    ss_file = tmp_path / "ss.jpg"
    ss_file.write_bytes(b"\xff\xd8\xff\xe0" + b"\x00" * 100)  # fake JPEG

    async def fake_similar(db, asset, description):
        return {
            "status": "ok",
            "count": 1,
            "min_required": 5,
            "situations": [
                {
                    "date": "2026-07-01", "direction": "BUY", "outcome": "Win",
                    "result_pct": 2.5, "is_profit": True, "was_correct": True,
                    "notes": "test", "summary": "Situation 1",
                    "similarity_reason": "similar pattern",
                    "has_screenshot": True,
                    "_screenshot_path": str(ss_file),
                }
            ],
        }

    monkeypatch.setattr(va.api_service, "get_similar_situations_service", fake_similar)

    placeholder = json.dumps({
        "speech": "Запросил у системы поиск похожих ситуаций, сейчас посмотрим",
        "detail": "Запросил у системы поиск похожих ситуаций, сейчас посмотрим",
    }, ensure_ascii=False)
    final_answer = json.dumps({
        "speech": "Нашёл похожую ситуацию.",
        "detail": "Нашёл похожую ситуацию: BUY 2.5%.",
    }, ensure_ascii=False)
    script = [
        _content_msg(placeholder),  # round 0: placeholder без tool_calls
        _tool_msg("get_similar_situations", {"asset": "XAUUSD", "description": "похожая ситуация"}, call_id="c1"),  # round 1: retry вызывает tool
        _content_msg(final_answer),  # round 2: финальный ответ
    ]
    calls, log = _install_llm_log(monkeypatch, script)

    result = await handle_voice_audio(
        db_session, audio_bytes=None,
        transcript="найди похожую ситуацию на рынке золота",
        session_id="s_retry_ss",
    )

    assert result["error"] is None
    assert result["tool_calls"] == ["get_similar_situations"]
    assert len(result["similar_situations_images"]) == 1
    img = result["similar_situations_images"][0]
    assert img["date"] == "2026-07-01"
    assert img["index"] == 0
    assert calls["n"] == 3  # placeholder → retry (tool) → final
    # Во втором вызове (retry) должно быть системное сообщение со списком инструментов
    retry_sys = [m for m in log[1] if m.get("role") == "system"]
    assert any("get_similar_situations" in m.get("content", "") for m in retry_sys)


@pytest.mark.asyncio
async def test_non_visual_substantive_request_accepted_after_retry(
    monkeypatch, clean_sessions, db_session,
):
    """Содержательный НЕ визуальный запрос без вызова инструмента.
    После retry модель снова не вызывает инструмент — принимаем ответ
    как есть, без честной ошибки (инструмент действительно не нужен)."""
    _monkeypatch_tts(monkeypatch, b"<mp3>")

    answer1 = json.dumps({
        "speech": "Я работаю как торговый ассистент.",
        "detail": "Я работаю как торговый ассистент.",
    }, ensure_ascii=False)
    answer2 = json.dumps({
        "speech": "Я могу анализировать портфель и давать рекомендации.",
        "detail": "Я могу анализировать портфель и давать рекомендации.",
    }, ensure_ascii=False)
    script = [
        _content_msg(answer1),  # round 0: без tool_calls -> retry
        _content_msg(answer2),  # round 1: снова без tool_calls -> принимаем
    ]
    calls, _log = _install_llm_log(monkeypatch, script)

    result = await handle_voice_audio(
        db_session, audio_bytes=None,
        transcript="расскажи про свою архитектуру",
        session_id="s_nonvis",
    )

    assert result["error"] is None
    assert result["tool_calls"] == []
    # Два вызова: первый -> retry, второй -> принят (не ошибка)
    assert calls["n"] == 2
    assert "ассистент" in result["answer"].lower() or "анализировать" in result["answer"].lower()
