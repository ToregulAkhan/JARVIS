"""Conservative numeric grounding of prose against the actual prompt payload.

Historical pattern examples are deliberately NOT evidence for this report.
An unsupported price/percentage invalidates the AI narrative, not measured data.
"""
import math
import re
from copy import deepcopy

NUMBER = r"[+−-]?(?:\d{1,3}(?:[\u00a0\u202f ,]\d{3})+(?:[.,]\d+)?|\d+(?:[.,]\d+)?)"
TOKEN = re.compile(rf"(?P<prefix>[$€])?\s*(?P<value>{NUMBER})\s*(?P<unit>%|базисн\w*\s+пункт\w*|б\.?\s*п\.?|bps?\b|basis points?\b|USD\b|доллар\w*|[$€])?", re.I)
PRICE_CONTEXT = re.compile(r"(?:цен\w*|золот\w*|нефт\w*|серебр\w*|уров\w*|достиг\w*|поддерж\w*|сопротив\w*|торгу\w*|price|gold|level|silver|oil)[^.!?\n]{0,50}$", re.I)

LEVEL_ABOVE = re.compile(rf"выше\s*\$?\s*({NUMBER})", re.I)
LEVEL_BELOW = re.compile(rf"ниже\s*\$?\s*({NUMBER})", re.I)
LEVEL_NOT_HELD_ABOVE = re.compile(rf"не\s+\w*(?:смогл|удержал|устоял)\w*[^.!?\n]{{0,40}}?выше\s*\$?\s*({NUMBER})", re.I)
LEVEL_BREACHED = re.compile(rf"проб(?:и[лво]\w*|ива\w*)[^.!?\n]{{0,20}}?\$?\s*({NUMBER})", re.I)

# The prompt explicitly asks for forward-looking scenarios ("what happens if
# the situation intensifies, and what if it fades") — those legitimately say
# "could go above $4,200" / "a break below $3,958 opens the door to ..." for
# levels the period never touched. Only a claim about the CURRENT state is a
# grounding violation; conditional/scenario language is exempt.
SCENARIO_MARKERS = re.compile(
    r"если\b|в случае|способн\w*|сможет\w*|может\s+(?:уйти|выйти|пробить|протестировать|вернуться)|"
    r"при (?:деэскалации|эскалации|пробое|прорыве)|баланс риск\w*|"
    r"открыва\w*\s+путь|активир\w*\s+цел\w*|для\s+(?:роста|падения|отскока)|"
    r"импульс\w*\s+для|сценари\w*|перспектив\w*", re.I)

YIELD_CHANGE_VERB_SRC = (
    r"вырос\w*|упал\w*|сниз\w*|повысил\w*|увеличил\w*|уменьш\w*|измени\w*|"
    r"rose\b|fell\b|increased\b|decreased\b|rising\b|falling\b")
# Tightly bound: the yield word, then a change verb, then a %-number, all
# within one short run — NOT "sentence contains all three independently",
# which flagged "доходности ... не изменились, DXY вырос на 0.27%" (a
# different market's % change, same sentence) as a yield-in-percent claim.
YIELD_PCT_CHANGE = re.compile(
    rf"(?:доходност\w*|yield\w*)(?:(?!\.|!|\?)[^,;]){{0,35}}?(?:{YIELD_CHANGE_VERB_SRC})"
    rf"[^.!?\n]{{0,15}}?({NUMBER})\s*%", re.I)

# The prompt tells the AI never to write these JSON key names into prose —
# a model that leaks "(cross_asset)" or "(significant)" into a sentence is
# citing its own input schema instead of describing the market in plain
# language. Finite, explicit list (not a generic snake_case heuristic) to
# avoid flagging unrelated words.
FORBIDDEN_FIELD_NAMES = (
    "cross_asset", "news_ids", "technical_period", "market_reaction",
    "breadth_scope", "reaction_type", "horizon_from_ai", "source_tier",
    "expected_direction", "sentiment_vs_technical", "data_quality",
    "numeric_validation", "range_position_pct", "change_pct", "significant",
    "technical", "breadth", "horizon",
)
FIELD_NAME_LEAK = re.compile(
    r"\b(?:" + "|".join(re.escape(name) for name in FORBIDDEN_FIELD_NAMES) + r")\b", re.I)

# "от $3,989 до $4,061 (+1%)" / "с 3989 до 4061, +1%" — the model's own
# arithmetic on a price pair it already stated, which it sometimes gets
# wrong. Groups: (from price, to price, stated signed % — '%'' itself stays
# outside the group so only the number gets spliced out when correcting it).
PRICE_PAIR_PCT = re.compile(
    rf"(?:от|с)\s*\$?({NUMBER})\s*(?:до|к|→|->)\s*\$?({NUMBER})\s*[,(]\s*([+−-]?{NUMBER})\s*%\s*\)?", re.I)
ARITHMETIC_TOLERANCE_PP = 0.15

# Historical/past-period review language ("итоги третьего квартала", "обзор за
# прошлый год") describing OLD episodes, not this report's period — a
# legitimate factor must be about what happened in the selected window, not a
# retrospective aside about a prior quarter/year.
RETROSPECTIVE_REVIEW = re.compile(
    r"(?:итог\w*|обзор\w*|результат\w*|анализ\w*)\s+(?:за\s+)?(?:прошл\w*|предыдущ\w*|минувш\w*)\s*"
    r"(?:квартал\w*|год\w*|месяц\w*)|"
    r"в\s+прошл\w*\s+(?:квартал\w*|год\w*)|"
    r"ретроспектив\w*|"
    r"\bQ[1-4]\s*20\d{2}\b|"
    r"(?:итог\w*|результат\w*)\s+20\d{2}\s+год\w*",
    re.I)


def fix_price_pair_percent(text):
    """Recompute the implied % change from a stated price pair and correct
    a wrong headline number — but only the number, nothing else in the
    sentence; the AI did the subtraction wrong, the prices themselves stay."""
    def repl(match):
        start, end = number_value(match[1])[0], number_value(match[2])[0]
        if start == 0:
            return match[0]
        stated = number_value(match[3])[0]
        actual = round((end / start - 1) * 100, 1)
        if abs(actual - stated) <= ARITHMETIC_TOLERANCE_PP:
            return match[0]
        fixed = f"{'+' if actual >= 0 else ''}{actual}"
        full = match[0]
        rel_start, rel_end = match.start(3) - match.start(0), match.end(3) - match.start(0)
        return full[:rel_start] + fixed + full[rel_end:]
    return PRICE_PAIR_PCT.sub(repl, text)


def fix_arithmetic_in_report(report):
    for key in ("main_reasons", "positive_factors", "negative_factors"):
        report[key] = [fix_price_pair_percent(item) for item in report.get(key, [])]
    report["general_analysis"] = fix_price_pair_percent(report.get("general_analysis", ""))
    for factor in report.get("factors", []):
        factor["text"] = fix_price_pair_percent(factor.get("text", ""))
    return report


def is_retrospective_review(text):
    """A factor built from a retrospective review of a PAST quarter/year
    (not this report's own period) is backward-looking filler, not a driver
    of the selected window."""
    return bool(RETROSPECTIVE_REVIEW.search(text))


# Internal DB identifiers ("(news_id 3045)", "новость 3045") leaking into
# reader-facing prose — a source name is useful context, a raw row ID is not.
NEWS_ID_MENTION = re.compile(r"\s?\(?\s*(?:news_id\s*[:#]?\s*|новост\w*\s+)(\d+)\s*\)?", re.I)


def strip_news_id_mentions(text, news_items):
    """Replace "(news_id 3045)" with that item's source name, or drop it
    entirely if the id can't be resolved or the source is already named
    right before it (no "Commerzbank (Commerzbank)")."""
    if not text:
        return text
    id_to_source = {}
    for item in news_items or []:
        if not isinstance(item, dict):
            continue
        news_id, source = item.get("news_id"), item.get("source")
        if news_id is not None and source:
            id_to_source[str(news_id)] = str(source)

    def repl(match):
        source = id_to_source.get(match[1])
        if not source:
            return ""
        before = text[max(0, match.start() - 60):match.start()]
        if re.search(re.escape(source), before, re.I):
            return ""
        return " " + source

    result = NEWS_ID_MENTION.sub(repl, text)
    result = re.sub(r"\(\s*\)", "", result)
    result = re.sub(r"\s{2,}", " ", result)
    result = re.sub(r"\s+([.,;:!?])", r"\1", result)
    return result.strip()


def strip_news_id_mentions_from_report(report, news_items):
    """Apply strip_news_id_mentions() to every reader-facing text field."""
    for key in ("main_reasons", "positive_factors", "negative_factors"):
        report[key] = [strip_news_id_mentions(item, news_items) for item in report.get(key, [])]
    report["general_analysis"] = strip_news_id_mentions(report.get("general_analysis", ""), news_items)
    for factor in report.get("factors", []):
        factor["text"] = strip_news_id_mentions(factor.get("text", ""), news_items)
    return report


def number_value(raw):
    raw = raw.replace("−", "-").replace("\u00a0", "").replace("\u202f", "").replace(" ", "")
    if re.search(r",\d{3}(?:,|\.|$)", raw) and not re.match(r"[+-]?0,", raw):
        raw = raw.replace(",", "")
    else:
        raw = raw.replace(",", ".")
    return float(raw), len(raw.split(".")[1]) if "." in raw else 0


def tokens(text):
    for match in TOKEN.finditer(text):
        raw = match["value"]
        value, precision = number_value(raw)
        unit = match["unit"] or ""
        kind = ("pct" if unit == "%" else "bp" if re.match(r"б|bp|basis", unit, re.I)
                else "price" if match["prefix"] or unit else None)
        non_price_unit = re.match(r"(?:час\w*|дн\w*|день|лет|год\w*|новост\w*|hours?\b|days?\b|years?\b)", text[match.end():], re.I)
        if kind is None and abs(value) >= 10 and not non_price_unit and PRICE_CONTEXT.search(text[max(0, match.start()-65):match.start()]):
            kind = "price"
        if kind:
            yield kind, value, precision, raw.startswith(("+", "-", "−"))


def price_level_contradicts_technical(text, technical):
    """Articles are often written before this report's own price snapshot —
    a headline claiming "below $4,000" may simply be stale by the time the
    report runs. technical.last_price/low/high for THIS period overrides it."""
    if not technical or technical.get("status") != "ok":
        return False
    last, low, high = technical.get("last_price"), technical.get("low"), technical.get("high")
    if last is None or SCENARIO_MARKERS.search(text):
        return False
    for match in LEVEL_NOT_HELD_ABOVE.finditer(text):
        if last >= number_value(match[1])[0]:
            return True
    remaining = LEVEL_NOT_HELD_ABOVE.sub("", text)
    for match in LEVEL_ABOVE.finditer(remaining):
        if last < number_value(match[1])[0]:
            return True
    for match in LEVEL_BELOW.finditer(text):
        if last > number_value(match[1])[0]:
            return True
    if low is not None and high is not None:
        for match in LEVEL_BREACHED.finditer(text):
            level = number_value(match[1])[0]
            if not (low - 1e-6 <= level <= high + 1e-6):
                return True
    return False


def yield_change_stated_in_percent(text):
    """A yield DELTA must be in basis points, never percent — "доходность
    выросла на 1.42%" is a unit error even when 1.42 is a real number
    elsewhere in the sentence (e.g. a different market's % change)."""
    return bool(YIELD_PCT_CHANGE.search(text))


def contains_json_field_name(text):
    """Catches the model citing its own input schema (e.g. "DXY вырос на
    0.27% (cross_asset)") instead of describing the market in plain language."""
    return bool(FIELD_NAME_LEAK.search(text))


def grounded_numbers(report, payload):
    allowed = {"pct": [], "bp": [], "price": []}
    technical = (payload or {}).get("technical") or {}

    def collect(value, key=""):
        if isinstance(value, dict):
            if value.get("status") == "ok" and "change" in value:
                allowed["bp" if value.get("unit") == "bp" else "pct"].append(value["change"])
                if value.get("unit") == "bp":
                    # Yahoo TNX quote levels are yield percentages; only DELTAS
                    # are converted to basis points. 4.986% is not a $4.986 price.
                    allowed["pct"].extend(value[k] for k in ("start_price", "last_price", "high", "low")
                                          if isinstance(value.get(k), (int, float)))
            for k, v in value.items():
                collect(v, k)
        elif isinstance(value, list):
            for v in value:
                collect(v, key)
        elif isinstance(value, str):
            for kind, number, _, _ in tokens(value):
                allowed[kind].append(number)
        elif isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value):
            if key.endswith("_pct"):
                allowed["pct"].append(value)
            elif key in {"base_price", "end_price", "start_price", "last_price", "high", "low"}:
                allowed["price"].append(value)

    collect(payload)
    prose = list(report.get("main_reasons", [])) + list(report.get("positive_factors", [])) + list(report.get("negative_factors", []))
    prose += [report.get("general_analysis", "")] + [f.get("text", "") for f in report.get("factors", [])]
    for text in prose:
        if (price_level_contradicts_technical(text, technical) or yield_change_stated_in_percent(text)
                or contains_json_field_name(text) or is_retrospective_review(text)):
            return False
        for kind, number, precision, signed in tokens(text):
            tolerance = .5 * 10 ** -precision + 1e-8
            if not any(abs((candidate if signed else abs(candidate)) - (number if signed else abs(number))) <= tolerance
                       for candidate in allowed[kind]):
                return False
    return True


def _violation_reason(text, payload):
    technical = (payload or {}).get("technical") or {}
    if price_level_contradicts_technical(text, technical):
        return "price_level"
    if yield_change_stated_in_percent(text):
        return "yield_percent"
    if contains_json_field_name(text):
        return "field_name_leak"
    if is_retrospective_review(text):
        return "retrospective"
    return "unsupported_number"


def _new_stats():
    return {"dropped_sentences": 0, "dropped_items": 0,
            "reasons": {"unsupported_number": 0, "price_level": 0, "yield_percent": 0,
                        "field_name_leak": 0, "retrospective": 0}}


def remove_unsupported_sentences(report, payload, stats=None):
    """Keep grounded prose when a model adds an unsupported price target.

    Fallback to the non-AI aggregator only when removing claims leaves NO
    main_reasons at all, or wipes out general_analysis entirely. Otherwise
    whatever survives review is shown as-is — PeriodReport.main_reasons only
    requires >=1 item, so there is no minimum count to pad up to.

    `stats`, if given a dict, is mutated with counts of what was removed and
    why (unsupported_number / price_level / yield_percent / field_name_leak) —
    for the caller to log; it is not part of the returned report.
    """
    if stats is None:
        stats = _new_stats()
    cleaned = deepcopy(report)

    def split(text):
        return [s for s in re.split(r"(?<=[.!?])\s+(?=[А-ЯA-Z«])", text) if s.strip()]

    def record(sentence):
        stats["dropped_sentences"] += 1
        stats["reasons"][_violation_reason(sentence, payload)] += 1

    def clean_prose(text):
        # general_analysis is free-flowing narrative, not a single bulleted claim —
        # dropping one bad sentence out of many does not make the rest incoherent.
        kept = []
        for s in split(text):
            if grounded_numbers({"general_analysis": s}, payload):
                kept.append(s)
            else:
                record(s)
        return " ".join(kept)

    def clean_item(text):
        # main_reasons/positive_factors/negative_factors/factors entries are each
        # a single multi-sentence claim. Dropping the first sentence usually
        # breaks what follows ("ING объясняет это ..." with no antecedent), and
        # fewer than 2 surviving sentences is not coherent prose either way — in
        # both cases drop the whole item instead of patching it mid-claim.
        sentences = split(text)
        if not sentences:
            return ""
        grounded = [grounded_numbers({"general_analysis": s}, payload) for s in sentences]
        if all(grounded):
            return " ".join(sentences)
        for s, ok in zip(sentences, grounded):
            if not ok:
                record(s)
        if not grounded[0]:
            stats["dropped_items"] += 1
            return ""
        kept = [s for s, ok in zip(sentences, grounded) if ok]
        if len(kept) < 2:
            stats["dropped_items"] += 1
            return ""
        return " ".join(kept)

    for key in ("main_reasons", "positive_factors", "negative_factors"):
        cleaned[key] = [value for item in cleaned.get(key, []) if (value := clean_item(item))]
    cleaned["general_analysis"] = clean_prose(cleaned.get("general_analysis", ""))
    factors = []
    for factor in cleaned.get("factors", []):
        factor["text"] = clean_item(factor["text"])
        if factor["text"]:
            factors.append(factor)
    cleaned["factors"] = factors
    if not cleaned["main_reasons"] or not cleaned["general_analysis"]:
        return None
    return cleaned if grounded_numbers(cleaned, payload) else None
