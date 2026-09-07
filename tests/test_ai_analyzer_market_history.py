"""Tests for AI market-history helper functions in ai_analyzer.py."""

from unittest.mock import patch
import json
import pytest

from app.ai_analyzer import extract_pattern_signature, rank_similar_market_situations


@pytest.mark.parametrize("direction", ["BUY", "SELL", None])
def test_extract_signature_preserves_direction(direction):
    response = {"tags": ["trend:bullish"], "summary": "Разворот", "direction": direction}
    with patch("app.ai_analyzer._call_completion", return_value=json.dumps(response)):
        result = extract_pattern_signature({"entry_idea": "Вход после разворота"})
    assert result["direction"] == direction


def test_extract_pattern_signature_from_text_and_analysis(monkeypatch):
    mock_response = '{"tags": ["impulse_move", "bos"], "summary": "Трендовый setup."}'
    with patch("app.ai_analyzer._call_completion", return_value=mock_response):
        result = extract_pattern_signature({"screenshot_analysis": {"trend": "up"}, "user_text": "Long setup"})

    assert result is not None
    assert result["tags"] == ["trend:impulse", "structure:bos_up"]
    assert result["summary"] == "Трендовый setup."
    assert result["direction"] is None


def test_rank_similar_market_situations_parses_response(monkeypatch):
    mock_response = '[{"id": 1, "similarity_reason": "Похож на прошлую импульсную волну."}]'
    with patch("app.ai_analyzer._call_completion", return_value=mock_response):
        result = rank_similar_market_situations(
            "Текущая ситуация",
            ["impulse_move"],
            [{"id": 1, "summary": "test", "tags": ["impulse_move"], "trade_context": None}],
        )

    assert result is not None
    assert result == [{"id": 1, "similarity_reason": "Похож на прошлую импульсную волну."}]
