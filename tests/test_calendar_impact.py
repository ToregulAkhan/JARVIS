"""Tests for app/calendar_impact.py: verdicts are code-only, never AI."""
import pytest

from app.calendar_impact import (
    classify_event, parse_value, compute_surprise, pre_release_hint, verdict_for_event, event_star_level,
    is_gdp_price_index_variant, expectation_for_event, expectation_lines,
    EXPECTATION_PREFIX, INDEX_EPS_POINTS,
)


@pytest.mark.parametrize("title,expected", [
    ("Advance GDP Price Index q/q", True),
    ("GDP Deflator q/q", True),
    ("Advance GDP q/q", False),
    ("GDP q/q", False),
    ("Core PCE Price Index m/m", False),  # has "price index" but no "gdp" -> not the GDP ambiguity
])
def test_is_gdp_price_index_variant(title, expected):
    assert is_gdp_price_index_variant(title) is expected


# --- event_star_level: our own tiering, independent of ForexFactory's High/Medium ---

@pytest.mark.parametrize("title,expected_stars", [
    ("Federal Funds Rate", 3),
    ("FOMC Statement", 3),
    ("FOMC Press Conference", 3),
    ("CPI m/m", 3),
    ("Core CPI m/m", 3),
    ("Non-Farm Payrolls", 3),
    ("Unemployment Rate", 3),
    ("Average Hourly Earnings m/m", 3),
    ("Core PCE Price Index m/m", 3),
    ("PCE Price Index m/m", 3),
    ("PPI m/m", 2),
    ("Advance GDP q/q", 2),
    ("Advance GDP Price Index q/q", 1),  # the deflator, not growth — not in our ⭐⭐⭐/⭐⭐ list
    ("GDP Deflator q/q", 1),
    ("Retail Sales m/m", 2),
    ("ISM Manufacturing PMI", 2),
    ("ISM Services PMI", 2),
    ("JOLTS Job Openings", 2),
    ("Fed Chair Powell Speaks", 1),  # dropped from ⭐⭐ — not in the narrowed list
    ("Initial Jobless Claims", 1),
    ("ADP Employment Change", 1),
    ("Consumer Confidence", 1),
    ("Durable Goods Orders m/m", 1),
    ("Some Totally Unknown Indicator", 1),
])
def test_event_star_level(title, expected_stars):
    assert event_star_level(title) == expected_stars


# --- parse_value: %, K, M, B, negative, empty ---

@pytest.mark.parametrize("raw,expected", [
    ("0.4%", (0.4, "percent")),
    ("-0.1%", (-0.1, "percent")),
    ("275K", (275_000.0, "count")),
    ("-50K", (-50_000.0, "count")),
    ("1.2M", (1_200_000.0, "count")),
    ("3B", (3_000_000_000.0, "count")),
    ("42", (42.0, "count")),
    ("-3.5", (-3.5, "count")),
])
def test_parse_value(raw, expected):
    assert parse_value(raw) == expected


@pytest.mark.parametrize("raw", [None, "", "   ", "n/a"])
def test_parse_value_empty_is_none(raw):
    assert parse_value(raw) is None


def test_compute_surprise_missing_actual_or_forecast_is_none():
    assert compute_surprise(None, "0.3%") is None
    assert compute_surprise("0.4%", "") is None


def test_compute_surprise_percent_in_line_threshold():
    # 0.35 - 0.3 = 0.05pp < 0.1pp -> in_line
    s = compute_surprise("0.35%", "0.3%")
    assert s["in_line"] is True
    s2 = compute_surprise("0.5%", "0.3%")
    assert s2["in_line"] is False
    assert s2["direction"] == "above"


def test_compute_surprise_absolute_5_percent_threshold():
    # 262.5K vs 250K forecast = +5% exactly -> NOT in_line (strict <)
    s = compute_surprise("262.5K", "250K")
    assert s["in_line"] is False
    s2 = compute_surprise("260K", "250K")  # +4% -> in_line
    assert s2["in_line"] is True


def test_verdict_and_expectation_share_one_relative_threshold():
    from app.calendar_impact import RELATIVE_EPS, VERDICT_EPS_RELATIVE, EXPECTATION_EPS_RELATIVE
    assert RELATIVE_EPS == 0.05
    assert VERDICT_EPS_RELATIVE == EXPECTATION_EPS_RELATIVE == RELATIVE_EPS


def test_verdict_jolts_report_0411_above_forecast_is_bad_for_gold():
    # Live report 04.11: JOLTS 7.523M vs forecast 7.15M (+5.2%) — beyond the
    # 5% band, so NOT "в рамках ожиданий": more openings -> 🔴 for gold.
    v = verdict_for_event("JOLTS Job Openings", "7.523M", "7.15M", "7.23M")
    assert v["emoji"] == "🔴"
    assert v["text"] == "выше прогноза"
    assert v["surprise"]["in_line"] is False


def test_expectation_and_verdict_agree_on_same_relative_gap():
    # The same +5.2% gap must not be "≈" in one line and a surprise in the other.
    e = expectation_for_event("JOLTS Job Openings", "7.523M", "7.15M")
    assert e["emoji"] == "🔴"
    assert "≈" not in e["text"]
    # +4% gap: flat in both.
    assert expectation_for_event("JOLTS Job Openings", "7.436M", "7.15M")["emoji"] == "⚪"
    assert verdict_for_event("JOLTS Job Openings", "7.436M", "7.15M", "7.0M")["emoji"] == "⚪"

    # %-values (0.1 п.п.) and PMI (0.5 pts) keep their own rules.
    assert verdict_for_event("CPI m/m", "0.39%", "0.3%", "0.2%")["emoji"] == "⚪"
    assert verdict_for_event("ISM Manufacturing PMI", "54.9", "54.5", "54.0")["emoji"] == "⚪"


# --- classify_event ---

@pytest.mark.parametrize("title,expected", [
    ("Core CPI m/m", "higher_bad"),
    ("CPI m/m", "higher_bad"),
    ("Core PCE Price Index m/m", "higher_bad"),
    ("Non-Farm Payrolls", "higher_bad"),
    ("Initial Jobless Claims", "higher_good"),
    ("Unemployment Rate", "higher_good"),
    ("Advance GDP q/q", "higher_bad"),
    ("ISM Manufacturing PMI", "higher_bad"),
    ("Federal Funds Rate", "rate_decision"),
    ("FOMC Statement", "tone_dependent"),
    ("FOMC Press Conference", "tone_dependent"),
    ("Some Totally Unknown Indicator", "unknown"),
])
def test_classify_event(title, expected):
    assert classify_event(title) == expected


def test_pre_release_hint_text_per_polarity():
    # Shortened: the hint now follows the "📌 Ожидание по прогнозу" line.
    assert pre_release_hint("higher_bad") == "факт > прогноза → 🔴, < → 🟢"
    assert pre_release_hint("higher_good") == "факт > прогноза → 🟢, < → 🔴"
    assert "ставки" in pre_release_hint("rate_decision")
    assert pre_release_hint("tone_dependent") == "⚪ зависит от тона"
    assert pre_release_hint("unknown") is None


def test_pre_release_hint_rate_decision_defaults_to_fed_polarity():
    assert pre_release_hint("rate_decision") == "повышение ставки → 🔴, снижение → 🟢, без изменений → ⚪"
    assert pre_release_hint("rate_decision", "USD") == "повышение ставки → 🔴, снижение → 🟢, без изменений → ⚪"


def test_pre_release_hint_rate_decision_inverted_for_non_fed_currency():
    """Caught live: BOJ Policy Rate (not yet released) was showing the
    Fed's own hike=🔴 wording — before verdict_for_event() got the
    currency-aware fix, pre_release_hint() never did."""
    assert pre_release_hint("rate_decision", "JPY") == "повышение ставки → 🟢, снижение → 🔴, без изменений → ⚪"
    assert pre_release_hint("rate_decision", "EUR") == "повышение ставки → 🟢, снижение → 🔴, без изменений → ⚪"
    assert pre_release_hint("rate_decision", "CNY") == "повышение ставки → 🟢, снижение → 🔴, без изменений → ⚪"


# --- verdict_for_event: выше / ниже / в рамках / неизвестное ---

def test_verdict_higher_bad_above_forecast_is_red():
    v = verdict_for_event("Core PCE Price Index m/m", "0.4%", "0.3%", "0.3%")
    assert v["emoji"] == "🔴"
    assert v["available"] is True
    assert "ФРС" in v["mechanism"]


def test_verdict_higher_bad_below_forecast_is_green():
    v = verdict_for_event("CPI m/m", "0.1%", "0.3%", "0.2%")
    assert v["emoji"] == "🟢"


def test_verdict_higher_good_inverts_direction():
    # Unemployment Rate: higher is GOOD for gold (risk-off), lower is bad.
    v_up = verdict_for_event("Unemployment Rate", "4.5%", "4.1%", "4.1%")
    assert v_up["emoji"] == "🟢"
    v_down = verdict_for_event("Unemployment Rate", "3.8%", "4.1%", "4.1%")
    assert v_down["emoji"] == "🔴"


def test_verdict_in_line_is_neutral():
    v = verdict_for_event("CPI m/m", "0.31%", "0.3%", "0.2%")
    assert v["emoji"] == "⚪"
    assert v["text"] == "в рамках ожиданий"


def test_verdict_unknown_event_is_neutral_and_says_so():
    v = verdict_for_event("Some Totally Unknown Indicator", "5", "4", "4")
    assert v["emoji"] == "⚪"
    assert v["text"] == "влияние неоднозначно"
    assert v["mechanism"] is None


def test_verdict_actual_not_yet_available():
    v = verdict_for_event("CPI m/m", "", "0.3%", "0.2%")
    assert v["available"] is False
    assert v["text"] == "факт ещё не доступен"
    assert v["emoji"] == "⚪"


def test_verdict_rate_decision_hike_cut_and_unchanged():
    hike = verdict_for_event("Federal Funds Rate", "4.75%", "4.50%", "4.50%")
    assert hike["emoji"] == "🔴"
    cut = verdict_for_event("Federal Funds Rate", "4.25%", "4.50%", "4.50%")
    assert cut["emoji"] == "🟢"
    unchanged = verdict_for_event("Federal Funds Rate", "4.50%", "4.50%", "4.50%")
    assert unchanged["emoji"] == "⚪"


@pytest.mark.parametrize("title,currency", [
    ("Main Refinancing Rate", "EUR"),
    ("Deposit Facility Rate", "EUR"),
    ("BOJ Policy Rate", "JPY"),
    ("Loan Prime Rate", "CNY"),
])
def test_verdict_non_fed_rate_decision_polarity_is_inverted(title, currency):
    """A cut by a FOREIGN central bank weakens ITS currency -> dollar
    strengthens -> bad for gold (🔴) -- the OPPOSITE of a Fed cut (🟢)."""
    hike = verdict_for_event(title, "2.75%", "2.50%", "2.50%", currency)
    assert hike["emoji"] == "🟢", f"{title}: hike should be good for gold (foreign currency strengthens)"
    cut = verdict_for_event(title, "2.25%", "2.50%", "2.50%", currency)
    assert cut["emoji"] == "🔴", f"{title}: cut should be bad for gold (foreign currency weakens)"
    unchanged = verdict_for_event(title, "2.50%", "2.50%", "2.50%", currency)
    assert unchanged["emoji"] == "⚪"


def test_verdict_fed_rate_decision_defaults_to_usd_polarity_without_currency_arg():
    """Backward compatibility: callers that don't pass `currency` keep the
    original Fed-style polarity (hike = bad for gold)."""
    hike = verdict_for_event("Federal Funds Rate", "4.75%", "4.50%", "4.50%")
    assert hike["emoji"] == "🔴"


@pytest.mark.parametrize("title", [
    "Main Refinancing Rate", "Deposit Facility Rate", "BOJ Policy Rate", "Loan Prime Rate",
    "Overnight Rate", "Official Cash Rate", "Cash Rate",
])
def test_non_fed_rate_titles_are_classified_as_rate_decision(title):
    assert classify_event(title) == "rate_decision"


@pytest.mark.parametrize("title", [
    "ECB Press Conference", "Monetary Policy Statement", "BOJ Press Conference", "Monetary Policy Report",
])
def test_non_fed_central_bank_statements_are_tone_dependent(title):
    assert classify_event(title) == "tone_dependent"
    v = verdict_for_event(title, "", "", "")
    assert v["emoji"] == "⚪"
    assert v["text"] == "зависит от тона"
    assert v["available"] is True


def test_fomc_press_conference_still_matches_its_own_specific_rule_first():
    """The generic "press conference" tone_dependent rule must not shadow
    the more specific FOMC rule it sits after in the keyword table."""
    assert classify_event("FOMC Press Conference") == "tone_dependent"


# --- mechanism text differs by event category (item 6) ---

@pytest.mark.parametrize("title", ["CPI m/m", "Core CPI m/m", "Core PCE Price Index m/m", "PPI m/m", "Average Hourly Earnings m/m"])
def test_mechanism_inflation_category_hot(title):
    v = verdict_for_event(title, "0.5%", "0.3%", "0.3%")
    assert "инфляция горячее" in v["mechanism"]


@pytest.mark.parametrize("title", ["CPI m/m", "PPI m/m"])
def test_mechanism_inflation_category_cold(title):
    v = verdict_for_event(title, "0.1%", "0.3%", "0.3%")
    assert "инфляция холоднее" in v["mechanism"]


@pytest.mark.parametrize("title", ["Non-Farm Payrolls", "Advance GDP q/q", "ISM Manufacturing PMI", "Retail Sales m/m"])
def test_mechanism_growth_category_hot(title):
    v = verdict_for_event(title, "5%", "3%", "3%")
    assert "экономика сильнее" in v["mechanism"]


@pytest.mark.parametrize("title", ["Non-Farm Payrolls", "Advance GDP q/q", "ISM Manufacturing PMI", "Retail Sales m/m"])
def test_mechanism_growth_category_cold(title):
    v = verdict_for_event(title, "1%", "3%", "3%")
    assert "экономика слабее" in v["mechanism"]


@pytest.mark.parametrize("title", ["Initial Jobless Claims", "Unemployment Rate"])
def test_mechanism_labor_category_weak_is_good_for_gold(title):
    """higher_good polarity: actual ABOVE forecast means the labor market
    is weaker than expected (good for gold)."""
    v = verdict_for_event(title, "5%", "3%", "3%")
    assert "рынок труда слабее" in v["mechanism"]
    assert v["emoji"] == "🟢"


@pytest.mark.parametrize("title", ["Initial Jobless Claims", "Unemployment Rate"])
def test_mechanism_labor_category_strong_is_bad_for_gold(title):
    v = verdict_for_event(title, "1%", "3%", "3%")
    assert "рынок труда крепче" in v["mechanism"]
    assert v["emoji"] == "🔴"


def test_mechanism_falls_back_to_generic_for_unlisted_higher_bad_event():
    """Consumer Confidence is higher_bad but not inflation or growth —
    must keep the generic fallback wording, not crash or mislabel."""
    v = verdict_for_event("Consumer Confidence", "110", "100", "100")
    assert "инфляция горячее" not in v["mechanism"]
    assert "экономика сильнее" not in v["mechanism"]
    assert "ФРС жёстче" in v["mechanism"]


def test_verdict_tone_dependent_event():
    v = verdict_for_event("FOMC Statement", "", "", "")
    assert v["emoji"] == "⚪"
    assert v["text"] == "зависит от тона"
    assert v["available"] is True


# --- expectation_for_event: прогноз против пред. (до выхода данных) ---

def test_expectation_acceleration_is_pressure_on_gold():
    e = expectation_for_event("CPI m/m", "0.3%", "0.1%")
    assert e["emoji"] == "🔴"
    assert e["text"] == "прогноз 0.3% против пред. 0.1%, ускорение → давление на золото 🔴"


def test_expectation_deceleration_is_support_for_gold():
    e = expectation_for_event("CPI m/m", "0.1%", "0.3%")
    assert e["emoji"] == "🟢"
    assert e["text"] == "прогноз 0.1% против пред. 0.3%, замедление → поддержка золоту 🟢"


def test_expectation_flat_within_percent_threshold():
    e = expectation_for_event("Core PCE Price Index m/m", "0.25%", "0.2%")
    assert e["emoji"] == "⚪"
    assert "≈" in e["text"] and "без явного смещения" in e["text"]
    # exactly 0.1 п.п. is already a change (float-noise safe: 0.3 - 0.2)
    assert expectation_for_event("CPI m/m", "0.3%", "0.2%")["emoji"] == "🔴"


def test_expectation_unemployment_is_inverted():
    up = expectation_for_event("Unemployment Rate", "4.3%", "4.1%")
    assert up["emoji"] == "🟢"
    assert up["text"] == "прогноз 4.3% против пред. 4.1%, рост → поддержка золоту 🟢"
    down = expectation_for_event("Unemployment Rate", "3.9%", "4.1%")
    assert down["emoji"] == "🔴"
    assert "снижение → давление на золото 🔴" in down["text"]


def test_expectation_jobless_claims_is_inverted_with_relative_threshold():
    assert expectation_for_event("Initial Jobless Claims", "250K", "220K")["emoji"] == "🟢"
    assert expectation_for_event("Initial Jobless Claims", "225K", "220K")["emoji"] == "⚪"  # +2.3% < 5%


def test_expectation_pmi_uses_absolute_points():
    assert INDEX_EPS_POINTS == 0.5
    assert expectation_for_event("ISM Manufacturing PMI", "49.3", "49.0")["emoji"] == "⚪"
    assert expectation_for_event("ISM Manufacturing PMI", "49.5", "49.0")["emoji"] == "🔴"
    assert expectation_for_event("ISM Services PMI", "51.0", "52.0")["emoji"] == "🟢"


def test_expectation_rate_decision_fed_and_non_usd():
    assert "ожидается повышение ставки → давление на золото 🔴" in \
        expectation_for_event("Federal Funds Rate", "4.75%", "4.50%")["text"]
    assert expectation_for_event("Main Refinancing Rate", "2.75%", "2.50%", "EUR")["emoji"] == "🟢"


@pytest.mark.parametrize("forecast,previous", [("", "0.2%"), ("0.3%", ""), (None, None), ("n/a", "0.2%")])
def test_expectation_missing_forecast_or_previous_gives_nothing(forecast, previous):
    assert expectation_for_event("CPI m/m", forecast, previous) is None
    assert expectation_lines([{"event": "CPI m/m", "forecast": forecast, "previous": previous}]) == []


def test_expectation_none_for_tone_dependent_and_unknown():
    assert expectation_for_event("FOMC Statement", "1", "2") is None
    assert expectation_for_event("Some Totally Unknown Indicator", "5", "4") is None


def test_expectation_lines_single_event_has_no_label():
    lines = expectation_lines([{"event": "CPI m/m", "forecast": "0.3%", "previous": "0.1%"}])
    assert lines == [f"{EXPECTATION_PREFIX}: прогноз 0.3% против пред. 0.1%, ускорение → давление на золото 🔴"]


def test_expectation_lines_composite_event_per_indicator():
    members = [
        {"event": "Average Hourly Earnings m/m", "forecast": "0.4%", "previous": "0.2%"},
        {"event": "Unemployment Rate", "forecast": "4.3%", "previous": "4.1%"},
    ]
    lines = expectation_lines(members)
    assert len(lines) == 2
    assert lines[0].startswith(f"{EXPECTATION_PREFIX} (Average Hourly Earnings m/m): ")
    assert lines[0].endswith("ускорение → давление на золото 🔴")
    assert lines[1].startswith(f"{EXPECTATION_PREFIX} (Unemployment Rate): ")
    assert lines[1].endswith("рост → поддержка золоту 🟢")


def test_expectation_lines_composite_event_only_member_with_data():
    members = [
        {"event": "Average Hourly Earnings m/m", "forecast": "0.4%", "previous": ""},
        {"event": "Unemployment Rate", "forecast": "4.3%", "previous": "4.1%"},
    ]
    lines = expectation_lines(members)
    assert len(lines) == 1
    assert "(Unemployment Rate)" in lines[0]


# --- Проблема 2: PMI сравнивается в абсолютных пунктах ---

def test_verdict_ism_pmi_one_point_above_is_red():
    v = verdict_for_event("ISM Manufacturing PMI", "55.5", "54.5", "52.0")
    assert v["emoji"] == "🔴"
    assert v["text"] == "выше прогноза"


def test_verdict_ism_pmi_within_half_point_is_in_line():
    v = verdict_for_event("ISM Services PMI", "54.8", "54.5", "52.0")
    assert v["emoji"] == "⚪"
    assert v["text"] == "в рамках ожиданий"


def test_verdict_non_index_absolute_rule_unchanged():
    # 260K vs 250K is +4% — still in line under the 5% relative rule.
    assert verdict_for_event("Non-Farm Payrolls", "260K", "250K", "200K")["emoji"] == "⚪"
    # %-values keep the 0.1 п.п. rule.
    assert verdict_for_event("CPI m/m", "0.35%", "0.3%", "0.2%")["emoji"] == "⚪"
