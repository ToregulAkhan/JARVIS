"""
Pydantic schemas for AI response validation in JARVIS.

Each model corresponds to the JSON shape that a public function in
app/ai_analyzer.py expects from the LLM.  All models forbid extra
keys (ConfigDict(extra="forbid")) so that unexpected fields from the
AI are caught and logged rather than silently ignored or passed
through to handlers.
"""

from __future__ import annotations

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

class PeriodReport(BaseModel):
    model_config = ConfigDict(extra="forbid")

    main_reasons: list[str] = Field(min_length=3, max_length=5)
    positive_factors: list[str]
    negative_factors: list[str]
    general_analysis: str
    sentiment: Literal["BULLISH", "BEARISH", "NEUTRAL"]
    # Explicit structured field for "news narrative vs actual price action".
    # Previously this was only a free-text ask inside general_analysis ("how the
    # technical picture confirms or contradicts"), so the model could bury the
    # single most useful signal (narrative vs fact divergence) in a paragraph
    # instead of surfacing it. "UNKNOWN" covers periods where no technical
    # snapshot was available to compare against.
    sentiment_vs_technical: Literal["ALIGNED", "DIVERGING", "UNKNOWN"] = "UNKNOWN"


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
