"""
Unit tests for integrating XAUUSD Zone Signal Bot data into JARVIS AI Chat
(build_zone_bot_ai_context + app/bot/handlers/ai_chat.py).

Strictly offline (zero network calls) and isolated in in-memory SQLite.
"""

from __future__ import annotations

import json
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

import app.bot.handlers.ai_chat as ai_chat
from app.config import settings
from app.migrate import upgrade_database
from app.models import EconomicEvent, ZoneLesson, ZoneSignal, ZoneStrategyVersion
from app.zone_evolution import seed_v2_intraday_preset
from app.zone_signal_engine import build_zone_bot_ai_context


@pytest.fixture
def temp_db():
    engine = create_engine("sqlite:///:memory:")
    upgrade_database(engine)
    SessionLocal = sessionmaker(bind=engine)
    session = SessionLocal()
    try:
        yield session
    finally:
        session.close()
        engine.dispose()


def test_build_zone_bot_ai_context_on_empty_db_without_network(temp_db, monkeypatch):
    # Ensure ZERO HTTP requests can be made
    import requests

    def _forbid_network(*a, **k):
        raise AssertionError("build_zone_bot_ai_context must never hit the network")

    monkeypatch.setattr(requests, "get", _forbid_network)
    monkeypatch.setattr(requests, "post", _forbid_network)

    block = build_zone_bot_ai_context(
        temp_db, now_utc=datetime(2026, 3, 12, 10, 0, tzinfo=timezone.utc)
    )
    assert "=== ZONE SIGNAL BOT DATA ===" in block
    assert "0 signals yet" in block
    assert "zone_lessons): none yet" in block
    assert "News Guard (USD, DB-only):" in block


def test_build_zone_bot_ai_context_populated_stats_signals_snapshots_lessons_and_news(
    temp_db, monkeypatch
):
    import requests

    monkeypatch.setattr(requests, "get", lambda *a, **k: (_ for _ in ()).throw(AssertionError("no network")))
    monkeypatch.setattr(settings, "USER_TIMEZONE_OFFSET_HOURS", 5)

    # 1. Seed active v2 strategy
    seed_v2_intraday_preset(temp_db)

    now_utc = datetime(2026, 3, 12, 12, 15, tzinfo=timezone.utc)  # 17:15 UTC+5

    # 2. Insert 12 signals (mix of OPEN, TP, SL, EXPIRED) to verify 10-signal cap & ordering
    base_dt = datetime(2026, 3, 10, 8, 0)
    for i in range(12):
        ts = base_dt + timedelta(hours=i * 3)
        if i == 11:
            status, exit_p, r_val, mfe, mae, tag, note = ("OPEN", None, None, 0.45, 0.15, None, None)
        elif i % 3 == 0:
            status, exit_p, r_val, mfe, mae, tag, note = (
                "TP", 2645.0, 2.50, 2.55, 0.20, None, "Отработка по плану (TP)"
            )
        elif i % 3 == 1:
            status, exit_p, r_val, mfe, mae, tag, note = (
                "SL", 2595.0, -1.00, 0.10, 1.00, "ANALYSIS_ERROR", "Ложная свеча реакции"
            )
        else:
            status, exit_p, r_val, mfe, mae, tag, note = (
                "SL", 2595.0, -1.00, 0.90, 1.00, "MARKET_STOP", "Нормальный рыночный стоп"
            )

        snap = {
            "htf_bias": "bullish",
            "entry_zone": [2600.0 + i, 2606.0 + i],
            "zone_touch_number": 1 if i == 11 else 2,
            "trigger_type": "pinbar",
            "premium_discount_pct": 0.38,
        }
        temp_db.add(
            ZoneSignal(
                asset="XAUUSD",
                mode="intraday",
                trigger_mode="candlestick",
                trigger_type="pinbar",
                bar_timestamp=ts,
                direction="BUY" if i % 2 == 0 else "SELL",
                entry_price=2610.0 + i,
                stop_loss=2595.0 + i,
                take_profit=2645.0 + i,
                rr=2.50,
                entry_zone_low=2600.0 + i,
                entry_zone_high=2606.0 + i,
                zone_touch_number=1 if i == 11 else 2,
                htf_bias="bullish",
                premium_discount_pct=0.38,
                reason=f"intraday/pinbar setup #{i}",
                status=status,
                exit_price=exit_p,
                r_multiple=r_val,
                mfe_r=mfe,
                mae_r=mae,
                post_mortem_tag=tag,
                post_mortem_note=note,
                strategy_version="v2",
                context_snapshot_json=json.dumps(snap),
                sent_to_telegram=True,
            )
        )
    temp_db.commit()

    # 3. Insert lessons
    temp_db.add(
        ZoneLesson(
            zone_signal_id=2,
            strategy_version="v2",
            error_code="FALSE_REACTION_IMMEDIATE_STOP",
            lesson_text="Избегать входа со слабой тенью на плоском участке",
        )
    )

    # 4. Insert USD High-Impact CPI event in DB (17:30 local UTC+5 -> 15 min from now_utc -> Blackout!)
    temp_db.add(
        EconomicEvent(
            event_date=datetime(2026, 3, 12, 17, 30),  # naive local UTC+5 == 12:30 UTC
            currency="USD",
            country_ru="США",
            title="CPI m/m",
            importance="High",
            forecast="0.3%",
            previous="0.2%",
            dedup_key="usd-cpi-2026-03-12-1730",
        )
    )
    temp_db.commit()

    block = build_zone_bot_ai_context(temp_db, now_utc=now_utc, max_chars=5000)

    # Active strategy v2 details
    assert "Active strategy: v2" in block
    assert "P/D=off" in block
    assert "tp_mode=medium_or_r" in block
    assert "pin_wick>=0.45" in block

    # Summary stats: 12 total, 1 OPEN, 4 TP, 7 SL (4 ANALYSIS_ERROR, 3 MARKET_STOP)
    assert "total=12" in block
    assert "OPEN=1" in block
    assert "TP=4" in block
    assert "SL=7" in block
    assert "MARKET_STOP=3" in block
    assert "ANALYSIS_ERROR=4" in block

    # Newest 10 signals included (oldest #1 and #2 excluded), freshest 3 have `context:` line
    assert "#12 [v2]" in block
    assert "#3 [v2]" in block
    assert "  #1 [v2]" not in block
    assert block.count("    context:") == 3

    # Lessons included
    assert "FALSE_REACTION_IMMEDIATE_STOP" in block

    # DB-only News Guard detects CPI Blackout!
    assert "News Blackout" in block
    assert "CPI m/m" in block

    # Token/char cap respected
    capped = build_zone_bot_ai_context(temp_db, now_utc=now_utc, max_chars=400)
    assert len(capped) <= 400
    assert capped.endswith("…")


@pytest.mark.asyncio
async def test_handle_ai_chat_message_injects_zone_bot_context_into_prompt(temp_db, monkeypatch):
    seed_v2_intraday_preset(temp_db)
    temp_db.add(
        ZoneSignal(
            asset="XAUUSD",
            mode="intraday",
            trigger_mode="candlestick",
            trigger_type="pinbar",
            bar_timestamp=datetime(2026, 3, 12, 9, 0),
            direction="BUY",
            entry_price=2621.50,
            stop_loss=2611.00,
            take_profit=2647.75,
            rr=2.50,
            status="TP",
            exit_price=2647.75,
            r_multiple=2.50,
            mfe_r=2.60,
            mae_r=0.25,
            strategy_version="v2",
            htf_bias="bullish",
            reason="4H/1H bullish + strong support pinbar",
            sent_to_telegram=True,
        )
    )
    temp_db.commit()

    @contextmanager
    def _fake_db_session():
        yield temp_db

    captured: dict[str, str] = {}

    def _fake_completion(system_prompt: str, user_text: str, **kwargs):
        captured["system"] = system_prompt
        captured["user"] = user_text
        return "Последний сигнал #1 BUY по 2621.50 закрылся по TP (+2.50R)."

    monkeypatch.setattr(ai_chat, "db_session", _fake_db_session)
    monkeypatch.setattr(ai_chat, "_ai_completion", _fake_completion)

    status_msg = SimpleNamespace(edit_text=AsyncMock(), delete=AsyncMock())
    reply_mock = AsyncMock(return_value=status_msg)
    send_action_mock = AsyncMock()
    update = SimpleNamespace(
        message=SimpleNamespace(
            text="Почему бот дал последний сигнал по золоту и как он закрылся?",
            reply_text=reply_mock,
        ),
        effective_chat=SimpleNamespace(id=12345),
    )
    context = SimpleNamespace(
        user_data={"nav": "ai_chat"},
        bot=SimpleNamespace(send_chat_action=send_action_mock),
    )

    await ai_chat.handle_ai_chat_message(update, context)

    assert "ZONE SIGNAL BOT DATA" in captured["system"]
    assert "Ход анализа" in captured["system"]
    assert "Вывод" in captured["system"]
    assert "=== ZONE SIGNAL BOT DATA ===" in captured["user"]
    assert "Active strategy: v2" in captured["user"]
    assert "2621.50" in captured["user"]
    assert "status=TP" in captured["user"]
    assert "+2.50R" in captured["user"]

    # Initial status message + live status transition + final reply via edit_text
    reply_mock.assert_awaited_once_with("⏳ Читаю сигналы v2, сделки и новости...")
    edit_texts = [call.args[0] for call in status_msg.edit_text.await_args_list]
    assert edit_texts[0] == "🧠 Сопоставляю факты и формирую ответ..."
    assert "2621.50" in edit_texts[-1]
    assert send_action_mock.await_count >= 2


@pytest.mark.asyncio
async def test_handle_ai_chat_never_queries_closed_db_session(temp_db, monkeypatch):
    """Regression guard: no DB call may touch `db` after `with db_session()` exits."""

    class _StrictSessionGuard:
        def __init__(self, inner):
            self._inner = inner
            self.closed = False

        def query(self, *args, **kwargs):
            if self.closed:
                raise RuntimeError("DB session was accessed after closing!")
            return self._inner.query(*args, **kwargs)

        def __getattr__(self, name):
            if self.closed:
                raise RuntimeError(f"DB session attribute {name!r} accessed after closing!")
            return getattr(self._inner, name)

    @contextmanager
    def _guarded_db_session():
        guard = _StrictSessionGuard(temp_db)
        try:
            yield guard
        finally:
            guard.closed = True

    monkeypatch.setattr(ai_chat, "db_session", _guarded_db_session)
    monkeypatch.setattr(ai_chat, "_ai_completion", lambda *a, **k: "Краткий ответ.")

    status_msg = SimpleNamespace(edit_text=AsyncMock(), delete=AsyncMock())
    update = SimpleNamespace(
        message=SimpleNamespace(text="📊 Статистика v2", reply_text=AsyncMock(return_value=status_msg)),
        effective_chat=SimpleNamespace(id=1),
    )
    context = SimpleNamespace(
        user_data={"nav": "ai_chat"},
        bot=SimpleNamespace(send_chat_action=AsyncMock()),
    )

    await ai_chat.handle_ai_chat_message(update, context)
    assert status_msg.edit_text.await_args_list[-1].args[0] == "Краткий ответ."


@pytest.mark.asyncio
async def test_handle_ai_chat_similar_query_updates_status_and_handles_llm_failures(temp_db, monkeypatch):
    @contextmanager
    def _fake_db_session():
        yield temp_db

    monkeypatch.setattr(ai_chat, "db_session", _fake_db_session)
    monkeypatch.setattr(ai_chat, "extract_pattern_signature", lambda txt: {"tags": ["trend:up"], "summary": "up"})
    monkeypatch.setattr(ai_chat, "rank_similar_market_situations", lambda *a, **k: [])

    # Case 1: LLM returns None -> status_msg replaced with error text (no silence)
    monkeypatch.setattr(ai_chat, "_ai_completion", lambda *a, **k: None)
    status_msg = SimpleNamespace(edit_text=AsyncMock(), delete=AsyncMock())
    update = SimpleNamespace(
        message=SimpleNamespace(text="Было ли такое похожее раньше?", reply_text=AsyncMock(return_value=status_msg)),
        effective_chat=SimpleNamespace(id=2),
    )
    context = SimpleNamespace(
        user_data={"nav": "ai_chat"},
        bot=SimpleNamespace(send_chat_action=AsyncMock()),
    )

    await ai_chat.handle_ai_chat_message(update, context)
    edit_texts = [call.args[0] for call in status_msg.edit_text.await_args_list]
    assert "🔍 Ищу похожие ситуации на истории..." in edit_texts
    assert "🧠 Сопоставляю факты и формирую ответ..." in edit_texts
    assert edit_texts[-1].startswith("⚠️")

    # Case 2: LLM raises exception -> status_msg replaced with error text (no silence)
    def _boom(*a, **k):
        raise RuntimeError("OpenRouter timeout")

    monkeypatch.setattr(ai_chat, "_ai_completion", _boom)
    status_msg2 = SimpleNamespace(edit_text=AsyncMock(), delete=AsyncMock())
    update2 = SimpleNamespace(
        message=SimpleNamespace(text="Разбери рынок", reply_text=AsyncMock(return_value=status_msg2)),
        effective_chat=SimpleNamespace(id=2),
    )
    await ai_chat.handle_ai_chat_message(update2, context)
    assert status_msg2.edit_text.await_args_list[-1].args[0].startswith("⚠️")


@pytest.mark.asyncio
async def test_handle_ai_chat_splits_long_reply_over_4000_chars(temp_db, monkeypatch):
    @contextmanager
    def _fake_db_session():
        yield temp_db

    long_reply = ("Анализ по XAUUSD. " * 260).strip()  # > 4000 chars
    assert len(long_reply) > ai_chat.TELEGRAM_MESSAGE_LIMIT

    monkeypatch.setattr(ai_chat, "db_session", _fake_db_session)
    monkeypatch.setattr(ai_chat, "_ai_completion", lambda *a, **k: long_reply)

    status_msg = SimpleNamespace(edit_text=AsyncMock(), delete=AsyncMock())
    reply_mock = AsyncMock(return_value=status_msg)
    update = SimpleNamespace(
        message=SimpleNamespace(text="Дай полный разбор", reply_text=reply_mock),
        effective_chat=SimpleNamespace(id=3),
    )
    context = SimpleNamespace(
        user_data={"nav": "ai_chat"},
        bot=SimpleNamespace(send_chat_action=AsyncMock()),
    )

    await ai_chat.handle_ai_chat_message(update, context)
    status_msg.delete.assert_awaited_once()
    # First reply_text is the status msg; remaining calls are chunks <= 4000
    chunk_calls = [c.args[0] for c in reply_mock.await_args_list[1:]]
    assert len(chunk_calls) >= 2
    assert all(len(c) <= ai_chat.TELEGRAM_MESSAGE_LIMIT for c in chunk_calls)


@pytest.mark.asyncio
async def test_start_ai_chat_shows_quick_buttons_above_back_and_back_works(monkeypatch):
    reply_mock = AsyncMock()
    update = SimpleNamespace(message=SimpleNamespace(reply_text=reply_mock))
    context = SimpleNamespace(user_data={})

    await ai_chat.start_ai_chat(update, context, "XAUUSD")
    assert context.user_data["nav"] == "ai_chat"

    markup = reply_mock.await_args.kwargs["reply_markup"]
    rows = [[btn.text for btn in row] for row in markup.keyboard]
    flat = [label for row in rows for label in row]
    assert ai_chat.BTN_QUICK_LAST_SIGNAL in flat
    assert ai_chat.BTN_QUICK_V2_STATS in flat
    assert ai_chat.BTN_QUICK_USD_NEWS in flat
    assert rows[-1] == [ai_chat.BTN_BACK]

    # Clicking BTN_BACK still navigates back to dashboard
    dash_mock = AsyncMock()
    monkeypatch.setattr(ai_chat, "show_dashboard", dash_mock)
    back_update = SimpleNamespace(message=SimpleNamespace(text=ai_chat.BTN_BACK, reply_text=AsyncMock()))
    await ai_chat.handle_ai_chat_message(back_update, context)
    dash_mock.assert_awaited_once()

