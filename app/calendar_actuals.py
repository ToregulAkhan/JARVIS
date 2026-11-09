"""Extract a calendar event's ACTUAL value from already-fetched RSS
headlines (FXStreet / Investinglive / ForexLive — see settings.RSS_FEEDS)
when the free ForexFactory feed doesn't provide it.

Confirmed (2026-10-29 live check): the free nfs.faireconomy.media mirror
NEVER populates "actual", even for events that released hours earlier —
this is the only source of real post-release numbers available without a
paid API. Regex first (cheap, deterministic); one AI call per event only
when regex finds nothing, and only among headlines already pre-filtered
by country/keyword/period (the AI never free-associates a number from an
unrelated headline).
"""
from __future__ import annotations

import json
import logging
import re
import threading
import time
from datetime import datetime, timedelta, timezone

from app.calendar_impact import (
    ADP_KEYWORDS, NFP_KEYWORDS, classify_event, is_adp_event, is_gdp_price_index_variant, parse_value,
)

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Short, display-friendly feed name — persisted as a "<Feed>: <headline>"
# prefix inside EconomicEvent.actual_source_title (no extra DB column),
# so the "(по FXStreet)" marker survives into later runs that reuse the
# archived fact instead of re-extracting it.
# ---------------------------------------------------------------------------
_SOURCE_SHORT_NAMES: tuple[tuple[str, str], ...] = (
    ("fxstreet", "FXStreet"),
    ("investinglive", "InvestingLive"),
    ("forexlive", "ForexLive"),
    ("federal reserve", "ФРС"),
)


def short_source_name(raw_source: str | None) -> str | None:
    low = (raw_source or "").lower()
    for key, label in _SOURCE_SHORT_NAMES:
        if key in low:
            return label
    return None


def _tag_source_title(title: str, raw_source: str | None) -> str:
    feed = short_source_name(raw_source)
    return f"{feed}: {title}" if feed else title


def source_feed_label(actual_source_title: str | None) -> str | None:
    """Recover the short feed name from a stored "<Feed>: <headline>"
    title — used by display code, including on a LATER run that's reusing
    an already-archived fact rather than re-extracting it."""
    if not actual_source_title:
        return None
    for _key, label in _SOURCE_SHORT_NAMES:
        if actual_source_title.startswith(f"{label}: "):
            return label
    return None


# ---------------------------------------------------------------------------
# Country guard (defensive #1): a headline may only supply "actual" for a
# currency if it explicitly names that currency's country/bank — otherwise
# "Egypt CBE Interest Rate Decision ... Actual (20%)" would get attached to
# a USD Federal Funds Rate event just because both mention "rate decision".
# "powell" is included too — a headline naming the sitting Fed chair
# ("Powell set to signal a December rate cut") is unambiguously about the
# Fed even when it never spells out "Fed"/"US" itself.
# ---------------------------------------------------------------------------
_CURRENCY_COUNTRY_TOKENS: dict[str, tuple[str, ...]] = {
    "USD": ("u.s.", "us ", "united states", "america", "fed ", "fomc", "federal reserve", "powell"),
    "EUR": ("eurozone", "euro area", "ecb", "europe"),
    "GBP": ("u.k.", "uk ", "britain", "british", "boe", "sterling"),
    "JPY": ("japan", "boj"),
    "CNY": ("china", "chinese", "pboc"),
    "CAD": ("canada", "boc"),
    "AUD": ("australia", "rba"),
    "NZD": ("new zealand", "rbnz"),
    "CHF": ("switzerland", "swiss", "snb"),
    "RUB": ("russia", "cbr"),
}


def _headline_matches_country(headline_lower: str, currency: str) -> bool:
    tokens = _CURRENCY_COUNTRY_TOKENS.get(currency)
    if not tokens:
        return False
    return any(token in headline_lower for token in tokens)


# ---------------------------------------------------------------------------
# Event -> headline search terms. Ordered most-specific-first (mirrors
# app/calendar_impact.py's _EVENT_RULES pattern) so "core cpi" matches
# before the more general "cpi".
# ---------------------------------------------------------------------------
_EVENT_SEARCH_TERMS: list[tuple[str, tuple[str, ...]]] = [
    # Search terms deliberately drop "core"/"headline" qualifiers — the
    # separate Core-vs-headline guard below (_CORE_RE) decides acceptance,
    # so a search term doesn't need to anticipate word order ("PCE core"
    # vs "core PCE").
    ("core cpi", ("cpi", "consumer price")),
    ("cpi", ("cpi", "consumer price")),
    ("core pce", ("pce",)),
    ("pce price index", ("pce",)),
    ("ppi", ("ppi", "producer price")),
    # ADP before NFP: its FF title also contains "non-farm employment change".
    *[(kw, ("adp",)) for kw in ADP_KEYWORDS],
    *[(kw, ("nonfarm payroll", "non-farm payroll", "nonfarm employment", "non-farm employment", "nfp", "payroll"))
      for kw in NFP_KEYWORDS],
    ("average hourly earnings", ("average hourly earnings", "hourly earnings")),
    ("unemployment rate", ("unemployment rate",)),
    ("initial jobless claims", ("initial jobless claim", "initial claim")),
    ("continuing jobless claims", ("continuing jobless claim", "continuing claim")),
    ("unemployment claims", ("jobless claim", "unemployment claim")),
    ("retail sales", ("retail sales",)),
    ("gdp", ("gdp",)),
    ("ism manufacturing", ("ism manufacturing", "manufacturing pmi")),
    ("ism services", ("ism services", "services pmi")),
    ("jolts", ("jolts", "job opening")),
    ("federal funds rate", ("fed funds rate", "interest rate", "rate decision", "fomc", "rate")),
    ("fed funds rate", ("fed funds rate", "interest rate", "rate decision", "fomc", "rate")),
]


def _event_search_terms(event_title: str) -> tuple[str, ...] | None:
    title_lower = (event_title or "").lower()
    for keyword, terms in _EVENT_SEARCH_TERMS:
        if keyword in title_lower:
            return terms
    return None


# ---------------------------------------------------------------------------
# Core vs. headline guard (defensive #2) + period guard (m/m vs q/q vs y/y).
# ---------------------------------------------------------------------------
_CORE_RE = re.compile(r"\bcore\b", re.IGNORECASE)

_PERIOD_SYNONYMS: dict[str, tuple[str, ...]] = {
    "m/m": ("m/m", "mom", "month-over-month", "monthly", "month on month"),
    "q/q": ("q/q", "qoq", "quarter-over-quarter", "quarterly", "quarter", "annualized"),
    "y/y": ("y/y", "yoy", "year-over-year", "annual", "yearly"),
}


def _event_period_token(event_title: str) -> str | None:
    title_lower = (event_title or "").lower()
    for token in ("m/m", "q/q", "y/y"):
        if token in title_lower:
            return token
    return None


def _headline_matches_period(headline_lower: str, period: str | None) -> bool:
    if period is None:
        return True
    return any(syn in headline_lower for syn in _PERIOD_SYNONYMS.get(period, (period,)))


def _headline_has_other_period(headline_lower: str, period: str | None) -> bool:
    """True if the headline names a DIFFERENT period (an m/m event vs "YoY",
    "annual"...). Whole words only: "annual" must not hit "annualized"."""
    if period is None:
        return False
    return any(
        re.search(rf"(?<![a-z]){re.escape(syn)}(?![a-z])", headline_lower)
        for other, synonyms in _PERIOD_SYNONYMS.items() if other != period
        for syn in synonyms
    )


def _headline_mentions_other_country(headline_lower: str, currency: str) -> bool:
    return any(
        token in headline_lower
        for other, tokens in _CURRENCY_COUNTRY_TOKENS.items() if other != currency
        for token in tokens
    )


# ---------------------------------------------------------------------------
# Revision guard (defensive #3): never pick up a number that is actually a
# restated PRIOR figure ("revised from 3.0% to 3.4%", "prior reading 0.2%").
# ---------------------------------------------------------------------------
_REVISION_WORDS_RE = re.compile(r"\b(prior|previous|revised|rev\.?|from)\b", re.IGNORECASE)


def _is_revision_context(text: str, match_start: int, lookback: int = 12) -> bool:
    window = text[max(0, match_start - lookback):match_start]
    return bool(_REVISION_WORDS_RE.search(window))


# ---------------------------------------------------------------------------
# Sanity check: the extracted number must share the forecast's/previous's
# unit and not be an implausible multiple of it.
# ---------------------------------------------------------------------------
def _passes_sanity(actual_val: float, unit: str, forecast_raw: str | None, previous_raw: str | None) -> bool:
    reference = parse_value(forecast_raw) or parse_value(previous_raw)
    if reference is None:
        return True  # nothing to compare against — same tolerance as calendar_impact's own verdict logic
    ref_val, ref_unit = reference
    if ref_unit != unit:
        return False
    if unit == "percent":
        return abs(actual_val - ref_val) <= 2.0
    if ref_val == 0:
        return actual_val == 0
    ratio = abs(actual_val / ref_val)
    return 0.2 <= ratio <= 5.0


# ---------------------------------------------------------------------------
# Regex extraction — plain (non-rate) events: "<actual> vs <forecast> expected"
# or FXStreet's auto-generated "... Actual (<actual>)".
# ---------------------------------------------------------------------------
_COMPARISON_RE = re.compile(
    r"([+-]?\d+(?:\.\d+)?)\s*(%|[KkMmBb])?(?:\s*(?:m/m|q/q|y/y|annualized))?[\s,]*(?:vs\.?|versus)\s*"
    r"[+-]?\d+(?:\.\d+)?\s*(?:%|[KkMmBb])?\s*(?:expected|est\.?|estimate[sd]?|forecast|consensus)",
    re.IGNORECASE,
)
_ACTUAL_PAREN_RE = re.compile(r"actual\s*\(\s*([+-]?\d+(?:\.\d+)?)\s*(%|[KkMmBb])?\s*\)", re.IGNORECASE)
# FXStreet prose: "Nonfarm Payrolls rose by 165K ..., above expectations (59K)".
# Count changes (K/M/B) only — "rose by 0.1%" on a rate is a delta, not the print.
_MOVE_BY_RE = re.compile(
    r"\b(rose|rises?|increased|increases|grew|grows|added|adds|gained|gains|"
    r"fell|falls|declined|declines|dropped|drops|decreased|decreases|lost|loses)\s+(?:by\s+)?"
    r"([+-]?\d+(?:\.\d+)?)\s*([KkMmBb])\b",
    re.IGNORECASE,
)
_DOWN_VERBS = ("fell", "fall", "declin", "drop", "decreas", "lost", "lose")
_EXPECTATION_WORD_RE = re.compile(r"\b(expect\w*|forecast\w*|consensus|estimate[sd]?|est\.)", re.IGNORECASE)


def _extract_comparison_actual(headline: str, forecast_raw: str | None, previous_raw: str | None) -> str | None:
    for m in _COMPARISON_RE.finditer(headline):
        if _is_revision_context(headline, m.start(1)):
            continue
        candidate = m.group(1) + (m.group(2) or "")
        parsed = parse_value(candidate)
        if parsed is None or not _passes_sanity(parsed[0], parsed[1], forecast_raw, previous_raw):
            continue
        return candidate
    m = _ACTUAL_PAREN_RE.search(headline)
    if m and not _is_revision_context(headline, m.start(1)):
        candidate = m.group(1) + (m.group(2) or "")
        parsed = parse_value(candidate)
        if parsed and _passes_sanity(parsed[0], parsed[1], forecast_raw, previous_raw):
            return candidate
    if _EXPECTATION_WORD_RE.search(headline):
        m = _MOVE_BY_RE.search(headline)
        if m and not _is_revision_context(headline, m.start(2)):
            sign = "-" if m.group(1).lower().startswith(_DOWN_VERBS) else ""
            candidate = sign + m.group(2).lstrip("+-") + m.group(3).upper()
            parsed = parse_value(candidate)
            if parsed and _passes_sanity(parsed[0], parsed[1], forecast_raw, previous_raw):
                return candidate
    return None


# ---------------------------------------------------------------------------
# Regex extraction — rate-decision events: ranges, "upper bound", hold/hike/cut.
# ---------------------------------------------------------------------------
_RATE_UPPER_BOUND_RE = re.compile(r"(\d+\.\d{1,2})\s*%\s*upper bound", re.IGNORECASE)
_RATE_RANGE_RE = re.compile(r"(\d+\.\d{1,2})\s*%?\s*(?:-|–|to)\s*(\d+\.\d{1,2})\s*%")
_RATE_UNCHANGED_RE = re.compile(r"\b(holds?|keeps?|leaves?|left|kept)\b[^.]{0,20}\bunchanged\b", re.IGNORECASE)
_RATE_HIKE_RE = re.compile(r"\b(hikes?|raises?|lifts?)\b[^.]{0,20}?(\d+(?:\.\d+)?)\s*(?:bp|bps|basis points?)", re.IGNORECASE)
_RATE_CUT_RE = re.compile(r"\b(cuts?|lowers?|trims?)\b[^.]{0,20}?(\d+(?:\.\d+)?)\s*(?:bp|bps|basis points?)", re.IGNORECASE)


def _extract_rate_actual(headline: str, forecast_raw: str | None, previous_raw: str | None) -> str | None:
    m = _RATE_UPPER_BOUND_RE.search(headline)
    if m:
        return f"{float(m.group(1)):.2f}%"
    m = _RATE_RANGE_RE.search(headline)
    if m:
        lo, hi = float(m.group(1)), float(m.group(2))
        return f"{max(lo, hi):.2f}%"
    if _RATE_UNCHANGED_RE.search(headline):
        reference = previous_raw or forecast_raw
        return reference or None
    m = _RATE_HIKE_RE.search(headline)
    if m:
        prev = parse_value(previous_raw)
        if prev:
            return f"{prev[0] + float(m.group(2)) / 100:.2f}%"
    m = _RATE_CUT_RE.search(headline)
    if m:
        prev = parse_value(previous_raw)
        if prev:
            return f"{prev[0] - float(m.group(2)) / 100:.2f}%"
    return None


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------

def filter_candidate_news(
    event_title: str, currency: str, news_items: list[dict], *,
    period_mode: str = "require", reject_other_countries: bool = False,
) -> list[dict]:
    """News items passing the country + event-keyword + core + period
    guards — the ONLY pool the AI fallback is ever allowed to see.

    Previews (app.calendar_preview) rarely spell out "m/m", so they use
    period_mode="exclude_other" (drop only headlines naming a different
    period) and reject_other_countries=True (drop "Canada ..." etc.)."""
    search_terms = _event_search_terms(event_title)
    if search_terms is None:
        return []
    period = _event_period_token(event_title)
    wants_core = bool(_CORE_RE.search(event_title or ""))
    # "Advance GDP Price Index q/q" (the deflator) vs "Advance GDP q/q"
    # (growth) — same keyword match ("gdp"), different metric. Without
    # this, a plain "US GDP grows 3.4%" headline (about growth) would get
    # misapplied as the GDP Price Index event's own actual, and vice versa.
    wants_gdp_price_index = is_gdp_price_index_variant(event_title)
    wants_adp = is_adp_event(event_title)

    candidates = []
    for item in news_items:
        title = item.get("title") or ""
        lower = title.lower()
        if not _headline_matches_country(lower, currency):
            continue
        if reject_other_countries and _headline_mentions_other_country(lower, currency):
            continue
        if not any(term in lower for term in search_terms):
            continue
        if bool(_CORE_RE.search(lower)) != wants_core:
            continue
        if is_gdp_price_index_variant(title) != wants_gdp_price_index:
            continue
        # ADP private payrolls vs official NFP: both say "payrolls".
        if is_adp_event(title) != wants_adp:
            continue
        if period_mode == "exclude_other":
            if _headline_has_other_period(lower, period):
                continue
        elif not _headline_matches_period(lower, period):
            continue
        candidates.append(item)
    return candidates


def extract_actual_from_news(
    event_title: str, currency: str, forecast_raw: str | None, previous_raw: str | None,
    news_items: list[dict],
) -> dict | None:
    """Regex-only pass. Returns {"actual": str, "source": "news_regex",
    "source_title": str} or None — never guesses when nothing qualifies."""
    candidates = filter_candidate_news(event_title, currency, news_items)
    is_rate = classify_event(event_title) == "rate_decision"
    for item in candidates:
        title = item.get("title") or ""
        actual = (
            _extract_rate_actual(title, forecast_raw, previous_raw) if is_rate
            else _extract_comparison_actual(title, forecast_raw, previous_raw)
        )
        if actual:
            return {
                "actual": actual, "source": "news_regex",
                "source_title": _tag_source_title(title, item.get("source")),
            }
    return None


_AI_PROMPT = """You are extracting ONE economic-calendar "actual" figure from pre-filtered news headlines.
Event: {event_title}
Forecast: {forecast}
Previous: {previous}

Headlines (already filtered to this exact event and country — pick the ACTUAL released
figure for THIS event, never a different metric, never a PRIOR/revised restatement of
an old figure):
{headlines}

Respond ONLY with JSON: {{"actual": "<value with its unit, e.g. '0.4%' or '254K'>", "source_title": "<the exact headline you used>"}}
If none of the headlines actually state this event's released figure, respond {{"actual": null, "source_title": null}}.
Do not add anything else."""


def ai_extract_actual(
    event_title: str, currency: str, forecast_raw: str | None, previous_raw: str | None,
    candidates: list[dict],
) -> dict | None:
    """One AI call, over an ALREADY pre-filtered candidate pool (see
    filter_candidate_news) — the model picks among headlines regex missed,
    it never searches raw news itself. Still sanity-checked afterwards."""
    if not candidates:
        return None
    from app.ai_analyzer import ModelTask, _call_completion

    headlines_text = "\n".join(f"- {c.get('title', '')}" for c in candidates[:5])
    prompt = _AI_PROMPT.format(
        event_title=event_title, forecast=forecast_raw or "—", previous=previous_raw or "—",
        headlines=headlines_text,
    )
    reply = _call_completion(
        prompt, prompt, label="calendar_actual_extract", task=ModelTask.CLASSIFY,
        disable_thinking=True, max_tokens=150,
    )
    if not reply:
        return None
    try:
        data = json.loads(reply.replace("```json", "").replace("```", "").strip())
    except (json.JSONDecodeError, TypeError):
        return None
    actual = data.get("actual")
    source_title = data.get("source_title")
    if not actual or not isinstance(actual, str):
        return None
    parsed = parse_value(actual)
    if parsed is None or not _passes_sanity(parsed[0], parsed[1], forecast_raw, previous_raw):
        logger.warning("calendar_actuals: AI actual %r failed sanity check for %r", actual, event_title)
        return None
    matched = next((c for c in candidates if c.get("title") == source_title), None)
    tagged_title = _tag_source_title(source_title or "", matched.get("source") if matched else None)
    return {"actual": actual, "source": "news_ai", "source_title": tagged_title}


# ---------------------------------------------------------------------------
# Shared regex -> AI pipeline (Market Analysis run + background RSS job).
# ---------------------------------------------------------------------------
AI_RETRY_INTERVAL_SECONDS = 30 * 60
NEWS_LOOKBACK_HOURS = 30
_ai_attempts: dict[str, float] = {}  # event key -> monotonic time of last AI call
_ai_attempts_lock = threading.Lock()


def event_key(currency: str, title: str, time_utc: datetime | str) -> str:
    ts = time_utc.isoformat() if isinstance(time_utc, datetime) else str(time_utc)
    return f"{currency}|{title}|{ts}"


def _claim_ai_slot(key: str) -> bool:
    """At most one AI extraction per event per AI_RETRY_INTERVAL_SECONDS."""
    now = time.monotonic()
    with _ai_attempts_lock:
        last = _ai_attempts.get(key)
        if last is not None and now - last < AI_RETRY_INTERVAL_SECONDS:
            return False
        _ai_attempts[key] = now
        return True


def find_actual(
    event_title: str, currency: str, forecast_raw: str | None, previous_raw: str | None,
    news_items: list[dict], *, key: str, allow_ai: bool = True,
) -> tuple[dict | None, bool]:
    """Regex first; AI only if regex found nothing, there are candidates and
    the per-event throttle allows it. Returns (result, ai_was_called)."""
    result = extract_actual_from_news(event_title, currency, forecast_raw, previous_raw, news_items)
    if result is not None or not allow_ai:
        return result, False
    candidates = filter_candidate_news(event_title, currency, news_items)
    if not candidates or not _claim_ai_slot(key):
        return None, False
    return ai_extract_actual(event_title, currency, forecast_raw, previous_raw, candidates), True


def recent_news_items(db, now: datetime, lookback_hours: int = NEWS_LOOKBACK_HOURS,
                      limit: int = 300) -> list[dict]:
    from app.models import News

    cutoff = (now - timedelta(hours=lookback_hours)).replace(tzinfo=None)
    rows = (
        db.query(News)
        .filter(News.archived_at.is_(None), News.published_at >= cutoff)
        .order_by(News.published_at.desc())
        .limit(limit)
        .all()
    )
    return [{"title": n.title, "source": n.source,
             "published_at": n.published_at.replace(tzinfo=timezone.utc) if n.published_at else None}
            for n in rows]


def fill_pending_week_actuals(db, now_utc: datetime | None = None) -> int:
    """Background pass: for this week's important events that already
    released but still have no actual, extract it from stored RSS headlines
    and persist into EconomicEvent. Returns how many were filled."""
    from app.calendar_engine import get_current_week_events

    now_utc = now_utc or datetime.now(timezone.utc)
    rows, _ = get_current_week_events(db=db, now_utc=now_utc)
    pending = [r for r in rows if r["time_utc"] <= now_utc and not r.get("actual")]
    if not pending:
        return 0
    news_items = recent_news_items(db, now_utc)
    if not news_items:
        return 0
    filled = 0
    for row in pending:
        result, _ = find_actual(
            row["event"], row["currency"], row.get("forecast"), row.get("previous"), news_items,
            key=event_key(row["currency"], row["event"], row["time_utc"]),
        )
        if result is None:
            continue
        persist_actual(
            db, row["currency"], row["event"], row["time_utc"], row.get("importance") or "High",
            row.get("forecast"), row.get("previous"), row.get("country") or "",
            result["actual"], result["source"], result["source_title"],
        )
        filled += 1
    return filled


def persist_actual(
    db, currency: str, title: str, time_utc: datetime, importance: str,
    forecast_raw: str | None, previous_raw: str | None, country_ru: str,
    actual: str, source: str, source_title: str | None,
) -> None:
    """Upsert into EconomicEvent — same dedup_key scheme as
    app.calendar_engine.archive_calendar_events() (currency|title|local-at-+05:00
    isoformat) so this write merges with, rather than duplicates, whatever
    the periodic archive job already stored."""
    from app.models import EconomicEvent, _utc_now

    local_dt = time_utc.astimezone(timezone(timedelta(hours=5)))
    dedup_key = f"{currency}|{title}|{local_dt.isoformat()}"

    existing = db.query(EconomicEvent).filter_by(dedup_key=dedup_key).first()
    if existing:
        existing.actual = actual
        existing.actual_source = source
        existing.actual_source_title = source_title
        existing.fetched_at = _utc_now()
    else:
        db.add(EconomicEvent(
            event_date=local_dt.replace(tzinfo=None), currency=currency, country_ru=country_ru,
            title=title, importance=importance, forecast=forecast_raw or "", previous=previous_raw or "",
            actual=actual, actual_source=source, actual_source_title=source_title, dedup_key=dedup_key,
        ))
    db.commit()
