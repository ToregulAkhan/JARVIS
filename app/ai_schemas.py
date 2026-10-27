"""
Pydantic schemas for AI response validation in JARVIS.

Each model corresponds to the JSON shape that a public function in
app/ai_analyzer.py expects from the LLM.  All models forbid extra
keys (ConfigDict(extra="forbid")) so that unexpected fields from the
AI are caught and logged rather than silently ignored or passed
through to handlers.
"""

from __future__ import annotations

import difflib
import re
from typing import Literal, Optional

from pydantic import BaseModel, ConfigDict, Field


# ---------------------------------------------------------------------------
# Per-headline signal (analyze_news)
# ---------------------------------------------------------------------------

class NewsSignal(BaseModel):
    model_config = ConfigDict(extra="forbid")

    ticker: str = Field(min_length=1)
    direction: Literal["UP", "DOWN", "NEUTRAL"]
    confidence: int = Field(ge=0, le=100)
    reasoning: str


class NewsSignalList(BaseModel):
    model_config = ConfigDict(extra="forbid")

    assets: list[NewsSignal] = []


# ---------------------------------------------------------------------------
# Whole-picture synthesis (synthesize_asset_report)
# ---------------------------------------------------------------------------

class AssetReport(BaseModel):
    model_config = ConfigDict(extra="forbid")

    direction: Literal["UP", "DOWN", "NEUTRAL"]
    confidence: int = Field(ge=0, le=100)
    news_summary: list[str] = Field(min_length=3, max_length=8)
    reasoning: str
    recommendation: Literal["BUY", "SELL", "HOLD"]
    risk_level: Literal["LOW", "MEDIUM", "HIGH"]


# ---------------------------------------------------------------------------
# Period-based news report (synthesize_news_period_report)
# ---------------------------------------------------------------------------

class PeriodFactor(BaseModel):
    model_config = ConfigDict(extra="forbid")

    text: str
    news_ids: list[int] = Field(default_factory=list)
    polarity: Literal["positive", "negative", "neutral"] = "neutral"
    reaction_type: Literal["consistent", "amplified", "dampened", "inverse", "neutral", "unknown"] = "unknown"
    horizon: Optional[Literal["regime_change", "trend_confirmation", "isolated", "contrary"]] = None


class PeriodReport(BaseModel):
    model_config = ConfigDict(extra="forbid")

    main_reasons: list[str] = Field(min_length=1, max_length=5)
    positive_factors: list[str]
    negative_factors: list[str]
    general_analysis: str
    sentiment: Literal["BULLISH", "BEARISH", "NEUTRAL"]
    factors: list[PeriodFactor] = Field(default_factory=list)
    # Explicit structured field for "news narrative vs actual price action".
    # Previously this was only a free-text ask inside general_analysis ("how the
    # technical picture confirms or contradicts"), so the model could bury the
    # single most useful signal (narrative vs fact divergence) in a paragraph
    # instead of surfacing it. "UNKNOWN" covers periods where no technical
    # snapshot was available to compare against.
    sentiment_vs_technical: Literal["ALIGNED", "DIVERGING", "UNKNOWN"] = "UNKNOWN"


_SENTIMENT_CHOICES = ("BULLISH", "BEARISH", "NEUTRAL")
_SENTIMENT_VS_TECHNICAL_CHOICES = ("ALIGNED", "DIVERGING", "UNKNOWN")
_HORIZON_CHOICES = ("regime_change", "trend_confirmation", "isolated", "contrary")
_REACTION_TYPE_CHOICES = ("consistent", "amplified", "dampened", "inverse", "neutral", "unknown")
_POLARITY_CHOICES = ("positive", "negative", "neutral")


def _normalize_key(value) -> str:
    return re.sub(r"[\s_-]+", "", str(value).strip().lower())


def _closest_choice(value, choices, cutoff: float = 0.8) -> str | None:
    """Exact match (case/space/dash-insensitive) first, then the nearest
    choice by difflib similarity — a typo like "tend_confimation" for
    "trend_confirmation" should not throw away an otherwise-good report."""
    if not isinstance(value, str) or not value.strip():
        return None
    key = _normalize_key(value)
    lookup = {_normalize_key(c): c for c in choices}
    if key in lookup:
        return lookup[key]
    match = difflib.get_close_matches(key, list(lookup.keys()), n=1, cutoff=cutoff)
    return lookup[match[0]] if match else None


def _infer_sentiment(technical: dict | None, factors: list[dict]) -> str:
    bullish = sum(1 for f in factors if f.get("polarity") == "positive")
    bearish = sum(1 for f in factors if f.get("polarity") == "negative")
    if bullish > bearish:
        return "BULLISH"
    if bearish > bullish:
        return "BEARISH"
    change = (technical or {}).get("change_pct")
    if isinstance(change, (int, float)):
        if change > 0.1:
            return "BULLISH"
        if change < -0.1:
            return "BEARISH"
    return "NEUTRAL"


def normalize_period_report_payload(raw_data, *, technical: dict | None = None):
    """Tolerate near-miss typos in AI-generated enum fields instead of
    discarding an otherwise-good report over one literal_error. Unmatched or
    missing enum values fall back to a safe default (horizon stays None —
    "not from AI" — everything else gets a concrete value) rather than
    raising; PeriodReport.model_validate still enforces the final shape.
    """
    if not isinstance(raw_data, dict):
        return raw_data
    raw_data = dict(raw_data)

    raw_factors = raw_data.get("factors")
    factors = [dict(f) for f in raw_factors if isinstance(f, dict)] if isinstance(raw_factors, list) else []
    for factor in factors:
        if "horizon" in factor:
            factor["horizon"] = _closest_choice(factor.get("horizon"), _HORIZON_CHOICES)
        if "reaction_type" in factor:
            factor["reaction_type"] = _closest_choice(factor.get("reaction_type"), _REACTION_TYPE_CHOICES) or "unknown"
        if "polarity" in factor:
            factor["polarity"] = _closest_choice(factor.get("polarity"), _POLARITY_CHOICES) or "neutral"
    raw_data["factors"] = factors

    raw_data["sentiment"] = _closest_choice(raw_data.get("sentiment"), _SENTIMENT_CHOICES) \
        or _infer_sentiment(technical, factors)
    raw_data["sentiment_vs_technical"] = _closest_choice(
        raw_data.get("sentiment_vs_technical"), _SENTIMENT_VS_TECHNICAL_CHOICES) or "UNKNOWN"

    raw_data.setdefault("main_reasons", [])
    raw_data.setdefault("positive_factors", [])
    raw_data.setdefault("negative_factors", [])
    raw_data.setdefault("general_analysis", "")
    return raw_data


class EditorReport(BaseModel):
    """Output of the cheap post-synthesis editor pass (see
    ai_analyzer._apply_editor_pass): reorganizes main_reasons/positive_factors/
    negative_factors only — moves misplaced polarity, merges duplicate
    drivers, drops retrospective filler. Never introduces new text fields;
    factors/general_analysis/sentiment are untouched by the editor."""
    model_config = ConfigDict(extra="forbid")

    main_reasons: list[str] = Field(default_factory=list)
    positive_factors: list[str] = Field(default_factory=list)
    negative_factors: list[str] = Field(default_factory=list)


# ---------------------------------------------------------------------------
# Chart screenshot analysis (analyze_chart_screenshot)
# ---------------------------------------------------------------------------

class ChartAnalysis(BaseModel):
    model_config = ConfigDict(extra="forbid")

    trend: str
    market_structure: str
    liquidity: str
    order_blocks: str
    fair_value_gaps: str
    entry_idea: str
    stop_loss: str
    take_profit: str
    risk: str


# ---------------------------------------------------------------------------
# Market-history pattern signature (extract_pattern_signature)
# ---------------------------------------------------------------------------
# tags are re-validated downstream by _normalize_pattern_tags() against
# PATTERN_TAGS — keep this as plain List[str] intentionally.

class PatternSignature(BaseModel):
    model_config = ConfigDict(extra="forbid")

    tags: list[str]
    summary: str
    direction: Literal["BUY", "SELL"] | None = None


# ---------------------------------------------------------------------------
# Gold news relevance + severity (analyze_chart_screenshot)
# ---------------------------------------------------------------------------

class GoldNewsItem(BaseModel):
    model_config = ConfigDict(extra="forbid")

    relevant_to_gold: bool
    severity: Literal["CRITICAL", "HIGH"]
    translated_title: Optional[str] = None


# ---------------------------------------------------------------------------
# Ranked similar-market-situation (rank_similar_market_situations)
# ---------------------------------------------------------------------------

class SimilarSituation(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: int
    similarity_reason: str
