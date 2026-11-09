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
import re
import threading
import time
from datetime import datetime, timezone
from enum import Enum
from functools import lru_cache
from pathlib import Path
from typing import Any

import httpx
from pydantic import ValidationError

from openai import OpenAI
from app.ai_limits import acquire_slot, limited_completion, release_slot

from app.article_fetcher import cap_text
from app.assets import get_asset, normalize_ticker
from app.ai_schemas import (
    AssetReport, ChartAnalysis, EditorReport, NewsSignalList, PatternSignature, PeriodReport,
    normalize_period_report_payload,
)
from app.config import settings

logger = logging.getLogger(__name__)

# httpx's read timeout is per chunk: OpenRouter's whitespace keep-alive bytes
# reset it, so it never bounds a whole request — see _call_completion's
# `deadline_seconds`. Retries are ours only (max_retries=0), never the SDK's.
_OPENROUTER_CONNECT_TIMEOUT = 10.0
client = OpenAI(
    api_key=settings.OPENROUTER_API_KEY or "missing",
    base_url="https://openrouter.ai/api/v1",
    timeout=httpx.Timeout(settings.OPENROUTER_TIMEOUT_SECONDS, connect=_OPENROUTER_CONNECT_TIMEOUT),
    max_retries=0,
)


class _DeadlineExceeded(Exception):
    pass


def _run_with_deadline(fn, timeout: float):
    """fn() in a daemon thread; _DeadlineExceeded if it hasn't returned
    within `timeout` seconds. A request stuck on keep-alive bytes is
    abandoned (its thread ends when OpenRouter closes the connection)."""
    box: dict[str, Any] = {}
    done = threading.Event()

    def runner() -> None:
        try:
            box["result"] = fn()
        except BaseException as exc:  # handed back to the caller below
            box["error"] = exc
        finally:
            done.set()

    threading.Thread(target=runner, name="ai-deadline-call", daemon=True).start()
    if not done.wait(max(0.0, timeout)):
        raise _DeadlineExceeded()
    if "error" in box:
        raise box["error"]
    return box["result"]


def _deadline_http_client() -> httpx.Client:
    """A connection pool of its own for one deadline-bound request, so the
    request can be aborted by closing it (tests swap in a mock transport)."""
    return httpx.Client(timeout=httpx.Timeout(settings.OPENROUTER_TIMEOUT_SECONDS,
                                              connect=_OPENROUTER_CONNECT_TIMEOUT))


def _deadline_completion(kwargs: dict, timeout: float):
    """One completion within `timeout` seconds, or None. The AI slot is
    taken and released HERE (not by the worker thread), and at the deadline
    the request's own httpx client is closed — the connection is dropped
    and the worker thread ends instead of hanging on keep-alive bytes."""
    started = time.monotonic()
    if not acquire_slot(timeout):
        return None  # every slot busy for the whole remaining budget
    http_client = _deadline_http_client()
    try:
        call_client = client.with_options(http_client=http_client, max_retries=0)
        return _run_with_deadline(lambda: call_client.chat.completions.create(**kwargs),
                                  timeout - (time.monotonic() - started))
    except _DeadlineExceeded:
        return None
    finally:
        release_slot()
        http_client.close()

_RETRYABLE_MARKERS = ("429", "500", "502", "503", "504", "timeout", "timed out")
_MODEL_NOT_FOUND_MARKERS = (
    "model not found",
    "no longer available",
    "does not exist",
    "invalid model",
    "no endpoints found",
)
# Default model lists used when a task's own setting is empty (and for the
# "openrouter/free" safeguard below). The canonical values live in
# app.config.Settings.DEFAULT_OPENROUTER_{TEXT,VISION}_MODEL — these lists are
# just the parsed form of those comma-separated strings.
_DEFAULT_TEXT_MODELS = [
    m.strip() for m in settings.DEFAULT_OPENROUTER_TEXT_MODEL.split(",") if m.strip()
]
_DEFAULT_VISION_MODELS = [
    m.strip() for m in settings.DEFAULT_OPENROUTER_VISION_MODEL.split(",") if m.strip()
]
_DEFAULT_CLASSIFY_MODELS = [
    m.strip() for m in settings.DEFAULT_OPENROUTER_CLASSIFY_MODEL.split(",") if m.strip()
]

_DAILY_QUOTA_MARKERS = ("free-models-per-day", "daily quota", "per-day")
# UTC time of the last daily-quota error from OpenRouter; cleared on success.
_daily_quota_exhausted_at: datetime | None = None

# Per-request timeout (seconds) used for the one retry after an "Empty model
# response". Thinking models (DeepSeek V4 Pro) can burn the whole max_tokens
# budget on reasoning and return an empty answer; retrying with the default
# timeout would risk waiting another ~30s for the same failure. A short cap
# makes the retry a cheap hail-mary before falling through to the next model.
_EMPTY_RESPONSE_RETRY_TIMEOUT = 15


class ModelTask(str, Enum):
    """Task family that selects which OpenRouter model list to use.

    TEXT     -> settings.OPENROUTER_TEXT_MODEL     (news, synthesis, pattern/ranking)
    VISION   -> settings.OPENROUTER_VISION_MODEL   (chart-screenshot analysis)
    CLASSIFY -> settings.OPENROUTER_CLASSIFY_MODEL (per-news relevance/severity/translation)
    """

    TEXT = "text"
    VISION = "vision"
    CLASSIFY = "classify"


def _get_model_candidates(task: ModelTask = ModelTask.TEXT) -> list[str]:
    """Resolve the OpenRouter candidate list for a task family.

    The list comes from settings.OPENROUTER_TEXT_MODEL / VISION_MODEL /
    CLASSIFY_MODEL (which app.config already resolves with defaults and the
    legacy OPENROUTER_MODEL fallback). Only the source of the list changes
    here — the retry/fallback logic in _call_completion stays untouched.
    """
    if task == ModelTask.VISION:
        raw = settings.OPENROUTER_VISION_MODEL
        default_models = _DEFAULT_VISION_MODELS
    elif task == ModelTask.CLASSIFY:
        raw = settings.OPENROUTER_CLASSIFY_MODEL
        default_models = _DEFAULT_CLASSIFY_MODELS
    else:
        raw = settings.OPENROUTER_TEXT_MODEL
        default_models = _DEFAULT_TEXT_MODELS

    configured = [m.strip() for m in (raw or "").split(",") if m.strip()]

    # Safeguard: if only "openrouter/free" is configured, replace it with the
    # default fallback list for this task. This prevents silent defeat of
    # fallback since openrouter/free is a meta-router that randomly picks from
    # a shared free pool, making it impossible to distinguish in logs.
    if len(configured) == 1 and configured[0] == "openrouter/free":
        var_names = {
            ModelTask.TEXT: "OPENROUTER_TEXT_MODEL",
            ModelTask.VISION: "OPENROUTER_VISION_MODEL",
            ModelTask.CLASSIFY: "OPENROUTER_CLASSIFY_MODEL",
        }
        logger.warning(
            f"{var_names[task]} is set to 'openrouter/free' alone, which hides real fallback. "
            f"Substituting with explicit model list: {default_models}"
        )
        return default_models.copy()

    if configured:
        return configured
    return default_models.copy()


def _is_daily_quota_error(error: Exception) -> bool:
    """Return True only for permanent OpenRouter daily free-model quota exhaustion."""
    text = str(error).lower()
    return any(marker in text for marker in _DAILY_QUOTA_MARKERS)


def _is_model_not_found_error(error: Exception) -> bool:
    """Return True for permanent model-not-found / removed model errors."""
    text = str(error).lower()
    return any(marker in text for marker in _MODEL_NOT_FOUND_MARKERS)


def _is_retryable(error: Exception) -> bool:
    text = str(error).lower()
    return any(marker in text for marker in _RETRYABLE_MARKERS)


def ai_unavailable_message() -> str | None:
    """
    Return a user-facing explanation when AI is unavailable.

    Returns the quota message only if _call_completion actually hit
    OpenRouter's daily free-model quota today (UTC), otherwise None.
    """
    if not settings.OPENROUTER_API_KEY:
        return None
    hit_at = _daily_quota_exhausted_at
    if hit_at is None or hit_at.date() != datetime.now(timezone.utc).date():
        return None
    return (
        "⚠️ <i>OpenRouter daily free-model quota is exhausted right now. "
        "AI analysis will resume after the daily reset.</i>"
    )


# NOTE: max_tokens is required here — do not remove, see history of 402 errors
def _call_completion(
    system_prompt: str,
    user_content: str,
    *,
    label: str,
    max_tokens: int | None = None,
    task: ModelTask = ModelTask.TEXT,
    disable_thinking: bool = False,
    temperature: float = 0.2,
    deadline_seconds: float | None = None,
    outcome: dict | None = None,
) -> str | None:
    """Single point of contact with the OpenRouter completion endpoint.

    `deadline_seconds`: one wall-clock budget for ALL attempts and models
    together. Once spent, returns None (the caller's fallback text) with a
    WARNING and sets outcome["timed_out"] = True."""
    global _daily_quota_exhausted_at
    if not settings.OPENROUTER_API_KEY:
        logger.error("OPENROUTER_API_KEY is missing")
        return None

    last_error: Exception | None = None
    models = _get_model_candidates(task)
    deadline = time.monotonic() + deadline_seconds if deadline_seconds else None

    def remaining() -> float | None:
        return None if deadline is None else deadline - time.monotonic()

    def timed_out(reason: str) -> None:
        logger.warning(
            f"AI deadline {deadline_seconds:g}s exceeded for {label}: {reason} - using fallback text"
        )
        if outcome is not None:
            outcome["timed_out"] = True
        return None

    def pause(seconds: float) -> None:
        left = remaining()
        time.sleep(seconds if left is None else max(0.0, min(seconds, left)))

    for model_index, model_name in enumerate(models):
        # Log before each attempt
        logger.info(f"Attempting model: {model_name} for {label}")

        # Set once a model returns an empty response: the next attempt for the
        # same model runs with a short timeout so we fail fast instead of
        # waiting out the full request timeout again.
        empty_retried = False
        for attempt in range(1, settings.OPENROUTER_MAX_RETRIES + 1):
            left = remaining()
            if left is not None and left <= 0:
                return timed_out(f"no time left before attempt {attempt} via {model_name}")
            try:
                kwargs: dict[str, Any] = {
                    "model": model_name,
                    "temperature": temperature,
                    "messages": [
                        {"role": "system", "content": system_prompt},
                        {"role": "user", "content": user_content},
                    ],
                }
                if max_tokens is not None:
                    kwargs["max_tokens"] = max_tokens
                # Disable chain-of-thought for cheap high-volume tasks (per-news
                # classification). Only DeepSeek models support
                # reasoning={"effort": "none"} to fully turn thinking off; other
                # providers (e.g. Gemini) reject or ignore it, so leave them alone.
                # Sent via extra_body because `reasoning` is an OpenRouter
                # extension that the vanilla openai SDK rejects as a kwarg.
                if disable_thinking and model_name.startswith("deepseek/"):
                    kwargs["extra_body"] = {"reasoning": {"effort": "none"}}
                if empty_retried:
                    kwargs["timeout"] = _EMPTY_RESPONSE_RETRY_TIMEOUT
                if left is None:
                    response = limited_completion(client.chat.completions.create, **kwargs)
                else:
                    read = min(float(kwargs.get("timeout", settings.OPENROUTER_TIMEOUT_SECONDS)), left)
                    kwargs["timeout"] = httpx.Timeout(read, connect=min(_OPENROUTER_CONNECT_TIMEOUT, left))
                    response = _deadline_completion(kwargs, left)
                    if response is None:
                        return timed_out(f"no answer from {model_name} (attempt {attempt})")

                content = response.choices[0].message.content
                if not content:
                    raise ValueError("Empty model response")

                text = content.strip().replace("```json", "").replace("```", "").strip()
                logger.info(f"AI request succeeded using model {model_name} for {label}")
                _daily_quota_exhausted_at = None
                return text

            except Exception as e:
                last_error = e

                # Empty content on a thinking model usually means the reasoning
                # consumed the whole max_tokens budget, leaving no tokens for
                # the answer. Retry the same model once with a short timeout,
                # then fall through to the next model.
                if str(e) == "Empty model response" and not empty_retried:
                    empty_retried = True
                    logger.warning(
                        f"Empty model response from {model_name} for {label} - "
                        f"retrying once with a {_EMPTY_RESPONSE_RETRY_TIMEOUT}s timeout"
                    )
                    pause(1)
                    continue

                # Fast-fail for OpenRouter daily free-model quota exhaustion (no retries)
                if _is_daily_quota_error(e):
                    _daily_quota_exhausted_at = datetime.now(timezone.utc)
                    logger.warning(
                        f"Model {model_name} hit daily free-model quota, "
                        f"skipping retries and falling back for {label}"
                    )
                    if model_index < len(models) - 1:
                        next_model = models[model_index + 1]
                        logger.warning(f"Switching model for {label}: {model_name} -> {next_model}")
                        break
                    logger.error(f"All {len(models)} model(s) exhausted for {label} via {model_name}")
                    return None

                # Fast-fail for model not found / removed model errors (no retries)
                if _is_model_not_found_error(e):
                    logger.warning(
                        f"Model {model_name} not found or no longer available for {label}, "
                        f"skipping retries and falling back"
                    )
                    if model_index < len(models) - 1:
                        next_model = models[model_index + 1]
                        logger.warning(f"Switching model for {label}: {model_name} -> {next_model}")
                        break
                    logger.error(f"All {len(models)} model(s) exhausted for {label} via {model_name}")
                    return None

                # Transient errors - retry with exponential backoff
                if attempt < settings.OPENROUTER_MAX_RETRIES and _is_retryable(e):
                    wait = min(2 ** (attempt - 1), 8)
                    logger.warning(
                        f"Transient AI error ({attempt}/{settings.OPENROUTER_MAX_RETRIES}) "
                        f"for {label} via {model_name}. Retry in {wait}s."
                    )
                    pause(wait)
                    continue

                # Non-retryable error - move to next model
                logger.warning(f"AI failed for {label} via {model_name}")
                if model_index < len(models) - 1:
                    next_model = models[model_index + 1]
                    logger.warning(f"Switching model for {label}: {model_name} -> {next_model}")
                    break
                logger.error(f"All {len(models)} model(s) exhausted for {label} via {model_name}")
                return None

    # All models exhausted (safety fallback - should not normally reach here)
    logger.error(
        f"All {len(models)} model(s) exhausted for {label}"
    )
    return None


def _looks_russian(value: str | None) -> bool:
    """Cheap check that a headline is actually in Russian.

    The classify prompt asks for a natural-Russian translation, but the fast
    flash model sometimes echoes the English input verbatim. This regex only
    requires at least one Cyrillic character (English terms like CPI/FED stay
    as-is in a valid translation), so it flags exactly the "echoed, not
    translated" case without any AI call.
    """
    if not value:
        return False
    return bool(re.search(r"[А-Яа-яЁё]", str(value)))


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
        max_tokens=2000,
        disable_thinking=True,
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


def _build_russian_text_fields_regeneration_prompt(fields: list[str], payload: Any) -> str:
    field_list = ", ".join(fields)
    return (
        "You are correcting a previous AI response. Rewrite only the specified text fields in fluent Russian "
        "while preserving the exact JSON shape, field names, ticker symbols, and English keyword values such as UP, DOWN, NEUTRAL, BUY, SELL, HOLD, HIGH, MEDIUM, LOW. "
        "Do not translate JSON keys or ticker symbols. Return only valid JSON.\n\n"
        f"Fields to rewrite: {field_list}\n"
        f"Previous payload:\n{json.dumps(payload, ensure_ascii=False)}"
    )


def _ensure_russian_text_fields(payload: Any, fields: list[str], *, label: str) -> Any:
    if not isinstance(payload, dict):
        return payload

    if not any(_looks_like_english_text(payload.get(field)) for field in fields):
        return payload

    regenerated_text = _call_completion(
        _build_russian_text_fields_regeneration_prompt(fields, payload),
        json.dumps(payload, ensure_ascii=False),
        label=f"russian-regeneration / {label}",
        max_tokens=500,
    )
    if regenerated_text is None:
        return payload

    try:
        regenerated = json.loads(regenerated_text)
    except json.JSONDecodeError:
        logger.warning(f"Regeneration response was not valid JSON for {label}")
        return payload

    if not isinstance(regenerated, dict):
        logger.warning(f"Regenerated response was not a dict for {label}: {regenerated!r}")
        return payload

    return regenerated


def _translate_text_to_russian_if_english(text: str, *, label: str) -> str:
    if not _looks_like_english_text(text):
        return text

    prompt = (
        "You are translating a short trading market summary or explanation into fluent Russian. "
        "Preserve numeric values, ticker symbols, and standard English trading keywords such as UP, DOWN, NEUTRAL, BUY, SELL, HOLD, HIGH, MEDIUM, LOW. "
        "Return only the translated text, with no markdown, no extra explanation."
    )
    response = _call_completion(prompt, text, label=label, max_tokens=300)
    if response is None:
        return text
    return response.strip()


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
    text = _call_completion(system_prompt, title, label=f"'{title}' / {ticker}", max_tokens=500)

    if text is None:
        return None

    try:
        raw_data = json.loads(text)
    except json.JSONDecodeError as e:
        logger.error(f"Invalid JSON from AI for '{title}' / {ticker}: {e}")
        return []

    try:
        data = NewsSignalList.model_validate(raw_data)
    except ValidationError as e:
        logger.error(f"AI response validation failed for '{title}' / {ticker}: {e}")
        return []

    data = _ensure_russian_explanations(
        ticker, data.model_dump(), label=f"'{title}' / {ticker}"
    )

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
    user_content = json.dumps(
        payload,
        ensure_ascii=False,
        default=lambda value: value.isoformat() if isinstance(value, datetime) else str(value),
    )

    # Synthesis runs with DeepSeek thinking disabled (same pattern as the cheap
    # classify calls): a thinking-enabled synth took ~56s, far beyond the
    # 15-40s end-to-end target. max_tokens=1500 caps the answer so generation
    # stays fast while still fitting the report schema. (Thinking on with a
    # small budget was also the original empty-response cause - reasoning ate
    # the whole max_tokens.)
    text = _call_completion(
        system_prompt,
        user_content,
        label=f"report synthesis / {ticker}",
        max_tokens=1500,
        disable_thinking=True,
    )
    if text is None:
        return None

    try:
        raw_data = json.loads(text)
    except json.JSONDecodeError as e:
        logger.error(f"Invalid JSON from AI synthesis for {ticker}: {e}")
        return None

    try:
        validated = AssetReport.model_validate(raw_data)
    except ValidationError as e:
        logger.error(f"AI synthesis validation failed for {ticker}: {e}")
        return None

    data = _ensure_russian_explanations(ticker, validated.model_dump(), label=f"report synthesis / {ticker}")

    if not isinstance(data, dict):
        logger.warning(f"AI synthesis returned non-dict for {ticker}: {data!r}")
        return None

    return data


@lru_cache(maxsize=1)
def _gold_news_patterns() -> str:
    try:
        return (Path(__file__).parent / "knowledge" / "gold_news_patterns.md").read_text(encoding="utf-8")
    except OSError:
        logger.warning("Gold news pattern reference unavailable")
        return "Pattern reference unavailable; do not invent historical examples."


def _build_period_report_prompt(asset: str) -> str:
    """System prompt для синтеза period-отчёта по новостям + календарю.

    История изменения: раньше здесь стояло жёсткое ограничение "2-5 sentence
    professional synthesis", а факторы шли вообще без требований к глубине -
    модель честно выполняла инструкцию и выдавала обрывки вроде "технический
    отскок" в трёх секциях подряд. Теперь лимит снят, и каждый пункт обязан
    быть разбором с цифрами, механизмом влияния и сценариями.

    Вторая половина решения - поле article_text в каждой новости (см.
    app/article_fetcher.py и _build_period_news_context ниже): без исходного
    текста разворачивать было нечего, и любое углубление промпта давало бы
    разбавленную воду вместо дополнительной информации.
    """
    ticker = normalize_ticker(asset)
    cfg = get_asset(ticker)
    display = cfg["name"] if cfg else ticker

    return f"""You are a senior sell-side analyst writing a research note on
{display} ({ticker}) for a professional trader who knows the terminology and
wants depth, not a digest.

You will receive JSON with:
- "news_items": the news selected for this period. Each item has "title",
  "translated_title", "source", "published_at", "severity" and, when available,
  "article_text" - the body of the article (or its RSS description). The field
  "content_level" tells you what you actually got:
    * "full_article" - full article body: mine it for numbers, price levels,
      dates, official quotes, forecasts.
    * "rss_summary" - only a short description: use what is there, stay careful.
    * "headline_only" - headline only: you may explain the mechanism, but you
      MUST NOT invent figures, quotes or details that are not present.
- "calendar_events": optional confirmed economic calendar events with
  actual/forecast/previous values.
- "technical": optional technical snapshot (last price, recent % change,
  trend read). May be absent if the feed was unavailable.
- "cross_asset": measured changes over the SELECTED period, with actual timestamps.
  Each market also carries "significant": true/false — whether its move cleared this
  report's noise threshold for the period. A market with significant=false barely moved;
  do NOT build a factor on it. You may still mention it in general_analysis, but only as
  "practically unchanged" / "практически без изменений", never framed as a driver.
- Each news item also has news_id, expected_direction, source_tier and market_reaction.
  market_reaction contains measured GC=F futures returns after publication, NOT proof
  of causality. Multiple headlines may share a reaction; do not add their returns.
  US10Y is a nominal yield, NOT a real yield. GC=F prices are NOT spot XAUUSD levels.
  news_id is ONLY for the "news_ids" array in factors - never write it into prose for the
  reader (no "(news_id 3045)", no "новость 3045"). Refer to a headline by its source name
  instead (Commerzbank, FXStreet, ING, BNY, ...).

Проверяй механизм на фактах: доллар — DXY, доходности — US10Y, risk-off — VIX и SP500.
Любое утверждение о положении цены относительно уровня (выше/ниже/удержалось/пробило)
сверяй с technical.last_price/high/low — статья могла быть написана раньше, текущая цена
важнее формулировки в тексте статьи.
Если факты противоречат объяснению, явно скажи об этом. Отсутствующие данные не равны нулю.
При противоречии источников доверяй более высокому уровню: tier1, затем tier2, затем tier3.
Сравни фактическую реакцию с паттерном ниже, укажи отклонение и возможную причину.
Паттерны — условные ориентиры для объяснения МЕХАНИЗМА, а не источник фактов или цифр
текущего отчёта; не переноси их исторические цифры, даты или примеры в текущий анализ:
{_gold_news_patterns()}

Каждый фактор (main_reasons, positive_factors, negative_factors, factors) должен
опираться на конкретную новость из news_items. Фактор без новости в основе не добавляй.
Исключение — фоновые структурные факторы (общий макро-контекст вроде уровня ставок или
векового тренда), которых разрешено не более ОДНОГО на весь отчёт; помечай такой фактор
припиской "(фон, не из новостей)" в конце текста и не указывай в нём цифры/уровни/проценты.
Не дублируй один и тот же драйвер в main_reasons, positive_factors и negative_factors:
если фактор двойственный (например, укрепление DXY одновременно и давит, и отражает
ужесточение Fed), опиши его ОДИН раз в наиболее подходящем блоке, не повторяя в других.
Один драйвер — один фактор: если собираешься описать, например, "геополитика" и
"нефтяной шок" отдельными пунктами, но они ссылаются на одни и те же новости и цифры
(нефть, Ближний Восток) — это один драйвер, объедини в один пункт/factor вместо двух.

ПОЛЯРНОСТЬ ПО ЧИСТОМУ ЭФФЕКТУ: positive_factors — только факторы с итоговым положительным
эффектом на {display}; negative_factors — только с итоговым отрицательным. Если фактор
двойственный, помещай его в блок по ТЕКУЩЕМУ преобладающему эффекту и укажи альтернативу
одной фразой, не разбивай на два пункта в разных блоках. Пример: слабый евро ослабляет золото
через укрепление доллара (чистый эффект сейчас негативный) — весь фактор идёт в
negative_factors с фразой вида "хотя сам по себе спрос на safe haven в еврозоне мог бы
поддержать золото, сейчас доминирует долларовый канал".

Один рыночный факт — один фактор: если VIX и S&P 500 вместе образуют один risk-on/risk-off
сигнал, опиши его ОДИН раз в одном пункте (positive или negative). Не повторяй тот же факт
(те же цифры, тот же рынок) в нескольких пунктах positive_factors/negative_factors — в
general_analysis его можно упомянуть кратко для контекста, это не считается дублированием.

Изменения доходностей (US10Y и любых других) указывай ТОЛЬКО в базисных пунктах (б.п.),
никогда в процентах. Если в статье написано "доходность выросла на X%", переведи это в
б.п. по входным данным (cross_asset/calendar_events) или вовсе не называй число, если
пересчитать нельзя — не повторяй формулировку "на X%" для доходности.

Все проценты и цены бери ТОЛЬКО из входных данных текущего отчёта; не вычисляй новые
и не переноси исторические числа справочника в текущий анализ. Не придумывай score.
Сохраняй FOMC, CPI, NFP, DXY, VIX, risk-off, priced in без перевода.
Для каждого фактора добавь запись в factors с text, news_ids (только реальные входные ID),
polarity (positive/negative/neutral), reaction_type (consistent/amplified/dampened/inverse/
neutral/unknown), horizon (regime_change/trend_confirmation/isolated/contrary; omit the
key entirely if you are not confident, do not guess "isolated" as a default).
reaction_type сверяй с измерением кода; horizon — твоя качественная оценка.
Факторы с несколькими новостями связывай через news_ids; код использует наиболее сильную
доступную реакцию, без суммирования общих окон. Широта относится ко всему периоду.

Write ONE cohesive analytical note. Weigh the items together, say where they
agree or conflict, and integrate confirmed macro data and the technical picture.

IMPORTANT: Calendar events are CONFIRMED FACTS (actual values), not
interpretations. News items are market interpretations. Keep that distinction
explicit in your reasoning.

NARRATIVE VS FACT: this is the single most valuable signal in the report, so it
gets its own required field instead of being buried in prose. Compare what the
news narrative claims is happening (e.g. "gold rallying on rate-cut bets")
against what "technical" actually shows for the same period. Set
"sentiment_vs_technical" to:
  * "ALIGNED" - price action for the period is consistent with the news
    narrative and your overall sentiment.
  * "DIVERGING" - the narrative and the actual price action point in
    different directions (this is the case most worth flagging).
  * "UNKNOWN" - no usable technical snapshot was provided, so no comparison
    is possible - do not guess.

PLAIN LANGUAGE ONLY: never write this payload's own JSON field names into the
prose (cross_asset, technical, significant, news_ids, horizon, breadth,
reaction_type, source_tier, expected_direction, sentiment_vs_technical, and
so on). Describe the market in natural Russian instead — "VIX и S&P 500
сдвинулись значимо", not "VIX и S&P 500 (significant) по cross_asset".

DEPTH REQUIREMENTS (this is the core of the task):
For EVERY entry in positive_factors and negative_factors write 4-5 full
sentences that cover:
1. Concrete figures: percentages, price levels, volumes, dates - whenever the
   source material contains them. Quote them, do not round the detail away.
2. The mechanism: WHY this moves {display} - through the dollar, through real
   yields, through risk-off or risk-on flows, through central-bank or ETF
   demand? Name the channel explicitly.
3. Context: a one-off event or part of an existing trend? Any historical
   analogue?
4. Time horizon: short-term shock, tactical driver, or structural factor?
5. Scenarios: what happens if the situation intensifies, and what if it fades.
Do not compress. Do not reuse the same phrase in several sections - if two
items share a driver, merge them into one deeper factor instead of restating it.
Long paragraphs are welcome. Name the source inline when it matters.

Return ONLY JSON, no code fences, no other text, in exactly this shape. Write
"sentiment" and "sentiment_vs_technical" FIRST — if your response gets cut off
by a length limit, those two fields must already exist:

{{
  "sentiment": "BULLISH" | "BEARISH" | "NEUTRAL",
  "sentiment_vs_technical": "ALIGNED" | "DIVERGING" | "UNKNOWN",
  "main_reasons": ["reason 1", "reason 2", "..."],
  "positive_factors": ["factor 1", "factor 2", "..."],
  "negative_factors": ["factor 1", "factor 2", "..."],
  "general_analysis": "long multi-block professional synthesis",
  "factors": [{{"text": "factor", "news_ids": [1], "polarity": "positive",
    "reaction_type": "consistent", "horizon": "isolated"}}]
}}

Rules:
- All explanatory text must be written in fluent, professional Russian.
- Keep all JSON field names, ticker symbols, and English keyword values exactly as shown.
- Do not translate ticker symbols or JSON keys.
- main_reasons: up to 5 items, 2-3 sentences each - the key drivers of the period,
  each with the number or fact that makes it a driver.
- positive_factors: 3-5 bullish factors, 4-5 sentences each, per the depth
  requirements above.
- negative_factors: 3-5 bearish factors, 4-5 sentences each, same depth.
- factors: up to 6 entries total, one per material driver.
- general_analysis: 8-12 sentences, no more than 12. Structure it as:
  what happened, then how the drivers net out, then what the technical picture
  confirms or contradicts, then the levels and triggers to watch next, then the
  balance of risks.
- sentiment: overall market sentiment based on the weight of evidence.
- sentiment_vs_technical: required. "UNKNOWN" only if technical is genuinely
  empty - do not use it to avoid taking a position when data is present.
- If a factor rests on a headline with no body text, say so honestly instead of
  fabricating detail, then explain the transmission mechanism.
- If calendar_events is empty, base the analysis on news_items and technical.
- CRITICAL FORMATTING: the reply must be ONE valid JSON object. Escape every
  double quote inside strings, keep each JSON string on a single line, and
  finish the object - never stop mid-sentence."""


# Сколько контекста отдать какой новости: бюджет расходуется в порядке
# важности, чтобы CRITICAL гарантированно получили полный текст, а не те, кто
# случайно оказался выше в списке.
_PERIOD_SEVERITY_PRIORITY = {"CRITICAL": 0, "HIGH": 1, "MEDIUM": 2}

_PERIOD_ITEM_PASSTHROUGH_KEYS = (
    "news_id",
    "expected_direction",
    "market_reaction",
    "source_tier",
    "title",
    "translated_title",
    "source",
    "link",
    "severity",
    "published_at",
)


def _build_period_news_context(news_items: list[dict]) -> tuple[list[dict], dict[str, int]]:
    """Готовит news_items для промпта: заголовок + ТЕЛО статьи.

    Приоритет содержания (тот самый тихий fallback, из-за которого ничего не
    ломается, если сайт статьи не отдался):
        article_text (полный текст) -> summary (RSS) -> только заголовок.

    Два ограничителя, чтобы не раздуть цену и время запроса:
    PERIOD_REPORT_ITEM_CONTEXT_CHARS на одну новость и
    PERIOD_REPORT_CONTEXT_BUDGET_CHARS на весь промпт.

    Поле content_level говорит модели, насколько можно доверять деталям и
    где запрещено выдумывать цифры (защита от галлюцинаций).
    """
    if not news_items:
        return [], {"full_article": 0, "rss_summary": 0, "headline_only": 0}

    per_item = max(0, getattr(settings, "PERIOD_REPORT_ITEM_CONTEXT_CHARS", 2000))
    budget = max(0, getattr(settings, "PERIOD_REPORT_CONTEXT_BUDGET_CHARS", 24000))
    # Past ~15 items the fixed per-item allowance starves the tail of the list
    # entirely (budget runs out before reaching them) — shrink the per-item
    # share proportionally so every selected item still gets SOME body text
    # instead of CRITICAL/HIGH getting full_article and everyone else headline_only.
    if len(news_items) > 15:
        per_item = max(200, int(per_item * 15 / len(news_items)))

    order = sorted(
        range(len(news_items)),
        key=lambda index: _PERIOD_SEVERITY_PRIORITY.get(
            str((news_items[index] or {}).get("severity") or "HIGH").upper()
            if isinstance(news_items[index], dict)
            else "HIGH",
            3,
        ),
    )

    bodies: dict[int, tuple[str, str]] = {}
    spent = 0
    for index in order:
        item = news_items[index]
        if not isinstance(item, dict) or spent >= budget:
            continue
        article_text = (item.get("article_text") or "").strip()
        level = "full_article" if article_text else "rss_summary"
        body = article_text or (item.get("summary") or "").strip()
        if not body:
            continue
        allowance = min(per_item, budget - spent)
        if allowance <= 0:
            break
        piece = cap_text(body, allowance)
        bodies[index] = (piece, level)
        spent += len(piece)

    prepared: list[dict] = []
    for index, item in enumerate(news_items):
        if not isinstance(item, dict):
            prepared.append({"title": str(item), "content_level": "headline_only"})
            continue
        entry = {
            key: item.get(key)
            for key in _PERIOD_ITEM_PASSTHROUGH_KEYS
            if item.get(key) is not None
        }
        body = bodies.get(index)
        if body:
            entry["article_text"], entry["content_level"] = body
        else:
            entry["content_level"] = "headline_only"
        prepared.append(entry)

    levels = {"full_article": 0, "rss_summary": 0, "headline_only": 0}
    for entry in prepared:
        levels[entry.get("content_level", "headline_only")] += 1
    logger.info(
        "period report context: full=%s, summary=%s, headline_only=%s, символов тела=%s",
        levels["full_article"], levels["rss_summary"], levels["headline_only"], spent,
    )
    # levels was only reaching the logs before — the user in Telegram never
    # saw whether a report was built from 8 full articles or 8 bare headlines,
    # which is exactly the kind of thing that should change how much trust you
    # put in the conclusions. Returned alongside prepared so callers can surface
    # it as a "data_quality" line in the final report.
    return prepared, levels


def _salvage_truncated_json(raw: str) -> dict | None:
    """Пытается спасти JSON, обрезанный по лимиту токенов.

    Страховка к развёрнутым ответам: чем длиннее ответ, тем выше шанс
    упереться в max_tokens и получить обрезок. Вместо полного падения в
    fallback отрезаем последний недописанный элемент и закрываем скобки.
    Возвращает dict либо None, если спасти не вышло.
    """
    if not raw:
        return None

    text = raw.strip()
    if not text.startswith("{"):
        start = text.find("{")
        if start < 0:
            return None
        text = text[start:]

    candidates = [
        index
        for index, char in enumerate(text)
        if char in ",}]\""
    ][-400:]

    for cut in reversed(candidates):
        prefix = text[:cut] if text[cut] == "," else text[: cut + 1]

        stack: list[str] = []
        in_string = False
        escape = False
        for char in prefix:
            if in_string:
                if escape:
                    escape = False
                elif char == "\\":
                    escape = True
                elif char == '"':
                    in_string = False
                continue
            if char == '"':
                in_string = True
            elif char in "{[":
                stack.append("}" if char == "{" else "]")
            elif char in "}]":
                if stack:
                    stack.pop()

        if in_string:
            continue

        candidate = prefix + "".join(reversed(stack))
        try:
            parsed = json.loads(candidate)
        except json.JSONDecodeError:
            continue
        if isinstance(parsed, dict):
            return parsed

    return None


_EDITOR_PROMPT = """You are a strict editor reviewing the three text blocks of an
already-written gold (XAUUSD) market report: main_reasons, positive_factors,
negative_factors. You receive JSON with exactly these three keys, each a list
of Russian sentences/paragraphs written by another model.

Apply ONLY these edits:
(a) If an item sits in positive_factors but its own text argues a bearish
    case for gold (or vice versa), MOVE it to the correct list.
(b) If the same single driver (dollar strength, Fed policy, geopolitics, a
    technical level, a specific data release, etc.) appears as separate
    items within or across these three lists, MERGE them into ONE item in
    the most appropriate list, keeping the most complete wording.
(c) If an item is built around a RETROSPECTIVE review of a past quarter or
    year (not this report's own period), REMOVE it entirely.

Do NOT add any fact, number, price, percentage, or date that is not already
present somewhere in the input. Do NOT rewrite sentences stylistically beyond
what moving/merging/removing requires. If a list needs no edit, return it
unchanged, including items with no issue at all.

Return ONLY JSON, no code fences, no other text, in exactly this shape:
{"main_reasons": ["..."], "positive_factors": ["..."], "negative_factors": ["..."]}"""


def _apply_editor_pass(result: dict, payload: dict, ticker: str) -> dict:
    """One cheap follow-up AI call that only reorganizes already-written text:
    fixes misplaced polarity, merges duplicate drivers, drops retrospective
    filler. Never introduces new facts/numbers — verified against the
    pre-edit text's own numbers before accepting. Any failure (no response,
    bad JSON/schema, new numbers, failed re-validation) discards the edit and
    returns `result` unchanged — the report never gets WORSE from this pass."""
    from app.news_report_validation import grounded_numbers, tokens

    editable_keys = ("main_reasons", "positive_factors", "negative_factors")
    editable = {key: result.get(key, []) for key in editable_keys}
    allowed_numbers = {round(number, 2) for texts in editable.values() for text in texts
                       for _, number, _, _ in tokens(text)}

    text = _call_completion(
        _EDITOR_PROMPT,
        json.dumps(editable, ensure_ascii=False),
        label=f"period report editor / {ticker}",
        max_tokens=2000,
        disable_thinking=True,
    )
    if text is None:
        return result

    try:
        edited = EditorReport.model_validate(json.loads(text)).model_dump()
    except (json.JSONDecodeError, ValidationError) as e:
        logger.warning(f"Editor pass produced invalid output for {ticker}, skipping: {e}")
        return result

    edited_numbers = {round(number, 2) for key in editable_keys for text in edited.get(key, [])
                      for _, number, _, _ in tokens(text)}
    if not edited_numbers <= allowed_numbers:
        logger.warning(f"Editor pass introduced new numbers for {ticker}, discarding edit")
        return result

    candidate = {**result, **edited}
    if not grounded_numbers(candidate, payload):
        logger.warning(f"Editor pass output failed re-validation for {ticker}, discarding edit")
        return result
    return candidate


def synthesize_news_period_report(
    news_items: list[dict],
    asset: str = "XAUUSD",
    calendar_events: list[dict] | None = None,
    technical: dict | None = None,
    cross_asset: dict | None = None,
) -> dict:
    """
    Synthesize a period-based news report combining multiple analyzed news items
    with optional calendar events.

    Parameters
    ----------
    news_items : list[dict]
        List of analyzed news items with keys like title, direction, confidence, reasoning.
    asset : str
        Asset ticker (default "XAUUSD").
    calendar_events : list[dict] | None
        Optional list of economic calendar events with keys like date, currency, event,
        importance, forecast, previous, actual.
    technical : dict | None
        Optional technical snapshot (price / % change / trend) for the same period.
        Lets the model compare the news narrative against actual price action instead
        of only discussing the narrative in isolation.

    Returns
    -------
    dict
        Report with keys: main_reasons, positive_factors, negative_factors,
        general_analysis, sentiment, sentiment_vs_technical, data_quality.
        Falls back to non-AI aggregation if AI unavailable.
    """
    ticker = normalize_ticker(asset)
    system_prompt = _build_period_report_prompt(ticker)

    # В модель уходят не голые заголовки, а тело статей (где удалось его
    # вытянуть) с пометкой content_level — без этого разворачивать было нечего.
    prepared_news, content_levels = _build_period_news_context(news_items)
    payload = {
        "asset": ticker,
        "news_items": prepared_news,
        "calendar_events": calendar_events or [],
        "technical": technical or {},
        "cross_asset": cross_asset or {},
    }
    from app.news_market_context import score_factors
    from app.news_report_validation import (
        grounded_numbers, remove_unsupported_sentences, _new_stats, strip_news_id_mentions_from_report,
        fix_arithmetic_in_report, tokens,
    )

    def finish(result, *, fallback=False):
        if not technical or technical.get("status") == "unavailable":
            result["sentiment_vs_technical"] = "UNKNOWN"
        factors = result.get("factors") or []
        if fallback or not factors:
            factors = [{"text": n.get("translated_title") or n.get("title") or "Новость",
                        "news_ids": [n["news_id"]], "polarity": "neutral"}
                       for n in news_items if n.get("news_id") is not None
                       and n.get("severity") in {"CRITICAL", "HIGH"}]
        result["factors"] = score_factors(factors, news_items, cross_asset)
        result["cross_asset"] = cross_asset or {}
        result["technical_period"] = technical or {"status": "unavailable"}
        result["numeric_validation"] = "fallback" if fallback else "passed"
        return result

    def fallback_report():
        return finish(_aggregate_period_report_fallback(news_items, content_levels), fallback=True)
    user_content = json.dumps(
        payload,
        ensure_ascii=False,
        default=lambda value: value.isoformat() if isinstance(value, datetime) else str(value),
    )

    # Thinking выключен, как и в synthesize_asset_report: с thinking синтез занимал
    # ~56с. А вот max_tokens было 1500 — это и был второй потолок глубины: даже
    # если модель хотела развернуться, ответ обрезался и ломал JSON.
    # Теперь лимит настраиваемый (PERIOD_REPORT_MAX_TOKENS, по умолчанию 8000),
    # а на случай всё равно обрезанного ответа есть _salvage_truncated_json +
    # нормализация enum-опечаток, плюс один повтор запроса ниже.
    def attempt(retry: bool):
        text = _call_completion(
            system_prompt,
            user_content,
            label=f"period report synthesis / {ticker}" + (" (retry)" if retry else ""),
            max_tokens=max(1500, getattr(settings, "PERIOD_REPORT_MAX_TOKENS", 8000)),
            disable_thinking=True,
        )
        if text is None:
            return None
        try:
            raw_data = json.loads(text)
        except json.JSONDecodeError as e:
            # Развёрнутые ответы иногда упираются в max_tokens и обрываются на
            # полуслове. Лучше спасти то, что успело прийти, чем выбросить всё.
            raw_data = _salvage_truncated_json(text)
            if raw_data is None:
                logger.warning(f"Invalid JSON from AI period synthesis for {ticker}: {e}")
                return None
            logger.warning(
                "AI period synthesis JSON was truncated for %s — восстановили частичный ответ",
                ticker,
            )
        if not isinstance(raw_data, dict):
            logger.warning(f"AI period synthesis returned non-dict for {ticker}: {raw_data!r}")
            return None
        raw_data = normalize_period_report_payload(raw_data, technical=technical)
        try:
            return PeriodReport.model_validate(raw_data).model_dump()
        except ValidationError as e:
            logger.warning(f"AI period report validation failed for {ticker} after enum normalization: {e}")
            return None

    result = attempt(retry=False)
    if result is None:
        logger.warning("Retrying AI period synthesis once for %s after invalid/truncated response", ticker)
        result = attempt(retry=True)
    if result is None:
        # Both attempts failed to produce anything usable - non-AI aggregation.
        return fallback_report()
    result = strip_news_id_mentions_from_report(result, news_items)
    result = fix_arithmetic_in_report(result)
    sanitized = False
    if not grounded_numbers(result, payload):
        stats = _new_stats()
        result = remove_unsupported_sentences(result, payload, stats=stats)
        if result is None:
            logger.warning(
                "Unsupported numeric claims invalidate news report; using grounded fallback "
                "(dropped %s item(s), %s sentence(s); reasons=%s)",
                stats["dropped_items"], stats["dropped_sentences"], stats["reasons"],
            )
            return fallback_report()
        sanitized = True
        logger.warning(
            "Removed unsupported numeric sentences from news report "
            "(dropped %s item(s), %s sentence(s); reasons=%s)",
            stats["dropped_items"], stats["dropped_sentences"], stats["reasons"],
        )
    result = _apply_editor_pass(result, payload, ticker)
    # Surfaced to the user (see bot/formatters.py) so a report built from 8
    # bare headlines doesn't read with the same implied confidence as one
    # built from 8 full articles.
    result["data_quality"] = content_levels
    result = finish(result)
    if sanitized:
        result["numeric_validation"] = "sanitized"
    return result


def _aggregate_period_report_fallback(
    news_items: list[dict], content_levels: dict[str, int] | None = None,
) -> dict:
    """Non-AI fallback for period report synthesis.

    news_items only carries title/translated_title/source/link/severity/published_at
    (see async_generate_news_period_report) — there is no per-item direction/confidence/
    reasoning here, that only exists in the separate per-headline analyze_news() pipeline.
    Without AI we cannot honestly determine bullish/bearish — this fallback just gives
    a plain, severity-ordered list of what was found, and always reports NEUTRAL sentiment
    rather than guessing.

    PeriodReport requires 3-5 main_reasons (min_length=3, max_length=5). When only 1-2
    headlines are in scope we pad with honest meta-statements so the fallback output still
    passes response_model validation instead of 500ing the endpoint with a schema error.
    """
    empty_levels = {"full_article": 0, "rss_summary": 0, "headline_only": 0}
    if not news_items:
        return {
            "main_reasons": [
                "Нет данных для анализа",
                "За период не найдено значимых новостей по золоту.",
                "Повторите запрос позже или расширьте период.",
            ],
            "positive_factors": [],
            "negative_factors": [],
            "general_analysis": "За указанный период не найдено значимых новостей.",
            "sentiment": "NEUTRAL",
            "sentiment_vs_technical": "UNKNOWN",
            "data_quality": content_levels or empty_levels,
        }

    severity_order = {"CRITICAL": 0, "HIGH": 1, "MEDIUM": 2}
    ordered = sorted(
        news_items,
        key=lambda n: (severity_order.get(str(n.get("severity") or "HIGH").upper(), 3), n.get("published_at") or ""),
    )

    reasons = []
    for item in ordered[:5]:
        title = item.get("translated_title") or item.get("title", "")
        if title:
            reasons.append(title)

    # Pad to the 3-item minimum required by PeriodReport. ordered[:5] already
    # caps the list at 5, so padding keeps main_reasons within 3..5.
    _PAD_REASONS = (
        "Свежих новостей за период немного — сигнал слабый.",
        "AI-синтез факторов недоступен, приведён базовый список заголовков.",
        "Оценка влияния на цену без AI-разбора не выполнялась.",
    )
    for pad in _PAD_REASONS:
        if len(reasons) >= 3:
            break
        reasons.append(pad)

    critical_count = sum(1 for n in news_items if str(n.get("severity") or "").upper() == "CRITICAL")
    high_count = sum(1 for n in news_items if str(n.get("severity") or "").upper() == "HIGH")
    medium_count = sum(1 for n in news_items if str(n.get("severity") or "").upper() == "MEDIUM")

    return {
        "main_reasons": reasons,
        "positive_factors": [],
        "negative_factors": [],
        "general_analysis": (
            f"AI-синтез временно недоступен, показан базовый список без оценки влияния на курс. "
            f"Всего новостей за период: {len(news_items)} "
            f"(критичных: {critical_count}, важных: {high_count}, средних: {medium_count})."
        ),
        "sentiment": "NEUTRAL",
        "sentiment_vs_technical": "UNKNOWN",
        "data_quality": content_levels or empty_levels,
    }


# ---------------------------------------------------------------------------
# Chart screenshot analysis (Trades > Analyze Screenshot)
# ---------------------------------------------------------------------------
# Independent from the trade journal / New Trade flow — just reads a chart
# image and returns a structured technical read (SMC-style: structure,
# liquidity, order blocks, FVGs) plus an entry idea. The model candidate list
# comes from settings.OPENROUTER_VISION_MODEL (default: Gemini 3.1 Flash Lite
# first, then gpt-4o-mini) — only models that accept image input belong there.

_SCREENSHOT_SYSTEM_PROMPT = """You are an expert price-action / Smart Money Concepts (SMC) chart analyst.
You will be shown a screenshot of a trading chart (TradingView / MetaTrader).
Analyze it visually and return ONLY a single JSON object, no markdown, no commentary, with this exact shape:

{
  "trend": "...",
  "market_structure": "...",
  "liquidity": "...",
  "order_blocks": "...",
  "fair_value_gaps": "...",
  "entry_idea": "...",
  "stop_loss": "...",
  "take_profit": "...",
  "risk": "..."
}

Rules:
- Every value must be a short, concrete string written in fluent Russian (2-3 sentences max, or "не определено" if not visible on the chart).
- Base every field strictly on what is visible in the screenshot (candles, levels, drawn lines) — never invent price levels you cannot see.
- Every value must reference concrete visible price levels/zones whenever visible, not vague descriptions. This includes market_structure, liquidity, order_blocks and fair_value_gaps. If prices are unreadable, say so and describe relative visible structure without inventing numbers.
- stop_loss and take_profit should reference actual visible price levels/zones when possible, otherwise describe them relative to visible structure.
- risk should be a short qualitative read (e.g. low/medium/high and why), not financial advice disclaimers.
- Return valid JSON only — nothing before or after it."""


def _call_vision_completion(image_b64: str, mime_type: str, *, label: str) -> str | None:
    """Vision-capable variant of _call_completion: sends one image + prompt."""
    if not settings.OPENROUTER_API_KEY:
        logger.error("OPENROUTER_API_KEY is missing")
        return None

    last_error: Exception | None = None

    models = _get_model_candidates(ModelTask.VISION)
    for model_index, model_name in enumerate(models):
        logger.info(f"Attempting vision model: {model_name} for {label}")
        for attempt in range(1, settings.OPENROUTER_MAX_RETRIES + 1):
            try:
                response = limited_completion(client.chat.completions.create,
                    model=model_name,
                    temperature=0.0,
                    messages=[
                        {"role": "system", "content": _SCREENSHOT_SYSTEM_PROMPT},
                        {
                            "role": "user",
                            "content": [
                                {"type": "text", "text": "Analyze this chart screenshot."},
                                {
                                    "type": "image_url",
                                    "image_url": {"url": f"data:{mime_type};base64,{image_b64}"},
                                },
                            ],
                        },
                    ],
                )
                content = response.choices[0].message.content
                if not content:
                    raise ValueError("Empty model response")
                text = content.strip().replace("```json", "").replace("```", "").strip()
                logger.info(f"Vision AI request succeeded using model {model_name} for {label}")
                return text
            except Exception as e:
                last_error = e
                if _is_retryable(e) and attempt < settings.OPENROUTER_MAX_RETRIES:
                    wait = min(2 ** (attempt - 1), 8)
                    logger.warning(f"Transient vision AI error for {label} via {model_name}: {e}. Retry in {wait}s.")
                    time.sleep(wait)
                    continue
                logger.warning(f"Vision AI failed for {label} via {model_name}: {e}")
                break

    logger.error(f"All vision model(s) exhausted for {label}. Last error: {last_error}")
    return None


PATTERN_TAGS = [
    "trend:bullish", "trend:bearish", "trend:ranging", "trend:channel", "trend:impulse",
    "structure:bos_up", "structure:bos_down", "structure:choch_up", "structure:choch_down",
    "structure:hh_hl", "structure:lh_ll",
    "liquidity:sell_side_swept", "liquidity:buy_side_swept",
    "liquidity:sell_side_resting", "liquidity:buy_side_resting",
    "liquidity:equal_highs", "liquidity:equal_lows",
    "ob:bullish_fresh", "ob:bearish_fresh", "ob:bullish_mitigated", "ob:bearish_mitigated",
    "fvg:bullish_unfilled", "fvg:bearish_unfilled", "fvg:filled",
    "setup:breakout_retest", "setup:false_breakout", "setup:trend_continuation",
    "setup:trend_reversal", "setup:deep_correction", "setup:accumulation",
    "setup:distribution", "setup:sharp_drop", "setup:slow_recovery",
    "zone:premium", "zone:discount", "zone:equilibrium",
    "risk:low", "risk:medium", "risk:high",
]

# Directionless legacy tags use fixed compatibility aliases, not newly observed direction.
LEGACY_TAG_MAP = {
    "impulse_move": "trend:impulse", "bos": "structure:bos_up",
    "choch": "structure:choch_up", "retest": "setup:breakout_retest",
    "accumulation": "setup:accumulation", "distribution": "setup:distribution",
    "false_breakout": "setup:false_breakout", "deep_correction": "setup:deep_correction",
    "trend_reversal": "setup:trend_reversal", "trend_continuation": "setup:trend_continuation",
    "premium_zone": "zone:premium", "discount_zone": "zone:discount",
    "range_bound": "trend:ranging", "breakout_continuation": "setup:trend_continuation",
    "slow_recovery": "setup:slow_recovery", "sharp_drop": "setup:sharp_drop",
    "order_block_reaction": "ob:bullish_mitigated", "fvg_fill": "fvg:filled",
    "liquidity_sweep": "liquidity:sell_side_swept",
}


def _normalize_pattern_tags(raw_tags: list) -> list[str]:
    if not isinstance(raw_tags, list):
        return ["other"]

    normalized: list[str] = []
    for tag in raw_tags:
        if isinstance(tag, str):
            tag = LEGACY_TAG_MAP.get(tag, tag)
        if isinstance(tag, str) and tag in PATTERN_TAGS:
            if tag not in normalized:
                normalized.append(tag)
        elif isinstance(tag, str) and tag != "other":
            logger.warning(f"Dropped unknown market history tag: {tag}")

    if not normalized:
        return ["other"]
    return normalized


def extract_pattern_signature(analysis_or_text: dict | str) -> dict | None:
    """Extract market logic tags and a short Russian summary from chart analysis or free text.

    The caller may pass either:
    - a dict from analyze_chart_screenshot(),
    - a free-form text string,
    - or a mixed payload dict containing both screenshot_analysis and user_text.
    """
    if isinstance(analysis_or_text, str):
        payload = {"user_text": analysis_or_text}
    else:
        payload = analysis_or_text

    system_prompt = (
        "You are an AI that extracts the underlying market logic from a chart analysis and/or a trader's text. "
        "Focus on price movement logic and market structure, not visual chart decorations. "
        "The summary MUST preserve any concrete price levels/zones mentioned in the input "
        "(they matter for later comparison), while tags themselves must never contain numbers. "
        "Pick 4-8 tags, but ONLY for categories where the input gives clear, unambiguous evidence. "
        "It is normal and expected to return tags from just 1-2 categories "
        "(e.g. only trend + structure) if that's all the input clearly supports. "
        "NEVER fabricate a tag just to cover a category — a missing category is better "
        "than a guessed one. When in doubt about a specific tag, omit it rather than guess. "
        "Use ONLY the following tags, and never invent additional tags. If none of them fit, return [\"other\"].\n\n"
        f"Allowed tags: {', '.join(PATTERN_TAGS)}\n\n"
        "Return only valid JSON with exactly these fields:\n"
        "{\n"
        "  \"tags\": [ ... ],\n"
        "  \"summary\": \"...\",\n"
        "  \"direction\": \"BUY\" | \"SELL\" | null\n"
        " }\n"
        "Determine direction from the intended trade logic in the source text/chart analysis: "
        "an upward reversal or long entry means BUY, a downward reversal or short entry means SELL. "
        "Do not confuse the preceding trend with the intended trade direction. "
        "Return null when the direction is absent, ambiguous, or conflicting. Never infer it from tags alone. "
        "The summary must be written in fluent Russian. No extra fields, no markdown, no explanation."
    )
    user_content = json.dumps(payload, ensure_ascii=False)
    text = _call_completion(
        system_prompt,
        user_content,
        label="market_history pattern signature",
        temperature=0.0,
        max_tokens=500,
        disable_thinking=True,
    )
    if text is None:
        return None

    try:
        raw_data = json.loads(text)
    except json.JSONDecodeError as e:
        logger.error(f"Invalid JSON from pattern signature AI: {e}")
        return None

    if not isinstance(raw_data, dict):
        logger.warning(f"Pattern signature AI returned non-dict: {raw_data!r}")
        return None

    raw_data = _ensure_russian_text_fields(raw_data, ["summary"], label="market_history pattern signature")

    tags = raw_data.get("tags")
    summary = raw_data.get("summary")
    if isinstance(summary, str):
        summary = _translate_text_to_russian_if_english(summary, label="market_history summary translation")
    if not isinstance(summary, str):
        logger.warning("Pattern signature AI returned invalid summary")
        return None

    validated_tags = _normalize_pattern_tags(tags) if isinstance(tags, list) else ["other"]
    result = {"tags": validated_tags, "summary": summary.strip(), "direction": raw_data.get("direction")}

    try:
        validated = PatternSignature.model_validate(result)
    except ValidationError as e:
        logger.error(f"Pattern signature validation failed: {e}")
        return None

    return validated.model_dump()


def rank_similar_market_situations(
    query_summary: str,
    query_tags: list[str],
    candidates: list[dict],
) -> list[dict] | None:
    """Rank similar market situations by logic and return up to 5 results.

    Note: the caller should pre-filter candidates to at most ~20 items before
    calling this function, to keep the prompt size reasonable.
    """
    system_prompt = (
        "You are a trader's memory assistant. You are given the current market situation "
        "and a list of past candidate situations. Your task is to rank the truly similar "
        "market movements by logic, not by wording or surface similarity. "
        "Tags are a rough hint, not ground truth — always judge similarity primarily from "
        "query_summary and candidate summary text, not from tag overlap alone. Two situations "
        "sharing a risk/zone tag but differing in trend or structure are NOT similar. "
        "Return at most 5 candidates, sorted from most to least similar. If none are genuinely similar, return an empty list. "
        "Do not invent similarity. Only choose candidates that are really relevant. "
        "Return strictly JSON: an array of objects with fields {\n"
        "  \"id\": int,\n"
        "  \"similarity_reason\": \"...\"\n"
        "}. The similarity_reason must be written in fluent Russian. No additional fields, no markdown."
    )
    user_payload = {
        "query_summary": query_summary,
        "query_tags": query_tags,
        "candidates": candidates,
    }
    user_content = json.dumps(user_payload, ensure_ascii=False)

    text = _call_completion(
        system_prompt,
        user_content,
        label="market_history rank candidates",
        # 800 токенов не хватает, когда в candidates 20 сделок + сигналов:
        # DeepSeek возвращает "Empty model response" (thinking не успевает),
        # а fallback gpt-4o-mini обрубает JSON на середине ("unterminated string").
        # 1500 — запас для полного JSON-массива с 5-ю результатами и reasons.
        max_tokens=1500,
        disable_thinking=True,
    )
    if text is None:
        return None

    try:
        result = json.loads(text)
    except json.JSONDecodeError as e:
        logger.error(f"Invalid JSON from similarity ranking AI: {e}")
        return None

    if not isinstance(result, list):
        logger.warning(f"Similarity ranking AI returned non-list: {result!r}")
        return None

    result = [
        _ensure_russian_text_fields(item, ["similarity_reason"], label="market_history rank candidates")
        if isinstance(item, dict)
        else item
        for item in result
    ]

    parsed_results: list[dict] = []
    for item in result:
        if not isinstance(item, dict):
            continue
        item_id = item.get("id")
        similarity_reason = item.get("similarity_reason")
        if isinstance(similarity_reason, str):
            similarity_reason = _translate_text_to_russian_if_english(
                similarity_reason,
                label="market_history similarity_reason translation",
            )
        if not isinstance(item_id, int) or not isinstance(similarity_reason, str):
            continue
        parsed_results.append({"id": item_id, "similarity_reason": similarity_reason.strip()})

    return parsed_results


def analyze_chart_screenshot(image_bytes: bytes, mime_type: str = "image/jpeg") -> dict | None:
    """Analyze a chart screenshot and return a structured SMC-style read.

    Returns a dict with keys: trend, market_structure, liquidity,
    order_blocks, fair_value_gaps, entry_idea, stop_loss, take_profit, risk.
    Returns None on any AI/network failure.
    """
    import base64

    image_b64 = base64.b64encode(image_bytes).decode("ascii")
    text = _call_vision_completion(image_b64, mime_type, label="chart screenshot analysis")
    if text is None:
        return None

    try:
        raw_data = json.loads(text)
    except json.JSONDecodeError as e:
        logger.error(f"Invalid JSON from vision AI for screenshot analysis: {e}")
        return None

    if not isinstance(raw_data, dict):
        logger.warning(f"Vision AI returned non-dict for screenshot analysis: {raw_data!r}")
        return None

    try:
        validated = ChartAnalysis.model_validate(raw_data)
    except ValidationError as e:
        logger.error(f"Screenshot analysis validation failed: {e}")
        return None

    return validated.model_dump()


# ---------------------------------------------------------------------------
# Gold news classification (relevance + severity + translation)
# ---------------------------------------------------------------------------
# This function was originally in telegram_handlers.py but was moved here
# to avoid circular imports (async_helpers needs it, telegram_handlers imports async_helpers).

_GOLD_NEWS_ENGLISH_KEYWORDS = [
    "Fed", "FOMC", "Federal Reserve", "Powell",
    "CPI", "inflation", "NFP", "non-farm payrolls",
    "ECB", "BOJ", "BOE", "SNB", "central bank",
    "USD", "EUR", "GBP", "JPY", "CHF",
    "gold", "XAUUSD", "bullion", "precious metals",
    "rate decision", "interest rate", "monetary policy",
    "Treasury", "bond yield", "10-year",
    "GDP", "recession", "economic slowdown",
    "safe haven", "geopolitical", "war", "conflict",
    "sanctions", "trade war", "tariff",
]

_GOLD_NEWS_SOURCE_COUNTRY = {
    "reuters": "🇺🇸",
    "forexlive": "🇺🇸",
    "cointelegraph": "🇺🇸",
    "bloomberg": "🇺🇸",
    "cnbc": "🇺🇸",
    "marketwatch": "🇺🇸",
    "financial times": "🇬🇧",
    "ft": "🇬🇧",
    "bbc": "🇬🇧",
    "wsj": "🇺🇸",
    "zero hedge": "🇺🇸",
    "dailyfx": "🇺🇸",
    "fxstreet": "🇪🇸",
}

_AI_COMBINED_PROMPT = (
    "You are filtering financial news for a Gold (XAUUSD) trading terminal. "
    "Given this headline: '{title}' — determine whether it has a DIRECT, "
    "MATERIAL impact on Gold/XAUUSD price specifically (not just because it "
    "mentions USD, EUR, GBP, or a generic macro topic — the news must actually "
    "matter for Gold). If relevant_to_gold is true, also classify the severity "
    "of this news for Gold trading as either \"CRITICAL\" (major, market-moving "
    "event — e.g. central bank rate decisions, war/conflict escalation, major "
    "CPI/NFP surprises, extreme volatility triggers) or \"HIGH\" (clearly "
    "relevant and worth knowing, but not an extreme market mover — e.g. routine "
    "data releases in line with expectations, minor central bank commentary, "
    "moderate technical levels). Only these two values are allowed for severity "
    "when relevant_to_gold is true. Then translate the headline into natural Russian. Keep "
    "these terms unchanged in the translation: "
    f"{', '.join(_GOLD_NEWS_ENGLISH_KEYWORDS)}. "
    "Respond with ONLY this JSON, no other text: "
    '{{"relevant_to_gold": true or false, "severity": "CRITICAL" or "HIGH", "translated_title": "..."}}. '
    "Respond with ONLY the JSON object below. Do not include any explanation, preamble, safety notice, or text before or after the JSON. Do not use markdown code fences."
)

# A separate prompt used by classify_gold_news_item (period report aggregation)
# which additionally allows a "MEDIUM" severity level so that the news-period
# selector can distinguish run-of-the-mill headlines from the truly important ones.
_AI_PERIOD_REPORT_GOLD_PROMPT = (
    "You are filtering financial news for a Gold (XAUUSD) trading terminal. "
    "Given this headline: '{title}' — determine whether it has a DIRECT, "
    "MATERIAL impact on Gold/XAUUSD price specifically (not just because it "
    "mentions USD, EUR, GBP, or a generic macro topic — the news must actually "
    "matter for Gold). If relevant_to_gold is true, also classify the severity "
    "of this news for Gold trading as one of: \"CRITICAL\" (major, market-moving "
    "event — e.g. central bank rate decisions, war/conflict escalation, major "
    "CPI/NFP surprises, extreme volatility triggers), \"HIGH\" (clearly "
    "relevant and worth knowing, but not an extreme market mover — e.g. routine "
    "data releases in line with expectations, minor central bank commentary, "
    "moderate technical levels), or \"MEDIUM\" (tangentially related or low-impact "
    "headlines that are still worth noting). Only these three values are allowed "
    "for severity when relevant_to_gold is true. Then translate the headline into "
    "natural Russian. Keep these terms unchanged in the translation: "
    f"{', '.join(_GOLD_NEWS_ENGLISH_KEYWORDS)}. "
    "Respond with ONLY this JSON, no other text: "
    '{{"relevant_to_gold": true or false, "severity": "CRITICAL" or "HIGH" or "MEDIUM", "translated_title": "...", "expected_direction": "UP" or "DOWN" or "NEUTRAL"}}. '
    "expected_direction is the expected effect of this headline on gold, ignoring subsequent price action. "
    "Respond with ONLY the JSON object below. Do not include any explanation, preamble, safety notice, or text before or after the JSON. Do not use markdown code fences."
)


def _process_gold_news_item(title: str) -> dict:
    """
    Send ONE request to the AI asking for relevance-to-gold, severity, and
    translation in a single JSON response.  Reuses the existing
    _call_completion helper from app/ai_analyzer.py.

    Returns {"relevant_to_gold": bool, "severity": str, "translated_title": str}
    On failure / invalid JSON — returns relevance False, severity HIGH, and no title.
    (fail closed — exclude the item from display entirely).
    """
    if not title:
        return {"relevant_to_gold": False, "severity": "HIGH", "translated_title": None}

    prompt = _AI_COMBINED_PROMPT.format(title=title)
    reply = _call_completion(
        prompt,
        title,
        label="gold_news_relevance_translate",
        max_tokens=500,
        task=ModelTask.CLASSIFY,
        disable_thinking=True,
    )

    if reply is None:
        logger.warning(f"AI call failed for Gold news item: {title[:60]!r} — excluding")
        return {"relevant_to_gold": False, "severity": "HIGH", "translated_title": None}

    try:
        data = json.loads(reply)
    except json.JSONDecodeError:
        logger.warning(f"AI returned invalid JSON for Gold news: {reply[:120]!r} — attempt 1 failed, retrying")
        reply2 = _call_completion(
            prompt,
            title,
            label="gold_news_relevance_translate",
            max_tokens=500,
            task=ModelTask.CLASSIFY,
            disable_thinking=True,
        )
        if reply2 is None:
            logger.warning(f"AI call failed for Gold news item on retry: {title[:60]!r} — excluding after 2 failed attempts")
            return {"relevant_to_gold": False, "severity": "HIGH", "translated_title": None}
        try:
            data = json.loads(reply2)
        except json.JSONDecodeError:
            logger.warning(f"AI returned invalid JSON for Gold news on retry: {reply2[:120]!r} — excluding after 2 failed attempts")
            return {"relevant_to_gold": False, "severity": "HIGH", "translated_title": None}
        reply = reply2

    relevant = data.get("relevant_to_gold", False)
    severity = data.get("severity")
    translated = data.get("translated_title")
    if not isinstance(relevant, bool):
        logger.warning(f"AI returned non-bool relevant_to_gold={relevant!r} — excluding")
        return {"relevant_to_gold": False, "severity": "HIGH", "translated_title": None}
    if not translated or not isinstance(translated, str):
        logger.warning("AI returned missing/invalid translated_title — excluding")
        return {"relevant_to_gold": False, "severity": "HIGH", "translated_title": None}
    if severity not in {"CRITICAL", "HIGH"}:
        logger.warning(f"AI returned missing/invalid severity={severity!r} — defaulting to HIGH")
        severity = "HIGH"

    # Same cheap Cyrillic guard as classify_gold_news_item: if the fast model
    # echoed the English headline instead of translating, re-ask it once.
    if not _looks_russian(translated):
        logger.warning(
            f"AI returned non-Cyrillic translated_title for Gold news "
            f"{translated[:60]!r} — retrying once"
        )
        retry_reply = _call_completion(
            prompt,
            title,
            label="gold_news_relevance_translate",
            max_tokens=500,
            task=ModelTask.CLASSIFY,
            disable_thinking=True,
        )
        if retry_reply is not None:
            try:
                retry_data = json.loads(retry_reply)
                retry_translated = retry_data.get("translated_title")
                if isinstance(retry_translated, str) and _looks_russian(retry_translated):
                    translated = retry_translated.strip()
            except json.JSONDecodeError:
                pass

    return {
        "relevant_to_gold": relevant,
        "severity": severity,
        "translated_title": translated.strip(),
    }


def classify_gold_news_direction(title: str) -> str | None:
    """Lazy backfill for selected old cache entries; does not reclassify relevance."""
    reply = _call_completion(
        'Determine the expected effect of the headline on gold BEFORE seeing price action. '
        'Return only JSON: {"expected_direction": "UP"|"DOWN"|"NEUTRAL"}. '
        'NEUTRAL means genuinely balanced/ambiguous expected impact.',
        title, label="gold_direction_backfill", task=ModelTask.CLASSIFY,
        disable_thinking=True, max_tokens=100,
    )
    try:
        value = json.loads(reply or "null")
        direction = value.get("expected_direction") if isinstance(value, dict) else None
        return direction if isinstance(direction, str) and direction in {"UP", "DOWN", "NEUTRAL"} else None
    except (ValueError, TypeError):
        return None


def classify_gold_news_item(title: str) -> dict:
    """
    Classify a single news headline for Gold relevance + severity + translation.

    Unlike _process_gold_news_item (used in the live bot dashboard, which only
    allows CRITICAL/HIGH), this variant also accepts MEDIUM so the period-report
    aggregation can distinguish run-of-the-mill headlines.

    Returns {"relevant_to_gold": bool, "severity": str, "translated_title": str}
    On failure returns relevance False, severity HIGH, and no title.
    """
    if not title:
        return {"relevant_to_gold": False, "severity": "HIGH", "translated_title": None}

    prompt = _AI_PERIOD_REPORT_GOLD_PROMPT.format(title=title)
    reply = _call_completion(
        prompt,
        title,
        label="gold_period_classify",
        task=ModelTask.CLASSIFY,
        disable_thinking=True,
    )

    if reply is None:
        logger.warning(f"classify_gold_news_item: AI call failed for {title[:60]!r}")
        return {"relevant_to_gold": False, "severity": "HIGH", "translated_title": None}

    try:
        data = json.loads(reply)
    except json.JSONDecodeError:
        logger.warning(f"classify_gold_news_item: invalid JSON {reply[:120]!r} — retrying")
        reply2 = _call_completion(
            prompt,
            title,
            label="gold_period_classify",
            task=ModelTask.CLASSIFY,
            disable_thinking=True,
        )
        if reply2 is None:
            return {"relevant_to_gold": False, "severity": "HIGH", "translated_title": None}
        try:
            data = json.loads(reply2)
        except json.JSONDecodeError:
            return {"relevant_to_gold": False, "severity": "HIGH", "translated_title": None}
        reply = reply2

    relevant = data.get("relevant_to_gold", False)
    severity = data.get("severity")
    translated = data.get("translated_title")

    if not isinstance(relevant, bool):
        logger.warning(f"classify_gold_news_item: non-bool relevant_to_gold={relevant!r}")
        return {"relevant_to_gold": False, "severity": "HIGH", "translated_title": None}
    if not translated or not isinstance(translated, str):
        logger.warning("classify_gold_news_item: missing/invalid translated_title")
        return {"relevant_to_gold": False, "severity": "HIGH", "translated_title": None}
    if severity not in {"CRITICAL", "HIGH", "MEDIUM"}:
        logger.warning(f"classify_gold_news_item: invalid severity={severity!r} — defaulting to HIGH")
        severity = "HIGH"

    # The fast flash model sometimes echoes the English headline instead of
    # translating it; the project requires Russian headlines. Cheap regex check
    # (no AI), then re-ask the cheap classifier once. Rare (~5% of items).
    if not _looks_russian(translated):
        logger.warning(
            f"classify_gold_news_item: translated_title not in Cyrillic "
            f"{translated[:60]!r} — retrying once"
        )
        retry_reply = _call_completion(
            prompt,
            title,
            label="gold_period_classify",
            task=ModelTask.CLASSIFY,
            disable_thinking=True,
        )
        if retry_reply is not None:
            try:
                retry_data = json.loads(retry_reply)
                retry_translated = retry_data.get("translated_title")
                if isinstance(retry_translated, str) and _looks_russian(retry_translated):
                    translated = retry_translated.strip()
            except json.JSONDecodeError:
                pass

    return {
        "relevant_to_gold": relevant,
        "severity": severity,
        "translated_title": translated.strip(),
        "expected_direction": data.get("expected_direction") if isinstance(data.get("expected_direction"), str) and data.get("expected_direction") in {"UP", "DOWN", "NEUTRAL"} else None,
    }
