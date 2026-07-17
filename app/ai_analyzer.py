"""
AI news analysis via OpenRouter — asset-aware.

Returns:
- list[dict] — successful response (may be empty if news doesn't affect the asset)
- None — API/network failure (news must NOT be marked processed)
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


def _is_retryable(error: Exception) -> bool:
    text = str(error).lower()
    return any(marker in text for marker in _RETRYABLE_MARKERS)


def analyze_news(title: str, asset: str) -> list[dict] | None:
    """
    Analyze a headline for a single asset.

    Success → list of asset dicts (possibly empty).
    Failure → None (caller must NOT mark news as processed).
    """
    ticker = normalize_ticker(asset)
    if not get_asset(ticker):
        logger.error(f"Unknown asset for AI analysis: {asset}")
        return []

    if not settings.OPENROUTER_API_KEY:
        logger.error("OPENROUTER_API_KEY is missing")
        return None

    system_prompt = _build_system_prompt(ticker)
    last_error: Exception | None = None

    for attempt in range(1, settings.OPENROUTER_MAX_RETRIES + 1):
        try:
            response = client.chat.completions.create(
                model=settings.OPENROUTER_MODEL,
                temperature=0.2,
                messages=[
                    {"role": "system", "content": system_prompt},
                    {"role": "user", "content": title},
                ],
            )

            content = response.choices[0].message.content
            if not content:
                raise ValueError("Empty model response")

            text = content.strip().replace("```json", "").replace("```", "").strip()
            logger.debug(f"[AI {ticker}] {title}")
            logger.debug(f"[RAW] {text}")

            data = json.loads(text)
            assets = data.get("assets", [])

            if not isinstance(assets, list):
                logger.warning(
                    f"AI returned non-list assets for '{title}' / {ticker}: {assets!r}"
                )
                return []

            logger.info(f"[PARSED {ticker}] {title!r} -> {len(assets)} signal(s)")
            return assets

        except json.JSONDecodeError as e:
            logger.error(f"Invalid JSON from AI for '{title}' / {ticker}: {e}")
            return []

        except Exception as e:
            last_error = e
            if attempt < settings.OPENROUTER_MAX_RETRIES and _is_retryable(e):
                wait = 2 ** (attempt - 1)
                logger.warning(
                    f"Transient AI error ({attempt}/{settings.OPENROUTER_MAX_RETRIES}) "
                    f"for '{title}' / {ticker}: {e}. Retry in {wait}s."
                )
                time.sleep(wait)
                continue

            logger.error(f"AI error for '{title}' / {ticker}: {e}")
            return None

    logger.error(
        f"AI failed after all retries for '{title}' / {ticker}: {last_error}"
    )
    return None
