"""
Tests for Pydantic schemas in ai_schemas.py — validates that each model
accepts well-formed AI output and rejects malformed output with a
ValidationError.
"""

from typing import Any

import pytest
from pydantic import ValidationError

from app.ai_schemas import (
    AssetReport,
    ChartAnalysis,
    GoldNewsItem,
    NewsSignal,
    NewsSignalList,
    PatternSignature,
    PeriodReport,
    SimilarSituation,
    normalize_period_report_payload,
)


# ---------------------------------------------------------------------------
# Helper — call model_validate and return whether it raised ValidationError
# ---------------------------------------------------------------------------


def _assert_valid(model: type, data: dict[str, Any]) -> None:
    """Assert that *data* validates successfully against *model*."""
    instance = model.model_validate(data)
    assert instance is not None


def _assert_invalid(model: type, data: dict[str, Any]) -> None:
    """Assert that *data* raises ValidationError against *model*."""
    with pytest.raises(ValidationError):
        model.model_validate(data)


# ---------------------------------------------------------------------------
# NewsSignal / NewsSignalList
# ---------------------------------------------------------------------------


class TestNewsSignal:
    valid_signal = {
        "ticker": "XAUUSD",
        "direction": "UP",
        "confidence": 80,
        "reasoning": "Сильный бычий импульс на новостях.",
    }

    def test_valid_signal(self):
        s = NewsSignal.model_validate(self.valid_signal)
        assert s.ticker == "XAUUSD"
        assert s.direction == "UP"
        assert s.confidence == 80
        assert "бычий" in s.reasoning

    def test_empty_ticker_rejected(self):
        data = dict(self.valid_signal, ticker="")
        _assert_invalid(NewsSignal, data)

    def test_bad_direction_rejected(self):
        data = dict(self.valid_signal, direction="UPWARD")
        _assert_invalid(NewsSignal, data)

    def test_confidence_out_of_range_rejected(self):
        data = dict(self.valid_signal, confidence=150)
        _assert_invalid(NewsSignal, data)

    def test_negative_confidence_rejected(self):
        data = dict(self.valid_signal, confidence=-5)
        _assert_invalid(NewsSignal, data)

    def test_missing_ticker_rejected(self):
        data = {k: v for k, v in self.valid_signal.items() if k != "ticker"}
        _assert_invalid(NewsSignal, data)

    def test_extra_keys_rejected(self):
        data = dict(self.valid_signal, extra_field="should_not_pass")
        _assert_invalid(NewsSignal, data)

    def test_string_confidence_rejected(self):
        data = dict(self.valid_signal, confidence="eighty")
        _assert_invalid(NewsSignal, data)


class TestNewsSignalList:
    def test_empty_assets(self):
        lst = NewsSignalList.model_validate({"assets": []})
        assert lst.assets == []

    def test_missing_assets_defaults_empty(self):
        lst = NewsSignalList.model_validate({})
        assert lst.assets == []

    def test_one_signal(self):
        data = {
            "assets": [
                {
                    "ticker": "BTCUSD",
                    "direction": "DOWN",
                    "confidence": 65,
                    "reasoning": "resistencia clave.",
                }
            ]
        }
        lst = NewsSignalList.model_validate(data)
        assert len(lst.assets) == 1
        assert lst.assets[0].ticker == "BTCUSD"

    def test_invalid_signal_in_list_rejected(self):
        data = {"assets": [{"ticker": "", "direction": "UP", "confidence": 50, "reasoning": "..."}]}
        _assert_invalid(NewsSignalList, data)

    def test_extra_keys_on_wrapper_rejected(self):
        _assert_invalid(NewsSignalList, {"assets": [], "unexpected": True})


# ---------------------------------------------------------------------------
# AssetReport
# ---------------------------------------------------------------------------


class TestAssetReport:
    valid = {
        "direction": "UP",
        "confidence": 75,
        "news_summary": ["Пункт 1", "Пункт 2", "Пункт 3"],
        "reasoning": "Общий синтез новостей и технического анализа.",
        "recommendation": "BUY",
        "risk_level": "MEDIUM",
    }

    def test_valid(self):
        r = AssetReport.model_validate(self.valid)
        assert r.news_summary == ["Пункт 1", "Пункт 2", "Пункт 3"]

    def test_confidence_negative_rejected(self):
        _assert_invalid(AssetReport, dict(self.valid, confidence=-1))

    def test_confidence_above_100_rejected(self):
        _assert_invalid(AssetReport, dict(self.valid, confidence=101))

    def test_bad_recommendation_rejected(self):
        _assert_invalid(AssetReport, dict(self.valid, recommendation="HODL"))

    def test_bad_risk_level_rejected(self):
        _assert_invalid(AssetReport, dict(self.valid, risk_level="EXTREME"))

    def test_news_summary_too_short_rejected(self):
        _assert_invalid(AssetReport, dict(self.valid, news_summary=["Only one"]))

    def test_news_summary_too_long_rejected(self):
        _assert_invalid(AssetReport, dict(self.valid, news_summary=list("ABCDEFGHI")))

    def test_extra_keys_rejected(self):
        _assert_invalid(AssetReport, dict(self.valid, extra="no"))

    def test_missing_reasoning_rejected(self):
        data = {k: v for k, v in self.valid.items() if k != "reasoning"}
        _assert_invalid(AssetReport, data)


# ---------------------------------------------------------------------------
# PeriodReport
# ---------------------------------------------------------------------------


class TestPeriodReport:
    valid = {
        "main_reasons": ["Причина 1", "Причина 2", "Причина 3"],
        "positive_factors": ["Фактор 1"],
        "negative_factors": ["Фактор 2"],
        "general_analysis": "Общий анализ ситуации за период.",
        "sentiment": "BULLISH",
    }

    def test_valid(self):
        r = PeriodReport.model_validate(self.valid)
        assert r.sentiment == "BULLISH"

    def test_bad_sentiment_rejected(self):
        _assert_invalid(PeriodReport, dict(self.valid, sentiment="EXTREME"))

    def test_main_reasons_minimum_is_one(self):
        # Lowered from 3: remove_unsupported_sentences no longer pads with
        # meta-statements, so the schema must accept whatever survives review.
        r = PeriodReport.model_validate(dict(self.valid, main_reasons=["Только одно"]))
        assert r.main_reasons == ["Только одно"]

    def test_main_reasons_empty_rejected(self):
        _assert_invalid(PeriodReport, dict(self.valid, main_reasons=[]))

    def test_main_reasons_too_long_rejected(self):
        _assert_invalid(PeriodReport, dict(self.valid, main_reasons=list("ABCDEF")))

    def test_extra_keys_rejected(self):
        _assert_invalid(PeriodReport, dict(self.valid, extra_key=1))

    def test_missing_general_analysis_rejected(self):
        data = {k: v for k, v in self.valid.items() if k != "general_analysis"}
        _assert_invalid(PeriodReport, data)


# ---------------------------------------------------------------------------
# ChartAnalysis
# ---------------------------------------------------------------------------


class TestChartAnalysis:
    valid = {
        "trend": "Восходящий тренд.",
        "market_structure": "BOS вверх.",
        "liquidity": "Ликвидность выше.",
        "order_blocks": "Бычий OB на 2630.",
        "fair_value_gaps": "FVG не заполнен.",
        "entry_idea": "Откат к зоне.",
        "stop_loss": "Ниже 2620.",
        "take_profit": "Цель 2700.",
        "risk": "Средний.",
    }

    def test_valid(self):
        r = ChartAnalysis.model_validate(self.valid)
        assert r.trend == "Восходящий тренд."

    def test_missing_field_rejected(self):
        data = {k: v for k, v in self.valid.items() if k != "risk"}
        _assert_invalid(ChartAnalysis, data)

    def test_extra_keys_rejected(self):
        _assert_invalid(ChartAnalysis, dict(self.valid, extra="no"))

    def test_null_value_rejected(self):
        data = dict(self.valid, trend=None)
        _assert_invalid(ChartAnalysis, data)

    def test_not_defined_is_still_a_valid_string(self):
        data = dict(self.valid, entry_idea="не определено")
        r = ChartAnalysis.model_validate(data)
        assert r.entry_idea == "не определено"


# ---------------------------------------------------------------------------
# PatternSignature
# ---------------------------------------------------------------------------

# Note: tags are NOT validated against PATTERN_TAGS here — that happens
# downstream in _normalize_pattern_tags(). The model only checks that
# tags is a list[str] and summary is a str.


class TestPatternSignature:
    valid = {"tags": ["impulse_move", "liquidity_sweep"], "summary": "Импульс с заметанием ликвидности."}

    def test_valid(self):
        r = PatternSignature.model_validate(self.valid)
        assert "impulse_move" in r.tags

    def test_empty_tags(self):
        r = PatternSignature.model_validate({"tags": [], "summary": "nothing."})
        assert r.tags == []

    def test_missing_tags_rejected(self):
        _assert_invalid(PatternSignature, {"summary": "some text"})

    def test_missing_summary_rejected(self):
        _assert_invalid(PatternSignature, {"tags": ["other"]})

    def test_extra_keys_rejected(self):
        _assert_invalid(PatternSignature, dict(self.valid, extra_field="x"))

    def test_tags_wrong_type_rejected(self):
        _assert_invalid(PatternSignature, {"tags": "not a list", "summary": "x"})


# ---------------------------------------------------------------------------
# GoldNewsItem
# ---------------------------------------------------------------------------


class TestGoldNewsItem:
    valid = {"relevant_to_gold": True, "severity": "CRITICAL", "translated_title": "Рост цен на нефть."}

    def test_valid(self):
        r = GoldNewsItem.model_validate(self.valid)
        assert r.relevant_to_gold is True
        assert r.severity == "CRITICAL"

    def test_not_relevant(self):
        r = GoldNewsItem.model_validate({
            "relevant_to_gold": False,
            "severity": "HIGH",
            "translated_title": None,
        })
        assert r.relevant_to_gold is False
        assert r.translated_title is None

    def test_bad_severity_rejected(self):
        _assert_invalid(GoldNewsItem, dict(self.valid, severity="LOW"))

    def test_non_bool_relevant_rejected(self):
        # list/dict can never be coerced to bool by Pydantic v2
        _assert_invalid(GoldNewsItem, dict(self.valid, relevant_to_gold=[1, 2, 3]))

    def test_extra_keys_rejected(self):
        _assert_invalid(GoldNewsItem, dict(self.valid, extra=True))


# ---------------------------------------------------------------------------
# SimilarSituation
# ---------------------------------------------------------------------------


class TestSimilarSituation:
    valid = {"id": 42, "similarity_reason": "Похожий паттерн BOS и заметание ликвидности."}

    def test_valid(self):
        r = SimilarSituation.model_validate(self.valid)
        assert r.id == 42
        assert "BOS" in r.similarity_reason

    def test_string_id_rejected(self):
        _assert_invalid(SimilarSituation, {"id": "forty-two", "similarity_reason": "x"})

    def test_missing_reason_rejected(self):
        _assert_invalid(SimilarSituation, {"id": 1})

    def test_extra_keys_rejected(self):
        _assert_invalid(SimilarSituation, dict(self.valid, extra="no"))


# ---------------------------------------------------------------------------
# normalize_period_report_payload — enum typo tolerance
# ---------------------------------------------------------------------------


class TestNormalizePeriodReportPayload:
    def test_horizon_typo_corrected(self):
        raw = {"factors": [{"text": "x", "horizon": "tend_confimation"}]}
        result = normalize_period_report_payload(raw)
        assert result["factors"][0]["horizon"] == "trend_confirmation"

    def test_horizon_unrecognizable_falls_back_to_none(self):
        raw = {"factors": [{"text": "x", "horizon": "completely_made_up_value"}]}
        result = normalize_period_report_payload(raw)
        assert result["factors"][0]["horizon"] is None

    def test_horizon_absent_key_left_untouched(self):
        raw = {"factors": [{"text": "x"}]}
        result = normalize_period_report_payload(raw)
        assert "horizon" not in result["factors"][0]

    def test_reaction_type_and_polarity_typos_corrected(self):
        raw = {"factors": [{"text": "x", "reaction_type": "consistant", "polarity": "positiv"}]}
        result = normalize_period_report_payload(raw)
        assert result["factors"][0]["reaction_type"] == "consistent"
        assert result["factors"][0]["polarity"] == "positive"

    def test_sentiment_typo_corrected(self):
        raw = {"sentiment": "bullish "}
        result = normalize_period_report_payload(raw)
        assert result["sentiment"] == "BULLISH"

    def test_sentiment_missing_inferred_from_factor_polarity(self):
        raw = {"factors": [{"text": "a", "polarity": "negative"}, {"text": "b", "polarity": "negative"},
                            {"text": "c", "polarity": "positive"}]}
        result = normalize_period_report_payload(raw)
        assert result["sentiment"] == "BEARISH"

    def test_sentiment_missing_inferred_from_technical_change(self):
        raw = {"factors": []}
        result = normalize_period_report_payload(raw, technical={"change_pct": 1.5})
        assert result["sentiment"] == "BULLISH"

    def test_sentiment_missing_no_signal_defaults_neutral(self):
        raw = {"factors": []}
        result = normalize_period_report_payload(raw, technical={"change_pct": 0.01})
        assert result["sentiment"] == "NEUTRAL"

    def test_sentiment_vs_technical_typo_corrected(self):
        raw = {"sentiment": "NEUTRAL", "sentiment_vs_technical": "alined"}
        result = normalize_period_report_payload(raw)
        assert result["sentiment_vs_technical"] == "ALIGNED"

    def test_sentiment_vs_technical_missing_defaults_unknown(self):
        raw = {"sentiment": "NEUTRAL"}
        result = normalize_period_report_payload(raw)
        assert result["sentiment_vs_technical"] == "UNKNOWN"

    def test_missing_list_and_text_fields_defaulted_so_validation_proceeds(self):
        raw = {"sentiment": "NEUTRAL"}
        result = normalize_period_report_payload(raw)
        assert result["main_reasons"] == []
        assert result["positive_factors"] == []
        assert result["negative_factors"] == []
        assert result["general_analysis"] == ""

    def test_normalized_payload_then_validates_successfully(self):
        raw = {
            "main_reasons": ["Единственная причина."],
            "sentiment": "bullish",
            "factors": [{"text": "DXY укрепился.", "news_ids": [1], "horizon": "tend_confimation",
                         "reaction_type": "consistant", "polarity": "positiv"}],
        }
        normalized = normalize_period_report_payload(raw, technical={"change_pct": 0.5})
        report = PeriodReport.model_validate(normalized)
        assert report.sentiment == "BULLISH"
        assert report.factors[0].horizon == "trend_confirmation"


if __name__ == "__main__":
    pytest.main([__file__, "-v"])
