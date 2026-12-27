"""Unit tests for XAUUSD Zone Signal Bot integration in the JARVIS web chat."""
from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest
import requests
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app import voice_assistant as va
from app.api.routes import router as api_router
from app.config import settings
from app.models import (
    Base,
    EconomicEvent,
    ZoneLesson,
    ZoneSignal,
    ZoneStrategyVersion,
    get_db,
)
from app.voice_assistant import (
    SYSTEM_PROMPT,
    TOOLS,
    _execute_tool,
    _sanitize_llm_text,
    handle_voice_audio,
)


@pytest.fixture()
def db_engine():
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(bind=engine)
    yield engine
    engine.dispose()


@pytest.fixture()
def db_session(db_engine):
    session = sessionmaker(bind=db_engine)()
    try:
        yield session
    finally:
        session.close()


@pytest.fixture()
def clean_sessions():
    with va._sessions_lock:
        va._sessions.clear()
    yield
    with va._sessions_lock:
        va._sessions.clear()


@pytest.fixture()
def api_client(db_engine):
    app = FastAPI()
    app.include_router(api_router, prefix="/api")

    def _override():
        s = sessionmaker(bind=db_engine)()
        try:
            yield s
        finally:
            s.close()

    app.dependency_overrides[get_db] = _override
    with TestClient(app, headers={"X-API-Key": "test-local-key"}) as c:
        yield c
    app.dependency_overrides.pop(get_db, None)


def _tool_msg(name: str, args: dict, call_id: str = "call_1"):
    fn = SimpleNamespace(name=name, arguments=json.dumps(args, ensure_ascii=False))
    tc = SimpleNamespace(id=call_id, type="function", function=fn)
    return SimpleNamespace(content=None, tool_calls=[tc])


def _content_msg(text: str):
    return SimpleNamespace(content=text, tool_calls=None)


def _install_llm_script(monkeypatch, script: list):
    state = {"n": 0, "calls": []}

    def fake_create(**kwargs):
        idx = state["n"]
        state["n"] += 1
        state["calls"].append(kwargs)
        msg = script[idx] if idx < len(script) else script[-1]
        return SimpleNamespace(choices=[SimpleNamespace(message=msg)])

    monkeypatch.setattr(va.client.chat.completions, "create", fake_create)
    return state


def test_zone_tool_registered_and_prompt_instructs_usage():
    tool_names = [t["function"]["name"] for t in TOOLS]
    assert "get_zone_signal_bot_data" in tool_names
    assert "get_zone_signal_bot_data" in SYSTEM_PROMPT
    assert "Ход анализа" in SYSTEM_PROMPT
    assert "Вывод" in SYSTEM_PROMPT
    assert "News Guard" in SYSTEM_PROMPT
    assert "не вызывай дополнительные инструменты" in SYSTEM_PROMPT.lower()
    assert settings.VOICE_MAX_TOOL_ROUNDS >= 6


@pytest.mark.asyncio
async def test_execute_tool_get_zone_signal_bot_data_empty_db_no_network(monkeypatch, db_session):
    def _forbid_network(*args, **kwargs):
        raise AssertionError("Network call is forbidden inside get_zone_signal_bot_data")

    monkeypatch.setattr(requests, "get", _forbid_network)
    monkeypatch.setattr(requests, "post", _forbid_network)

    result = await _execute_tool(db_session, {}, "get_zone_signal_bot_data", {})
    assert result["status"] == "ok"
    assert result["asset"] == "XAUUSD"
    assert result["summary"]["total"] == 0
    assert result["recent_signals"] == []
    assert result["lessons"] == []
    assert result["news_guard"]["in_blackout"] is False
    assert "=== ZONE SIGNAL BOT DATA ===" in result["context"]


@pytest.mark.asyncio
async def test_execute_tool_get_zone_signal_bot_data_populated_db(monkeypatch, db_session):
    def _forbid_network(*args, **kwargs):
        raise AssertionError("Network call is forbidden inside get_zone_signal_bot_data")

    monkeypatch.setattr(requests, "get", _forbid_network)
    monkeypatch.setattr(requests, "post", _forbid_network)

    now_utc = datetime.now(timezone.utc)
    offset_hours = int(getattr(settings, "USER_TIMEZONE_OFFSET_HOURS", 5))
    local_tz = timezone(timedelta(hours=offset_hours))

    db_session.add(
        ZoneStrategyVersion(
            version_name="v2_intraday",
            status="ACTIVE",
            params_json=json.dumps(
                {
                    "mode": "intraday",
                    "trigger_mode": "candlestick",
                    "min_rr": 2.0,
                    "use_premium_discount": False,
                    "tp_fallback_mode": "medium_or_r",
                    "pinbar_wick_ratio": 0.45,
                }
            ),
        )
    )
    db_session.add(
        ZoneSignal(
            asset="XAUUSD",
            mode="intraday",
            trigger_mode="candlestick",
            trigger_type="pinbar",
            bar_timestamp=(now_utc - timedelta(hours=3)).replace(tzinfo=None),
            direction="BUY",
            htf_bias="BULLISH",
            entry_price=3020.50,
            stop_loss=3010.50,
            take_profit=3045.50,
            rr=2.5,
            entry_zone_low=3014.0,
            entry_zone_high=3019.0,
            zone_touch_number=1,
            reason="Отскок от сильной H1 зоны по тренду",
            status="TP",
            exit_price=3045.50,
            r_multiple=2.5,
            mfe_r=2.6,
            mae_r=0.3,
            strategy_version="v2_intraday",
            context_snapshot_json=json.dumps(
                {
                    "htf_bias": "BULLISH",
                    "entry_zone": [3014.0, 3019.0],
                    "zone_touch_number": 1,
                    "trigger_type": "pinbar",
                }
            ),
        )
    )
    db_session.add(
        ZoneSignal(
            asset="XAUUSD",
            mode="intraday",
            trigger_mode="candlestick",
            trigger_type="engulfing",
            bar_timestamp=(now_utc - timedelta(hours=1)).replace(tzinfo=None),
            direction="SELL",
            htf_bias="BEARISH",
            entry_price=3050.00,
            stop_loss=3060.00,
            take_profit=3025.00,
            rr=2.5,
            status="SL",
            exit_price=3060.00,
            r_multiple=-1.0,
            mfe_r=0.4,
            mae_r=1.1,
            post_mortem_tag="ANALYSIS_ERROR",
            post_mortem_note="Вход против свежего импульса перед CPI",
            strategy_version="v2_intraday",
        )
    )
    db_session.add(
        ZoneLesson(
            strategy_version="v2_intraday",
            error_code="NEWS_PROXIMITY",
            lesson_text="Избегать входа перед CPI: стоп на шипе за 15 минут до публикации CPI USD.",
        )
    )
    # High-impact USD event 10 minutes from now -> triggers blackout
    ev_local_naive = (now_utc + timedelta(minutes=10)).astimezone(local_tz).replace(tzinfo=None)
    db_session.add(
        EconomicEvent(
            title="US CPI YoY",
            currency="USD",
            importance="high",
            event_date=ev_local_naive,
        )
    )
    db_session.commit()

    result = await _execute_tool(
        db_session, {}, "get_zone_signal_bot_data", {"asset": "XAUUSD", "signals_limit": 10}
    )

    assert result["status"] == "ok"
    assert result["active_strategy"]["version_name"] == "v2_intraday"
    assert result["summary"]["total"] == 2
    assert result["summary"]["tp"] == 1
    assert result["summary"]["sl"] == 1
    assert result["summary"]["win_rate_pct"] == 50.0
    assert result["summary"]["total_r"] == 1.5
    assert result["summary"]["analysis_error"] == 1
    assert len(result["recent_signals"]) == 2
    assert result["recent_signals"][0]["post_mortem_tag"] == "ANALYSIS_ERROR"
    assert result["recent_signals"][1]["context_snapshot"]["htf_bias"] == "BULLISH"
    assert len(result["lessons"]) == 1
    assert result["lessons"][0]["error_code"] == "NEWS_PROXIMITY"
    assert "CPI" in result["lessons"][0]["lesson_text"]
    assert result["news_guard"]["in_blackout"] is True
    assert "v2_intraday" in result["context"]
    assert "ANALYSIS_ERROR" in result["context"]


@pytest.mark.asyncio
async def test_handle_voice_audio_text_only_calls_zone_tool_and_returns_tools_used(
    monkeypatch, clean_sessions, db_session
):
    db_session.add(
        ZoneStrategyVersion(
            version_name="v2_intraday",
            status="ACTIVE",
            params_json=json.dumps({"mode": "intraday", "min_rr": 2.0}),
        )
    )
    db_session.commit()

    final_json = json.dumps(
        {
            "speech": "Активна стратегия v2 intraday, открытых сигналов пока нет.",
            "detail": (
                "**Ход анализа**\n"
                "- Активная стратегия: `v2_intraday` (RR >= 2.0).\n"
                "- В базе пока 0 сигналов по XAUUSD.\n\n"
                "**Вывод**\nБот v2 работает штатно и ждёт сетап."
            ),
        },
        ensure_ascii=False,
    )
    calls = _install_llm_script(
        monkeypatch,
        [
            _tool_msg("get_zone_signal_bot_data", {"asset": "XAUUSD"}, call_id="z1"),
            _content_msg(final_json),
        ],
    )

    result = await handle_voice_audio(
        db_session,
        audio_bytes=None,
        transcript="Покажи статистику бота v2",
        session_id="web_zone_1",
        include_tts=False,
    )

    assert result["error"] is None
    assert result["tools_used"] == ["get_zone_signal_bot_data"]
    assert result["tool_calls"] == ["get_zone_signal_bot_data"]
    assert result["audio_b64"] is None
    assert "Ход анализа" in result["answer"]
    assert "Вывод" in result["answer"]
    assert len(result["tool_results"]) == 1
    assert result["tool_results"][0]["name"] == "get_zone_signal_bot_data"

    second_call_msgs = calls["calls"][1]["messages"]
    tool_msgs = [m for m in second_call_msgs if m.get("role") == "tool"]
    assert len(tool_msgs) == 1
    assert "=== ZONE SIGNAL BOT DATA ===" in tool_msgs[0]["content"]
    assert "v2_intraday" in tool_msgs[0]["content"]


@pytest.mark.asyncio
async def test_handle_voice_audio_llm_failure_returns_clear_error(
    monkeypatch, clean_sessions, db_session
):
    def _boom(**kwargs):
        raise RuntimeError("OpenRouter 503 unavailable")

    monkeypatch.setattr(va.client.chat.completions, "create", _boom)

    result = await handle_voice_audio(
        db_session,
        audio_bytes=None,
        transcript="Разбери последний сигнал v2",
        session_id="web_err_1",
        include_tts=False,
    )

    assert result["error"] is not None
    assert "Не удалось связаться с моделью" in result["error"]
    assert "Не удалось связаться с моделью" in result["answer"]
    assert result["tools_used"] == []
    assert result["audio_b64"] is None


def test_api_voice_text_only_endpoint_supports_transcript_and_tools_used(
    monkeypatch, clean_sessions, api_client
):
    final_json = json.dumps(
        {
            "speech": "Новостей в окне паузы сейчас нет.",
            "detail": "**Ход анализа**\n- News Guard: паузы нет.\n\n**Вывод**\nМожно работать в штатном режиме.",
        },
        ensure_ascii=False,
    )
    _install_llm_script(
        monkeypatch,
        [
            _tool_msg("get_zone_signal_bot_data", {"asset": "XAUUSD"}, call_id="z_api"),
            _content_msg(final_json),
        ],
    )

    resp = api_client.post(
        "/api/voice",
        data={
            "transcript": "Какие ближайшие новости USD в News Guard?",
            "tts": "false",
            "session_id": "web_api_test",
        },
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["error"] is None
    assert body["tools_used"] == ["get_zone_signal_bot_data"]
    assert body["tool_calls"] == ["get_zone_signal_bot_data"]
    assert body["audio_b64"] is None
    assert "Ход анализа" in body["answer"]


def test_frontend_jarvis_html_has_zone_chips_chat_feed_and_cache_bust():
    root = Path(__file__).resolve().parent.parent
    html = (root / "app" / "static" / "jarvis.html").read_text(encoding="utf-8")
    voice_js = (root / "app" / "static" / "js" / "voice.js").read_text(encoding="utf-8")
    assert 'id="jw-chat-feed"' in html
    assert "🔎 Последний сигнал" in html
    assert "📊 Статистика v2" in html
    assert "📰 Новости USD" in html
    assert "voice.js?v=20261227c" in html
    assert "jarvis-widget.css?v=20261227c" in html
    assert "/api/voice/stream" in voice_js
    assert "getReader" in voice_js
    assert "jw-sources-details" in voice_js
    assert "Подробные данные и источники" in voice_js
    assert "Читаю сигналы v2 и базу сделок" not in voice_js


@pytest.mark.asyncio
async def test_tool_loop_exhausted_runs_final_synthesis_without_tools(
    monkeypatch, clean_sessions, db_session
):
    """When all VOICE_MAX_TOOL_ROUNDS return tool_calls, run a final LLM call without tools."""
    monkeypatch.setattr(va.settings, "VOICE_MAX_TOOL_ROUNDS", 6)

    db_session.add(
        ZoneStrategyVersion(
            version_name="v2_intraday",
            status="ACTIVE",
            params_json=json.dumps({"mode": "intraday", "min_rr": 2.0}),
        )
    )
    db_session.commit()

    final_json = json.dumps(
        {
            "speech": "Активна стратегия v2, паузы по новостям сейчас нет.",
            "detail": (
                "**Ход анализа**\n"
                "- Активная стратегия: `v2_intraday`.\n"
                "- News Guard: паузы нет.\n\n"
                "**Вывод**\nБот готов к работе."
            ),
        },
        ensure_ascii=False,
    )
    script = [
        _tool_msg("get_zone_signal_bot_data", {"asset": "XAUUSD"}, call_id=f"z{i}")
        for i in range(6)
    ] + [_content_msg(final_json)]
    calls = _install_llm_script(monkeypatch, script)

    result = await handle_voice_audio(
        db_session,
        audio_bytes=None,
        transcript="Покажи стратегию v2 и новости News Guard",
        session_id="web_exhaust_1",
        include_tts=False,
    )

    assert result["error"] is None
    assert "слишком много шагов" not in result["answer"].lower()
    assert "Ход анализа" in result["answer"]
    assert "v2_intraday" in result["answer"]
    assert len(result["tools_used"]) == 6
    assert calls["n"] == 7

    final_call = calls["calls"][-1]
    assert "tools" not in final_call
    assert "tool_choice" not in final_call
    assert any(
        m.get("role") == "system" and "Данные уже получены" in str(m.get("content") or "")
        for m in final_call["messages"]
    )


def _parse_sse_events(raw_body: str) -> list[dict]:
    events: list[dict] = []
    for block in raw_body.replace("\r\n", "\n").split("\n\n"):
        data_lines = [
            line[5:].strip()
            for line in block.split("\n")
            if line.startswith("data:")
        ]
        if data_lines:
            events.append(json.loads("\n".join(data_lines)))
    return events


def test_api_voice_stream_emits_real_status_step_thinking_and_final(
    monkeypatch, clean_sessions, api_client, db_session
):
    db_session.add(
        ZoneStrategyVersion(
            version_name="v2_intraday",
            status="ACTIVE",
            params_json=json.dumps({"mode": "intraday", "min_rr": 2.0}),
        )
    )
    db_session.commit()

    tool_call_msg = _tool_msg("get_zone_signal_bot_data", {"asset": "XAUUSD"}, call_id="sse_c1")
    tool_call_msg.reasoning_content = "Проверяю актуальную стратегию v2 и статус News Guard."

    final_json = json.dumps(
        {
            "speech": "Активна v2 intraday, паузы нет.",
            "detail": "**Ход анализа**\n- Активная стратегия: v2_intraday.\n\n**Вывод**\nБот в работе.",
        },
        ensure_ascii=False,
    )
    _install_llm_script(monkeypatch, [tool_call_msg, _content_msg(final_json)])

    resp = api_client.post(
        "/api/voice/stream",
        data={"text": "Покажи статистику бота v2", "session_id": "sse_sess_1"},
    )
    assert resp.status_code == 200
    assert "text/event-stream" in resp.headers.get("content-type", "")

    events = _parse_sse_events(resp.text)
    event_types = [ev["type"] for ev in events]
    assert event_types[0] == "status"
    assert events[0]["text"] == "Анализирую запрос…"
    assert "thinking" in event_types
    assert any(
        ev["type"] == "thinking" and "v2" in ev.get("delta", "")
        for ev in events
    )
    step_events = [ev for ev in events if ev["type"] == "step"]
    assert len(step_events) == 1
    assert step_events[0]["tool"] == "get_zone_signal_bot_data"
    assert step_events[0]["text"] == "Читаю данные сигнального бота…"

    assert events[-1]["type"] == "final"
    payload = events[-1]["payload"]
    assert payload["error"] is None
    assert payload["session_id"] == "sse_sess_1"
    assert payload["tools_used"] == ["get_zone_signal_bot_data"]
    assert "Ход анализа" in payload["answer"]


def test_api_voice_stream_without_tools_emits_no_fake_steps(
    monkeypatch, clean_sessions, api_client
):
    final_json = json.dumps(
        {
            "speech": "Привет! Чем могу помочь?",
            "detail": "Привет! Чем могу помочь?",
        },
        ensure_ascii=False,
    )
    _install_llm_script(monkeypatch, [_content_msg(final_json)])

    resp = api_client.post(
        "/api/voice/stream",
        json={"transcript": "Привет", "session_id": "sse_sess_2"},
    )
    assert resp.status_code == 200
    events = _parse_sse_events(resp.text)
    assert [ev["type"] for ev in events if ev["type"] == "step"] == []
    assert [ev["type"] for ev in events if ev["type"] == "thinking"] == []
    assert events[0]["type"] == "status"
    assert events[-1]["type"] == "final"
    assert events[-1]["payload"]["error"] is None
    assert events[-1]["payload"]["tools_used"] == []
    assert "Привет" in events[-1]["payload"]["answer"]


def test_sanitize_llm_text_strips_degenerative_loops_and_broken_html_preserving_markdown():
    dirty = (
        "### Ход анализа\n"
        "- Активная стратегия: **v2_intraday** (`RR >= 2.0`)\n"
        "- Зона поддержки: `3014.00–3019.00` sup>\n"
        "- Статус News Guard: паузы нет </list>\n\n"
        "**Вывод**\n"
        "Бот работает штатно, ждём реакцию у зоны. end listend listend listend listend"
    )
    cleaned = _sanitize_llm_text(dirty)
    assert "end list" not in cleaned
    assert "sup>" not in cleaned
    assert "</list>" not in cleaned
    assert "### Ход анализа" in cleaned
    assert "**v2_intraday**" in cleaned
    assert "`RR >= 2.0`" in cleaned
    assert "`3014.00–3019.00`" in cleaned
    assert "**Вывод**" in cleaned
    assert "Бот работает штатно, ждём реакцию у зоны." in cleaned

    # Normal Markdown with tables, rules, headings, and repeated digits stays untouched
    normal_md = (
        "## Статистика v2\n\n"
        "- Сделок: **10** (Win Rate 60.0%)\n"
        "- Уровень: `3000.00`, цель `3100.00`\n\n"
        "---\n\n"
        "| Актив | Entry | SL | TP |\n"
        "|---|---|---|---|\n"
        "| XAUUSD | 3000.00 | 2990.00 | 3025.00 |"
    )
    assert _sanitize_llm_text(normal_md) == normal_md


@pytest.mark.asyncio
async def test_frequency_penalty_fallback_when_provider_rejects_it(
    monkeypatch, clean_sessions, db_session
):
    seen_kwargs: list[dict] = []

    def flaky_create(**kwargs):
        seen_kwargs.append(dict(kwargs))
        if "frequency_penalty" in kwargs:
            raise RuntimeError("unsupported parameter: frequency_penalty")
        payload = json.dumps(
            {
                "speech": "Всё чисто.",
                "detail": "**Ход анализа**\n- OK sup>\n\n**Вывод**\nГотово. end listend listend list",
            },
            ensure_ascii=False,
        )
        return SimpleNamespace(choices=[SimpleNamespace(message=_content_msg(payload))])

    monkeypatch.setattr(va.client.chat.completions, "create", flaky_create)

    result = await handle_voice_audio(
        db_session,
        audio_bytes=None,
        transcript="Привет",
        session_id="web_fp_fallback",
        include_tts=False,
    )

    assert result["error"] is None
    assert len(seen_kwargs) == 2
    assert seen_kwargs[0]["frequency_penalty"] == 0.2
    assert "frequency_penalty" not in seen_kwargs[1]
    assert "end list" not in result["answer"]
    assert "sup>" not in result["answer"]
    assert "Готово." in result["answer"]

