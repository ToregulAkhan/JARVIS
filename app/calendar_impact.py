"""Rule-based (non-AI) verdicts for how a calendar event's ACTUAL figure
affects gold (XAUUSD). The verdict is always computed by code, never by the
AI model — see app/market_analysis.py's AI prompt, which is told to copy
these verdicts verbatim rather than infer its own.

Two independent things are produced for each event:
  - a PRE-release hint: which direction of a surprise would be bad/good for
    gold, before the number exists;
  - a POST-release verdict: 🔴/🟢/⚪ plus a one-line mechanism, once ACTUAL
    is known.
"""
from __future__ import annotations

import re
from typing import Literal

Polarity = Literal["higher_bad", "higher_good", "rate_decision", "tone_dependent", "unknown"]

# First matching keyword wins — more specific titles must come before more
# general ones (e.g. "core pce" before "pce", "non-farm" before "employment").
_EVENT_RULES: list[tuple[str, Polarity]] = [
    ("core cpi", "higher_bad"),
    ("cpi", "higher_bad"),
    ("core pce", "higher_bad"),
    ("pce price index", "higher_bad"),
    ("ppi", "higher_bad"),
    ("average hourly earnings", "higher_bad"),
    ("non-farm payrolls", "higher_bad"),
    ("non farm payrolls", "higher_bad"),
    ("nfp", "higher_bad"),
    ("adp employment", "higher_bad"),
    ("initial jobless claims", "higher_good"),
    ("continuing jobless claims", "higher_good"),
    ("unemployment claims", "higher_good"),
    ("unemployment rate", "higher_good"),
    ("gdp", "higher_bad"),
    ("retail sales", "higher_bad"),
    ("ism manufacturing", "higher_bad"),
    ("ism services", "higher_bad"),
    ("pmi", "higher_bad"),
    ("durable goods", "higher_bad"),
    ("consumer confidence", "higher_bad"),
    ("consumer sentiment", "higher_bad"),
    ("jolts", "higher_bad"),
    ("federal funds rate", "rate_decision"),
    ("fed funds rate", "rate_decision"),
    ("interest rate decision", "rate_decision"),
    # ECB/BOJ/PBOC/BOC/RBA/RBNZ/SNB rate decisions — same "rate_decision"
    # bucket as the Fed, but verdict_for_event() flips the hike/cut
    # direction for any currency other than USD (see _RATE_DECISION_FED_POLARITY).
    ("main refinancing rate", "rate_decision"),
    ("deposit facility rate", "rate_decision"),
    ("marginal lending rate", "rate_decision"),
    ("boj policy rate", "rate_decision"),
    ("policy rate", "rate_decision"),
    ("loan prime rate", "rate_decision"),
    ("official cash rate", "rate_decision"),
    ("cash rate", "rate_decision"),
    ("overnight rate", "rate_decision"),
    ("libor rate", "rate_decision"),
    ("fomc statement", "tone_dependent"),
    ("fomc press conference", "tone_dependent"),
    ("fomc", "tone_dependent"),
    ("fed chair", "tone_dependent"),
    ("powell", "tone_dependent"),
    # Tone-dependent for every central bank, not just the Fed — these carry
    # no reliable number-vs-forecast comparison, only rhetoric. Deliberately
    # AFTER the FOMC-specific rules above so "FOMC Press Conference" keeps
    # matching its own, more specific rule first.
    ("monetary policy statement", "tone_dependent"),
    ("press conference", "tone_dependent"),
    ("monetary policy report", "tone_dependent"),
    ("outlook report", "tone_dependent"),
]

_MECHANISM: dict[Polarity, tuple[str, str]] = {
    # (hot/above-forecast mechanism, cold/below-forecast mechanism) — generic
    # fallback for higher_bad/higher_good events that don't match a more
    # specific category below (e.g. Consumer Confidence, Durable Goods, JOLTS).
    "higher_bad": (
        "инфляция/данные горячее ожиданий → ФРС жёстче → доллар↑ → золото↓",
        "данные слабее ожиданий → ожидания смягчения ФРС растут → золото↑",
    ),
    "higher_good": (
        "данные слабее экономики → ожидания смягчения ФРС растут → золото↑",
        "данные крепче ожиданий → ФРС может быть жёстче → золото↓",
    ),
}

# Category-specific mechanism wording, keyed by event title keywords — more
# precise than the generic higher_bad/higher_good pair above: inflation
# releases get "инфляция горячее/холоднее", growth/activity releases get
# "экономика сильнее/слабее", and the labor-market (higher_good) releases
# get "рынок труда слабее/крепче" instead of a generic "данные" phrasing.
_INFLATION_KEYWORDS: tuple[str, ...] = ("cpi", "pce", "ppi", "average hourly earnings")
_GROWTH_KEYWORDS: tuple[str, ...] = (
    "non-farm payrolls", "non farm payrolls", "nfp", "adp employment",
    "gdp", "retail sales", "ism manufacturing", "ism services", "pmi",
)
_LABOR_WEAK_KEYWORDS: tuple[str, ...] = (
    "jobless claims", "unemployment claims", "unemployment rate",
)

_MECHANISM_INFLATION: tuple[str, str] = (
    "инфляция горячее ожиданий → ФРС жёстче → доллар↑ → золото↓",
    "инфляция холоднее ожиданий → ожидания смягчения ФРС растут → золото↑",
)
_MECHANISM_GROWTH: tuple[str, str] = (
    "экономика сильнее ожиданий → ФРС может быть жёстче → доллар↑ → золото↓",
    "экономика слабее ожиданий → ожидания смягчения ФРС растут → золото↑",
)
_MECHANISM_LABOR_WEAK_GOOD: tuple[str, str] = (
    "рынок труда слабее ожиданий → ожидания смягчения ФРС растут → золото↑",
    "рынок труда крепче ожиданий → ФРС может быть жёстче → доллар↑ → золото↓",
)


def _mechanism_pair(title: str, polarity: Polarity) -> tuple[str, str]:
    """(hot, cold) mechanism text for a higher_bad/higher_good event,
    picking the category-specific wording when the title matches one."""
    title_lower = (title or "").lower()
    if polarity == "higher_bad":
        if any(kw in title_lower for kw in _INFLATION_KEYWORDS):
            return _MECHANISM_INFLATION
        if any(kw in title_lower for kw in _GROWTH_KEYWORDS):
            return _MECHANISM_GROWTH
    elif polarity == "higher_good":
        if any(kw in title_lower for kw in _LABOR_WEAK_KEYWORDS):
            return _MECHANISM_LABOR_WEAK_GOOD
    return _MECHANISM[polarity]


# ---------------------------------------------------------------------------
# "Important events" star rating — OUR OWN tiering, independent of
# ForexFactory's own High/Medium impact tag (which is inconsistent: weekly
# jobless claims is tagged "Medium" even though markets react to it, while
# some genuinely second-tier releases are tagged "High"). Only ⭐⭐⭐/⭐⭐
# events are shown in the Market Analysis calendar block; ⭐ is noise there.
# ---------------------------------------------------------------------------
_STAR_3_KEYWORDS: tuple[str, ...] = (
    "federal funds rate", "fed funds rate", "interest rate decision",
    "fomc statement", "fomc press conference",
    "core cpi", "cpi",
    "non-farm payrolls", "non farm payrolls", "nfp",
    "unemployment rate",
    "average hourly earnings",
    "core pce", "pce price index",
)
_STAR_2_KEYWORDS: tuple[str, ...] = (
    "ppi",
    "gdp",
    "retail sales",
    "ism manufacturing", "ism services", "pmi",
    "jolts",
)

# "Advance GDP Price Index q/q" (the GDP deflator) is a DIFFERENT metric
# from "Advance GDP q/q" (growth) that happens to also match the "gdp"
# keyword above — it's not in our ⭐⭐⭐/⭐⭐ list at all, so the generic
# "gdp" match must not accidentally promote it to ⭐⭐. Deliberately scoped
# to GDP only (via is_gdp_price_index_variant, not a bare "price index"
# check) — PCE's full standard name IS "PCE Price Index", with no
# separate "plain PCE growth" sibling metric to disambiguate from, so a
# generic price-index guard would wrongly break normal PCE matching.
_PRICE_INDEX_RE = re.compile(r"\b(price index|deflator)\b", re.IGNORECASE)
_GDP_RE = re.compile(r"\bgdp\b", re.IGNORECASE)


def is_gdp_price_index_variant(title: str) -> bool:
    """Whether `title` is the GDP price index/deflator release (distinct
    from plain "GDP q/q" growth, which happens to share the "gdp"
    keyword). Shared with app.calendar_actuals' Core-style guard: a GDP
    event WITH this in its title must only match headlines that also
    have it, and vice versa — otherwise a plain "GDP grows 3.4%" headline
    gets misapplied as the GDP Price Index's own actual."""
    title = title or ""
    return bool(_GDP_RE.search(title)) and bool(_PRICE_INDEX_RE.search(title))


# ---------------------------------------------------------------------------
# Combo grouping — several calendar rows that are really ONE release for
# a trader (Fed Funds Rate + FOMC Statement + FOMC Press Conference; CPI +
# Core CPI; NFP + Unemployment Rate + Average Hourly Earnings; PCE + Core
# PCE; PPI + Core PPI) collapse into a single display row in
# app.market_analysis.build_calendar_impact_block(), instead of repeating
# the same release several times. The MAIN keyword picks which member's
# actual/forecast/previous the merged row shows (Core for inflation
# prints, NFP for the employment report, the rate itself for the Fed).
# ---------------------------------------------------------------------------
_COMBO_KEYWORDS: dict[str, tuple[str, ...]] = {
    "fed_decision": ("federal funds rate", "fed funds rate", "fomc statement", "fomc press conference"),
    "cpi": ("cpi",),
    "employment": ("non-farm payrolls", "non farm payrolls", "nfp", "unemployment rate", "average hourly earnings"),
    "pce": ("pce",),
    "ppi": ("ppi",),
}
_COMBO_MAIN_KEYWORDS: dict[str, tuple[str, ...]] = {
    "fed_decision": ("federal funds rate", "fed funds rate"),
    "cpi": ("core cpi",),
    "employment": ("non-farm payrolls", "non farm payrolls", "nfp"),
    "pce": ("core pce",),
    "ppi": ("core ppi",),
}
_COMBO_LABELS: dict[str, str] = {
    "fed_decision": "ФРС: ставка + заявление + пресс-конференция",
}


def combo_key(title: str) -> str | None:
    """Which combo (if any) this event title belongs to. None means it's
    shown standalone (GDP, Retail Sales, ISM, JOLTS have no combo)."""
    title_lower = (title or "").lower()
    for key, keywords in _COMBO_KEYWORDS.items():
        if any(keyword in title_lower for keyword in keywords):
            return key
    return None


def combo_is_main(combo_id: str, title: str) -> bool:
    """Whether `title` is the "headline" member of its combo — the one
    whose actual/forecast/previous the merged row displays."""
    title_lower = (title or "").lower()
    return any(keyword in title_lower for keyword in _COMBO_MAIN_KEYWORDS.get(combo_id, ()))


def combo_label(combo_id: str, member_titles: list[str]) -> str:
    """Display title for a merged combo row. Fixed wording for fed_decision
    (its members' raw titles are a less useful "Federal Funds Rate" to a
    reader); otherwise join the member titles (deduplicated, in order)."""
    if combo_id in _COMBO_LABELS:
        return _COMBO_LABELS[combo_id]
    seen: list[str] = []
    for title in member_titles:
        if title not in seen:
            seen.append(title)
    return " + ".join(seen)


def event_star_level(title: str) -> int:
    """3 = ⭐⭐⭐ (always shown), 2 = ⭐⭐ (shown), 1 = ⭐ (not shown in the
    Market Analysis calendar block — see app.calendar_engine._collect_window_rows)."""
    title_lower = (title or "").lower()
    if any(keyword in title_lower for keyword in _STAR_3_KEYWORDS):
        return 3
    if is_gdp_price_index_variant(title):
        return 1  # the GDP deflator is NOT in our ⭐⭐⭐/⭐⭐ list — only plain GDP growth is
    if any(keyword in title_lower for keyword in _STAR_2_KEYWORDS):
        return 2
    return 1


def classify_event(title: str) -> Polarity:
    """Resolve a calendar event title to its gold-impact rule. Purely
    keyword-based — no AI call, no network."""
    title_lower = (title or "").lower()
    for keyword, polarity in _EVENT_RULES:
        if keyword in title_lower:
            return polarity
    return "unknown"


_NUMBER_RE = re.compile(r"(-?\d+(?:[.,]\d+)?)\s*([%KkMmBb]?)")


def parse_value(raw: str | None) -> tuple[float, str] | None:
    """Parse a calendar value like "0.4%", "-275K", "1.2M", "3B", "4.50%".

    Returns (value, unit) where unit is "percent" (value already in
    percentage points) or "count" (value is the absolute number, K/M/B
    suffixes expanded). Returns None for empty/unparseable input — callers
    must treat that as "not available", never as zero.
    """
    if raw is None:
        return None
    text = str(raw).strip()
    if not text:
        return None
    match = _NUMBER_RE.search(text)
    if not match:
        return None
    try:
        number = float(match.group(1).replace(",", "."))
    except ValueError:
        return None
    suffix = match.group(2).upper()
    if "%" in text:
        return (number, "percent")
    multiplier = {"K": 1e3, "M": 1e6, "B": 1e9}.get(suffix, 1.0)
    return (number * multiplier, "count")


def compute_surprise(actual_raw: str | None, forecast_raw: str | None) -> dict | None:
    """Compare ACTUAL to FORECAST. Returns None if either side is missing
    or unparseable — callers must show "факт ещё не доступен", never guess.

    "in_line" (⚪, within tolerance) is:
      - |actual - forecast| < 0.1 percentage points for %-denominated values
      - |actual - forecast| < 10% of |forecast| for absolute values
    """
    actual = parse_value(actual_raw)
    forecast = parse_value(forecast_raw)
    if actual is None or forecast is None:
        return None
    actual_val, unit = actual
    forecast_val, _ = forecast
    diff = actual_val - forecast_val
    if unit == "percent":
        in_line = abs(diff) < 0.1
    else:
        in_line = abs(forecast_val) > 0 and abs(diff) / abs(forecast_val) < 0.10
        if forecast_val == 0:
            in_line = actual_val == 0
    return {
        "actual": actual_val,
        "forecast": forecast_val,
        "unit": unit,
        "diff": diff,
        "in_line": in_line,
        "direction": "above" if diff > 0 else "below" if diff < 0 else "equal",
    }


def pre_release_hint(polarity: Polarity, currency: str = "USD") -> str | None:
    """Short Russian line describing which surprise direction would be
    good/bad for gold, shown BEFORE the event has released. None if the
    event has no reliable directional rule (tone-dependent / unknown).

    `currency` matters for "rate_decision" the same way it does in
    verdict_for_event() — a hike/cut by a non-USD central bank moves gold
    the OPPOSITE way from a Fed hike/cut (see that function's docstring).
    """
    if polarity == "higher_bad":
        return "выше прогноза → 🔴, ниже → 🟢"
    if polarity == "higher_good":
        return "выше прогноза → 🟢, ниже → 🔴"
    if polarity == "rate_decision":
        is_fed = (currency or "USD").upper() == "USD"
        if is_fed:
            return "повышение ставки → 🔴, снижение → 🟢, без изменений → ⚪"
        return "повышение ставки → 🟢, снижение → 🔴, без изменений → ⚪"
    if polarity == "tone_dependent":
        return "⚪ зависит от тона"
    return None


def verdict_for_event(title: str, actual_raw: str | None, forecast_raw: str | None,
                       previous_raw: str | None, currency: str = "USD") -> dict:
    """Full post-release verdict for one calendar event.

    `currency` only matters for polarity=="rate_decision": a Fed hike
    strengthens the dollar directly (🔴 for gold), but a hike by any OTHER
    central bank strengthens THEIR currency against the dollar instead —
    the dollar (and therefore gold) moves the OPPOSITE way. Defaults to
    USD/Fed polarity for backward compatibility with callers that don't
    pass it.

    Returns {"emoji": "🔴"|"🟢"|"⚪", "text": str, "mechanism": str|None,
    "surprise": dict|None, "available": bool}. "available" is False when
    ACTUAL isn't published yet — "text" is then the Russian
    "факт ещё не доступен" placeholder, never a guessed verdict.
    """
    polarity = classify_event(title)

    if polarity == "tone_dependent":
        return {"emoji": "⚪", "text": "зависит от тона", "mechanism": None,
                "surprise": None, "available": True, "polarity": polarity}
    if polarity == "unknown":
        return {"emoji": "⚪", "text": "влияние неоднозначно", "mechanism": None,
                "surprise": None, "available": True, "polarity": polarity}

    actual = parse_value(actual_raw)
    if actual is None:
        return {"emoji": "⚪", "text": "факт ещё не доступен", "mechanism": None,
                "surprise": None, "available": False, "polarity": polarity}

    if polarity == "rate_decision":
        is_fed = (currency or "USD").upper() == "USD"
        previous = parse_value(previous_raw)
        forecast = parse_value(forecast_raw)
        actual_val = actual[0]
        prev_val = previous[0] if previous else None
        fcst_val = forecast[0] if forecast else None
        hike_emoji = "🔴" if is_fed else "🟢"
        cut_emoji = "🟢" if is_fed else "🔴"
        hike_mechanism = (
            "ставка ФРС выше → доллар↑, доходности↑ → золото↓" if is_fed
            else "ставка иностранного ЦБ выше → его валюта крепче → доллар слабее → золото↑"
        )
        cut_mechanism = (
            "ставка ФРС ниже → доллар↓, доходности↓ → золото↑" if is_fed
            else "ставка иностранного ЦБ ниже → его валюта слабее → доллар крепче → золото↓"
        )
        if prev_val is not None and actual_val > prev_val:
            return {"emoji": hike_emoji, "text": "повышение ставки", "mechanism": hike_mechanism,
                    "surprise": None, "available": True, "polarity": polarity}
        if prev_val is not None and actual_val < prev_val:
            return {"emoji": cut_emoji, "text": "снижение ставки", "mechanism": cut_mechanism,
                    "surprise": None, "available": True, "polarity": polarity}
        if fcst_val is not None and actual_val > fcst_val:
            return {"emoji": hike_emoji, "text": "выше прогноза", "mechanism": hike_mechanism,
                    "surprise": None, "available": True, "polarity": polarity}
        if fcst_val is not None and actual_val < fcst_val:
            return {"emoji": cut_emoji, "text": "ниже прогноза", "mechanism": cut_mechanism,
                    "surprise": None, "available": True, "polarity": polarity}
        return {"emoji": "⚪", "text": "без изменений, как и ожидалось", "mechanism": None,
                "surprise": None, "available": True, "polarity": polarity}

    surprise = compute_surprise(actual_raw, forecast_raw)
    if surprise is None:
        return {"emoji": "⚪", "text": "нет прогноза для сравнения", "mechanism": None,
                "surprise": None, "available": True, "polarity": polarity}

    hot_mechanism, cold_mechanism = _mechanism_pair(title, polarity)
    if surprise["in_line"]:
        return {"emoji": "⚪", "text": "в рамках ожиданий", "mechanism": None,
                "surprise": surprise, "available": True, "polarity": polarity}

    above_is_bad = polarity == "higher_bad"
    if surprise["direction"] == "above":
        emoji = "🔴" if above_is_bad else "🟢"
        mechanism = hot_mechanism
    else:
        emoji = "🟢" if above_is_bad else "🔴"
        mechanism = cold_mechanism
    text = "выше прогноза" if surprise["direction"] == "above" else "ниже прогноза"
    return {"emoji": emoji, "text": text, "mechanism": mechanism,
            "surprise": surprise, "available": True, "polarity": polarity}
