"""
Synthetic, network-free tests for the AI-prompt enrichment round
(app/market_analysis.py): the main AI summary payload now carries zones
and scenarios (previously invisible to the model), the prompt enforces
no-generalization / must-mention-nearest-zones / no-confluence-absence-
implies-weakness / keep-SMC-terms-in-English rules, and the "main
scenario" fallback text handles probability ties instead of picking one
arbitrarily.
"""
from __future__ import annotations

import re

from app.market_analysis import (
    _build_ai_prompt,
    _build_scenarios_prompt,
    _fix_non_top_probability_wording,
    _fix_position_claims,
    _main_scenario_summary_ru,
    _nearest_zones_for_ai,
    _ob_fvg_for_ai,
    _position_ru,
    _sanitize_summary,
    _scenarios_for_ai,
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
    zones = [_zone(4016.30, 4020.00, "Daily", "resistance", strength="средняя")]
    out = _nearest_zones_for_ai(zones, current_price=4017.72, atr=10.0)
    assert out["resistance_above"][0]["distance"] == "📍 цена у зоны"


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


def test_fix_position_claims_corrects_wrong_direction_word():
    """Regression for a live report: a bearish FVG at 4044.00-4053.97 with
    price at 4056.2 is BELOW price, but the model wrote "над ценой"."""
    data = {"price": 4056.2, "bearish_fvg": {"range": "4044.00-4053.97", "position": "ниже цены"}}
    text = "Медвежий FVG (4044.00-4053.97) находится над ценой, что ограничивает рост."
    fixed = _fix_position_claims(text, data)
    assert "под ценой" in fixed
    assert "над ценой" not in fixed


def test_fix_position_claims_leaves_correct_claims_untouched():
    data = {"price": 4056.2, "bearish_fvg": {"range": "4044.00-4053.97", "position": "ниже цены"}}
    text = "Медвежий FVG (4044.00-4053.97) находится под ценой."
    assert _fix_position_claims(text, data) == text


def test_fix_position_claims_skips_ambiguous_range_containing_price():
    """Price sits INSIDE the range — nothing to correct either way."""
    data = {"price": 4056.2, "bearish_fvg": {"range": "4050.00-4060.00", "position": "цена внутри"}}
    text = "FVG (4050.00-4060.00) сейчас над ценой, хотя цена внутри него."
    assert _fix_position_claims(text, data) == text


def test_fix_position_claims_covers_zones_resistance_and_support():
    data = {
        "price": 4056.2,
        "zones": {
            "resistance_above": [{"range": "4098.87-4120.89", "strength": "сильная", "distance": "+$42.7 (+1.0%)"}],
            "support_below": [{"range": "4020.89-4035.54", "strength": "сильная", "distance": "-$20.7 (-0.5%)"}],
        },
    }
    text = "Зона сопротивления (4098.87-4120.89) находится под ценой, а зона поддержки (4020.89-4035.54) — над ценой."
    fixed = _fix_position_claims(text, data)
    assert "(4098.87-4120.89) находится над ценой" in fixed
    assert "(4020.89-4035.54) — под ценой" in fixed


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
# Probability wording: only the top scenario may be "вероятен".
# ---------------------------------------------------------------------------


def test_fix_non_top_probability_wording_demotes_non_top_scenario():
    payload = {
        "scenarios": [
            {"name": "Бычий сценарий", "probability_pct": 45},
            {"name": "Медвежий сценарий", "probability_pct": 25},
        ]
    }
    text = "Медвежий сценарий наиболее вероятен на этом уровне."
    fixed = _fix_non_top_probability_wording(text, payload)
    assert "возможен (25%)" in fixed
    assert "вероятен" not in fixed.lower()


def test_fix_non_top_probability_wording_leaves_top_scenario_untouched():
    payload = {
        "scenarios": [
            {"name": "Бычий сценарий", "probability_pct": 45},
            {"name": "Медвежий сценарий", "probability_pct": 25},
        ]
    }
    text = "Бычий сценарий наиболее вероятен на этом уровне."
    assert _fix_non_top_probability_wording(text, payload) == text


def test_fix_non_top_probability_wording_no_scenarios_is_noop():
    assert _fix_non_top_probability_wording("любой текст вероятен", {"scenarios": []}) == "любой текст вероятен"


# ---------------------------------------------------------------------------
# Prompt text carries the new rules.
# ---------------------------------------------------------------------------


def test_build_ai_prompt_instructs_using_position_field():
    prompt = _build_ai_prompt({"price": 4017.72})
    assert '"position"' in prompt
    assert "never infer it yourself" in prompt.lower() or "get it backwards" in prompt.lower()


def test_build_scenarios_prompt_instructs_probability_wording():
    prompt = _build_scenarios_prompt({"price": 4017.72, "scenarios": []})
    assert "возможен (N%)" in prompt
    assert "наиболее вероятен" in prompt.lower()


# ---------------------------------------------------------------------------
# _sanitize_summary: drop only the offending sentence, not the whole
# summary; SMC liquidity terms ("buy-side", "Buy Stops") are never
# mistaken for a "buy"/"sell" trading call.
# ---------------------------------------------------------------------------


def test_sanitize_summary_allows_buy_side_liquidity():
    summary = "Buy-side liquidity 4060 остаётся непротестированной. Структура остаётся бычьей выше 4035."
    assert _sanitize_summary(summary, "fallback") == summary


def test_sanitize_summary_allows_sell_side_liquidity_and_stops():
    summary = "Sell-side liquidity ниже 3990 не выбрана. Buy Stops выше 4040 остаются актуальными."
    assert _sanitize_summary(summary, "fallback") == summary


def test_sanitize_summary_allows_russian_liquidity_of_buyers_sellers():
    summary = "Ликвидность покупателей выше, ликвидность продавцов ниже текущей цены."
    assert _sanitize_summary(summary, "fallback") == summary


def test_sanitize_summary_drops_only_the_offending_sentence():
    summary = "Структура бычья на Daily. Buy now at 4050 перед пробоем. Momentum поддерживает рост."
    fixed = _sanitize_summary(summary, "fallback")
    assert fixed != "fallback"
    assert "Buy now" not in fixed
    assert "Структура бычья на Daily." in fixed
    assert "Momentum поддерживает рост." in fixed


def test_sanitize_summary_five_sentences_one_forbidden_keeps_four():
    summary = (
        "Первое предложение про структуру. "
        "Второе предложение про momentum. "
        "Купи сейчас, входи в buy, пока не поздно. "
        "Четвёртое предложение про зоны. "
        "Пятое предложение про сценарии."
    )
    fixed = _sanitize_summary(summary, "fallback")
    assert fixed != "fallback"
    assert len(re.split(r"(?<=[.!?])\s+", fixed)) == 4
    assert "входи" not in fixed.lower()


def test_sanitize_summary_falls_back_when_too_few_sentences_survive():
    summary = "Купи сейчас. Сигнал на вход очевиден."
    assert _sanitize_summary(summary, "fallback") == "fallback"


def test_sanitize_summary_short_clean_summary_is_not_penalized():
    """A short summary with NOTHING forbidden must pass through as-is —
    the <2-sentences fallback only applies after something was dropped."""
    summary = "Структура нейтральна, ждём подтверждения."
    assert _sanitize_summary(summary, "fallback") == summary


def test_sanitize_summary_still_catches_bare_sell_and_entry():
    summary = "Sell здесь уместен. Momentum поддерживает рост. Зона рядом с ценой."
    fixed = _sanitize_summary(summary, "fallback")
    assert "Sell здесь уместен." not in fixed

    summary2 = "Entry по рынку возможен здесь. Momentum поддерживает рост. Зона рядом с ценой."
    fixed2 = _sanitize_summary(summary2, "fallback")
    assert "Entry по рынку возможен здесь." not in fixed2


# ---------------------------------------------------------------------------
# _fix_non_top_probability_wording must catch ANY "вероятн*" word form
# (not just the exact "вероятен"), and recognize scenario synonyms (e.g.
# "диапазон" for the range scenario), including on the MAIN summary.
# ---------------------------------------------------------------------------


def test_fix_non_top_probability_wording_catches_adjective_form_and_range_synonym():
    """Regression: a live report's main summary said 'вероятное сохранение
    диапазона' while the top scenario was bearish (49%) and the range
    scenario was only 23% — "вероятное" (not "вероятен") describing the
    range scenario via its "диапазон" synonym must still get demoted."""
    payload = {
        "scenarios": [
            {"name": "Бычий сценарий", "probability_pct": 15},
            {"name": "Медвежий сценарий", "probability_pct": 49},
            {"name": "Боковик (диапазон)", "probability_pct": 23},
            {"name": "Альтернативный сценарий (разворот от HTF-зоны)", "probability_pct": 13},
        ]
    }
    text = "Боковики на 1H/15M указывают на вероятное сохранение диапазона до пробоя."
    fixed = _fix_non_top_probability_wording(text, payload)
    assert "возможен (23%)" in fixed
    assert "вероятное" not in fixed.lower()


def test_fix_non_top_probability_wording_does_not_touch_neutral_probability_noun():
    """"вероятность" (the noun, "probability") is not a claim that a
    SPECIFIC scenario is likely — must be left alone even near a
    non-top scenario's keyword, or the sentence would be mangled."""
    payload = {
        "scenarios": [
            {"name": "Медвежий сценарий", "probability_pct": 49},
            {"name": "Боковик (диапазон)", "probability_pct": 23},
        ]
    }
    text = "Это повышает вероятность реакции у границ диапазона."
    assert _fix_non_top_probability_wording(text, payload) == text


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
