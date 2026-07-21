"""
Tests for OpenRouter model fallback behavior in ai_analyzer.py.
All tests mock the OpenAI client - no real network calls.
"""

from unittest.mock import patch, MagicMock
import logging

import pytest

from app.ai_analyzer import (
    _get_model_candidates,
    _is_daily_quota_error,
    _is_model_not_found_error,
    _is_retryable,
    _call_completion,
    _DEFAULT_FREE_MODELS,
)
from app.config import settings


# ---------------------------------------------------------------------------
# Helper to create mock response
# ---------------------------------------------------------------------------


def _make_mock_response(content: str) -> MagicMock:
    """Create a mock OpenAI response with the given content."""
    mock_response = MagicMock()
    mock_response.choices = [MagicMock()]
    mock_response.choices[0].message.content = content
    return mock_response


# ---------------------------------------------------------------------------
# Tests for _get_model_candidates safeguard
# ---------------------------------------------------------------------------


def test_get_model_candidates_with_openrouter_free_solo_substitutes_defaults(caplog):
    """When OPENROUTER_MODEL=openrouter/free alone, it should return default fallback list."""
    with patch.object(settings, "OPENROUTER_MODEL", "openrouter/free"):
        caplog.set_level(logging.WARNING)
        result = _get_model_candidates()
        
        # Should return the default models, NOT including openrouter/free
        assert result == _DEFAULT_FREE_MODELS
        assert "openrouter/free" not in result
        
        # Should log a warning about the substitution
        assert "substituting" in caplog.text.lower() or "openrouter/free" in caplog.text.lower()


def test_get_model_candidates_with_multiple_models():
    """When multiple models are configured, they should be returned as-is."""
    with patch.object(settings, "OPENROUTER_MODEL", "model-a,model-b,model-c"):
        result = _get_model_candidates()
        assert result == ["model-a", "model-b", "model-c"]


def test_get_model_candidates_with_empty_config_uses_defaults():
    """When OPENROUTER_MODEL is empty, defaults should be used."""
    with patch.object(settings, "OPENROUTER_MODEL", ""):
        result = _get_model_candidates()
        assert result == _DEFAULT_FREE_MODELS


# ---------------------------------------------------------------------------
# Tests for error type detection
# ---------------------------------------------------------------------------


def test_is_daily_quota_error_detects_free_models_per_day():
    """Should detect daily quota error by 'free-models-per-day' marker."""
    assert _is_daily_quota_error(Exception("Error: free-models-per-day exceeded")) is True
    assert _is_daily_quota_error(Exception("DAILY QUOTA reached")) is True
    assert _is_daily_quota_error(Exception("per-day limit hit")) is True


def test_is_daily_quota_error_rejects_other_errors():
    """Should return False for non-quota errors."""
    assert _is_daily_quota_error(Exception("Rate limit error")) is False
    assert _is_daily_quota_error(Exception("Model not found")) is False


def test_is_model_not_found_error_detects_markers():
    """Should detect model not found errors."""
    assert _is_model_not_found_error(Exception("model not found")) is True
    assert _is_model_not_found_error(Exception("Model no longer available")) is True
    assert _is_model_not_found_error(Exception("model does not exist")) is True
    assert _is_model_not_found_error(Exception("Invalid model")) is True
    assert _is_model_not_found_error(Exception("No endpoints found for this model")) is True


def test_is_model_not_found_error_rejects_other_errors():
    """Should return False for non-model-not-found errors."""
    assert _is_model_not_found_error(Exception("Some other error")) is False
    assert _is_model_not_found_error(Exception("Rate limit")) is False


def test_is_retryable_detects_transient_errors():
    """Should detect transient error codes."""
    assert _is_retryable(Exception("Error 429")) is True
    assert _is_retryable(Exception("500 Internal Server Error")) is True
    assert _is_retryable(Exception("502 Bad Gateway")) is True
    assert _is_retryable(Exception("503 Service Unavailable")) is True
    assert _is_retryable(Exception("504 Gateway Timeout")) is True
    assert _is_retryable(Exception("timeout occurred")) is True
    assert _is_retryable(Exception("Connection timed out")) is True


def test_is_retryable_rejects_non_transient_errors():
    """Should return False for non-transient errors."""
    assert _is_retryable(Exception("Error 404")) is False
    assert _is_retryable(Exception("Invalid request")) is False


# ---------------------------------------------------------------------------
# Tests for _call_completion fallback behavior
# ---------------------------------------------------------------------------


def test_first_model_succeeds_no_fallback():
    """First model succeeds -> no fallback triggered, only one call made."""
    with patch("app.ai_analyzer.client") as mock_client:
        mock_client.chat.completions.create.return_value = _make_mock_response('{"result": "success"}')
        
        with patch.object(settings, "OPENROUTER_API_KEY", "test-key"):
            with patch.object(settings, "OPENROUTER_MODEL", "model-a,model-b"):
                result = _call_completion("system", "user", label="test-label")
        
        assert result == '{"result": "success"}'
        # Only one call should have been made
        mock_client.chat.completions.create.assert_called_once()
        # The call should have been to model-a
        assert mock_client.chat.completions.create.call_args[1]["model"] == "model-a"


def test_daily_quota_error_switches_to_next_model_immediately(caplog):
    """Daily quota error -> switch to next model without retrying first model."""
    with patch("app.ai_analyzer.client") as mock_client:
        # First call fails with daily quota error
        mock_client.chat.completions.create.side_effect = [
            Exception("Rate limit: free-models-per-day exceeded"),
            _make_mock_response('{"result": "success"}'),
        ]
        
        with patch.object(settings, "OPENROUTER_API_KEY", "test-key"):
            with patch.object(settings, "OPENROUTER_MAX_RETRIES", 3):
                with patch.object(settings, "OPENROUTER_MODEL", "model-a,model-b"):
                    caplog.set_level(logging.WARNING)
                    result = _call_completion("system", "user", label="test-label")
        
        assert result == '{"result": "success"}'
        # Should have made exactly 2 calls (one to each model)
        assert mock_client.chat.completions.create.call_count == 2
        
        # Check model names used
        first_call_model = mock_client.chat.completions.create.call_args_list[0][1]["model"]
        second_call_model = mock_client.chat.completions.create.call_args_list[1][1]["model"]
        assert first_call_model == "model-a"
        assert second_call_model == "model-b"
        
        # Should log switch message
        assert "switching" in caplog.text.lower()


def test_model_not_found_error_switches_immediately(caplog):
    """Model not found error -> switch to next model without retrying."""
    with patch("app.ai_analyzer.client") as mock_client:
        mock_client.chat.completions.create.side_effect = [
            Exception("Model not found: model-a"),
            _make_mock_response('{"result": "success"}'),
        ]
        
        with patch.object(settings, "OPENROUTER_API_KEY", "test-key"):
            with patch.object(settings, "OPENROUTER_MODEL", "model-a,model-b"):
                caplog.set_level(logging.WARNING)
                result = _call_completion("system", "user", label="test-label")
        
        assert result == '{"result": "success"}'
        assert mock_client.chat.completions.create.call_count == 2
        assert "not found" in caplog.text.lower() or "switching" in caplog.text.lower()


def test_invalid_model_slug_in_middle_continues_chain(caplog):
    """Invalid model slug in middle of list -> chain continues to remaining models."""
    with patch("app.ai_analyzer.client") as mock_client:
        # First model fails (daily quota), second model fails (model not found), third succeeds
        mock_client.chat.completions.create.side_effect = [
            Exception("Rate limit: per-day exceeded"),  # model-a fails with daily quota
            Exception("model not found for bad-model"),  # bad-model fails with model not found
            _make_mock_response('{"result": "success"}'),  # model-c succeeds
        ]
        
        with patch.object(settings, "OPENROUTER_API_KEY", "test-key"):
            with patch.object(settings, "OPENROUTER_MODEL", "model-a,bad-model,model-c"):
                caplog.set_level(logging.WARNING)
                result = _call_completion("system", "user", label="test-label")
        
        assert result == '{"result": "success"}'
        assert mock_client.chat.completions.create.call_count == 3
        
        # Check the models called in order
        first_call_model = mock_client.chat.completions.create.call_args_list[0][1]["model"]
        second_call_model = mock_client.chat.completions.create.call_args_list[1][1]["model"]
        third_call_model = mock_client.chat.completions.create.call_args_list[2][1]["model"]
        assert first_call_model == "model-a"
        assert second_call_model == "bad-model"
        assert third_call_model == "model-c"


def test_transient_error_retries_same_model():
    """Transient error (503) -> retried on same model before moving to next."""
    with patch("app.ai_analyzer.client") as mock_client:
        with patch("app.ai_analyzer.time.sleep"):  # Skip actual sleep
            mock_client.chat.completions.create.side_effect = [
                Exception("Error 503 Service Unavailable"),
                Exception("Error 503 Service Unavailable"),
                _make_mock_response('{"result": "success"}'),  # Success on 3rd try
            ]
            
            with patch.object(settings, "OPENROUTER_API_KEY", "test-key"):
                with patch.object(settings, "OPENROUTER_MAX_RETRIES", 3):
                    with patch.object(settings, "OPENROUTER_MODEL", "model-a,model-b"):
                        result = _call_completion("system", "user", label="test-label")
        
        assert result == '{"result": "success"}'
        # Should have made 3 calls, all to model-a
        assert mock_client.chat.completions.create.call_count == 3
        for call in mock_client.chat.completions.create.call_args_list:
            assert call[1]["model"] == "model-a"


def test_all_models_fail_returns_none(caplog):
    """All models fail -> function returns None with clear error log."""
    with patch("app.ai_analyzer.client") as mock_client:
        mock_client.chat.completions.create.side_effect = Exception("Error 500")
        
        with patch.object(settings, "OPENROUTER_API_KEY", "test-key"):
            with patch.object(settings, "OPENROUTER_MAX_RETRIES", 1):
                with patch.object(settings, "OPENROUTER_MODEL", "model-a,model-b"):
                    caplog.set_level(logging.ERROR)
                    result = _call_completion("system", "user", label="test-label")
        
        assert result is None
        assert "exhausted" in caplog.text.lower()


def test_attempting_model_logged_before_every_request(caplog):
    """Verify 'Attempting model: ...' is logged before every request."""
    with patch("app.ai_analyzer.client") as mock_client:
        mock_client.chat.completions.create.side_effect = [
            _make_mock_response('{"result": "success"}'),
        ]
        
        with patch.object(settings, "OPENROUTER_API_KEY", "test-key"):
            with patch.object(settings, "OPENROUTER_MODEL", "model-a,model-b"):
                caplog.set_level(logging.INFO)
                _call_completion("system", "user", label="test-label")
        
        # Should have "Attempting model: model-a" before the first call
        assert "attempting model: model-a" in caplog.text.lower()


# ---------------------------------------------------------------------------
# Integration-style tests with analyze_news
# ---------------------------------------------------------------------------


def test_analyze_news_uses_correct_model(caplog):
    """analyze_news should go through _call_completion with proper model fallback."""
    with patch("app.ai_analyzer.client") as mock_client:
        mock_client.chat.completions.create.return_value = _make_mock_response(
            '{"assets": [{"ticker": "XAUUSD", "direction": "UP", "confidence": 80, "reasoning": "Тест"}]}'
        )
        
        with patch.object(settings, "OPENROUTER_API_KEY", "test-key"):
            with patch.object(settings, "OPENROUTER_MODEL", "model-a,model-b"):
                caplog.set_level(logging.INFO)
                result = __import__("app.ai_analyzer", fromlist=["analyze_news"]).analyze_news(
                    "Test news", "XAUUSD"
                )
        
        assert result is not None
        assert len(result) == 1


if __name__ == "__main__":
    pytest.main([__file__, "-v"])