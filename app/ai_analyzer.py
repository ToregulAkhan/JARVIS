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
import time

from openai import OpenAI

from app.assets import get_asset, normalize_ticker
from app.config import settings

logger = logging.getLogger(__name__)

client = OpenAI(
    api_key=settings.OPENROUTER_API_KEY or "missing",
    base_url="https://openrouter.ai/api/v1",
)

_RETRYABLE_MARKERS = ("429", "500", "502", "503", "504", "timeout", "timed out")


def _is_retryable(error: Exception) -> bool:
    text = str(error).lower()
    return any(marker in text for marker in _RETRYABLE_MARKERS)


def _call_completion(system_prompt: str, user_content: str, *, label: str) -> str | None:
    """
    Single point of contact with the OpenRouter completion endpoint.
    Handles retries/backoff for transient errors.

    Returns the raw, fence-stripped response text on success, or None if
    the call ultimately failed (network/API error) after all retries.
    Does NOT parse JSON — callers own their own response shape.
    """
    if not settings.OPENROUTER_API_KEY:
        logger.error("OPENROUTER_API_KEY is missing")
        return None

    last_error: Exception | None = None

    for attempt in range(1, settings.OPENROUTER_MAX_RETRIES + 1):
        try:
            response = client.chat.completions.create(
                model=settings.OPENROUTER_MODEL,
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
            logger.debug(f"[AI RAW {label}] {text}")
            return text

        except Exception as e:
            last_error = e
            if attempt < settings.OPENROUTER_MAX_RETRIES and _is_retryable(e):
                wait = 2 ** (attempt - 1)
                logger.warning(
                    f"Transient AI error ({attempt}/{settings.OPENROUTER_MAX_RETRIES}) "
                    f"for {label}: {e}. Retry in {wait}s."
                )
                time.sleep(wait)
                continue

            logger.error(f"AI error for {label}: {e}")
            return None

    logger.error(f"AI failed after all retries for {label}: {last_error}")
    return None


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
      "reasoning":"Brief explanation."
    }}
  ]
}}

direction must be one of: UP, DOWN, NEUTRAL.
confidence is 0-100.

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

    if not isinstance(data, dict):
        logger.warning(f"AI synthesis returned non-dict for {ticker}: {data!r}")
        return None

    return data