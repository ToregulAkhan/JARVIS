"""
Synthetic, network-free tests for Zones & Scenarios
(app/market_analysis.py): zone clustering/strength, deterministic
scenario targets, probability normalization (sum == 100), and the
price-number validator used before trusting the scenarios AI narration.
"""
from __future__ import annotations

from app.market_analysis import (
    _build_scenarios,
    _classify_zone_strength,
    _cluster_zones,
    _scenario_probabilities,
    _validate_scenario_numbers,
)


# ---------------------------------------------------------------------------
# Zone clustering
# ---------------------------------------------------------------------------


def test_cluster_zones_merges_close_swings_and_weights_higher_tf():
    points = [
        {"price": 2400.0, "type": "high", "tf": "4H", "time": 1},
        {"price": 2401.0, "type": "high", "tf": "Daily", "time": 2},
        {"price": 2450.0, "type": "low", "tf": "4H", "time": 3},
    ]
    zones = _cluster_zones(points, current_price=2420.0, atr=1.0, tolerance_pct=0.003)
    assert len(zones) == 2
    merged = next(z for z in zones if z["touches"] == 2)
    assert merged["timeframe"] == "Daily"  # Daily (weight 2) outranks 4H (weight 1)
    assert merged["low"] == 2400.0 and merged["high"] == 2401.0


def test_cluster_zones_keeps_far_apart_swings_separate():
    points = [
        {"price": 2400.0, "type": "low", "tf": "4H", "time": 1},
        {"price": 2500.0, "type": "high", "tf": "4H", "time": 2},
    ]
    zones = _cluster_zones(points, current_price=2450.0, atr=1.0, tolerance_pct=0.003)
    assert len(zones) == 2


def test_zone_strength_more_touches_and_htf_scores_higher():
    weak = {"touches": 1, "timeframe": "4H"}
    strong = {"touches": 3, "timeframe": "Weekly", "retested": True}
    strength_weak, _ = _classify_zone_strength(weak, confluences=[])
    strength_strong, reason = _classify_zone_strength(strong, confluences=["Bullish OB"])
    assert strength_weak == "слабая"
    assert strength_strong == "сильная"
    assert "недельный" in reason


# ---------------------------------------------------------------------------
# Scenario probabilities
# ---------------------------------------------------------------------------


def test_scenario_probabilities_sum_to_exactly_100():
    scenarios = [
        {"bias": "bullish", "zone_strength": "сильная"},
        {"bias": "bearish", "zone_strength": "слабая"},
        {"bias": "range", "zone_strength": "средняя"},
    ]
    probs = _scenario_probabilities(scenarios, overall_bias="bullish", agree_count=4, total_tf=5)
    assert sum(probs) == 100
    assert all(p > 0 for p in probs)


def test_scenario_probabilities_sum_to_100_with_four_scenarios():
    scenarios = [
        {"bias": "bullish", "zone_strength": "сильная"},
        {"bias": "bearish", "zone_strength": "средняя"},
        {"bias": "range", "zone_strength": "средняя"},
        {"bias": "reversal", "zone_strength": "сильная"},
    ]
    probs = _scenario_probabilities(scenarios, overall_bias="bearish", agree_count=3, total_tf=5)
    assert sum(probs) == 100


# ---------------------------------------------------------------------------
# Scenario target/invalidation tracing to zones (no invented numbers)
# ---------------------------------------------------------------------------


def _zone(low, high, tf, zone_type, touches=2, strength="средняя"):
    return {
        "low": low, "high": high, "mid": (low + high) / 2,
        "timeframe": tf, "type": zone_type, "touches": touches,
        "strength": strength, "reason": "test",
    }


def test_build_scenarios_targets_trace_to_known_zones():
    zones = [
        _zone(2430, 2435, "Daily", "resistance"),
        _zone(2440, 2445, "Weekly", "resistance", strength="сильная"),
        _zone(2390, 2395, "Daily", "support"),
        _zone(2380, 2385, "Weekly", "support", strength="сильная"),
    ]
    current_price = 2410.0
    scenarios = _build_scenarios(
        zones, reversal_zones=[], overall_bias="bullish",
        agree_count=4, total_tf=5, current_price=current_price,
    )
    assert 2 <= len(scenarios) <= 4
    assert sum(s["probability"] for s in scenarios) == 100

    bull = next(s for s in scenarios if s["bias"] == "bullish")
    assert bull["target1"] == 2435
    assert bull["target2"] == 2445

    bear = next(s for s in scenarios if s["bias"] == "bearish")
    assert bear["target1"] == 2390  # nearest support zone BELOW price (2390-2395)'s low
    assert bear["target2"] == 2380  # next support zone beyond it (2380-2385)'s low


def test_build_scenarios_never_empty_even_with_no_zones():
    scenarios = _build_scenarios(
        [], reversal_zones=[], overall_bias="range",
        agree_count=2, total_tf=5, current_price=2400.0,
    )
    assert len(scenarios) >= 1
    assert sum(s["probability"] for s in scenarios) == 100


# ---------------------------------------------------------------------------
# AI scenario-narration number validation
# ---------------------------------------------------------------------------


def _payload():
    return {
        "price": 2410.0,
        "scenarios": [{
            "name": "Бычий сценарий", "trigger": "", "target1": 2435.0,
            "target2": 2445.0, "invalidation": 2395.0, "probability_pct": 60,
        }],
        "zones": [{"range": "2430.00-2435.00", "type": "resistance", "strength": "средняя", "reason": ""}],
        "vulnerable_zones": [], "reversal_zones": [],
    }


def test_validate_scenario_numbers_accepts_known_values():
    text = "Бычий сценарий предполагает пробой 2435 с целью 2445 при вероятности 60%."
    assert _validate_scenario_numbers(text, _payload(), current_price=2410.0) is True


def test_validate_scenario_numbers_rejects_invented_price_level():
    text = "Цель сценария — 2500, вероятность 60%."
    assert _validate_scenario_numbers(text, _payload(), current_price=2410.0) is False


def test_validate_scenario_numbers_rejects_invented_probability():
    text = "Бычий сценарий имеет вероятность 85%."
    assert _validate_scenario_numbers(text, _payload(), current_price=2410.0) is False


def test_validate_scenario_numbers_ignores_non_price_digits():
    text = "На 4H видно 2 касания зоны, сценарий с вероятностью 60%."
    assert _validate_scenario_numbers(text, _payload(), current_price=2410.0) is True
