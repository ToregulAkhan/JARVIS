"""
Tests for app/voice_assistant.py — the local JARVIS voice pipeline.

Everything external (OpenRouter STT/LLM, edge-tts) is mocked: no real AI
calls, no network. We exercise the function-calling loop with fake LLM
responses (tool_calls → tool → content) and fake TTS.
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
async def test_tts_failure_returns_text_without_audio(monkeypatch, clean_sessions, db_session):
    """TTS сетевая ошибка → текстовый ответ приходит без audio (fallback)."""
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


# ---------------------------------------------------------------------------
# get_similar_situations: скриншоты отдельно, тексты — модели
# ---------------------------------------------------------------------------


def _similar_situations_fake(situations: list[dict]):
    async def fake(db, asset, description):
        return {
            "status": "ok",
            "count": len(situations),
            "min_required": 5,
            "situations": situations,
        }

    return fake


@pytest.mark.asyncio
async def test_get_similar_situations_with_screenshots(
    monkeypatch, clean_sessions, db_session, tmp_path
):
    """Есть похожие ситуации со скриншотами → similar_situations_images непуст,
    а в tool result для модели — только текст, без base64 и путей."""
    _monkeypatch_tts(monkeypatch, b"<mp3>")

    shot1 = tmp_path / "shot1.jpg"
    shot1.write_bytes(b"fake-image-data-1")

    fake_service = _similar_situations_fake(
        [
            {
                "date": "2026-07-20", "direction": "BUY",
                "outcome": "прибыль +2.35%", "result_pct": 2.35, "is_profit": True,
                "was_correct": None, "notes": "Ретест уровня",
                "summary": "Пробой с ретестом", "similarity_reason": "Тот же пробой",
                "has_screenshot": True, "screenshot_path": str(shot1),
            },
            {
                "date": "2026-06-15", "direction": "SELL",
                "outcome": "убыток -1.10%", "result_pct": -1.1, "is_profit": False,
                "was_correct": None, "notes": None, "summary": "Пробой вниз",
                "similarity_reason": "Похожая структура",
                "has_screenshot": False, "screenshot_path": None,
            },
        ]
    )
    monkeypatch.setattr(va.api_service, "get_similar_situations_service", fake_service)

    script = [
        _tool_msg("get_similar_situations", {
            "asset": "XAUUSD", "description": "пробой уровня с ретестом",
        }, call_id="c1"),
        _content_msg("Нашёл 2 похожих случая, один со скриншотом."),
    ]
    calls = _install_llm_script(monkeypatch, script)

    result = await handle_voice_audio(
        db_session, audio_bytes=None,
        transcript="было у меня что-то похожее на пробой уровня с ретестом",
        session_id="s1",
    )

    assert result["error"] is None
    assert result["tool_calls"] == ["get_similar_situations"]

    # Скриншоты на верхнем уровне ответа /api/voice.
    images = result["similar_situations_images"]
    assert len(images) == 1
    assert images[0]["date"] == "2026-07-20"
    assert images[0]["index"] == 0
    assert images[0]["image_b64"] == base64.b64encode(b"fake-image-data-1").decode("ascii")

    # В tool result модели нет ни байтов картинок, ни путей.
    tool_msgs = [m for m in calls["last_kwargs"]["messages"] if m.get("role") == "tool"]
    content = json.loads(tool_msgs[0]["content"])
    assert "screenshot_path" not in content
    assert "image_b64" not in content
    assert content["situations"][0]["has_screenshot"] is True
    assert content["situations"][0]["similarity_reason"] == "Тот же пробой"


@pytest.mark.asyncio
async def test_get_similar_situations_insufficient_history(monkeypatch, db_session):
    """Порог MIN_SIMILAR_SITUATIONS не пройден → status insufficient_history,
    в LLM-ранжирование не идём."""
    from app.api import service as api_service

    monkeypatch.setattr(
        api_service, "extract_pattern_signature",
        lambda payload: {"tags": ["breakout"], "summary": "Пробой уровня"},
    )
    monkeypatch.setattr(api_service, "count_completed_situations", lambda db: 3)
    ranked_calls = {"n": 0}

    def fake_rank(*args, **kwargs):
        ranked_calls["n"] += 1
        return []

    monkeypatch.setattr(api_service, "rank_similar_market_situations", fake_rank)

    result = await api_service.get_similar_situations_service(
        db_session, "XAUUSD", "пробой уровня с ретестом"
    )

    assert result["status"] == "insufficient_history"
    assert result["count"] == 3
    assert result["min_required"] == 5
    assert ranked_calls["n"] == 0


@pytest.mark.asyncio
async def test_get_similar_situations_no_screenshots(
    monkeypatch, clean_sessions, db_session
):
    """Похожие ситуации есть, но ни у одной нет сохранённого скриншота →
    similar_situations_images пуст, а текстовые карточки приходят."""
    _monkeypatch_tts(monkeypatch, b"<mp3>")

    fake_service = _similar_situations_fake(
        [
            {
                "date": "2026-07-20", "direction": "BUY",
                "outcome": "прибыль +2.35%", "result_pct": 2.35, "is_profit": True,
                "was_correct": None, "notes": "Ретест уровня",
                "summary": "Пробой с ретестом", "similarity_reason": "Тот же пробой",
                "has_screenshot": False,
            },
            {
                "date": "2026-06-15", "direction": "SELL",
                "outcome": "убыток -1.10%", "result_pct": -1.1, "is_profit": False,
                "was_correct": None, "notes": None, "summary": "Пробой вниз",
                "similarity_reason": "Похожая структура",
                "has_screenshot": False,
            },
        ]
    )
    monkeypatch.setattr(va.api_service, "get_similar_situations_service", fake_service)

    script = [
        _tool_msg("get_similar_situations", {
            "asset": "XAUUSD", "description": "пробой уровня",
        }, call_id="c1"),
        _content_msg("Нашёл 2 похожих случая, оба без скриншотов."),
    ]
    calls = _install_llm_script(monkeypatch, script)

    result = await handle_voice_audio(
        db_session, audio_bytes=None, transcript="покажи похожие ситуации", session_id="s1"
    )

    assert result["error"] is None
    assert result["similar_situations_images"] == []

    tool_msgs = [m for m in calls["last_kwargs"]["messages"] if m.get("role") == "tool"]
    content = json.loads(tool_msgs[0]["content"])
    assert content["status"] == "ok"
    assert content["situations"][0]["date"] == "2026-07-20"
    assert content["situations"][0]["outcome"] == "прибыль +2.35%"
    assert content["situations"][1]["similarity_reason"] == "Похожая структура"


# ---------------------------------------------------------------------------
# _strip_markdown_for_speech: очистка ответа перед TTS
# ---------------------------------------------------------------------------


def test_strip_markdown_for_speech():
    """Markdown в ответе модели убирается перед озвучкой; сам ответ не трогаем."""
    sample = """### Статистика по стратегиям

| Стратегия | Сделок | Win-rate |
| --- | --- | --- |
| Breakout | 12 | 58% |
| Follow-trend | 8 | 75% |

**Итог:** лучшая — **Follow-trend** с 75%.

***

Подробнее: [открыть](https://example.com/rep).

Инлайн-код: `BUY XAUUSD`.
"""
    cleaned = va._strip_markdown_for_speech(sample)

    # Служебные символы разметки не должны дойти до TTS.
    for marker in ("|", "**", "---", "***", "[", "]", "`", "#", "___"):
        assert marker not in cleaned, f"marker {marker!r} дожил до озвучки: {cleaned!r}"

    # Смысловой текст вне таблиц сохранился.
    assert "Статистика по стратегиям" in cleaned
    assert "Итог:" in cleaned
    assert "Follow-trend" in cleaned
    assert "Подробнее" in cleaned

    # Таблица целиком убрана: cell-значения из таблицы НЕ озвучиваются.
    assert "Breakout" not in cleaned

    # Экранный answer с полной разметкой остаётся как есть.
    assert "|" in sample
    assert "**" in sample


def test_plain_text_passes_through_unchanged():
    """Обычный текст без разметки остаётся как есть."""
    cleaned = va._strip_markdown_for_speech("По золоту всё спокойно.")
    assert cleaned == "По золоту всё спокойно."


# ---------------------------------------------------------------------------
# Text-only mode (по маркерам в фразе)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_tts_always_called_regardless_of_wording(monkeypatch, clean_sessions, db_session):
    """Любой ответ теперь идёт И голосом, И текстом — независимо от
    ключевых слов в transcript."""
    tts_calls = {"n": 0}

    def fake_tts(text: str) -> bytes:
        tts_calls["n"] += 1
        return b"<mp3>"

    monkeypatch.setattr(va, "_tts_sync", fake_tts)

    variants = [
        ("напиши, что по золоту", "Вот данные по золоту."),
        ("расскажи про золото", "Золото сегодня растёт."),
        ("как дела с золотом", "Всё спокойно."),
    ]
    for transcript, answer in variants:
        _install_llm_script(monkeypatch, [_content_msg(answer)])
        result = await handle_voice_audio(
            db_session, audio_bytes=None, transcript=transcript, session_id="s1"
        )
        assert result["error"] is None
        assert result["answer"] == answer
        assert result["audio_b64"] is not None
        assert result["audio_format"] == "mp3"
        assert tts_calls["n"] >= 1


# ---------------------------------------------------------------------------
# get_price_chart: PNG на фронтенд, статус — модели
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_get_price_chart_tool(monkeypatch, clean_sessions, db_session):
    """get_price_chart → chart_b64 на верхнем уровне ответа, в tool result для
    модели — только подтверждение, без байтов графика."""
    _monkeypatch_tts(monkeypatch, b"<mp3>")

    def fake_chart(asset, timeframe, candles):
        assert asset == "XAUUSD"
        return b"\x89PNG-fake-chart-bytes"

    monkeypatch.setattr(va.api_service, "get_price_chart_service", fake_chart)

    script = [
        _tool_msg("get_price_chart", {"asset": "XAUUSD", "timeframe": "1h", "candles": 100}, call_id="c1"),
        _content_msg("График построен — смотрите на странице."),
    ]
    calls = _install_llm_script(monkeypatch, script)

    result = await handle_voice_audio(
        db_session, audio_bytes=None, transcript="покажи график золота", session_id="s1"
    )

    assert result["error"] is None
    assert result["tool_calls"] == ["get_price_chart"]
    assert result["chart_b64"] == base64.b64encode(b"\x89PNG-fake-chart-bytes").decode("ascii")
    assert result["audio_b64"] is not None  # график не отменяет озвучку ответа

    # Модели передаётся только статус — без байтов картинки.
    tool_msgs = [m for m in calls["last_kwargs"]["messages"] if m.get("role") == "tool"]
    content = json.loads(tool_msgs[0]["content"])
    assert content["status"] == "chart_generated"
    assert content["asset"] == "XAUUSD"
    assert "image_b64" not in content
    assert "chart_b64" not in content
    assert "screenshot_path" not in content


# ---------------------------------------------------------------------------
# _split_speech_and_detail
# ---------------------------------------------------------------------------


def test_split_speech_and_detail_normal():
    """Строка с КРАТКО:/ПОДРОБНО: парсится на две части."""
    from app.voice_assistant import _split_speech_and_detail

    raw = (
        "КРАТКО:\n"
        "Золото растёт, рекомендация BUY с уверенностью 80%.\n"
        "ПОДРОБНО:\n"
        "## Аналитика XAUUSD\n\n"
        "| Параметр | Значение |\n"
        "|----------|----------|\n"
        "| Направление | UP |\n"
        "| Уверенность | 80% |\n"
        "| Рекомендация | **BUY** |\n\n"
        "Подробное описание с деталями и таблицами."
    )
    speech, detail = _split_speech_and_detail(raw)

    assert "рекомендация BUY" in speech
    assert "80%" in speech
    assert "## Аналитика" in detail
    assert "Таблица" not in speech or "|" not in speech
    # Секции не пустые
    assert len(speech) > 0
    assert len(detail) > 0
    # КРАТКО/ПОДРОБНО не попадают в результат
    assert "КРАТКО:" not in speech
    assert "ПОДРОБНО:" not in detail


def test_split_speech_and_detail_fallback():
    """Строка без меток → возвращает (raw, raw)."""
    from app.voice_assistant import _split_speech_and_detail

    raw = "Простой ответ без формата КРАТКО/ПОДРОБНО."
    speech, detail = _split_speech_and_detail(raw)

    assert speech == raw
    assert detail == raw


def test_split_speech_and_detail_empty_section():
    """Если одна из секций пустая → fallback на (raw, raw)."""
    from app.voice_assistant import _split_speech_and_detail

    # Пустая секция КРАТКО
    raw_bad1 = "КРАТКО:\n\nПОДРОБНО:\nПодробный текст."
    s1, d1 = _split_speech_and_detail(raw_bad1)
    assert s1 == raw_bad1
    assert d1 == raw_bad1

    # Пустая секция ПОДРОБНО
    raw_bad2 = "КРАТКО:\nКраткий текст.\nПОДРОБНО:\n"
    s2, d2 = _split_speech_and_detail(raw_bad2)
    assert s2 == raw_bad2
    assert d2 == raw_bad2
