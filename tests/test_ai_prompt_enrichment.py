"""
Synthetic, network-free tests for the AI-prompt enrichment round
(app/market_analysis.py): the main AI summary payload now carries zones
and scenarios (previously invisible to the model), the prompt enforces
no-generalization / must-mention-nearest-zones / no-confluence-absence-
implies-weakness / keep-SMC-terms-in-English rules, and the "main
scenario" fallback text handles probability ties instead of picking one
arbitrarily. Later additions: a code-computed "position" field for every
OB/FVG, Russian-keyed payload fields (except SMC terms), scenario
trigger-direction verification, and overstated-probability detection —
all enforced by DROPPING the offending sentence (never patching a word
in place, which can leave the rest of the sentence still wrong).
"""
from __future__ import annotations

import re

from app.market_analysis import (
    _build_ai_prompt,
    _build_scenarios_prompt,
    _drop_flawed_sentences,
    _main_scenario_summary_ru,
    _nearest_zones_for_ai,
    _ob_fvg_for_ai,
    _position_ru,
    _scenarios_for_ai,
    _sentence_has_wrong_position_claim,
    _sentence_has_wrong_trigger_direction,
    _sentence_overstates_non_top_probability,
    _strip_confluence_leak,
    _strip_duplicate_position_tag,
)


def _zone(low, high, tf, zone_type, touches=2, strength="средняя"):
    return {
        "low": low, "high": high, "mid": (low + high) / 2,
        "timeframe": tf, "type": zone_type, "touches": touches,
        "strength": strength, "reason": "test",
    }


# ---------------------------------------------------------------------------
# item 1: zones/scenarios payload for the AI summary
# ---------------------------------------------------------------------------


def test_nearest_zones_for_ai_returns_two_per_side_with_strength_and_distance():
    zones = [
        _zone(4021.03, 4035.41, "Daily", "resistance", touches=3, strength="средняя"),
        _zone(4060.59, 4074.97, "Daily", "resistance", touches=3, strength="средняя"),
        _zone(4098.87, 4120.89, "Daily", "resistance", touches=6, strength="сильная"),
        _zone(3975.83, 3995.78, "Daily", "support", touches=2, strength="средняя"),
        _zone(3944.23, 3959.69, "Weekly", "support", touches=3, strength="средняя"),
    ]
    out = _nearest_zones_for_ai(zones, current_price=4017.72, atr=2.0)
    assert len(out["resistance_above"]) == 2
    assert len(out["support_below"]) == 2
    assert out["resistance_above"][0]["range"] == "4021.03-4035.41"
    assert out["resistance_above"][0]["strength"] == "средняя"
    assert "+$" in out["resistance_above"][0]["distance"]
    assert out["support_below"][0]["range"] == "3975.83-3995.78"


def test_nearest_zones_for_ai_marks_at_zone_when_within_0_3_atr():
    zone = _zone(4016.30, 4020.00, "Daily", "resistance", strength="средняя")
    # near edge is the LOW (4016.30), nudge current_price just outside the
    # zone but still within 0.3xATR of that edge, so this exercises the
    # "у зоны" (near, not inside) branch specifically.
    out = _nearest_zones_for_ai([zone], current_price=4016.00, atr=10.0)
    assert out["resistance_above"][0]["distance"] == "📍 цена у зоны"
    assert out["resistance_above"][0]["price_inside"] is False


def test_nearest_zones_for_ai_marks_price_inside_zone():
    """When price is literally inside a zone's [low, high], that zone
    must not be described as just "near" — it carries price_inside=True
    and the "цена в зоне" distance text, so the AI prompt can avoid
    calling it the "nearest resistance/support zone" (item 5)."""
    zone = _zone(4016.30, 4020.00, "Daily", "resistance", strength="средняя")
    out = _nearest_zones_for_ai([zone], current_price=4017.72, atr=10.0)
    assert out["resistance_above"][0]["distance"] == "📍 цена в зоне"
    assert out["resistance_above"][0]["price_inside"] is True


def test_scenarios_for_ai_has_name_probability_and_trigger_only():
    scenarios = [
        {"name": "Бычий сценарий", "probability": 24, "trigger": "закрытие выше 4035.41",
         "target1": 4060.59, "target2": 4098.87, "invalidation": 3975.83, "bias": "bullish"},
    ]
    out = _scenarios_for_ai(scenarios)
    assert out == [{"name": "Бычий сценарий", "probability_pct": 24, "trigger": "закрытие выше 4035.41"}]
    assert "target1" not in out[0]


def test_build_ai_prompt_enforces_no_generalization_and_mentions_zones():
    prompt = _build_ai_prompt({"price": 4017.72})
    assert "DO NOT generalize" in prompt or "do NOT generalize" in prompt.lower() or \
        "generalize" in prompt.lower()
    assert "nearest resistance zone AND the nearest support" in prompt
    assert "absence of confluence" in prompt.lower()
    assert "Order Block (OB)" in prompt
    assert "CHoCH" in prompt
    assert "premium/discount" in prompt


def test_build_scenarios_prompt_handles_ties_and_keeps_smc_terms():
    prompt = _build_scenarios_prompt({"price": 4017.72, "scenarios": []})
    assert "equally likely" in prompt.lower()
    assert "Order Block (OB)" in prompt
    assert "FVG" in prompt


# ---------------------------------------------------------------------------
# item 4: tie-aware "main scenario" summary
# ---------------------------------------------------------------------------


def test_main_scenario_summary_single_winner():
    scenarios = [
        {"name": "Бычий сценарий", "probability": 24, "bias": "bullish"},
        {"name": "Медвежий сценарий", "probability": 45, "bias": "bearish"},
        {"name": "Боковик (диапазон)", "probability": 31, "bias": "range"},
    ]
    assert _main_scenario_summary_ru(scenarios) == "Главный сценарий — «Медвежий сценарий» (45%)."


def test_main_scenario_summary_reports_tie_instead_of_picking_one():
    scenarios = [
        {"name": "Боковик (диапазон)", "probability": 40, "bias": "range"},
        {"name": "Медвежий сценарий", "probability": 40, "bias": "bearish"},
        {"name": "Бычий сценарий", "probability": 20, "bias": "bullish"},
    ]
    summary = _main_scenario_summary_ru(scenarios)
    assert summary == "Равновероятны боковик и медвежий (по 40%)."


def test_main_scenario_summary_empty_scenarios():
    assert _main_scenario_summary_ru([]) == "Сценарии недоступны — ориентируйтесь на зоны выше."


# ---------------------------------------------------------------------------
# Position relative to price, computed by code — the AI never infers it
# (and can't get it backwards).
# ---------------------------------------------------------------------------


def test_position_ru_above_below_inside():
    assert _position_ru("4044.00-4053.97", current_price=4056.2) == "ниже цены"
    assert _position_ru("4060.00-4070.00", current_price=4056.2) == "выше цены"
    assert _position_ru("4050.00-4060.00", current_price=4056.2) == "цена внутри"
    assert _position_ru(None, current_price=4056.2) is None


def test_ob_fvg_for_ai_carries_range_and_position():
    assert _ob_fvg_for_ai(None, 4056.2) is None
    out = _ob_fvg_for_ai("4044.00-4053.97", 4056.2)
    assert out == {"range": "4044.00-4053.97", "position": "ниже цены"}


# ---------------------------------------------------------------------------
# Wrong above/below claims get the whole SENTENCE dropped, not a
# word-swap (a swap can leave the rest of the sentence still asserting
# something wrong).
# ---------------------------------------------------------------------------


def test_sentence_has_wrong_position_claim_detects_backwards_direction():
    """Regression: a bearish FVG at 4044.00-4053.97 with price at 4056.2
    is BELOW price, but the model wrote "над ценой"."""
    data = {"price": 4056.2, "bearish_fvg": {"range": "4044.00-4053.97", "position": "ниже цены"}}
    sentence = "Медвежий FVG (4044.00-4053.97) находится над ценой, что ограничивает рост."
    assert _sentence_has_wrong_position_claim(sentence, data) is True


def test_sentence_has_wrong_position_claim_false_when_correct():
    data = {"price": 4056.2, "bearish_fvg": {"range": "4044.00-4053.97", "position": "ниже цены"}}
    sentence = "Медвежий FVG (4044.00-4053.97) находится под ценой."
    assert _sentence_has_wrong_position_claim(sentence, data) is False


def test_sentence_has_wrong_position_claim_skips_ambiguous_range_containing_price():
    """Price sits INSIDE the range — nothing to flag either way."""
    data = {"price": 4056.2, "bearish_fvg": {"range": "4050.00-4060.00", "position": "цена внутри"}}
    sentence = "FVG (4050.00-4060.00) сейчас над ценой, хотя цена внутри него."
    assert _sentence_has_wrong_position_claim(sentence, data) is False


def test_sentence_has_wrong_position_claim_covers_zones_resistance_and_support():
    data = {
        "price": 4056.2,
        "zones": {
            "resistance_above": [{"range": "4098.87-4120.89", "strength": "сильная", "distance": "+$42.7 (+1.0%)"}],
            "support_below": [{"range": "4020.89-4035.54", "strength": "сильная", "distance": "-$20.7 (-0.5%)"}],
        },
    }
    assert _sentence_has_wrong_position_claim(
        "Зона сопротивления (4098.87-4120.89) находится под ценой.", data
    ) is True
    assert _sentence_has_wrong_position_claim(
        "Зона поддержки (4020.89-4035.54) находится над ценой.", data
    ) is True
    assert _sentence_has_wrong_position_claim(
        "Зона сопротивления (4098.87-4120.89) находится над ценой.", data
    ) is False


def test_sentence_has_wrong_position_claim_accepts_russian_keyed_payload():
    """The main payload is keyed "цена"/"зоны" (Russian); the scenarios
    payload still uses "price"/"zones" — both must work."""
    data = {"цена": 4056.2, "bearish_fvg": {"range": "4044.00-4053.97", "position": "ниже цены"}}
    assert _sentence_has_wrong_position_claim("FVG (4044.00-4053.97) над ценой.", data) is True


def test_sentence_has_wrong_position_claim_handles_list_shaped_scenarios_zones():
    """Regression: a live crash — the scenarios payload's "zones" is a
    FLAT LIST (_scenarios_ai_payload), unlike the main payload's "зоны"/
    "zones" dict grouped by resistance_above/support_below
    (_nearest_zones_for_ai). Must not raise."""
    payload = {
        "price": 4056.2,
        "zones": [{"range": "4098.87-4120.89", "type": "resistance", "strength": "сильная", "reason": "x"}],
    }
    assert _sentence_has_wrong_position_claim("Зона (4098.87-4120.89) находится под ценой.", payload) is True
    assert _sentence_has_wrong_position_claim("Зона (4098.87-4120.89) находится над ценой.", payload) is False


def test_sentence_has_wrong_position_claim_ignores_unrelated_triggers_nearby():
    """Regression: a live false positive — "...поддержкой 4020.89-
    4035.54, при этом закрытие ВЫШЕ 4075.10..." got flagged as a wrong
    claim about the SUPPORT zone (4020.89-4035.54, correctly "below"),
    because "выше" happened to fall within the scan window even though
    it actually describes an unrelated trigger price (4075.10), not the
    support zone at all. Only a direction word immediately followed by
    "цены"/"ценой" counts as a position claim."""
    data = {
        "price": 4050.0,
        "zones": {
            "resistance_above": [{"range": "4060.45-4075.10"}],
            "support_below": [{"range": "4020.89-4035.54"}],
        },
    }
    sentence = (
        "Цена зажата между ближайшим сопротивлением 4060.45-4075.10 и ближайшей поддержкой "
        "4020.89-4035.54, при этом закрытие выше 4075.10 активирует бычий сценарий (21%), "
        "а закрытие ниже 4020.89 — медвежий (32%)."
    )
    assert _sentence_has_wrong_position_claim(sentence, data) is False


def test_drop_flawed_sentences_removes_wrong_position_sentence_entirely():
    data = {"price": 4056.2, "bearish_fvg": {"range": "4044.00-4053.97", "position": "ниже цены"}}
    text = (
        "Структура медвежья на Daily. "
        "Медвежий FVG (4044.00-4053.97) находится над ценой, что ограничивает рост. "
        "Momentum слабый."
    )
    fixed = _drop_flawed_sentences(text, "fallback", data)
    assert fixed != "fallback"
    assert "над ценой" not in fixed
    assert "Структура медвежья на Daily." in fixed
    assert "Momentum слабый." in fixed


# ---------------------------------------------------------------------------
# item 1 (this round): a scenario trigger's direction must not be flipped
# — "закрытие ниже X" when the bullish trigger is actually "выше X".
# ---------------------------------------------------------------------------


def _scenarios_payload(*pairs):
    return {"scenarios": [{"name": name, "probability_pct": prob, "trigger": trigger}
                           for name, prob, trigger in pairs]}


def test_sentence_has_wrong_trigger_direction_detects_flip():
    """Regression: a live report said "закрытие ниже 4075.10 откроет
    бычий сценарий" while the bullish trigger was actually "выше
    4075.10"."""
    payload = _scenarios_payload(
        ("Бычий сценарий", 15, "закрытие 4H/D1 выше 4075.10"),
        ("Медвежий сценарий", 49, "закрытие 4H/D1 ниже 4020.89"),
    )
    sentence = "Закрытие ниже 4075.10 откроет бычий сценарий (15%)."
    assert _sentence_has_wrong_trigger_direction(sentence, payload) is True


def test_sentence_has_wrong_trigger_direction_false_when_correct():
    payload = _scenarios_payload(
        ("Бычий сценарий", 15, "закрытие 4H/D1 выше 4075.10"),
        ("Медвежий сценарий", 49, "закрытие 4H/D1 ниже 4020.89"),
    )
    sentence = "Закрытие выше 4075.10 откроет бычий сценарий (15%)."
    assert _sentence_has_wrong_trigger_direction(sentence, payload) is False


def test_sentence_has_wrong_trigger_direction_ignores_unrelated_price():
    """A price that doesn't match any trigger's own price has nothing to
    verify against — must not be flagged."""
    payload = _scenarios_payload(("Бычий сценарий", 15, "закрытие 4H/D1 выше 4075.10"))
    sentence = "Пробой выше 4200.00 не связан с текущими сценариями."
    assert _sentence_has_wrong_trigger_direction(sentence, payload) is False


def test_sentence_has_wrong_trigger_direction_requires_closing_context():
    """The direction word must appear near "закрытие"/"пробой" — a bare
    mention of the number elsewhere (e.g. in a zone range) isn't a
    trigger-direction claim."""
    payload = _scenarios_payload(("Бычий сценарий", 15, "закрытие 4H/D1 выше 4075.10"))
    sentence = "Зона 4060.45-4075.10 расположена ниже 4075.10 по верхней границе."
    assert _sentence_has_wrong_trigger_direction(sentence, payload) is False


def test_drop_flawed_sentences_removes_wrong_trigger_direction_sentence():
    payload = _scenarios_payload(
        ("Бычий сценарий", 15, "закрытие 4H/D1 выше 4075.10"),
        ("Медвежий сценарий", 49, "закрытие 4H/D1 ниже 4020.89"),
    )
    text = (
        "Структура медвежья на Daily. "
        "Закрытие ниже 4075.10 откроет бычий сценарий (15%). "
        "Momentum слабый."
    )
    fixed = _drop_flawed_sentences(text, "fallback", payload)
    assert fixed != "fallback"
    assert "откроет бычий сценарий" not in fixed
    assert "Структура медвежья на Daily." in fixed
    assert "Momentum слабый." in fixed


# ---------------------------------------------------------------------------
# Confluence-absence instruction leak: dropped, not left as a meta remark.
# ---------------------------------------------------------------------------


def test_strip_confluence_leak_removes_leaked_sentence():
    text = (
        "Цена в Premium без confluence. "
        "Отсутствие confluence — это лишь недостаток информации, а не признак слабости. "
        "Следующая цель — пробой сопротивления."
    )
    fixed = _strip_confluence_leak(text)
    assert "недостаток информации" not in fixed
    assert "Следующая цель — пробой сопротивления." in fixed


def test_strip_confluence_leak_keeps_normal_confluence_mentions():
    text = "Confluence отсутствует на этом уровне, что требует дополнительного подтверждения."
    assert _strip_confluence_leak(text) == text


# ---------------------------------------------------------------------------
# Probability wording: only the top scenario may be "вероятен" — any
# OTHER scenario's sentence gets dropped entirely (item 2 this round:
# word-swapping "вероятен" -> "возможен (N%)" risked leaving the REST of
# the sentence misattributed, e.g. "возможен (23%) остаётся пробой
# вниз" wrongly pinning the bearish move to the range scenario's 23%).
# ---------------------------------------------------------------------------


def test_sentence_overstates_non_top_probability_detects_exact_form():
    payload = _scenarios_payload(("Бычий сценарий", 45, "x"), ("Медвежий сценарий", 25, "y"))
    sentence = "Медвежий сценарий наиболее вероятен на этом уровне."
    assert _sentence_overstates_non_top_probability(sentence, payload) is True


def test_sentence_overstates_non_top_probability_false_for_top_scenario():
    payload = _scenarios_payload(("Бычий сценарий", 45, "x"), ("Медвежий сценарий", 25, "y"))
    sentence = "Бычий сценарий наиболее вероятен на этом уровне."
    assert _sentence_overstates_non_top_probability(sentence, payload) is False


def test_sentence_overstates_non_top_probability_catches_adjective_form_and_range_synonym():
    """Regression: a live report's main summary said 'вероятное сохранение
    диапазона' while the top scenario was bearish (49%) and the range
    scenario was only 23% — "вероятное" (not "вероятен") describing the
    range scenario via its "диапазон" synonym must still be caught."""
    payload = _scenarios_payload(
        ("Бычий сценарий", 15, "x"), ("Медвежий сценарий", 49, "y"),
        ("Боковик (диапазон)", 23, "z"), ("Альтернативный сценарий (разворот от HTF-зоны)", 13, "w"),
    )
    sentence = "Боковики на 1H/15M указывают на вероятное сохранение диапазона до пробоя."
    assert _sentence_overstates_non_top_probability(sentence, payload) is True


def test_sentence_overstates_non_top_probability_does_not_touch_neutral_probability_noun():
    """"вероятность" (the noun, "probability") is not a claim that a
    SPECIFIC scenario is likely — must be left alone even near a
    non-top scenario's keyword."""
    payload = _scenarios_payload(("Медвежий сценарий", 49, "x"), ("Боковик (диапазон)", 23, "y"))
    sentence = "Это повышает вероятность реакции у границ диапазона."
    assert _sentence_overstates_non_top_probability(sentence, payload) is False


def test_sentence_overstates_non_top_probability_no_scenarios_is_false():
    assert _sentence_overstates_non_top_probability("любой текст вероятен", {"scenarios": []}) is False


def test_drop_flawed_sentences_removes_overstated_probability_without_mangling_rest():
    payload = _scenarios_payload(
        ("Бычий сценарий", 15, "x"), ("Медвежий сценарий", 49, "y"), ("Боковик (диапазон)", 23, "z"),
    )
    text = (
        "Медвежий сценарий остаётся основным (49%). "
        "Но возможен боковик, который наиболее вероятен в диапазоне до пробоя (23%). "
        "Momentum слабый."
    )
    fixed = _drop_flawed_sentences(text, "fallback", payload)
    assert fixed != "fallback"
    assert "наиболее вероятен" not in fixed.lower()
    assert "Медвежий сценарий остаётся основным (49%)." in fixed
    assert "Momentum слабый." in fixed


# ---------------------------------------------------------------------------
# _drop_flawed_sentences: fallback only if <2 sentences survive, and only
# when something was actually dropped (forbidden words + the checks
# above, all in ONE pass).
# ---------------------------------------------------------------------------


def test_drop_flawed_sentences_allows_buy_side_liquidity():
    summary = "Buy-side liquidity 4060 остаётся непротестированной. Структура остаётся бычьей выше 4035."
    assert _drop_flawed_sentences(summary, "fallback", {}) == summary


def test_drop_flawed_sentences_allows_sell_side_liquidity_and_stops():
    summary = "Sell-side liquidity ниже 3990 не выбрана. Buy Stops выше 4040 остаются актуальными."
    assert _drop_flawed_sentences(summary, "fallback", {}) == summary


def test_drop_flawed_sentences_allows_russian_liquidity_of_buyers_sellers():
    summary = "Ликвидность покупателей выше, ликвидность продавцов ниже текущей цены."
    assert _drop_flawed_sentences(summary, "fallback", {}) == summary


def test_drop_flawed_sentences_drops_only_the_offending_sentence():
    summary = "Структура бычья на Daily. Buy now at 4050 перед пробоем. Momentum поддерживает рост."
    fixed = _drop_flawed_sentences(summary, "fallback", {})
    assert fixed != "fallback"
    assert "Buy now" not in fixed
    assert "Структура бычья на Daily." in fixed
    assert "Momentum поддерживает рост." in fixed


def test_drop_flawed_sentences_five_sentences_one_forbidden_keeps_four():
    summary = (
        "Первое предложение про структуру. "
        "Второе предложение про momentum. "
        "Купи сейчас, входи в buy, пока не поздно. "
        "Четвёртое предложение про зоны. "
        "Пятое предложение про сценарии."
    )
    fixed = _drop_flawed_sentences(summary, "fallback", {})
    assert fixed != "fallback"
    assert len(re.split(r"(?<=[.!?])\s+", fixed)) == 4
    assert "входи" not in fixed.lower()


def test_drop_flawed_sentences_falls_back_when_too_few_sentences_survive():
    summary = "Купи сейчас. Сигнал на вход очевиден."
    assert _drop_flawed_sentences(summary, "fallback", {}) == "fallback"


def test_drop_flawed_sentences_short_clean_summary_is_not_penalized():
    """A short summary with NOTHING wrong must pass through as-is — the
    <2-sentences fallback only applies after something was dropped."""
    summary = "Структура нейтральна, ждём подтверждения."
    assert _drop_flawed_sentences(summary, "fallback", {}) == summary


def test_drop_flawed_sentences_still_catches_bare_sell_and_entry():
    summary = "Sell здесь уместен. Momentum поддерживает рост. Зона рядом с ценой."
    fixed = _drop_flawed_sentences(summary, "fallback", {})
    assert "Sell здесь уместен." not in fixed

    summary2 = "Entry по рынку возможен здесь. Momentum поддерживает рост. Зона рядом с ценой."
    fixed2 = _drop_flawed_sentences(summary2, "fallback", {})
    assert "Entry по рынку возможен здесь." not in fixed2


# ---------------------------------------------------------------------------
# Don't echo the literal "position" payload value in parentheses right
# after it's already been stated in words.
# ---------------------------------------------------------------------------


def test_strip_duplicate_position_tag_removes_redundant_echo():
    text = "Цена находится внутри медвежьего FVG (цена внутри), что ограничивает движение."
    fixed = _strip_duplicate_position_tag(text)
    assert "(цена внутри)" not in fixed
    assert "Цена находится внутри медвежьего FVG, что ограничивает движение." == fixed


def test_strip_duplicate_position_tag_leaves_standalone_tag_when_not_echoed():
    """If the text never said the position in words nearby, the
    parenthetical IS the only info — must not be stripped."""
    text = "Медвежий FVG 4044.00-4053.97 (цена внутри) заслуживает внимания."
    assert _strip_duplicate_position_tag(text) == text


def test_strip_duplicate_position_tag_handles_above_and_below():
    text = "OB находится выше цены (выше цены), а зона поддержки — ниже цены (ниже цены)."
    fixed = _strip_duplicate_position_tag(text)
    assert "(выше цены)" not in fixed
    assert "(ниже цены)" not in fixed


# ---------------------------------------------------------------------------
# Prompt text carries the new rules.
# ---------------------------------------------------------------------------


def test_build_ai_prompt_instructs_using_position_field():
    prompt = _build_ai_prompt({"price": 4017.72})
    assert '"position"' in prompt
    assert "never infer it yourself" in prompt.lower() or "get it backwards" in prompt.lower()


def test_build_ai_prompt_instructs_not_flipping_trigger_direction():
    prompt = _build_ai_prompt({"price": 4017.72})
    assert "never flip it" in prompt.lower()


def test_build_scenarios_prompt_instructs_probability_wording():
    prompt = _build_scenarios_prompt({"price": 4017.72, "scenarios": []})
    assert "возможен (N%)" in prompt
    assert "наиболее вероятен" in prompt.lower()
