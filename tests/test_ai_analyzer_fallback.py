"""
Tests for OpenRouter model fallback behavior in ai_analyzer.py.
All tests mock the OpenAI client - no real network calls.
"""

from unittest.mock import patch, MagicMock
import logging

import pytest

from app.ai_analyzer import (
    ModelTask,
    _call_completion,
    _call_vision_completion,
    _get_model_candidates,
    _DEFAULT_TEXT_MODELS,
    _DEFAULT_VISION_MODELS,
    _DEFAULT_CLASSIFY_MODELS,
    _looks_russian,
    _is_daily_quota_error,
    _is_model_not_found_error,
    _is_retryable,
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
# Tests for _get_model_candidates safeguard + TEXT/VISION separation
# ---------------------------------------------------------------------------


def test_get_model_candidates_text_openrouter_free_solo_substitutes_defaults(caplog):
    """When OPENROUTER_TEXT_MODEL=openrouter/free alone, default text list is used."""
    with patch.object(settings, "OPENROUTER_TEXT_MODEL", "openrouter/free"):
        caplog.set_level(logging.WARNING)
        result = _get_model_candidates(ModelTask.TEXT)

        # Should return the default text models, NOT including openrouter/free
        assert result == _DEFAULT_TEXT_MODELS
        assert "openrouter/free" not in result

        # Should log a warning about the substitution
        assert "substituting" in caplog.text.lower() or "openrouter/free" in caplog.text.lower()


def test_get_model_candidates_vision_openrouter_free_solo_substitutes_defaults(caplog):
    """When OPENROUTER_VISION_MODEL=openrouter/free alone, default vision list is used."""
    with patch.object(settings, "OPENROUTER_VISION_MODEL", "openrouter/free"):
        caplog.set_level(logging.WARNING)
        result = _get_model_candidates(ModelTask.VISION)

        assert result == _DEFAULT_VISION_MODELS
        assert "openrouter/free" not in result
        assert "substituting" in caplog.text.lower() or "openrouter/free" in caplog.text.lower()


def test_get_model_candidates_with_multiple_models():
    """When multiple models are configured, they should be returned as-is."""
    with patch.object(settings, "OPENROUTER_TEXT_MODEL", "model-a,model-b,model-c"):
        result = _get_model_candidates(ModelTask.TEXT)
        assert result == ["model-a", "model-b", "model-c"]


def test_get_model_candidates_with_empty_config_uses_defaults():
    """When OPENROUTER_TEXT_MODEL is empty, defaults should be used."""
    with patch.object(settings, "OPENROUTER_TEXT_MODEL", ""):
        result = _get_model_candidates(ModelTask.TEXT)
        assert result == _DEFAULT_TEXT_MODELS


def test_text_and_vision_tasks_use_their_own_lists():
    """TEXT reads OPENROUTER_TEXT_MODEL, VISION reads OPENROUTER_VISION_MODEL."""
    with patch.object(settings, "OPENROUTER_TEXT_MODEL", "text-model-a,text-model-b"):
        with patch.object(settings, "OPENROUTER_VISION_MODEL", "vision-model-a"):
            assert _get_model_candidates(ModelTask.TEXT) == ["text-model-a", "text-model-b"]
            assert _get_model_candidates(ModelTask.VISION) == ["vision-model-a"]


def test_get_model_candidates_defaults_to_text_task():
    """Calling without a task defaults to the TEXT list."""
    with patch.object(settings, "OPENROUTER_TEXT_MODEL", "text-model-a"):
        assert _get_model_candidates() == ["text-model-a"]


def test_get_model_candidates_classify_uses_classify_list():
    """CLASSIFY reads OPENROUTER_CLASSIFY_MODEL, not the TEXT/VISION lists."""
    with patch.object(settings, "OPENROUTER_TEXT_MODEL", "text-model-a"):
        with patch.object(settings, "OPENROUTER_VISION_MODEL", "vision-model-a"):
            with patch.object(settings, "OPENROUTER_CLASSIFY_MODEL", "classify-model-a,classify-model-b"):
                assert _get_model_candidates(ModelTask.CLASSIFY) == [
                    "classify-model-a",
                    "classify-model-b",
                ]


def test_get_model_candidates_classify_empty_uses_defaults():
    """When OPENROUTER_CLASSIFY_MODEL is empty, the default classify list is used."""
    with patch.object(settings, "OPENROUTER_CLASSIFY_MODEL", ""):
        result = _get_model_candidates(ModelTask.CLASSIFY)
        assert result == _DEFAULT_CLASSIFY_MODELS


def test_get_model_candidates_classify_openrouter_free_solo_substitutes_defaults(caplog):
    """CLASSIFY with 'openrouter/free' alone -> default classify list with a warning."""
    with patch.object(settings, "OPENROUTER_CLASSIFY_MODEL", "openrouter/free"):
        caplog.set_level(logging.WARNING)
        result = _get_model_candidates(ModelTask.CLASSIFY)

        assert result == _DEFAULT_CLASSIFY_MODELS
        assert "openrouter/free" not in result
        assert "OPENROUTER_CLASSIFY_MODEL" in caplog.text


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
            with patch.object(settings, "OPENROUTER_TEXT_MODEL", "model-a,model-b"):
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
                with patch.object(settings, "OPENROUTER_TEXT_MODEL", "model-a,model-b"):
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
            with patch.object(settings, "OPENROUTER_TEXT_MODEL", "model-a,model-b"):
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
            with patch.object(settings, "OPENROUTER_TEXT_MODEL", "model-a,bad-model,model-c"):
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
                    with patch.object(settings, "OPENROUTER_TEXT_MODEL", "model-a,model-b"):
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
                with patch.object(settings, "OPENROUTER_TEXT_MODEL", "model-a,model-b"):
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
            with patch.object(settings, "OPENROUTER_TEXT_MODEL", "model-a,model-b"):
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
            with patch.object(settings, "OPENROUTER_TEXT_MODEL", "model-a,model-b"):
                caplog.set_level(logging.INFO)
                result = __import__("app.ai_analyzer", fromlist=["analyze_news"]).analyze_news(
                    "Test news", "XAUUSD"
                )
        
        assert result is not None
        assert len(result) == 1


# ---------------------------------------------------------------------------
# CLASSIFY task: uses OPENROUTER_CLASSIFY_MODEL + thinking disabled for DeepSeek
# ---------------------------------------------------------------------------


def test_classify_task_disables_thinking_for_deepseek_model():
    """CLASSIFY + disable_thinking sends reasoning effort 'none' to DeepSeek models."""
    with patch("app.ai_analyzer.client") as mock_client:
        mock_client.chat.completions.create.return_value = _make_mock_response(
            '{"relevant_to_gold": true, "severity": "HIGH", "translated_title": "Тест"}'
        )

        with patch.object(settings, "OPENROUTER_API_KEY", "test-key"):
            with patch.object(settings, "OPENROUTER_CLASSIFY_MODEL", "deepseek/deepseek-v4-flash,openai/gpt-4o-mini"):
                result = _call_completion(
                    "system",
                    "user",
                    label="gold_period_classify",
                    task=ModelTask.CLASSIFY,
                    disable_thinking=True,
                )

        assert result is not None
        call = mock_client.chat.completions.create.call_args
        assert call[1]["model"] == "deepseek/deepseek-v4-flash"
        # Thinking is turned off for DeepSeek via extra_body (reasoning is an
        # OpenRouter extension the vanilla openai SDK won't accept as a kwarg)
        assert call[1]["extra_body"] == {"reasoning": {"effort": "none"}}


def test_classify_task_does_not_send_reasoning_to_non_deepseek():
    """disable_thinking must not add extra_body to non-DeepSeek models."""
    with patch("app.ai_analyzer.client") as mock_client:
        mock_client.chat.completions.create.return_value = _make_mock_response(
            '{"relevant_to_gold": false, "severity": "HIGH", "translated_title": "Тест"}'
        )

        with patch.object(settings, "OPENROUTER_API_KEY", "test-key"):
            with patch.object(settings, "OPENROUTER_CLASSIFY_MODEL", "openai/gpt-4o-mini"):
                result = _call_completion(
                    "system",
                    "user",
                    label="gold_period_classify",
                    task=ModelTask.CLASSIFY,
                    disable_thinking=True,
                )

        assert result is not None
        call = mock_client.chat.completions.create.call_args
        assert call[1]["model"] == "openai/gpt-4o-mini"
        assert "extra_body" not in call[1]


def test_disable_thinking_flag_required_for_reasoning_param():
    """Without disable_thinking=True, even a DeepSeek model gets no extra_body."""
    with patch("app.ai_analyzer.client") as mock_client:
        mock_client.chat.completions.create.return_value = _make_mock_response('{"ok": true}')

        with patch.object(settings, "OPENROUTER_API_KEY", "test-key"):
            with patch.object(settings, "OPENROUTER_CLASSIFY_MODEL", "deepseek/deepseek-v4-flash,openai/gpt-4o-mini"):
                _call_completion(
                    "system",
                    "user",
                    label="gold_period_classify",
                    task=ModelTask.CLASSIFY,
                    disable_thinking=False,
                )

        call = mock_client.chat.completions.create.call_args
        assert "extra_body" not in call[1]


def test_classify_gold_news_item_uses_classify_model_and_disables_thinking(caplog):
    """classify_gold_news_item routes through the CLASSIFY list with thinking off."""
    with patch("app.ai_analyzer.client") as mock_client:
        mock_client.chat.completions.create.return_value = _make_mock_response(
            '{"relevant_to_gold": true, "severity": "MEDIUM", "translated_title": "Золото дорожает"}'
        )

        with patch.object(settings, "OPENROUTER_API_KEY", "test-key"):
            with patch.object(settings, "OPENROUTER_CLASSIFY_MODEL", "deepseek/deepseek-v4-flash,openai/gpt-4o-mini"):
                caplog.set_level(logging.INFO)
                result = __import__("app.ai_analyzer", fromlist=["classify_gold_news_item"]).classify_gold_news_item(
                    "Gold rallies on weak dollar"
                )

        assert result["relevant_to_gold"] is True
        assert result["severity"] == "MEDIUM"
        call = mock_client.chat.completions.create.call_args
        assert call[1]["model"] == "deepseek/deepseek-v4-flash"
        assert call[1]["extra_body"] == {"reasoning": {"effort": "none"}}


# ---------------------------------------------------------------------------
# Empty-response retry (thinking models can exhaust max_tokens on reasoning)
# ---------------------------------------------------------------------------


def test_empty_model_response_retried_once_with_short_timeout(caplog):
    """Empty content -> one retry of the same model with a short timeout."""
    with patch("app.ai_analyzer.client") as mock_client:
        with patch("app.ai_analyzer.time.sleep"):
            mock_client.chat.completions.create.side_effect = [
                _make_mock_response(""),  # first attempt: empty content
                _make_mock_response('{"result": "ok"}'),  # retry: success
            ]

            with patch.object(settings, "OPENROUTER_API_KEY", "test-key"):
                with patch.object(settings, "OPENROUTER_TEXT_MODEL", "model-a,model-b"):
                    caplog.set_level(logging.WARNING)
                    result = _call_completion("system", "user", label="test-label")

        assert result == '{"result": "ok"}'
        assert mock_client.chat.completions.create.call_count == 2
        calls = mock_client.chat.completions.create.call_args_list
        assert calls[0][1]["model"] == "model-a"
        # First attempt keeps the client default timeout; the retry runs short.
        assert "timeout" not in calls[0][1]
        assert calls[1][1]["timeout"] == 15


def test_empty_model_response_after_retry_switches_to_next_model(caplog):
    """Two empty responses from model-a -> fall through to the next model."""
    with patch("app.ai_analyzer.client") as mock_client:
        with patch("app.ai_analyzer.time.sleep"):
            mock_client.chat.completions.create.side_effect = [
                _make_mock_response(""),  # model-a, attempt 1: empty
                _make_mock_response(""),  # model-a, retry: empty again
                _make_mock_response('{"result": "ok"}'),  # model-b: success
            ]

            with patch.object(settings, "OPENROUTER_API_KEY", "test-key"):
                with patch.object(settings, "OPENROUTER_TEXT_MODEL", "model-a,model-b"):
                    caplog.set_level(logging.WARNING)
                    result = _call_completion("system", "user", label="test-label")

        assert result == '{"result": "ok"}'
        calls = mock_client.chat.completions.create.call_args_list
        assert [c[1]["model"] for c in calls] == ["model-a", "model-a", "model-b"]
        assert "switching" in caplog.text.lower()


# ---------------------------------------------------------------------------
# Cyrillic guard for classify translations (project requires Russian headlines)
# ---------------------------------------------------------------------------


def test_looks_russian_detects_cyrillic():
    assert _looks_russian("Инфляция в еврозоне выросла до 2,9%") is True
    assert _looks_russian("CPI вырос") is True
    assert _looks_russian("Gold rallies on weak dollar") is False
    assert _looks_russian("") is False
    assert _looks_russian(None) is False


def test_classify_gold_news_item_retries_once_when_translation_not_russian(caplog):
    """Non-Cyrillic translated_title triggers one cheap re-classify."""
    english_json = (
        '{"relevant_to_gold": true, "severity": "HIGH", '
        '"translated_title": "Gold rallies on weak dollar"}'
    )
    russian_json = (
        '{"relevant_to_gold": true, "severity": "HIGH", '
        '"translated_title": "Золото дорожает на фоне слабого доллара"}'
    )

    with patch("app.ai_analyzer.client") as mock_client:
        mock_client.chat.completions.create.side_effect = [
            _make_mock_response(english_json),
            _make_mock_response(russian_json),
        ]

        with patch.object(settings, "OPENROUTER_API_KEY", "test-key"):
            with patch.object(settings, "OPENROUTER_CLASSIFY_MODEL", "deepseek/deepseek-v4-flash,openai/gpt-4o-mini"):
                caplog.set_level(logging.WARNING)
                result = __import__("app.ai_analyzer", fromlist=["classify_gold_news_item"]).classify_gold_news_item(
                    "Gold rallies on weak dollar"
                )

    assert result["translated_title"] == "Золото дорожает на фоне слабого доллара"
    assert mock_client.chat.completions.create.call_count == 2
    assert "not in Cyrillic" in caplog.text


def test_classify_gold_news_item_no_retry_when_translation_russian():
    """A Russian translation does NOT trigger an extra call."""
    russian_json = (
        '{"relevant_to_gold": true, "severity": "HIGH", '
        '"translated_title": "Золото дорожает"}'
    )

    with patch("app.ai_analyzer.client") as mock_client:
        mock_client.chat.completions.create.return_value = _make_mock_response(russian_json)

        with patch.object(settings, "OPENROUTER_API_KEY", "test-key"):
            with patch.object(settings, "OPENROUTER_CLASSIFY_MODEL", "deepseek/deepseek-v4-flash,openai/gpt-4o-mini"):
                result = __import__("app.ai_analyzer", fromlist=["classify_gold_news_item"]).classify_gold_news_item(
                    "Gold rallies on weak dollar"
                )

    assert result["translated_title"] == "Золото дорожает"
    mock_client.chat.completions.create.assert_called_once()


# ---------------------------------------------------------------------------
# Vision path: _call_vision_completion uses OPENROUTER_VISION_MODEL
# ---------------------------------------------------------------------------


def test_call_vision_completion_uses_vision_model():
    """_call_vision_completion should pick the model from OPENROUTER_VISION_MODEL."""
    with patch("app.ai_analyzer.client") as mock_client:
        mock_client.chat.completions.create.return_value = _make_mock_response('{"trend": "up"}')

        with patch.object(settings, "OPENROUTER_API_KEY", "test-key"):
            with patch.object(settings, "OPENROUTER_VISION_MODEL", "vision-model-a,vision-model-b"):
                result = _call_vision_completion("ZmFrZQ==", "image/jpeg", label="test-vision")

        assert result == '{"trend": "up"}'
        mock_client.chat.completions.create.assert_called_once()
        call = mock_client.chat.completions.create.call_args
        # Model comes from the VISION list, not the TEXT list.
        assert call[1]["model"] == "vision-model-a"
        # Payload actually carries the base64 image.
        user_content = call[1]["messages"][1]["content"]
        assert user_content[1]["type"] == "image_url"
        assert "data:image/jpeg;base64,ZmFrZQ==" in user_content[1]["image_url"]["url"]


if __name__ == "__main__":
    pytest.main([__file__, "-v"])