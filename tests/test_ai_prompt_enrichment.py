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

from app.market_analysis import (
    _build_ai_prompt,
    _build_scenarios_prompt,
    _main_scenario_summary_ru,
    _nearest_zones_for_ai,
    _scenarios_for_ai,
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
