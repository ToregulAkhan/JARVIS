import asyncio
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from app.assets import normalize_ticker, get_asset
from app.ai_analyzer import analyze_news
from app.news_fetcher import normalize_title_for_dedup
from app.signal_engine import _calculate_signal_strength
from app.models import Signal, News
from app.outcomes import evaluate_outcome
from app.task_manager import TaskManager
from app.config import settings
from app.morning_briefing import format_briefing_for_telegram
from app.telegram_handlers import (
    build_main_keyboard,
    build_other_assets_keyboard,
    get_back_target,
    get_main_menu_action,
)


def test_normalize_ticker_supports_aliases():
    assert normalize_ticker("XAU/USD") == "XAUUSD"
    assert normalize_ticker("BTC-USD") == "BTCUSD"
    assert normalize_ticker("SP500") == "SPX500"


def test_get_asset_returns_expected_config():
    asset = get_asset("EURUSD")
    assert asset is not None
    assert asset["category"] == "forex"
    assert asset["name"] == "EUR/USD"


def test_analyze_news_parses_ai_payload():
    with patch("app.ai_analyzer._call_completion", return_value='{"assets": [{"ticker": "XAUUSD", "direction": "UP", "confidence": 82, "reasoning": "Fed comments support gold"}]}'):
        result = analyze_news("Gold rises after Fed comments", "XAUUSD")

    assert result is not None
    assert result[0]["ticker"] == "XAUUSD"
    assert result[0]["direction"] == "UP"


def test_analyze_news_regenerates_russian_explanation_when_response_is_english():
    english_response = '{"assets": [{"ticker": "XAUUSD", "direction": "UP", "confidence": 82, "reasoning": "Gold rises after the Fed comments."}]}'
    russian_response = '{"assets": [{"ticker": "XAUUSD", "direction": "UP", "confidence": 82, "reasoning": "Золото растёт после комментариев ФРС."}]}'

    with patch("app.ai_analyzer._call_completion", side_effect=[english_response, russian_response]) as mocked_call:
        result = analyze_news("Fed comments support gold", "XAUUSD")

    assert result is not None
    assert result[0]["reasoning"] == "Золото растёт после комментариев ФРС."
    assert mocked_call.call_count == 2


def test_signal_strength_increases_with_recent_similar_signals(db_session):
    signal = Signal(asset="XAUUSD", direction="UP", confidence=70.0, reasoning="test")
    db_session.add(signal)
    db_session.flush()

    for _ in range(2):
        db_session.add(Signal(asset="XAUUSD", direction="UP", confidence=70.0, reasoning="similar"))
    db_session.commit()

    strength = _calculate_signal_strength(db_session, signal)
    assert strength >= 80.0


def test_news_title_normalization_is_stable():
    title_a = "Fed! Cuts rates,  again??"
    title_b = "fed cuts rates again"
    assert normalize_title_for_dedup(title_a) == normalize_title_for_dedup(title_b)


def test_outcome_evaluation_marks_correct_signal():
    result = evaluate_outcome(price_at_signal=100.0, price_after_1h=105.0, price_after_4h=102.0, price_after_24h=98.0, direction="UP")
    assert result["was_correct"] is True
    assert result["outcome_direction"] == "UP"


def test_outcome_evaluation_marks_incorrect_signal():
    result = evaluate_outcome(price_at_signal=100.0, price_after_1h=95.0, price_after_4h=92.0, price_after_24h=90.0, direction="UP")
    assert result["was_correct"] is False
    assert result["outcome_direction"] == "DOWN"


def test_task_manager_cancellation():
    async def main():
        manager = TaskManager()

        async def long_task():
            await asyncio.sleep(10)

        task = await manager.start("chat", long_task, label="test")
        await manager.cancel("chat", reason="test")
        assert manager.is_running("chat") is False
        assert task.cancelled()

    asyncio.run(main())


def test_main_keyboard_lists_jarvis_sections():
    keyboard = build_main_keyboard()
    labels = [button.text for row in keyboard.keyboard for button in row]

    assert "🤖 JARVIS" in labels
    assert "🧠 Morning Briefing" in labels
    assert "🌍 Other Assets" in labels
    assert "⚙ Settings" in labels


def test_other_assets_keyboard_lists_supported_assets():
    keyboard = build_other_assets_keyboard()
    labels = [button.text for row in keyboard.keyboard for button in row]

    assert "BTC" in labels
    assert "ETH" in labels
    assert "EURUSD" in labels
    assert "NASDAQ" in labels
    assert "⬅️ Back" in labels


def test_back_target_from_other_assets_returns_to_other_assets():
    context = SimpleNamespace(user_data={"nav": "dashboard", "return_nav": "other_assets"})
    assert get_back_target(context) == "other_assets"


def test_morning_briefing_routes_to_dedicated_page():
    from app.telegram_handlers import BTN_MORNING_BRIEFING

    assert get_main_menu_action(BTN_MORNING_BRIEFING) == "morning_briefing"


def test_auto_morning_briefing_is_disabled_by_default():
    assert settings.AUTO_MORNING_BRIEFING_ENABLED is False


def test_format_briefing_for_telegram_renders_expected_sections():
    briefing = {
        "asset": "XAUUSD",
        "date": "2026-07-19",
        "technical": {"summary": "Bullish structure"},
        "calendar_events": [{"time": "12:30", "country": "USD", "event": "FOMC", "importance": "High"}],
        "session": {"status": "Open"},
        "sentiment": {"summary": "Risk-on"},
        "ai_report": "Watch for breakout above resistance.",
    }

    text = format_briefing_for_telegram(briefing)

    assert "Morning Briefing" in text
    assert "XAUUSD" in text
    assert "Bullish structure" in text
    assert "FOMC" in text
    assert "High" in text
    assert "Watch for breakout above resistance." in text
