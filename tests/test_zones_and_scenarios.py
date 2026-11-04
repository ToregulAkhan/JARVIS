"""
Synthetic, network-free tests for Zones & Scenarios
(app/market_analysis.py): zone clustering/strength/touch-dedup, the
"flip" (retest) detector, timeframe-weighted scenario probabilities,
deterministic scenario-target chaining (items 1-3), neutral-bias
alignment (item 4), and the vulnerable-zone distance filter (item 7).
"""
from __future__ import annotations

import itertools

import pandas as pd

from app.market_analysis import (
    _alignment_score,
    _build_scenarios,
    _chain_targets,
    _classify_zone_strength,
    _cluster_zones,
    _collect_zone_points,
    _dedup_zone_events,
    _fmt_target,
    _format_zone_line,
    _format_zones_scenarios_block,
    _merge_overlapping_zones,
    _scenario_probabilities,
    _tag_vulnerable_and_reversal,
    _validate_scenario_numbers,
    _weighted_alignment,
    _zone_distance,
    _zone_retested,
)


# ---------------------------------------------------------------------------
# Zone clustering (item 7: minimum width)
# ---------------------------------------------------------------------------


def test_cluster_zones_merges_close_swings_and_weights_higher_tf():
    points = [
        {"price": 2400.0, "type": "high", "tf": "4H", "time": 1},
        {"price": 2401.0, "type": "high", "tf": "Daily", "time": 2},
        {"price": 2450.0, "type": "low", "tf": "4H", "time": 3},
    ]
    zones = _cluster_zones(points, current_price=2420.0, atr=3.0, tolerance_pct=0.003)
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


def test_cluster_zones_single_touch_never_collapses_to_zero_width():
    """A single-point cluster has hi - lo == 0 before padding; it must be
    padded to >= 0.3xATR, never left zero-width (item 7)."""
    points = [{"price": 2400.0, "type": "high", "tf": "4H", "time": 1}]
    zones = _cluster_zones(points, current_price=2420.0, atr=2.0, tolerance_pct=0.003)
    assert len(zones) == 1
    z = zones[0]
    width = z["high"] - z["low"]
    assert width >= 0.3 * 2.0 - 1e-9
    assert width > 0


# ---------------------------------------------------------------------------
# Zone strength (item 6: not everything is "strong")
# ---------------------------------------------------------------------------


def test_zone_strength_more_touches_and_htf_scores_higher():
    weak = {"touches": 1, "timeframe": "4H"}
    strong = {"touches": 3, "timeframe": "Weekly", "retested": True}
    strength_weak, _ = _classify_zone_strength(weak, confluences=[])
    strength_strong, reason = _classify_zone_strength(strong, confluences=["Bullish OB"])
    assert strength_weak == "слабая"
    assert strength_strong == "сильная"
    assert "недельный" in reason


def test_zone_strength_requires_combination_not_single_factor():
    """A single strong-ish factor alone (e.g. just 3 touches on a 4H zone,
    no flip, no confluence) must NOT reach "сильная" (item 6) — the old
    looser scoring let any one factor push a zone to "strong"."""
    zone = {"touches": 3, "timeframe": "4H", "retested": False}
    strength, _ = _classify_zone_strength(zone, confluences=[])
    assert strength != "сильная"


# ---------------------------------------------------------------------------
# Touch collection: retracement filter + same-touch dedup (item 6)
# ---------------------------------------------------------------------------


def _flat_df(values: list[float]) -> pd.DataFrame:
    return pd.DataFrame({"Open": values, "High": values, "Low": values, "Close": values})


def test_collect_zone_points_filters_touch_without_real_retracement():
    """A fractal swing high that isn't followed by a real pull-away
    (>= 0.5xATR) is noise, not a touch — it must be dropped (item 6)."""
    values = [50, 60, 70, 100, 99.6, 99.7, 99.8, 99.9, 100.1, 100.2,
              100.3, 100.4, 100.5, 100.6, 100.7, 100.8, 100.9, 101.0, 101.1, 101.2]
    df = _flat_df(values)
    points = _collect_zone_points({"Daily": df}, atr=2.0)  # min_retracement = 1.0
    assert not any(p["type"] == "high" and p["price"] == 100 for p in points)


def test_collect_zone_points_dedups_adjacent_same_visit_swings():
    """Two fractal detections within _SAME_TOUCH_CANDLE_GAP candles of each
    other are the SAME visit to the zone, not two separate touches."""
    values = [50, 60, 70, 100, 70, 60, 50, 40, 100, 70, 60, 50, 40, 30]
    df = _flat_df(values)
    points = _collect_zone_points({"Daily": df}, atr=None)
    highs = [p for p in points if p["type"] == "high"]
    assert len(highs) == 1


def test_collect_zone_points_keeps_touches_far_apart_as_separate():
    values = [50, 60, 70, 100, 70, 60, 50, 40, 30, 20, 10, 20, 100, 70, 60, 50]
    df = _flat_df(values)
    points = _collect_zone_points({"Daily": df}, atr=None)
    highs = [p for p in points if p["type"] == "high"]
    assert len(highs) == 2


# ---------------------------------------------------------------------------
# Zone "flip" (retest) detection (item 6)
# ---------------------------------------------------------------------------


def test_zone_retested_detects_genuine_flip():
    zone = {"low": 100.0, "high": 105.0}
    df = pd.DataFrame({"Close": [200.0, 108.0, 103.0, 100.5]})
    assert _zone_retested(zone, df) is True


def test_zone_retested_false_when_price_never_closes_inside_zone():
    """Price jumps clean over the zone without ever closing inside it —
    not a genuine retest, just a gap-through."""
    zone = {"low": 100.0, "high": 105.0}
    df = pd.DataFrame({"Close": [200.0, 110.0, 95.0]})
    assert _zone_retested(zone, df) is False


def test_zone_retested_false_for_immediate_continuation_through_zone():
    """Price closes back inside the zone but the very next close blows
    straight through again in the same direction — a mere pass-through,
    not a reaction, must NOT count (item 6)."""
    zone = {"low": 100.0, "high": 105.0}
    df = pd.DataFrame({"Close": [200.0, 108.0, 103.0, 108.0]})
    assert _zone_retested(zone, df) is False


# ---------------------------------------------------------------------------
# Vulnerable zones: distance filter (item 7)
# ---------------------------------------------------------------------------


def test_vulnerable_zones_excludes_distant_weak_levels():
    current_price = 2410.0
    atr = 2.0  # max_dist = 6.0
    near_weak = {"mid": 2412.0, "strength": "слабая", "touches": 1, "timeframe": "4H", "type": "resistance"}
    far_weak = {"mid": 2500.0, "strength": "слабая", "touches": 1, "timeframe": "4H", "type": "resistance"}
    vulnerable, _ = _tag_vulnerable_and_reversal(
        [near_weak, far_weak], overall_bias="bullish", current_price=current_price, atr=atr,
    )
    assert near_weak in vulnerable
    assert far_weak not in vulnerable


# ---------------------------------------------------------------------------
# Alignment score: a tie must resolve to neutral (item 4)
# ---------------------------------------------------------------------------


def test_alignment_score_tie_resolves_to_neutral():
    structures = {
        "Weekly": "Bullish Trend",
        "Daily": "Bearish Trend",
        "4H": "Bullish Trend",
        "1H": "Bearish Trend",
    }
    agree_count, total, overall_bias, desc = _alignment_score(structures)
    assert overall_bias == "neutral"
    assert desc == "смешанно"
    assert total == 4


def test_alignment_score_no_tie_still_picks_majority():
    structures = {
        "Weekly": "Bullish Trend",
        "Daily": "Bullish Trend",
        "4H": "Bullish Trend",
        "1H": "Bearish Trend",
    }
    agree_count, total, overall_bias, desc = _alignment_score(structures)
    assert overall_bias == "bullish"
    assert agree_count == 3


# ---------------------------------------------------------------------------
# Scenario probabilities: timeframe-weighted, not a flat head-count (item 5)
# ---------------------------------------------------------------------------


def test_weighted_alignment_favors_heavy_timeframes_over_raw_count():
    """Two bullish-leaning HTFs (Weekly/Daily) vs two bearish-leaning LTFs
    (1H/15M) is a 2-2 tie by raw head-count, but the weighted fraction must
    clearly favor bullish since Weekly+Daily >> 1H+15M in weight."""
    structures = {
        "Weekly": "Bullish Trend",
        "Daily": "Bullish Trend",
        "1H": "Bearish Trend",
        "15M": "Bearish Trend",
    }
    frac_bullish = _weighted_alignment(structures, "bullish")
    frac_bearish = _weighted_alignment(structures, "bearish")
    assert frac_bullish > 0.7
    assert frac_bullish > frac_bearish


def test_scenario_probabilities_reflect_timeframe_weighting():
    structures = {
        "Weekly": "Bullish Trend",
        "Daily": "Bullish Trend",
        "1H": "Bearish Trend",
        "15M": "Bearish Trend",
    }
    scenarios = [
        {"bias": "bullish", "zone_strength": "средняя"},
        {"bias": "bearish", "zone_strength": "средняя"},
    ]
    probs = _scenario_probabilities(scenarios, "bullish", structures)
    assert sum(probs) == 100
    assert probs[0] > probs[1]  # bullish scenario favored despite 2-2 raw TF count


def test_scenario_probabilities_sum_to_exactly_100():
    structures = {"Weekly": "Bullish Trend", "Daily": "Bullish Trend", "4H": "Bullish Trend",
                  "1H": "Range", "15M": "Range"}
    scenarios = [
        {"bias": "bullish", "zone_strength": "сильная"},
        {"bias": "bearish", "zone_strength": "слабая"},
        {"bias": "range", "zone_strength": "средняя"},
    ]
    probs = _scenario_probabilities(scenarios, "bullish", structures)
    assert sum(probs) == 100
    assert all(p > 0 for p in probs)


def test_scenario_probabilities_sum_to_100_with_four_scenarios():
    structures = {"Weekly": "Bearish Trend", "Daily": "Bearish Trend", "4H": "Bullish Trend",
                  "1H": "Range", "15M": "Range"}
    scenarios = [
        {"bias": "bullish", "zone_strength": "сильная"},
        {"bias": "bearish", "zone_strength": "средняя"},
        {"bias": "range", "zone_strength": "средняя"},
        {"bias": "reversal", "zone_strength": "сильная"},
    ]
    probs = _scenario_probabilities(scenarios, "bearish", structures)
    assert sum(probs) == 100


# ---------------------------------------------------------------------------
# Scenario target/invalidation tracing to zones (items 1, 2, 3)
# ---------------------------------------------------------------------------


_zone_call_counter = itertools.count()


def _zone(low, high, tf, zone_type, touches=2, strength="средняя", tf_confirmations=1, events=None):
    """`events` defaults to `touches` distinct, widely-spaced synthetic
    events (so _merge_overlapping_zones's re-dedup doesn't accidentally
    collapse them) — callers that only care about the plain `touches`
    number (scoring, formatting) never need to pass it explicitly. Each
    call gets its own far-apart time window (via the counter) so two
    unrelated _zone() calls never land in the same bucket by accident."""
    if events is None:
        ev_type = "low" if zone_type == "support" else "high"
        base = pd.Timestamp("2000-01-01", tz="UTC") + pd.Timedelta(days=1000 * next(_zone_call_counter))
        events = [
            {
                "type": ev_type, "price": (low + high) / 2,
                "time": base + pd.Timedelta(days=30 * i),
                "tfs": {tf},
            }
            for i in range(touches)
        ]
    return {
        "low": low, "high": high, "mid": (low + high) / 2,
        "timeframe": tf, "timeframes": [tf], "type": zone_type, "touches": touches,
        "strength": strength, "reason": "test",
        "tf_confirmations": tf_confirmations, "_events": events,
    }


_BASE_ZONES = [
    _zone(2430, 2435, "Daily", "resistance"),
    _zone(2440, 2445, "Weekly", "resistance", strength="сильная"),
    _zone(2390, 2395, "Daily", "support"),
    _zone(2380, 2385, "Weekly", "support", strength="сильная"),
]
_BASE_STRUCTURES = {"Weekly": "Bullish Trend", "Daily": "Bullish Trend",
                    "4H": "Bullish Trend", "1H": "Range", "15M": "Range"}
_CURRENT_PRICE = 2410.0


def test_build_scenarios_targets_chain_to_next_zone_beyond_trigger():
    """item 1: targets must never equal the trigger/zone-breakout edge —
    bullish target1 is the LOW of the NEXT zone above the trigger zone,
    not the trigger zone's own high."""
    scenarios = _build_scenarios(
        _BASE_ZONES, [], "bullish", _BASE_STRUCTURES, 4, 5, _CURRENT_PRICE, atr=None,
    )
    assert 2 <= len(scenarios) <= 4
    assert sum(s["probability"] for s in scenarios) == 100

    bull = next(s for s in scenarios if s["bias"] == "bullish")
    assert bull["target1"] != 2435  # not the trigger zone's own edge
    assert bull["target1"] == 2440  # low of the NEXT zone above (2440-2445)
    assert bull["target2"] > bull["target1"]

    bear = next(s for s in scenarios if s["bias"] == "bearish")
    assert bear["target1"] != 2390  # not the trigger zone's own edge
    assert bear["target1"] == 2385  # high of the NEXT zone below (2380-2385)
    assert bear["target2"] < bear["target1"]


def test_build_scenarios_targets_strictly_beyond_trigger_direction():
    scenarios = _build_scenarios(
        _BASE_ZONES, [], "bullish", _BASE_STRUCTURES, 4, 5, _CURRENT_PRICE, atr=5.0,
    )
    bull = next(s for s in scenarios if s["bias"] == "bullish")
    assert bull["target1"] > 2435 and bull["target2"] > bull["target1"]

    bear = next(s for s in scenarios if s["bias"] == "bearish")
    assert bear["target1"] < 2390 and bear["target2"] < bear["target1"]


def test_range_scenario_has_no_price_targets_only_boundaries():
    """item 2: range scenario carries no target1/target2 — only range
    boundaries; current price must never appear as a 'target'."""
    scenarios = _build_scenarios(
        _BASE_ZONES, [], "bullish", _BASE_STRUCTURES, 4, 5, _CURRENT_PRICE, atr=None,
    )
    rng = next(s for s in scenarios if s["bias"] == "range")
    assert rng["target1"] is None
    assert rng["target2"] is None
    assert rng["range_low"] == 2390  # nearest support zone's low
    assert rng["range_high"] == 2435  # nearest resistance zone's high
    for s in scenarios:
        assert s.get("target1") != _CURRENT_PRICE
        assert s.get("target2") != _CURRENT_PRICE


def test_reversal_scenario_omitted_when_unreachable_from_price():
    """item 3: overall_bias bullish -> reversal direction is bearish ->
    the reversal zone must sit ABOVE current price to be reachable; a
    zone below price is the wrong side and must be skipped entirely."""
    unreachable_zone = _zone(2390, 2395, "Weekly", "support", strength="сильная")
    scenarios = _build_scenarios(
        _BASE_ZONES, [unreachable_zone], "bullish", _BASE_STRUCTURES, 4, 5, _CURRENT_PRICE, atr=None,
    )
    assert not any(s["bias"] == "reversal" for s in scenarios)


def test_reversal_scenario_omitted_when_duplicate_of_existing_scenario(monkeypatch):
    """item 3: if the reversal's chained targets coincide exactly with an
    already-built bull/bear scenario's targets, it isn't a genuinely
    different scenario and must be dropped. Target-chaining itself is
    stubbed to force the collision deterministically."""
    import app.market_analysis as ma

    monkeypatch.setattr(ma, "_chain_targets", lambda *a, **k: [(2435.0, False), (2445.0, False)])
    distinct_zone = _BASE_ZONES[1]
    scenarios = ma._build_scenarios(
        _BASE_ZONES, [distinct_zone], "bullish", _BASE_STRUCTURES, 4, 5, _CURRENT_PRICE, atr=None,
    )
    assert not any(s["bias"] == "reversal" for s in scenarios)


def test_reversal_scenario_included_when_reachable_and_distinct():
    """item 3: a reachable, genuinely different HTF zone produces a valid
    reversal scenario, directionally framed as a rejection-after-test."""
    distinct_zone = _BASE_ZONES[1]  # 2440-2445, beyond the bullish trigger zone
    scenarios = _build_scenarios(
        _BASE_ZONES, [distinct_zone], "bullish", _BASE_STRUCTURES, 4, 5, _CURRENT_PRICE, atr=None,
    )
    reversal = next((s for s in scenarios if s["bias"] == "reversal"), None)
    assert reversal is not None
    assert "отказ" in reversal["trigger"]
    assert reversal["target1"] < 2440  # bearish-direction reversal targets go DOWN


def test_build_scenarios_never_empty_even_with_no_zones():
    scenarios = _build_scenarios(
        [], [], "range", _BASE_STRUCTURES, 2, 5, 2400.0, atr=None,
    )
    assert len(scenarios) >= 1
    assert sum(s["probability"] for s in scenarios) == 100


# ---------------------------------------------------------------------------
# Target distance cap at 3xATR(D1) (follow-up item 1): a "target" further
# than that from the trigger is not realistic — fall back to the far edge
# of the reference zone, or None, rather than guessing a distant number.
# ---------------------------------------------------------------------------


def test_chain_targets_rejects_next_zone_beyond_3x_atr_cap_and_falls_back_to_atr():
    zones = [_zone(2430, 2435, "Daily", "resistance"), _zone(2440, 2445, "Weekly", "resistance")]
    start = zones[0]
    # max_dist = 3 * 1.0 = 3.0; the next zone's near edge (2440) is 5 away
    # from the trigger edge (2435) -> capped out, and falling back to the
    # start zone's own far edge would just equal the trigger itself -> no
    # zone qualifies at all -> ATR fallback: trigger ± N*ATR(D1).
    targets = _chain_targets(zones, start, "above", current_price=2410.0, atr=1.0, count=2)
    assert targets == [(2436.0, True), (2437.0, True)]


def test_chain_targets_falls_back_to_far_edge_of_target1_zone():
    """When target1 lands on a real zone but nothing exists beyond it
    (still within the cap), target2 becomes that zone's FAR edge — not an
    extrapolated guess, and not equal to target1."""
    zones = [_zone(2430, 2435, "Daily", "resistance"), _zone(2440, 2445, "Weekly", "resistance")]
    start = zones[0]
    targets = _chain_targets(zones, start, "above", current_price=2410.0, atr=None, count=2)
    assert targets[0] == (2440, False)  # next zone's near edge
    assert targets[1] == (2445, False)  # that same zone's far edge (no zone beyond it)


def test_chain_targets_none_when_only_the_trigger_zone_exists_and_no_atr():
    """No other zone at all beyond the trigger, and ATR unavailable ->
    target1 can't legitimately be anything -> None, not an invented number."""
    zones = [_zone(2430, 2435, "Daily", "resistance")]
    targets = _chain_targets(zones, zones[0], "above", current_price=2410.0, atr=None, count=2)
    assert targets == [(None, False), (None, False)]


def test_chain_targets_falls_back_to_atr_when_only_the_trigger_zone_exists():
    """Same as above, but ATR IS available -> target = trigger ± N*ATR(D1),
    flagged by_atr=True, instead of "не определена"."""
    zones = [_zone(2430, 2435, "Daily", "resistance")]
    targets = _chain_targets(zones, zones[0], "above", current_price=2410.0, atr=1.5, count=2)
    assert targets == [(2436.5, True), (2438.0, True)]


def test_bearish_target2_falls_back_to_atr_not_a_distant_guess():
    """Regression for the live report showing target2 at -12.4% — with a
    tight cap and no qualifying zone within it, target2 must fall back to
    ATR(D1) from the trigger (close, realistic), never a distant guess."""
    zones = [
        _zone(2430, 2435, "Daily", "resistance"),
        _zone(2390, 2395, "Daily", "support"),
        _zone(1800, 1805, "Weekly", "support", strength="сильная"),  # far away
    ]
    scenarios = _build_scenarios(
        zones, [], "bullish", _BASE_STRUCTURES, 4, 5, 2410.0, atr=2.0,  # max_dist = 6.0
    )
    bear = next(s for s in scenarios if s["bias"] == "bearish")
    assert bear["target1"] is None or abs(bear["target1"] - 2390) <= 6.0
    assert bear["target2"] == 2386.0  # trigger (2390, the support zone's low) - 2*ATR(2.0)
    assert bear["target2_by_atr"] is True
    assert "(по ATR)" in _fmt_target(bear["target2"], bear["target2_by_atr"])


def test_fmt_target_renders_none_as_russian_placeholder():
    assert _fmt_target(None) == "следующая цель не определена"
    assert _fmt_target(2435.5) == "2435.50"


# ---------------------------------------------------------------------------
# Zone distance measured from the NEAR edge, not the midpoint (item 2)
# ---------------------------------------------------------------------------


def test_zone_distance_uses_near_edge_for_resistance_above_price():
    zone = _zone(4098.87, 4120.89, "Daily", "resistance")
    assert round(_zone_distance(zone, 4005.80), 2) == round(4098.87 - 4005.80, 2)


def test_zone_distance_uses_near_edge_for_support_below_price():
    zone = _zone(3975.83, 3995.78, "Daily", "support")
    assert round(_zone_distance(zone, 4005.80), 2) == round(3995.78 - 4005.80, 2)


def test_format_zone_line_shows_near_edge_distance_not_midpoint():
    zone = {
        "low": 4098.87, "high": 4120.89, "mid": (4098.87 + 4120.89) / 2,
        "timeframe": "Daily", "type": "resistance", "touches": 6,
        "strength": "сильная", "retested": True,
    }
    line = _format_zone_line(zone, 4005.80, is_reversal=False)
    assert "+$93.1" in line  # near edge (4098.87) - price, NOT the midpoint distance


# ---------------------------------------------------------------------------
# Zone list capped to 5xATR(D1) from price (item 3) — distant levels
# (e.g. -13%) must not clutter the Сопротивление/Поддержка lists.
# ---------------------------------------------------------------------------


def test_zones_scenarios_block_excludes_zones_beyond_5x_atr():
    current_price = 4005.80
    atr = 20.0  # max_list_dist = 100.0
    near_zone = _zone(4010, 4015, "Daily", "resistance", strength="сильная")
    far_zone = _zone(3493.14, 3507.52, "Weekly", "support", strength="слабая", touches=1)
    ma = {
        "price": current_price,
        "atr": atr,
        "zones": [near_zone, far_zone],
        "vulnerable_zones": [],
        "reversal_zones": [],
        "scenarios": [],
    }
    block = _format_zones_scenarios_block(ma)
    assert "4010.00" in block
    assert "3493.14" not in block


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


# ---------------------------------------------------------------------------
# Follow-up item 1: chain targets must use any zone (incl. weak/vulnerable)
# whose FAR edge is beyond the trigger, even if it overlaps the reference
# zone — "не определена" only when truly nothing qualifies within 3xATR.
# ---------------------------------------------------------------------------


def test_chain_targets_uses_overlapping_weak_zone_via_its_far_edge():
    """Regression for the live report: trigger 3983.02 (bearish), with an
    overlapping weak zone 3955.40-3989.10 right below it (its near edge
    3989.10 sits ABOVE the trigger, so it can't be used directly) and a
    separate zone 3890.52-3912.08 further out. Both must be usable as
    real targets, via the overlapping zone's FAR edge."""
    trigger_zone = _zone(3983.02, 4004.58, "Daily", "support", touches=1, strength="слабая")
    overlapping_weak = _zone(3955.40, 3989.10, "Weekly", "support", touches=4, strength="средняя")
    farther = _zone(3890.52, 3912.08, "Weekly", "support", touches=1, strength="слабая")
    zones = [trigger_zone, overlapping_weak, farther]

    # ATR 40 -> min gap 20: both levels clear the 0.5xATR rule (27.6 / 43.3).
    targets = _chain_targets(zones, trigger_zone, "below", current_price=4029.20, atr=40.0, count=2)
    assert targets[0] == (3955.40, False)  # overlapping_weak's FAR edge, not its (unusable) near edge
    assert targets[1] == (3912.08, False)  # farther zone's near edge, now legitimately beyond
    assert all(t[0] is not None for t in targets)


def test_chain_targets_falls_back_to_atr_when_truly_nothing_within_cap():
    trigger_zone = _zone(3983.02, 4004.58, "Daily", "support", touches=1, strength="слабая")
    zones = [trigger_zone]  # nothing else at all
    targets = _chain_targets(zones, trigger_zone, "below", current_price=4029.20, atr=2.0, count=2)
    assert targets == [(3981.02, True), (3979.02, True)]


def test_chain_targets_none_when_truly_nothing_within_cap_and_no_atr():
    trigger_zone = _zone(3983.02, 4004.58, "Daily", "support", touches=1, strength="слабая")
    zones = [trigger_zone]  # nothing else at all, and no ATR either
    targets = _chain_targets(zones, trigger_zone, "below", current_price=4029.20, atr=None, count=2)
    assert targets == [(None, False), (None, False)]


def test_build_scenarios_bearish_main_scenario_gets_real_targets_not_none():
    """End-to-end: the exact zone layout from the live report must produce
    real bearish targets, not 'следующая цель не определена'."""
    zones = [
        _zone(4037.42, 4058.98, "Daily", "resistance", touches=2, strength="средняя"),
        _zone(3983.02, 4004.58, "Daily", "support", touches=1, strength="слабая"),
        _zone(3955.40, 3989.10, "Weekly", "support", touches=4, strength="средняя"),
        _zone(3890.52, 3912.08, "Weekly", "support", touches=1, strength="слабая"),
    ]
    structures = {"Weekly": "Bearish Trend", "Daily": "Range", "4H": "Bearish Trend",
                  "1H": "Bearish Pullback", "15M": "Range"}
    scenarios = _build_scenarios(zones, [], "bearish", structures, 2, 5, 4029.20, atr=71.89)
    bear = next(s for s in scenarios if s["bias"] == "bearish")
    assert bear["target1"] is not None
    assert bear["target2"] is not None
    assert bear["target1"] > bear["target2"]


# ---------------------------------------------------------------------------
# Follow-up item 2: overlapping/touching zones collapse into one.
# ---------------------------------------------------------------------------


def test_merge_overlapping_zones_combines_touches_strength_timeframe():
    zones = [
        _zone(3983.02, 4004.58, "Daily", "support", touches=1, strength="слабая"),
        _zone(3955.40, 3989.10, "Weekly", "support", touches=4, strength="средняя"),
    ]
    merged = _merge_overlapping_zones(zones)
    assert len(merged) == 1
    z = merged[0]
    assert z["low"] == 3955.40 and z["high"] == 4004.58
    assert z["touches"] == 5
    assert z["strength"] == "средняя"  # max of слабая/средняя
    assert z["timeframe"] == "Weekly"  # higher-weight TF wins


def test_merge_overlapping_zones_leaves_separate_zones_untouched():
    zones = [
        _zone(4130.10, 4164.30, "Daily", "resistance", touches=6, strength="сильная"),
        _zone(3890.52, 3912.08, "Weekly", "support", touches=1, strength="слабая"),
    ]
    merged = _merge_overlapping_zones(zones)
    assert len(merged) == 2


def test_merge_overlapping_zones_merges_touching_not_just_overlapping():
    # Exactly touching (one's high == the other's low) must still merge.
    zones = [
        _zone(4130.10, 4160.07, "Daily", "resistance", touches=6, strength="сильная"),
        _zone(4160.07, 4181.63, "4H", "resistance", touches=5, strength="сильная"),
    ]
    merged = _merge_overlapping_zones(zones)
    assert len(merged) == 1
    assert merged[0]["low"] == 4130.10 and merged[0]["high"] == 4181.63


def test_merge_overlapping_zones_chains_through_three_zones():
    zones = [
        _zone(100, 110, "Daily", "support", touches=1, strength="слабая"),
        _zone(105, 115, "4H", "support", touches=2, strength="средняя"),
        _zone(112, 120, "Weekly", "support", touches=1, strength="слабая"),
    ]
    merged = _merge_overlapping_zones(zones)
    assert len(merged) == 1
    assert merged[0]["low"] == 100 and merged[0]["high"] == 120
    assert merged[0]["touches"] == 4


def test_merged_zone_list_has_no_pairwise_overlaps():
    zones = [
        _zone(4037.42, 4058.98, "Daily", "resistance", touches=2, strength="средняя"),
        _zone(3983.02, 4004.58, "Daily", "support", touches=1, strength="слабая"),
        _zone(3955.40, 3989.10, "Weekly", "support", touches=4, strength="средняя"),
        _zone(4130.10, 4164.30, "Daily", "resistance", touches=6, strength="сильная"),
        _zone(4160.07, 4181.63, "4H", "resistance", touches=5, strength="сильная"),
        _zone(3890.52, 3912.08, "Weekly", "support", touches=1, strength="слабая"),
    ]
    merged = _merge_overlapping_zones(zones)
    ordered = sorted(merged, key=lambda z: z["low"])
    for a, b in zip(ordered, ordered[1:]):
        assert a["high"] <= b["low"]


# ---------------------------------------------------------------------------
# Follow-up: target2 must come from the NEXT separate zone within 3xATR,
# not the far edge of the SAME zone target1 came from — that's only a
# fallback when no separate zone qualifies.
# ---------------------------------------------------------------------------


def test_chain_targets_bullish_target2_uses_next_separate_zone_not_same_zone_far_edge():
    """Regression for the live report: trigger 4035.41 -> target1 4060.59
    (zone 4060.59-4074.97's near edge) -> target2 must be 4098.87 (the
    NEXT zone's near edge), not 4074.97 (target1's own zone's far edge)."""
    trigger_zone = _zone(4021.03, 4035.41, "Daily", "resistance", touches=3, strength="средняя")
    zone2 = _zone(4060.59, 4074.97, "Daily", "resistance", touches=3, strength="средняя")
    zone3 = _zone(4098.87, 4120.89, "Daily", "resistance", touches=6, strength="сильная")
    zone4 = _zone(4125.92, 4142.67, "4H", "resistance", touches=5, strength="сильная")
    zones = [trigger_zone, zone2, zone3, zone4]

    targets = _chain_targets(zones, trigger_zone, "above", current_price=4017.72, atr=47.94, count=2)
    assert targets[0] == (4060.59, False)
    assert targets[1] == (4098.87, False)  # NOT 4074.97 (zone2's own far edge)


def test_chain_targets_falls_back_to_same_zone_far_edge_when_no_other_zone_qualifies():
    """When there truly is no separate zone within range, falling back to
    the far edge of target1's own zone is still correct (not None)."""
    trigger_zone = _zone(4021.03, 4035.41, "Daily", "resistance", touches=3, strength="средняя")
    zone2 = _zone(4060.59, 4074.97, "Daily", "resistance", touches=3, strength="средняя")
    zones = [trigger_zone, zone2]  # nothing beyond zone2

    # ATR 20 -> min gap 10: zone2's far edge is 14.38 beyond target1 -> usable.
    targets = _chain_targets(zones, trigger_zone, "above", current_price=4017.72, atr=20.0, count=2)
    assert targets[0] == (4060.59, False)
    assert targets[1] == (4074.97, False)  # fallback: zone2's own far edge, no other zone exists


def test_chain_targets_same_zone_far_edge_too_close_falls_back_to_atr():
    """Same layout with ATR 47.94: zone2's far edge is only 14.38 beyond
    target1 (< 0.5xATR = 23.97) -> skipped -> target2 by ATR (trigger+2xATR)."""
    trigger_zone = _zone(4021.03, 4035.41, "Daily", "resistance", touches=3, strength="средняя")
    zone2 = _zone(4060.59, 4074.97, "Daily", "resistance", touches=3, strength="средняя")
    targets = _chain_targets([trigger_zone, zone2], trigger_zone, "above", current_price=4017.72, atr=47.94, count=2)
    assert targets == [(4060.59, False), (4131.29, True)]


# ---------------------------------------------------------------------------
# Live report 04.11 14:24: targets must be >= 0.5xATR(D1) beyond the
# previous level (trigger for T1, T1 for T2); closer zones are skipped.
# ATR(D1) = 73.30 -> min gap 36.65.
# ---------------------------------------------------------------------------
_ATR_0411 = 73.30
_PRICE_0411 = 4060.0
_ZONES_0411 = [
    # resistance side: bullish trigger 4098.87
    _zone(4084.10, 4098.87, "Daily", "resistance", touches=3, strength="средняя"),
    _zone(4107.79, 4120.89, "4H", "resistance", touches=2, strength="средняя"),  # 8.9 / 22.0 past trigger -> skip
    _zone(4150.52, 4164.30, "Daily", "resistance", touches=4, strength="сильная"),
    _zone(4198.87, 4212.40, "Weekly", "resistance", touches=2, strength="средняя"),
    # support side: bearish trigger 4029.98
    _zone(4029.98, 4041.20, "Daily", "support", touches=3, strength="средняя"),
    _zone(4008.00, 4023.55, "4H", "support", touches=2, strength="слабая"),  # 6.4 / 22.0 past trigger -> skip
    _zone(3955.40, 3975.83, "Daily", "support", touches=3, strength="средняя"),
    _zone(3880.10, 3896.21, "Weekly", "support", touches=2, strength="средняя"),
]


def test_chain_targets_0411_bearish_skips_zone_hugging_trigger():
    trigger = _ZONES_0411[4]
    targets = _chain_targets(_ZONES_0411, trigger, "below", _PRICE_0411, _ATR_0411, count=2)
    assert targets == [(3975.83, False), (3896.21, False)]  # not 4023.55 (6.4 pts)


def test_chain_targets_0411_bullish_skips_zone_hugging_trigger():
    trigger = _ZONES_0411[0]
    targets = _chain_targets(_ZONES_0411, trigger, "above", _PRICE_0411, _ATR_0411, count=2)
    assert targets == [(4150.52, False), (4198.87, False)]  # not 4107.79 (8.9 pts)


def test_build_scenarios_0411_report_targets():
    structures = {"Weekly": "Bullish Trend", "Daily": "Range", "4H": "Bearish Pullback",
                  "1H": "Range", "15M": "Bullish Trend"}
    scenarios = _build_scenarios(_ZONES_0411, [], "bullish", structures, 2, 5, _PRICE_0411, atr=_ATR_0411)
    bear = next(s for s in scenarios if s["bias"] == "bearish")
    bull = next(s for s in scenarios if s["bias"] == "bullish")
    assert (bear["target1"], bear["target2"]) == (3975.83, 3896.21)
    assert (bull["target1"], bull["target2"]) == (4150.52, 4198.87)
    assert not any([bear["target1_by_atr"], bear["target2_by_atr"], bull["target1_by_atr"], bull["target2_by_atr"]])
    for sc in (bear, bull):
        trig = 4029.98 if sc is bear else 4098.87
        assert abs(sc["target1"] - trig) >= 0.5 * _ATR_0411
        assert abs(sc["target2"] - sc["target1"]) >= 0.5 * _ATR_0411


def test_build_scenarios_0411_alternative_scenario_uses_same_gap_rule():
    """Reversal from the 4150.52 HTF resistance chains DOWN from its low
    edge: the 4120.89/4107.79 zone and the trigger zone are too close
    (< 36.65) -> skipped; T1 must clear 0.5xATR from 4150.52."""
    structures = {"Weekly": "Bullish Trend", "Daily": "Bullish Trend", "4H": "Bullish Trend",
                  "1H": "Range", "15M": "Bullish Trend"}
    rz = _ZONES_0411[2]
    scenarios = _build_scenarios(_ZONES_0411, [rz], "bullish", structures, 4, 5, _PRICE_0411, atr=_ATR_0411)
    alt = next(s for s in scenarios if s["bias"] == "reversal")
    assert alt["target1"] is not None and alt["target2"] is not None
    assert rz["low"] - alt["target1"] >= 0.5 * _ATR_0411
    assert alt["target1"] - alt["target2"] >= 0.5 * _ATR_0411


def test_build_scenarios_no_zones_beyond_trigger_gives_atr_targets_with_label():
    """Only the two trigger zones exist -> nothing to chain to -> ATR targets
    (trigger ± 1/2 x ATR), flagged so the UI shows "(по ATR)"."""
    zones = [_ZONES_0411[0], _ZONES_0411[4]]
    scenarios = _build_scenarios(zones, [], "bullish", _BASE_STRUCTURES, 4, 5, _PRICE_0411, atr=_ATR_0411)
    bull = next(s for s in scenarios if s["bias"] == "bullish")
    bear = next(s for s in scenarios if s["bias"] == "bearish")
    assert (bull["target1"], bull["target2"]) == (4172.17, 4245.47)
    assert (bear["target1"], bear["target2"]) == (3956.68, 3883.38)
    assert bull["target1_by_atr"] and bull["target2_by_atr"]
    assert bear["target1_by_atr"] and bear["target2_by_atr"]
    assert "(по ATR)" in _fmt_target(bull["target1"], bull["target1_by_atr"])


def test_build_scenarios_bullish_targets_match_live_report_numbers():
    zones = [
        _zone(4021.03, 4035.41, "Daily", "resistance", touches=3, strength="средняя"),
        _zone(4060.59, 4074.97, "Daily", "resistance", touches=3, strength="средняя"),
        _zone(4098.87, 4120.89, "Daily", "resistance", touches=6, strength="сильная"),
        _zone(4125.92, 4142.67, "4H", "resistance", touches=5, strength="сильная"),
        _zone(3975.83, 3995.78, "Daily", "support", touches=2, strength="средняя"),
        _zone(3944.23, 3959.69, "Weekly", "support", touches=3, strength="средняя"),
    ]
    structures = {"Weekly": "Bearish Pullback", "Daily": "Range", "4H": "Bearish Pullback",
                  "1H": "Bullish Trend", "15M": "Range"}
    scenarios = _build_scenarios(zones, [], "bearish", structures, 2, 5, 4017.72, atr=47.94)
    bull = next(s for s in scenarios if s["bias"] == "bullish")
    assert bull["target1"] == 4060.59
    assert bull["target2"] == 4098.87


# ---------------------------------------------------------------------------
# Honest touch counting: one real event seen on several TFs is ONE touch,
# not one-per-TF (the original ask behind this change).
# ---------------------------------------------------------------------------


def test_dedup_zone_events_collapses_one_reversal_seen_on_three_tfs():
    """A single reversal visible as a swing high on Daily, 4H AND 1H (all
    on the same calendar day) must count as ONE event, with
    tf_confirmations=3 recording that it was confirmed on 3 timeframes."""
    day = pd.Timestamp("2024-03-04", tz="UTC")
    items = [
        {"type": "high", "price": 4110.0, "time": day, "tfs": {"Daily"}},
        {"type": "high", "price": 4110.5, "time": day + pd.Timedelta(hours=8), "tfs": {"4H"}},
        {"type": "high", "price": 4109.8, "time": day + pd.Timedelta(hours=14), "tfs": {"1H"}},
    ]
    events = _dedup_zone_events(items)
    assert len(events) == 1
    assert events[0]["tfs"] == {"Daily", "4H", "1H"}
    assert events[0]["price"] == 4110.5  # extreme (max) for a high


def test_cluster_zones_single_reversal_on_three_tfs_has_touches_one_tf_confirmations_three():
    day = pd.Timestamp("2024-03-04", tz="UTC")
    points = [
        {"price": 4110.0, "type": "high", "tf": "Daily", "time": day},
        {"price": 4110.5, "type": "high", "tf": "4H", "time": day + pd.Timedelta(hours=8)},
        {"price": 4109.8, "type": "high", "tf": "1H", "time": day + pd.Timedelta(hours=14)},
    ]
    zones = _cluster_zones(points, current_price=4050.0, atr=5.0, tolerance_pct=0.003)
    assert len(zones) == 1
    z = zones[0]
    assert z["touches"] == 1
    assert z["tf_confirmations"] == 3


def test_dedup_zone_events_keeps_separate_day_touches_apart():
    """Three genuinely separate visits to the same level, days apart, each
    confirmed on 2 TFs — must stay 3 distinct touches, not collapse just
    because they share a price/level."""
    d0 = pd.Timestamp("2024-03-04", tz="UTC")
    items = []
    for i, d in enumerate([d0, d0 + pd.Timedelta(days=10), d0 + pd.Timedelta(days=20)]):
        items.append({"type": "low", "price": 100.0 - i * 0.1, "time": d, "tfs": {"Daily"}})
        items.append({"type": "low", "price": 100.0 - i * 0.1, "time": d + pd.Timedelta(hours=2), "tfs": {"4H"}})
    events = _dedup_zone_events(items)
    assert len(events) == 3
    all_tfs = {tf for e in events for tf in e["tfs"]}
    assert all_tfs == {"Daily", "4H"}


def test_dedup_zone_events_does_not_chain_through_a_weekly_point():
    """Regression: a pairwise/transitive merge ('merge if close enough to
    an already-merged event') lets a single Weekly point glue together
    Daily touches that are genuinely unrelated, because the merged event
    inherits the Weekly's wide tolerance. Monday + Thursday + the
    following Tuesday dailies, plus one Weekly point, must NOT all
    collapse into a single event."""
    mon = pd.Timestamp("2024-03-04", tz="UTC")
    thu = pd.Timestamp("2024-03-07", tz="UTC")
    next_tue = pd.Timestamp("2024-03-12", tz="UTC")
    items = [
        {"type": "high", "price": 2500.0, "time": mon, "tfs": {"Daily"}},
        {"type": "high", "price": 2500.1, "time": thu, "tfs": {"Daily"}},
        {"type": "high", "price": 2499.9, "time": next_tue, "tfs": {"Daily"}},
        {"type": "high", "price": 2500.2, "time": mon, "tfs": {"Weekly"}},
    ]
    events = _dedup_zone_events(items)
    assert len(events) >= 2, "must not collapse into a single event"


def test_dedup_zone_events_never_merges_high_with_low():
    """A flip candle that is both a swing high and a swing low at the same
    timestamp is TWO events, never one."""
    t = pd.Timestamp("2024-03-04", tz="UTC")
    items = [
        {"type": "high", "price": 4110.0, "time": t, "tfs": {"Daily"}},
        {"type": "low", "price": 4090.0, "time": t, "tfs": {"Daily"}},
    ]
    events = _dedup_zone_events(items)
    assert len(events) == 2
    assert {e["type"] for e in events} == {"high", "low"}


def test_dedup_zone_events_merges_naive_and_tz_aware_times_of_the_same_day():
    """Twelve Data hands back naive timestamps meaning UTC; yfinance can
    hand back tz-aware ones. The SAME real touch must dedup regardless of
    which one it came in as."""
    naive = pd.Timestamp("2024-03-04 02:00")  # no tz -> treated as UTC
    aware = pd.Timestamp("2024-03-04 10:00", tz="UTC")
    items = [
        {"type": "high", "price": 2500.0, "time": naive, "tfs": {"Daily"}},
        {"type": "high", "price": 2501.0, "time": aware, "tfs": {"4H"}},
    ]
    events = _dedup_zone_events(items)
    assert len(events) == 1
    assert events[0]["price"] == 2501.0
    assert events[0]["tfs"] == {"Daily", "4H"}


def test_dedup_zone_events_does_not_bucket_non_timestamp_placeholder_times():
    """Synthetic callers (and any other code) that pass plain ints as
    "time" placeholders must get one event per point, not accidental
    merging — ints must never be interpreted as real candle opens."""
    items = [
        {"type": "high", "price": 2500.0, "time": 1, "tfs": {"Daily"}},
        {"type": "high", "price": 2500.0, "time": 1, "tfs": {"4H"}},
    ]
    events = _dedup_zone_events(items)
    assert len(events) == 2


def test_merge_overlapping_zones_shared_event_is_not_double_counted():
    """Two overlapping zones that both happen to include the SAME
    underlying touch (e.g. a cluster boundary split it across both) must
    not count that touch twice after merging."""
    t0 = pd.Timestamp("2024-01-01", tz="UTC")
    shared = t0 + pd.Timedelta(days=10)
    events_a = [
        {"type": "low", "price": 100.0, "time": t0, "tfs": {"Daily"}},
        {"type": "low", "price": 100.0, "time": shared, "tfs": {"Daily"}},
    ]
    events_b = [
        {"type": "low", "price": 103.0, "time": shared, "tfs": {"4H"}},
        {"type": "low", "price": 103.0, "time": t0 + pd.Timedelta(days=20), "tfs": {"4H"}},
    ]
    zone_a = _zone(100.0, 105.0, "Daily", "support", touches=2, strength="слабая", events=events_a)
    zone_b = _zone(103.0, 108.0, "4H", "support", touches=2, strength="слабая", events=events_b)

    merged = _merge_overlapping_zones([zone_a, zone_b])
    assert len(merged) == 1
    assert merged[0]["touches"] == 3  # t0, shared, t0+20d — not 4
    assert merged[0]["tf_confirmations"] == 2  # {Daily, 4H}


def test_merge_overlapping_zones_reclassifies_strength_not_just_max():
    """Strength after merging must come from _classify_zone_strength on
    the MERGED zone's actual touches/retested/confluences, not from
    picking the stronger of the two pre-merge strength labels — combined
    evidence (more touches AND a flip AND a confluence) can cross into
    "сильная" even though NEITHER zone alone reached it, which a plain
    max("слабая", "средняя") could never produce."""
    t0 = pd.Timestamp("2024-01-01", tz="UTC")
    events_a = [
        {"type": "low", "price": 100.0, "time": t0, "tfs": {"Daily"}},
        {"type": "low", "price": 100.0, "time": t0 + pd.Timedelta(days=10), "tfs": {"Daily"}},
    ]
    events_b = [
        {"type": "low", "price": 100.0, "time": t0 + pd.Timedelta(days=20), "tfs": {"Daily"}},
        {"type": "low", "price": 100.0, "time": t0 + pd.Timedelta(days=30), "tfs": {"Daily"}},
    ]
    zone_a = _zone(100.0, 101.0, "Daily", "support", touches=2, strength="слабая", events=events_a)
    zone_b = _zone(99.5, 100.5, "Daily", "support", touches=2, strength="средняя", events=events_b)
    zone_b["retested"] = True
    zone_b["confluences"] = ["EMA50"]

    merged = _merge_overlapping_zones([zone_a, zone_b])
    assert len(merged) == 1
    assert merged[0]["touches"] == 4
    assert merged[0]["strength"] == "сильная"


# ---------------------------------------------------------------------------
# Width cap at 0.5xATR(D1) (not 1x — a $72 ATR makes a $52-wide cluster
# 0.7xATR, already implausible as one level): wider clusters/merges are
# split at their largest internal price gap instead.
# ---------------------------------------------------------------------------


def test_cluster_zones_splits_wide_cluster_at_largest_price_gap():
    """The exact shape of a real reported case: a $52-wide run of swings
    at ATR=72 (0.7xATR — too wide for one level) must split at its
    biggest internal gap into two zones each <= 0.5xATR ($36), with
    touches distributed correctly (3 + 2 = 5, not lost or duplicated)."""
    points = [
        {"price": 3955.40, "type": "low", "tf": "Weekly", "time": 1},
        {"price": 3959.69, "type": "low", "tf": "Weekly", "time": 2},
        {"price": 3975.83, "type": "low", "tf": "Daily", "time": 3},
        {"price": 3995.78, "type": "low", "tf": "Daily", "time": 4},
        {"price": 4007.87, "type": "low", "tf": "Daily", "time": 5},
    ]
    # current_price high enough that the 0.3%-of-price tolerance (60)
    # exceeds 0.5xATR (36) — otherwise the tolerance pass itself would
    # already cap cluster width at 0.5xATR and never exercise the split.
    zones = _cluster_zones(points, current_price=20000.0, atr=72.0, tolerance_pct=0.003)
    assert len(zones) == 2
    ordered = sorted(zones, key=lambda z: z["low"])
    assert ordered[0]["high"] - ordered[0]["low"] <= 36.0 + 1e-9
    assert ordered[1]["high"] - ordered[1]["low"] <= 36.0 + 1e-9
    assert ordered[0]["high"] <= ordered[1]["low"]
    assert ordered[0]["touches"] == 3  # 3955.40, 3959.69, 3975.83
    assert ordered[1]["touches"] == 2  # 3995.78, 4007.87
    assert ordered[0]["touches"] + ordered[1]["touches"] == 5


def test_cluster_zones_leaves_narrow_cluster_unsplit():
    """A $20-wide cluster at ATR=72 (well under the $36 cap) stays one
    zone — the split only kicks in once the cap is actually exceeded."""
    points = [
        {"price": 4000.0, "type": "low", "tf": "Daily", "time": 1},
        {"price": 4010.0, "type": "low", "tf": "Daily", "time": 2},
        {"price": 4020.0, "type": "low", "tf": "Daily", "time": 3},
    ]
    zones = _cluster_zones(points, current_price=20000.0, atr=72.0, tolerance_pct=0.003)
    assert len(zones) == 1
    assert zones[0]["touches"] == 3


def test_merge_overlapping_zones_splits_over_wide_merge_at_largest_gap():
    """Two overlapping zones whose merge would exceed 0.5xATR split at
    their pooled events' largest price gap instead of merging into one
    over-wide zone — touches split 2/1 (not lost or double-counted), and
    confluences/retested are inherited (unioned) onto both resulting
    zones since that's zone-level evidence this function can't re-derive
    per sub-group."""
    t0 = pd.Timestamp("2024-01-01", tz="UTC")
    events_a = [
        {"type": "low", "price": 100.5, "time": t0, "tfs": {"Daily"}},
        {"type": "low", "price": 101.0, "time": t0 + pd.Timedelta(days=10), "tfs": {"Daily"}},
    ]
    events_b = [
        {"type": "low", "price": 139.0, "time": t0 + pd.Timedelta(days=20), "tfs": {"4H"}},
    ]
    zone_a = _zone(100.0, 102.0, "Daily", "support", touches=2, events=events_a)
    zone_a["confluences"] = ["EMA50"]
    zone_a["retested"] = True
    zone_b = _zone(101.0, 140.0, "4H", "support", touches=1, events=events_b)

    merged = _merge_overlapping_zones([zone_a, zone_b], atr=72.0)  # max_width = 36
    assert len(merged) == 2
    ordered = sorted(merged, key=lambda z: z["low"])
    assert ordered[0]["high"] - ordered[0]["low"] <= 36.0 + 1e-9
    assert ordered[1]["high"] - ordered[1]["low"] <= 36.0 + 1e-9
    assert ordered[0]["touches"] == 2
    assert ordered[1]["touches"] == 1
    # Zone-level evidence (confluences/retested) is inherited onto both.
    assert ordered[0]["confluences"] == ["EMA50"] and ordered[1]["confluences"] == ["EMA50"]
    assert ordered[0]["retested"] is True and ordered[1]["retested"] is True


def test_merge_overlapping_zones_width_cap_skipped_without_atr():
    """No ATR available (very short history) -> fall back to always
    merging, as before — the cap only applies when ATR is known."""
    zone_a = _zone(100.0, 103.0, "Daily", "support", touches=5)
    zone_b = _zone(102.0, 106.0, "4H", "support", touches=1)
    merged = _merge_overlapping_zones([zone_a, zone_b], atr=None)
    assert len(merged) == 1
    assert merged[0]["low"] == 100.0 and merged[0]["high"] == 106.0


# ---------------------------------------------------------------------------
# Strength: tf_confirmations>=3 bonus, gated on touches>=2 (one event seen
# on 3 TFs simultaneously is still just one touch, not a strong level).
# ---------------------------------------------------------------------------


def test_classify_zone_strength_single_event_on_three_tfs_is_not_strong():
    zone = {"touches": 1, "timeframe": "Weekly", "tf_confirmations": 3, "retested": False}
    strength, _ = _classify_zone_strength(zone, confluences=[])
    assert strength != "сильная"


def test_classify_zone_strength_three_events_on_three_tfs_gets_bonus():
    zone_without_bonus = {"touches": 3, "timeframe": "4H", "tf_confirmations": 1, "retested": False}
    zone_with_bonus = {"touches": 3, "timeframe": "4H", "tf_confirmations": 3, "retested": False}
    strength_without, _ = _classify_zone_strength(zone_without_bonus, confluences=[])
    strength_with, reason_with = _classify_zone_strength(zone_with_bonus, confluences=[])
    ladder = ["слабая", "средняя", "сильная"]
    assert ladder.index(strength_with) == ladder.index(strength_without) + 1
    assert "3+" in reason_with


# ---------------------------------------------------------------------------
# "N ТФ" display segment: shown only when tf_confirmations >= 2.
# ---------------------------------------------------------------------------


def test_format_zone_line_shows_tf_confirmations_when_two_or_more():
    zone = _zone(4098.87, 4120.89, "Daily", "resistance", touches=4, strength="сильная", tf_confirmations=3)
    line = _format_zone_line(zone, 4018.0, is_reversal=False)
    assert "3 ТФ" in line


def test_format_zone_line_hides_tf_confirmations_when_one():
    zone = _zone(4098.87, 4120.89, "Daily", "resistance", touches=4, strength="сильная", tf_confirmations=1)
    line = _format_zone_line(zone, 4018.0, is_reversal=False)
    assert "ТФ" not in line


# ---------------------------------------------------------------------------
# Internal "_events" must never leak out of the public zone shape.
# ---------------------------------------------------------------------------


def test_cluster_zones_events_field_is_internal_only():
    points = [
        {"price": 2400.0, "type": "high", "tf": "Daily", "time": pd.Timestamp("2024-03-04", tz="UTC")},
    ]
    zones = _cluster_zones(points, current_price=2420.0, atr=1.0, tolerance_pct=0.003)
    assert "_events" in zones[0]  # present internally...
    public = {k: v for k, v in zones[0].items() if not k.startswith("_")}
    import json
    json.dumps(public)  # ...but a stripped copy must be plain-JSON-serializable
