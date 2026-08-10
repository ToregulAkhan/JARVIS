"""Tests for AI market-history helper functions in ai_analyzer.py."""

from unittest.mock import patch

from app.ai_analyzer import extract_pattern_signature, rank_similar_market_situations


def test_extract_pattern_signature_from_text_and_analysis(monkeypatch):
    mock_response = '{"tags": ["impulse_move", "bos"], "summary": "Трендовый setup."}'
    with patch("app.ai_analyzer._call_completion", return_value=mock_response):
        result = extract_pattern_signature({"screenshot_analysis": {"trend": "up"}, "user_text": "Long setup"})

    assert result is not None
    assert result["tags"] == ["impulse_move", "bos"]
    assert result["summary"] == "Трендовый setup."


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
