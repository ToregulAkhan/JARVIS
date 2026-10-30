"""app/calendar_crowd_sentiment.py: "Толпа ждёт" — forward-looking crowd
sentiment for upcoming events, built from already-fetched RSS headlines."""
from __future__ import annotations

from unittest.mock import Mock

from app import calendar_crowd_sentiment as ccs


def _news(*titles):
    return [{"title": t} for t in titles]


# ---------------------------------------------------------------------------
# gather_crowd_materials
# ---------------------------------------------------------------------------

def test_gather_materials_requires_preview_language():
    news = _news(
        "US Core CPI m/m rose 0.4% last month",  # past-tense report, not a preview
        "Preview: what to expect from US Core CPI m/m this week",
    )
    materials = ccs.gather_crowd_materials("Core CPI m/m", "USD", news)
    assert len(materials) == 1
    assert "Preview" in materials[0]["title"]


def test_gather_materials_fed_event_also_matches_fed_specific_words_without_preview_language():
    news = _news(
        "Powell set to signal a December rate cut",  # no "preview/expect" word, but Fed-specific
        "Random unrelated headline about soccer",
    )
    materials = ccs.gather_crowd_materials("Federal Funds Rate", "USD", news)
    assert len(materials) == 1
    assert "Powell" in materials[0]["title"]


def test_gather_materials_non_fed_event_does_not_get_fed_word_bonus():
    news = _news("Fed officials cut their own travel budget")  # "fed"+"cut" but not a preview
    materials = ccs.gather_crowd_materials("Core CPI m/m", "USD", news)
    assert materials == []


def test_gather_materials_still_applies_country_and_core_guards():
    news = _news(
        "Canada preview: what to expect from Canadian GDP",  # wrong country
        "Preview: US PCE m/m expected to stay flat",  # wrong metric (PCE not CPI), no "core"
    )
    materials = ccs.gather_crowd_materials("Core CPI m/m", "USD", news)
    assert materials == []


# ---------------------------------------------------------------------------
# ai_crowd_sentiment
# ---------------------------------------------------------------------------

def test_ai_not_called_with_fewer_than_two_materials():
    fake = Mock(side_effect=AssertionError("must not call AI with <2 materials"))
    import app.ai_analyzer as ai_analyzer
    original = ai_analyzer._call_completion
    ai_analyzer._call_completion = fake
    try:
        assert ccs.ai_crowd_sentiment("Core CPI m/m", _news("one preview headline")) is None
    finally:
        ai_analyzer._call_completion = original
    fake.assert_not_called()


def test_ai_crowd_sentiment_happy_path(monkeypatch):
    monkeypatch.setattr(
        "app.ai_analyzer._call_completion",
        lambda *a, **k: '{"gold_direction": "DOWN", "reason": "ястребиный тон ФРС", "agree_count": 5}',
    )
    materials = _news("a", "b", "c", "d", "e", "f")
    result = ccs.ai_crowd_sentiment("Federal Funds Rate", materials)
    assert result == {"gold_direction": "DOWN", "reason": "ястребиный тон ФРС", "materials_count": 6, "agree_count": 5}


def test_reason_longer_than_six_words_is_truncated(monkeypatch):
    long_reason = "один два три четыре пять шесть семь восемь"
    monkeypatch.setattr(
        "app.ai_analyzer._call_completion",
        lambda *a, **k: f'{{"gold_direction": "UP", "reason": "{long_reason}", "agree_count": 2}}',
    )
    result = ccs.ai_crowd_sentiment("Core PCE Price Index m/m", _news("a", "b"))
    assert result["reason"] == "один два три четыре пять шесть"


def test_materials_count_is_code_counted_not_echoed_by_ai(monkeypatch):
    """Even if the model claims a different count, ours (len(materials)) wins."""
    monkeypatch.setattr(
        "app.ai_analyzer._call_completion",
        lambda *a, **k: '{"gold_direction": "UP", "reason": "слабый рынок труда", "agree_count": 3}',
    )
    result = ccs.ai_crowd_sentiment("Non-Farm Payrolls", _news("a", "b", "c", "d", "e"))
    assert result["materials_count"] == 5


def test_agree_count_clamped_to_materials_count(monkeypatch):
    monkeypatch.setattr(
        "app.ai_analyzer._call_completion",
        lambda *a, **k: '{"gold_direction": "UP", "reason": "x", "agree_count": 999}',
    )
    result = ccs.ai_crowd_sentiment("NFP", _news("a", "b"))
    assert result["agree_count"] == 2


def test_invalid_direction_returns_none(monkeypatch):
    monkeypatch.setattr(
        "app.ai_analyzer._call_completion",
        lambda *a, **k: '{"gold_direction": "SIDEWAYS", "reason": "x", "agree_count": 1}',
    )
    assert ccs.ai_crowd_sentiment("NFP", _news("a", "b")) is None


def test_malformed_json_returns_none(monkeypatch):
    monkeypatch.setattr("app.ai_analyzer._call_completion", lambda *a, **k: "not json at all")
    assert ccs.ai_crowd_sentiment("NFP", _news("a", "b")) is None


def test_missing_fields_returns_none(monkeypatch):
    monkeypatch.setattr("app.ai_analyzer._call_completion", lambda *a, **k: '{"gold_direction": "UP"}')
    assert ccs.ai_crowd_sentiment("NFP", _news("a", "b")) is None


def test_empty_reply_returns_none(monkeypatch):
    monkeypatch.setattr("app.ai_analyzer._call_completion", lambda *a, **k: None)
    assert ccs.ai_crowd_sentiment("NFP", _news("a", "b")) is None


# ---------------------------------------------------------------------------
# format_crowd_line_ru
# ---------------------------------------------------------------------------

def test_format_crowd_line_down():
    # 5/6 ≈ 0.83 >= 0.8 -> also gets the "· всё в цене?" marker (see the
    # dedicated priced-in tests below for the threshold itself).
    result = {"gold_direction": "DOWN", "reason": "ястребиный тон ФРС", "materials_count": 6, "agree_count": 5}
    assert ccs.format_crowd_line_ru(result) == "🗣 Толпа ждёт: золото 🔴↓ — ястребиный тон ФРС (5 из 6) · всё в цене?"


def test_format_crowd_line_up():
    result = {"gold_direction": "UP", "reason": "слабый рынок труда", "materials_count": 5, "agree_count": 3}
    assert ccs.format_crowd_line_ru(result) == "🗣 Толпа ждёт: золото 🟢↑ — слабый рынок труда (3 из 5)"


def test_format_crowd_line_mixed_has_no_reason_or_counts():
    result = {"gold_direction": "MIXED", "reason": "x", "materials_count": 4, "agree_count": 2}
    assert ccs.format_crowd_line_ru(result) == "🗣 Толпа ждёт: ⚪ мнения разделились"


def test_format_crowd_line_none_returns_none():
    assert ccs.format_crowd_line_ru(None) is None


def test_format_crowd_line_shows_priced_in_marker_at_80_percent_or_more():
    result = {"gold_direction": "DOWN", "reason": "ястребиный тон ФРС", "materials_count": 5, "agree_count": 4}
    assert ccs.format_crowd_line_ru(result).endswith("· всё в цене?")


def test_format_crowd_line_no_priced_in_marker_below_80_percent():
    result = {"gold_direction": "DOWN", "reason": "ястребиный тон ФРС", "materials_count": 5, "agree_count": 3}
    assert "всё в цене" not in ccs.format_crowd_line_ru(result)
