"""
AI news analysis via OpenRouter — asset-aware.

Two entry points:
- analyze_news(title, asset)            -> per-headline signal extraction (unchanged behavior)
- synthesize_asset_report(asset, ...)   -> combines several already-analyzed
                                            headlines + technicals into ONE
                                            professional-analyst report

Both share the same low-level retry/backoff call (`_call_completion`) so the
retry policy, error handling, and logging live in exactly one place.

Return conventions (unchanged):
- list[dict] / dict — successful response
- None — API/network failure (caller must NOT mark news as processed)
"""

from __future__ import annotations

import json
import logging
import os
import re
import time
from typing import Any

import requests
from openai import OpenAI

from app.assets import get_asset, normalize_ticker
from app.config import settings

logger = logging.getLogger(__name__)

client = OpenAI(
    api_key=settings.OPENROUTER_API_KEY or "missing",
    base_url="https://openrouter.ai/api/v1",
    timeout=settings.OPENROUTER_TIMEOUT_SECONDS,
)

_RETRYABLE_MARKERS = ("429", "500", "502", "503", "504", "timeout", "timed out")
_DEFAULT_FREE_MODELS = [
    "openai/gpt-4o-mini",
    "meta-llama/llama-3.1-8b-instruct:free",
    "google/gemini-2.0-flash-exp:free",
    "mistralai/mistral-7b-instruct:free",
]


def _get_model_candidates() -> list[str]:
    configured = [m.strip() for m in (settings.OPENROUTER_MODEL or "").split(",") if m.strip()]
    if configured:
        return configured
    if settings.OPENROUTER_MODELS:
        return settings.OPENROUTER_MODELS
    return _DEFAULT_FREE_MODELS


def _is_retryable(error: Exception) -> bool:
    text = str(error).lower()
    return any(marker in text for marker in _RETRYABLE_MARKERS)


def _call_completion(system_prompt: str, user_content: str, *, label: str) -> str | None:
    """Single point of contact with the OpenRouter completion endpoint."""
    if not settings.OPENROUTER_API_KEY:
        logger.error("OPENROUTER_API_KEY is missing")
        return None

    last_error: Exception | None = None
    models = _get_model_candidates()

    for model_index, model_name in enumerate(models):
        for attempt in range(1, settings.OPENROUTER_MAX_RETRIES + 1):
            try:
                response = client.chat.completions.create(
                    model=model_name,
                    temperature=0.2,
                    messages=[
                        {"role": "system", "content": system_prompt},
                        {"role": "user", "content": user_content},
                    ],
                )

                content = response.choices[0].message.content
                if not content:
                    raise ValueError("Empty model response")

                text = content.strip().replace("```json", "").replace("```", "").strip()
                logger.info(f"AI request succeeded using model {model_name} for {label}")
                return text

            except Exception as e:
                last_error = e
                if attempt < settings.OPENROUTER_MAX_RETRIES and _is_retryable(e):
                    wait = min(2 ** (attempt - 1), 8)
                    logger.warning(
                        f"Transient AI error ({attempt}/{settings.OPENROUTER_MAX_RETRIES}) "
                        f"for {label} via {model_name}: {e}. Retry in {wait}s."
                    )
                    time.sleep(wait)
                    continue

                logger.warning(f"AI failed for {label} via {model_name}: {e}")
                if model_index < len(models) - 1:
                    logger.info(f"Falling back to next model for {label}")
                    break
                return None

    logger.error(f"AI failed after all retries for {label}: {last_error}")
    return None


def _looks_like_english_text(value: str | None) -> bool:
    if not value:
        return False
    text = str(value).strip()
    if not text:
        return False
    has_latin = bool(re.search(r"[A-Za-z]", text))
    has_cyrillic = bool(re.search(r"[А-Яа-яЁё]", text))
    if not has_latin:
        return False
    if has_cyrillic:
        return False
    return True


def _contains_english_explanatory_text(payload: Any) -> bool:
    if isinstance(payload, dict):
        if _looks_like_english_text(payload.get("reasoning")):
            return True
        if _looks_like_english_text(payload.get("recommendation")):
            return True
        if _looks_like_english_text(payload.get("news_summary")):
            return True
        if isinstance(payload.get("assets"), list):
            return any(_contains_english_explanatory_text(item) for item in payload["assets"])
        return False

    if isinstance(payload, list):
        return any(_contains_english_explanatory_text(item) for item in payload)

    return False


def _build_russian_regeneration_prompt(asset: str, payload: Any) -> str:
    ticker = normalize_ticker(asset)
    return (
        f"You are correcting a previous AI response for {ticker}. "
        "Rewrite only the explanatory text values in fluent Russian while preserving "
        "the exact JSON shape, field names, ticker symbols, technical indicator names, "
        "and English keyword values such as UP, DOWN, NEUTRAL, BUY, SELL, HOLD, HIGH, MEDIUM, LOW. "
        "Do not translate the JSON keys or ticker symbols. Return only valid JSON.\n\n"
        f"Previous payload:\n{json.dumps(payload, ensure_ascii=False)}"
    )


def _ensure_russian_explanations(asset: str, payload: Any, *, label: str) -> Any:
    if not _contains_english_explanatory_text(payload):
        return payload

    regenerated_text = _call_completion(
        _build_russian_regeneration_prompt(asset, payload),
        json.dumps(payload, ensure_ascii=False),
        label=f"russian-regeneration / {label}",
    )
    if regenerated_text is None:
        return payload

    try:
        regenerated = json.loads(regenerated_text)
    except json.JSONDecodeError:
        logger.warning(f"Regeneration response was not valid JSON for {label}")
        return payload

    if _contains_english_explanatory_text(regenerated):
        logger.warning(f"Regenerated response still contained English explanation text for {label}")
        return payload

    return regenerated


# ---------------------------------------------------------------------------
# Per-headline signal extraction (unchanged behavior)
# ---------------------------------------------------------------------------


def _build_system_prompt(asset: str) -> str:
    ticker = normalize_ticker(asset)
    cfg = get_asset(ticker)
    display = cfg["name"] if cfg else ticker

    return f"""You are a professional financial analyst.

Analyze the news headline.

Find impact ONLY on {display} ({ticker}).

If the news does NOT affect {ticker}, return:

{{
  "assets": []
}}

If it does affect {ticker}, return:

{{
  "assets":[
    {{
      "ticker":"{ticker}",
      "direction":"UP",
      "confidence":80,
      "reasoning":"Краткое объяснение на русском языке."
    }}
  ]
}}

direction must be one of: UP, DOWN, NEUTRAL.
confidence is 0-100.

Important:
- Always write the explanation text in fluent Russian.
- Keep all JSON field names, ticker symbols, and English keyword values exactly as shown above.
- Do not translate ticker symbols, technical indicators, or JSON keys.
- If the response would otherwise be in English, regenerate it in Russian before returning.

Return ONLY JSON.
No ```json and no other text."""


def analyze_news(title: str, asset: str) -> list[dict] | None:
    """
    Analyze a single headline for one asset.

    Success -> list of asset dicts (possibly empty).
    Failure -> None (caller must NOT mark news as processed).
    """
    ticker = normalize_ticker(asset)
    if not get_asset(ticker):
        logger.error(f"Unknown asset for AI analysis: {asset}")
        return []

    if not settings.OPENROUTER_API_KEY:
        logger.error("OPENROUTER_API_KEY is missing")
        return None

    system_prompt = _build_system_prompt(ticker)
    text = _call_completion(system_prompt, title, label=f"'{title}' / {ticker}")

    if text is None:
        return None

    try:
        data = json.loads(text)
    except json.JSONDecodeError as e:
        logger.error(f"Invalid JSON from AI for '{title}' / {ticker}: {e}")
        return []

    data = _ensure_russian_explanations(ticker, data, label=f"'{title}' / {ticker}")

    assets = data.get("assets", [])
    if not isinstance(assets, list):
        logger.warning(f"AI returned non-list assets for '{title}' / {ticker}: {assets!r}")
        return []

    logger.info(f"[PARSED {ticker}] {title!r} -> {len(assets)} signal(s)")
    return assets


# ---------------------------------------------------------------------------
# Whole-picture synthesis — combines several already-analyzed headlines
# (+ optional technicals) into one cohesive analyst report
# ---------------------------------------------------------------------------


def _build_synthesis_prompt(asset: str) -> str:
    ticker = normalize_ticker(asset)
    cfg = get_asset(ticker)
    display = cfg["name"] if cfg else ticker

    return f"""You are a professional financial analyst preparing a single market
report for {display} ({ticker}).

You will receive JSON with:
- "news_items": a list of news headlines that have ALREADY been individually
  analyzed, each with its own AI-assessed direction, confidence, and short
  reasoning.
- "technical": an optional technical snapshot (last price, % change, daily
  RSI, SMA20/SMA50, trend).

Write ONE cohesive report that synthesizes ALL of this into the voice of a
professional analyst. Do not just restate each news item one by one —
weigh them together, note where they agree or conflict, and factor in the
technical picture if present.

Return ONLY JSON, no ```json fences, no other text, in exactly this shape:

{{
  "direction": "UP" | "DOWN" | "NEUTRAL",
  "confidence": 0-100,
  "news_summary": ["bullet point 1", "bullet point 2", "..."],
  "reasoning": "2-5 sentence professional synthesis combining the news and technicals",
  "recommendation": "BUY" | "SELL" | "HOLD",
  "risk_level": "LOW" | "MEDIUM" | "HIGH"
}}

Rules:
- All explanatory text inside the JSON values must be written in fluent Russian.
- Keep all JSON field names, ticker symbols, technical indicator names, and English keyword values exactly as shown above.
- Do not translate ticker symbols, technical indicators, or JSON keys.
- If the response would otherwise be in English, regenerate it in Russian before returning.
- news_summary must contain between 3 and 8 bullet points — only the most
  market-relevant items, written concisely in your own words, not copied
  headlines.
- direction, confidence and recommendation must be internally consistent
  with each other and with the overall weight of evidence.
- risk_level should reflect signal agreement/disagreement and market
  conditions, not direction alone (e.g. sharply conflicting signals or an
  overbought/oversold RSI should push risk toward MEDIUM/HIGH)."""


def synthesize_asset_report(
    asset: str,
    news_items: list[dict],
    technical: dict | None,
) -> dict | None:
    """
    One additional AI call that turns several already-analyzed headlines
    (+ optional technical snapshot) into a single structured report.

    `news_items`: [{"title": ..., "direction": ..., "confidence": ..., "reasoning": ...}, ...]

    Success -> dict matching the schema in _build_synthesis_prompt.
    Failure -> None (caller should fall back to a non-AI aggregation so the
    user still gets a report).
    """
    ticker = normalize_ticker(asset)
    system_prompt = _build_synthesis_prompt(ticker)

    payload = {
        "asset": ticker,
        "news_items": news_items,
        "technical": technical or {},
    }
    user_content = json.dumps(payload, ensure_ascii=False)

    text = _call_completion(system_prompt, user_content, label=f"report synthesis / {ticker}")
    if text is None:
        return None

    try:
        data = json.loads(text)
    except json.JSONDecodeError as e:
        logger.error(f"Invalid JSON from AI synthesis for {ticker}: {e}")
        return None

    data = _ensure_russian_explanations(ticker, data, label=f"report synthesis / {ticker}")

    if not isinstance(data, dict):
        logger.warning(f"AI synthesis returned non-dict for {ticker}: {data!r}")
        return None

    return data