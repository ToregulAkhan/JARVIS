"""
Synthetic, network-free tests for the simplified Market Analysis report
layout (app/market_analysis.py): the removed Liquidity/OB/FVG/Confluence/
Premium-Discount/Momentum blocks are now one context line under the
Verdict, and OB/FVG/liquidity levels are shown as inline tags on a zone
(or a standalone line when they don't land near any zone) instead of
their own sections. None of this touches build_market_analysis()'s keys
or any computed value — purely how the same data is rendered.
"""
from __future__ import annotations

from app.market_analysis import (
    _alignment_text_ru,
    _context_line_ru,
    _DISCLAIMER,
    _format_core_report,
    _format_distance_segment,
    _format_extra_line,
    _format_zone_line,
    _format_zones_scenarios_block,
    _match_ob_fvg_liquidity,
    _news_risk_ru,
    _verdict_label_ru,
    _zone_distance,
    format_market_analysis,
)


def _zone(low, high, tf, zone_type, touches=2, strength="средняя", retested=False):
    return {
        "low": low, "high": high, "mid": (low + high) / 2,
        "timeframe": tf, "type": zone_type, "touches": touches,
        "strength": strength, "retested": retested, "reason": "test",
    }


def _base_ma(**overrides):
    ma = {
        "data_source": "twelvedata",
        "verdict_label": "⏳ Better to Wait",
        "verdict_reason": "тест",
        "premium_discount": "Discount Zone",
        "momentum_label": "Strong Bullish",
        "confluence_text": None,
        "divergence_text": None,
        "structures": {"Weekly": "Range", "Daily": "Range", "4H": "Range", "1H": "Range", "15M": "Range"},
        "recency": {"Weekly": 0, "Daily": 0, "4H": 0, "1H": 0, "15M": 0},
        "alignment_text": "0/5 Neutral — смешанно",
        "news_risk": "No High Impact News",
        "ai_summary": "test summary",
        "price": 2410.0,
        "price_time_utc": "01.01 00:00",
        "atr": 2.0,
        "zones": [],
        "vulnerable_zones": [],
        "reversal_zones": [],
        "scenarios": [],
        "scenarios_ai_summary": "",
        "bullish_ob": None, "bearish_ob": None,
        "bullish_fvg": None, "bearish_fvg": None,
        "buy_liquidity": "—", "sell_liquidity": "—",
    }
    ma.update(overrides)
    return ma


# ---------------------------------------------------------------------------
# Context line (replaces Liquidity/OB/FVG/Confluence/Premium-Discount/Momentum)
# ---------------------------------------------------------------------------


def test_context_line_translates_all_fields_to_russian():
    ma = _base_ma(
        premium_discount="Premium Zone", momentum_label="Weak Bearish",
        confluence_text="Bullish OB + Bullish FVG overlap at 2430.00-2435.00",
        divergence_text="⚠ Bearish Divergence: Price made a higher high, momentum did not",
    )
    line = _context_line_ru(ma)
    assert line.startswith("📊 Контекст:")
    assert "премиум" in line
    assert "медвежий (слабый)" in line
    assert "confluence есть" in line
    assert "дивергенция (медвежья)" in line


def test_context_line_no_confluence_no_divergence():
    ma = _base_ma(premium_discount="Equilibrium", momentum_label="Neutral")
    line = _context_line_ru(ma)
    assert "равновесие" in line
    assert "нейтральный" in line
    assert "confluence нет" in line
    assert "дивергенция" not in line


def test_context_line_labels_premium_discount_source_timeframe():
    """So "дисконт" is never read as based on the same Weekly/Daily/4H
    zone range the "боковик" scenario uses — they're deliberately
    independent (impulse-leg vs multi-TF zone clustering)."""
    ma = _base_ma(premium_discount="Discount Zone", premium_discount_source_tf="1H")
    line = _context_line_ru(ma)
    assert "дисконт (1H, от последнего импульса)" in line


def test_context_line_omits_source_label_when_not_set():
    """Callers that still pass a bare build_market_analysis() dict without
    premium_discount_source_tf must render exactly as before."""
    ma = _base_ma(premium_discount="Discount Zone")
    line = _context_line_ru(ma)
    assert "дисконт" in line
    assert "от последнего импульса" not in line


def test_core_report_shows_market_closed_banner_when_set():
    """The banner REPLACES the normal price line entirely — one line, not
    two — since it already states the last real candle's own price/time."""
    ma = _base_ma(market_closed_banner="⚠️ Рынок закрыт (выходные). Последняя свеча: 3875.35 · пт 23:45 (GMT+5)")
    core = _format_core_report(ma)
    assert "⚠️ Рынок закрыт (выходные)" in core
    lines = core.split("\n")
    assert not any(l.startswith("💲 Цена:") for l in lines)
    banner_idx = next(i for i, l in enumerate(lines) if l.startswith("⚠️ Рынок закрыт"))
    assert lines[banner_idx - 1].startswith("🛰 Источник") or lines[banner_idx - 1].startswith("⚠️ Источник")


def test_core_report_omits_market_closed_banner_when_market_open():
    ma = _base_ma()  # _base_ma doesn't set market_closed_banner -> defaults to absent/None
    core = _format_core_report(ma)
    assert "Рынок закрыт" not in core


def test_core_report_no_longer_has_removed_blocks():
    ma = _base_ma()
    core = _format_core_report(ma)
    for removed in ("<b>Liquidity</b>", "<b>Order Blocks</b>", "<b>Fair Value Gap</b>",
                    "<b>Confluence</b>", "<b>Premium / Discount</b>", "<b>Momentum</b>"):
        assert removed not in core
    assert "📊 Контекст:" in core


def test_core_report_context_line_sits_right_under_verdict():
    ma = _base_ma()
    core = _format_core_report(ma)
    lines = core.split("\n")
    verdict_idx = next(i for i, l in enumerate(lines) if l.startswith("⏳ Лучше подождать —"))
    assert lines[verdict_idx + 1].startswith("📊 Контекст:")


# ---------------------------------------------------------------------------
# Disclaimer stays at the very end of the full report
# ---------------------------------------------------------------------------


def test_disclaimer_is_last_line_of_single_message():
    ma = _base_ma()
    text = format_market_analysis(ma)
    assert text.rstrip().endswith(_DISCLAIMER)


def test_disclaimer_is_last_line_when_zones_present():
    ma = _base_ma(zones=[_zone(2430, 2435, "Daily", "resistance")])
    text = format_market_analysis(ma)
    assert text.rstrip().endswith(_DISCLAIMER)
    assert text.index(_DISCLAIMER) > text.index("Зоны и сценарии")


# ---------------------------------------------------------------------------
# OB/FVG/liquidity: inline tag when near a zone, standalone line otherwise
# ---------------------------------------------------------------------------


def test_ob_tags_inline_onto_overlapping_zone():
    zones = [_zone(2430, 2435, "Daily", "resistance")]
    ma = _base_ma(bullish_ob="2431.00-2434.00")
    tag_map, extras = _match_ob_fvg_liquidity(zones, ma, atr=2.0)
    assert tag_map[(2430.0, 2435.0)] == ["🏦OB"]
    assert extras == []


def test_fvg_within_0_3_atr_tags_inline_not_as_extra():
    # Zone is 2430-2435, atr=2.0 -> pad=0.6; FVG at 2435.5-2436.5 is just
    # 0.5 beyond the zone edge, inside the 0.6 pad -> must tag, not extra.
    zones = [_zone(2430, 2435, "Daily", "resistance")]
    ma = _base_ma(bearish_fvg="2435.50-2436.50")
    tag_map, extras = _match_ob_fvg_liquidity(zones, ma, atr=2.0)
    assert tag_map.get((2430.0, 2435.0)) == ["⚡FVG"]
    assert extras == []


def test_fvg_beyond_0_3_atr_becomes_standalone_extra_item():
    # Same zone, but the FVG is 10 away from the edge -> far outside the
    # 0.6 pad -> must NOT be tagged, must appear as its own item.
    zones = [_zone(2430, 2435, "Daily", "resistance")]
    ma = _base_ma(bearish_fvg="2445.00-2446.00")
    tag_map, extras = _match_ob_fvg_liquidity(zones, ma, atr=2.0)
    assert tag_map == {}
    assert len(extras) == 1
    assert extras[0]["icon"] == "⚡" and extras[0]["label"] == "FVG"
    assert extras[0]["low"] == 2445.0 and extras[0]["high"] == 2446.0


def test_liquidity_point_tags_inline_when_inside_zone():
    zones = [_zone(2430, 2435, "Daily", "resistance")]
    ma = _base_ma(buy_liquidity="2432.00")
    tag_map, extras = _match_ob_fvg_liquidity(zones, ma, atr=2.0)
    assert tag_map[(2430.0, 2435.0)] == ["💧ликвидность"]
    assert extras == []


def test_liquidity_point_far_from_any_zone_becomes_extra():
    zones = [_zone(2430, 2435, "Daily", "resistance")]
    ma = _base_ma(sell_liquidity="2300.00")
    tag_map, extras = _match_ob_fvg_liquidity(zones, ma, atr=2.0)
    assert tag_map == {}
    assert len(extras) == 1
    assert extras[0]["low"] == extras[0]["high"] == 2300.0


def test_liquidity_dash_is_ignored_not_treated_as_a_level():
    zones = [_zone(2430, 2435, "Daily", "resistance")]
    ma = _base_ma(buy_liquidity="—", sell_liquidity="—")
    tag_map, extras = _match_ob_fvg_liquidity(zones, ma, atr=2.0)
    assert tag_map == {}
    assert extras == []


def test_format_zone_line_includes_tags_before_distance():
    zone = _zone(4098.87, 4120.89, "Daily", "resistance", touches=6, strength="сильная", retested=True)
    line = _format_zone_line(zone, 4018.0, is_reversal=False, tags=["🏦OB", "⚡FVG"])
    assert "🏦OB" in line
    assert "⚡FVG" in line
    assert line.index("🏦OB") < line.index("+$")


def test_format_extra_line_shows_range_and_near_edge_distance():
    item = {"low": 4052.19, "high": 4057.20, "mid": (4052.19 + 4057.20) / 2,
            "icon": "⚡", "label": "FVG", "timeframe": "4H"}
    line = _format_extra_line(item, 4018.0)
    assert line.startswith("• ⚡ FVG 4052.19–4057.20")
    assert "4H" in line
    assert "+$34.2" in line  # near edge (4052.19) - price


def test_format_extra_line_single_point_shows_one_price_not_a_range():
    item = {"low": 4022.20, "high": 4022.20, "mid": 4022.20,
            "icon": "💧", "label": "Ликвидность", "timeframe": "1H"}
    line = _format_extra_line(item, 4018.0)
    assert "4022.20–4022.20" not in line
    assert "4022.20" in line


# ---------------------------------------------------------------------------
# End-to-end: an unmatched OB/FVG/liquidity shows up pooled with zones,
# sorted by distance, inside the same 4/side cap.
# ---------------------------------------------------------------------------


def test_zones_scenarios_block_pools_extra_items_with_zones_sorted_by_distance():
    current_price = 4018.0
    atr = 100.0  # max_list_dist = 500 -> both items stay in range
    near_zone = _zone(4050, 4055, "Daily", "resistance", strength="средняя")  # ~32 away
    far_fvg = "4300.00-4301.00"  # farther than the zone, still inside 500 -> extra item
    ma = _base_ma(
        price=current_price, atr=atr,
        zones=[near_zone],
        bearish_fvg=far_fvg,
    )
    block = _format_zones_scenarios_block(ma)
    assert "4050.00" in block
    assert "4300.00" in block
    # Nearer item (the zone) must be listed before the farther FVG line.
    assert block.index("4050.00") < block.index("4300.00")


def test_zones_scenarios_block_still_filters_extras_beyond_5x_atr():
    current_price = 4018.0
    atr = 2.0  # max_list_dist = 10.0
    near_zone = _zone(4020, 4022, "Daily", "resistance", strength="средняя")
    far_fvg = "5000.00-5001.00"  # nowhere near 5xATR -> dropped entirely
    ma = _base_ma(price=current_price, atr=atr, zones=[near_zone], bearish_fvg=far_fvg)
    block = _format_zones_scenarios_block(ma)
    assert "5000.00" not in block


# ---------------------------------------------------------------------------
# Single current_price used everywhere in the report (follow-up item 1):
# every distance shown must equal near_edge - ma["price"], no other price.
# ---------------------------------------------------------------------------


def test_price_line_shown_at_top_of_core_report():
    # price_time_utc already carries its own "(GMT+N)" suffix (computed
    # upstream in _build_market_analysis_impl) -- _format_core_report no
    # longer appends a literal " UTC" of its own.
    ma = _base_ma(price=4016.15, price_time_utc="26.10 12:20 (GMT+5)")
    core = _format_core_report(ma)
    lines = core.split("\n")
    assert "💲 Цена: 4016.15 · 26.10 12:20 (GMT+5)" in lines


def test_zone_line_distance_matches_near_edge_minus_same_price():
    current_price = 4016.15
    zone = _zone(4021.03, 4035.41, "Daily", "resistance", touches=3, retested=True)
    line = _format_zone_line(zone, current_price, is_reversal=False, atr=2.0)
    expected_delta = _zone_distance(zone, current_price)
    assert abs(expected_delta - 4.88) < 0.01
    assert "+$4.9" in line


def test_zones_scenarios_block_all_distances_trace_to_same_price():
    """End-to-end guard: every $-distance printed in the block must equal
    (near edge - ma['price']) computed from THAT SAME result — nothing
    may use a different, stale, or re-fetched price."""
    current_price = 4016.15
    atr = 2.0
    zones = [
        _zone(4021.03, 4035.41, "Daily", "resistance", touches=3, retested=True),
        _zone(4008.00, 4011.00, "Daily", "support", touches=2, retested=True),
    ]
    ma = _base_ma(price=current_price, atr=atr, zones=zones)
    block = _format_zones_scenarios_block(ma)
    for z in zones:
        expected = _zone_distance(z, current_price)
        sign = "+" if expected >= 0 else "-"
        assert f"{sign}${abs(expected):.1f}" in block


# ---------------------------------------------------------------------------
# "цена у зоны" below 0.3xATR(D1); percent < 0.1% gets 2 decimals (item 3)
# ---------------------------------------------------------------------------


def test_distance_segment_shows_at_zone_text_below_0_3_atr():
    # atr=2.0 -> threshold = 0.6; delta = 0.5 is inside it.
    seg = _format_distance_segment(0.5, 4018.0, atr=2.0)
    assert seg == "📍 цена у зоны"


def test_distance_segment_shows_dollar_pct_at_or_above_threshold():
    seg = _format_distance_segment(0.6, 4018.0, atr=2.0)
    assert seg != "📍 цена у зоны"
    assert seg.startswith("+$0.6")


def test_distance_segment_uses_two_decimals_under_0_1_percent():
    # price=10000 -> 0.1% = 10.0; delta=5.0 is ~0.05% (< 0.1%), but still
    # above the 0.3xATR "at zone" threshold (atr=1.0 -> 0.3).
    seg = _format_distance_segment(5.0, 10000.0, atr=1.0)
    assert "(+0.05%)" in seg


def test_distance_segment_uses_one_decimal_at_or_above_0_1_percent():
    seg = _format_distance_segment(50.0, 10000.0, atr=1.0)  # 0.5%
    assert "(+0.5%)" in seg
    assert "(+0.50%)" not in seg


def test_zone_line_renders_at_zone_text_instead_of_distance():
    zone = _zone(4016.30, 4020.00, "Daily", "resistance", touches=2)
    line = _format_zone_line(zone, 4016.15, is_reversal=False, atr=2.0)
    assert "📍 цена у зоны" in line
    assert "+$" not in line


def test_distance_segment_shows_in_zone_text_when_price_truly_inside():
    """When price is literally inside [low, high], the label must be
    "цена в зоне", not "цена у зоны" — even if the raw delta happens to
    be large (far from the near edge but still within the zone)."""
    seg = _format_distance_segment(50.0, 10000.0, atr=1.0, inside=True)
    assert seg == "📍 цена в зоне"


def test_zone_line_renders_in_zone_text_when_price_truly_inside():
    zone = _zone(4010.00, 4020.00, "Daily", "resistance", touches=2)
    line = _format_zone_line(zone, 4015.00, is_reversal=False, atr=2.0)
    assert "📍 цена в зоне" in line
    assert "у зоны" not in line


# ---------------------------------------------------------------------------
# Remaining Russian label translations (follow-up item 4) — display only.
# ---------------------------------------------------------------------------


def test_verdict_label_translations():
    assert _verdict_label_ru("✅ Conditions Favorable") == "✅ Условия благоприятны"
    assert _verdict_label_ru("⏳ Better to Wait") == "⏳ Лучше подождать"
    assert "ждём подтверждения" in _verdict_label_ru("⚠️ Favorable Bias, Wait for Confirmation")


def test_alignment_text_translates_bias_word_and_description():
    assert _alignment_text_ru("3/5 Bullish — strong agreement") == "3/5 бычье — сильное согласие"
    assert _alignment_text_ru("2/5 Neutral — смешанно") == "2/5 нейтрально — смешанно"
    assert _alignment_text_ru("4/5 Bearish — mixed, transitional phase") == "4/5 медвежье — смешанная, переходная фаза"
    assert _alignment_text_ru("1/5 Bearish — weak / divergent") == "1/5 медвежье — слабое / разнонаправленное"


def test_news_risk_translates_the_no_news_placeholder_only():
    assert _news_risk_ru("No High Impact News") == "Важных новостей нет"
    assert _news_risk_ru("CPI release at 14:30 UTC") == "CPI release at 14:30 UTC"


def test_core_report_uses_russian_labels():
    ma = _base_ma(verdict_label="✅ Conditions Favorable", alignment_text="3/5 Bullish — strong agreement")
    core = _format_core_report(ma)
    assert "✅ Условия благоприятны" in core
    assert "Согласованность ТФ: 3/5 бычье" in core
    assert "Новостной риск" in core
    assert "Важных новостей нет" in core
    assert "Timeframe Alignment" not in core
    assert "News Risk" not in core or "<b>Новостной риск</b>" in core


def test_disclaimer_text_is_russian():
    assert _DISCLAIMER == "⚠️ Эвристический структурный анализ, не торговый сигнал."


def test_core_report_discloses_pullback_count_within_agreeing_timeframes():
    """"3/5 медвежье" must not read as stronger than it is when one of the
    agreeing timeframes is a "Pullback" (swing bias matches, EMA doesn't
    confirm it) rather than a clean "Trend" — the count itself is
    unchanged, only disclosed."""
    structures = {
        "Weekly": "Bearish Pullback", "Daily": "Bearish Trend", "4H": "Range",
        "1H": "Bearish Trend", "15M": "Range",
    }
    ma = _base_ma(structures=structures, alignment_text="3/5 Bearish — mixed, transitional phase")
    core = _format_core_report(ma)
    assert "Согласованность ТФ: 3/5 медвежье" in core
    assert "(1 из них без подтверждения EMA)" in core


def test_core_report_omits_pullback_breakdown_when_all_agreeing_are_clean_trends():
    structures = {
        "Weekly": "Bearish Trend", "Daily": "Bearish Trend", "4H": "Range",
        "1H": "Bearish Trend", "15M": "Range",
    }
    ma = _base_ma(structures=structures, alignment_text="3/5 Bearish — mixed, transitional phase")
    core = _format_core_report(ma)
    assert "без подтверждения EMA" not in core


def test_core_report_scenarios_header_carries_weight_disclaimer():
    ma = _base_ma(scenarios=[{
        "name": "Бычий сценарий", "probability": 60, "bias": "bullish",
        "trigger": "закрытие выше 4035.41", "target1": 4060.59, "target2": 4098.87,
        "invalidation": 3975.83,
    }])
    block = _format_zones_scenarios_block(ma)
    assert "🎭 <b>Сценарии</b> (оценка веса сценария, не статистическая вероятность)" in block


def test_zones_scenarios_block_title_is_russian():
    ma = _base_ma(zones=[_zone(2430, 2435, "Daily", "resistance")])
    block = _format_zones_scenarios_block(ma)
    assert "Зоны и сценарии" in block
    assert "Zones & Scenarios" not in block


# ---------------------------------------------------------------------------
# Follow-up item 3: no separate "Уязвимые зоны" block — inline tag instead.
# ---------------------------------------------------------------------------


def test_vulnerable_zone_tagged_inline_not_in_separate_block():
    zone = _zone(2412, 2415, "Daily", "resistance", touches=1, strength="слабая")
    ma = _base_ma(zones=[zone], vulnerable_zones=[zone])
    block = _format_zones_scenarios_block(ma)
    assert "Уязвимые зоны" not in block
    assert "⚠️уязвимая" in block


def test_non_vulnerable_zone_has_no_vulnerable_tag():
    zone = _zone(2412, 2415, "Daily", "resistance", touches=5, strength="сильная")
    ma = _base_ma(zones=[zone], vulnerable_zones=[])
    block = _format_zones_scenarios_block(ma)
    assert "2412.00" in block
    assert "⚠️уязвимая" not in block


# ---------------------------------------------------------------------------
# Follow-up item 6: Структура рынка / AI-резюме headers.
# ---------------------------------------------------------------------------


def test_core_report_market_structure_and_ai_summary_headers_are_russian():
    ma = _base_ma()
    core = _format_core_report(ma)
    assert "<b>Структура рынка</b>" in core
    assert "<b>AI-резюме</b>" in core
    assert "Market Structure" not in core
    assert "AI Technical Summary" not in core


# ---------------------------------------------------------------------------
# Follow-up minor items: recency-zero wording, report title, Weekly/Daily.
# ---------------------------------------------------------------------------


def test_recency_ru_zero_uses_last_candle_wording():
    from app.market_analysis import _recency_ru
    assert _recency_ru(0) == "смена на последней свече"
    assert _recency_ru(3) == "смена 3 свечи назад"
    assert _recency_ru(60) == "смена 60+ свечей назад"


def test_tf_label_ru_translates_weekly_daily_only():
    from app.market_analysis import _tf_label_ru
    assert _tf_label_ru("Weekly") == "Неделя"
    assert _tf_label_ru("Daily") == "День"
    assert _tf_label_ru("4H") == "4H"
    assert _tf_label_ru("1H") == "1H"


def test_core_report_title_is_anализ_rynka():
    ma = _base_ma()
    core = _format_core_report(ma)
    assert "🔍 <b>Анализ рынка</b>" in core
    assert "Market Analysis" not in core


def test_core_report_structure_lines_use_russian_tf_labels():
    ma = _base_ma(recency={"Weekly": 0, "Daily": 2, "4H": 1, "1H": 1, "15M": 1})
    core = _format_core_report(ma)
    assert "Неделя: " in core
    assert "День: " in core
    assert "смена на последней свече" in core
    assert "Weekly:" not in core
    assert "Daily:" not in core


def test_zone_line_uses_russian_tf_label():
    zone = _zone(2430, 2435, "Daily", "resistance")
    line = _format_zone_line(zone, 2410.0, is_reversal=False)
    assert "День" in line
    assert "Daily" not in line


# ---------------------------------------------------------------------------
# "📅 События недели" — replaces "⚠ Новостной риск" in the Telegram core
# report ONLY when the async orchestrator (app/async_helpers.py) has added
# the new keys; callers that still pass a bare build_market_analysis()
# dict keep getting the old news_risk line (no public key removed).
# The standalone "🗣 Настроение новостей" block (news_sentiment) has been
# removed entirely — it duplicated the dedicated "Новости" report.
# ---------------------------------------------------------------------------

def test_core_report_renders_new_calendar_block_when_present():
    ma = _base_ma(
        calendar_impact={"events": [{
            "title": "Core PCE Price Index m/m", "country": "США", "currency": "USD",
            "time_utc": "2026-10-28T17:30:00+00:00", "time_local": "22:30", "date_local": "28.10",
            "forecast": "0.3%", "previous": "0.3%", "actual": "0.4%", "released": True,
            "verdict_emoji": "🔴", "verdict_text": "выше прогноза", "available": True,
            "mechanism": "инфляция горячее → ФРС жёстче",
            "surprise": {"diff": 0.1, "unit": "percent", "forecast": 0.3},
            "reaction": {"status": "ok", "windows": [{"hours": 1, "change_pct": -0.4}]},
        }]},
        cot_summary={"report_date": "2026-10-27", "net_position": 100000,
                     "change_net_position": -12000, "direction": "reducing_longs"},
    )
    core = _format_core_report(ma)
    assert "📅 <b>События недели</b>" in core
    assert "Core PCE Price Index m/m" in core
    assert "плохо для золота" in core
    # Без раздельных лонгов/шортов — только факт по нетто, без «сократили лонги».
    assert "чистая позиция крупных спекулянтов снизилась на 12 000" in core
    assert "сократили лонги" not in core
    assert "⚠ <b>Новостной риск</b>" not in core
    assert "Настроение новостей" not in core


def test_core_report_falls_back_to_old_news_risk_without_new_keys():
    ma = _base_ma()  # no calendar_impact key
    core = _format_core_report(ma)
    assert "⚠ <b>Новостной риск</b>" in core
    assert "📅 <b>События недели</b>" not in core


def test_format_market_analysis_with_large_calendar_block_stays_under_telegram_limit():
    """Many events must never push the core message (the part WITHOUT the
    Zones&Scenarios split) over the Telegram 4000-char limit — _truncate()
    must still apply."""
    events = [{
        "title": f"Event number {i} with a fairly long descriptive title",
        "country": "США", "currency": "USD",
        "time_utc": "2026-10-28T17:30:00+00:00", "time_local": "22:30", "date_local": "28.10",
        "forecast": "0.3%", "previous": "0.3%", "actual": "0.4%", "released": True,
        "verdict_emoji": "🔴", "verdict_text": "выше прогноза", "available": True,
        "mechanism": "инфляция горячее → ФРС жёстче → доллар вверх → золото вниз, подробное объяснение механизма",
        "surprise": {"diff": 0.1, "unit": "percent", "forecast": 0.3},
        "reaction": {"status": "ok", "windows": [{"hours": 1, "change_pct": -0.4}, {"hours": 4, "change_pct": -0.6}]},
    } for i in range(40)]
    ma = _base_ma(calendar_impact={"events": events}, cot_summary=None)
    text = format_market_analysis(ma)
    core_part = text.split("\x00--SPLIT--\x00")[0]
    assert len(core_part) <= 4000
