import pytest
from app.market_analysis import _build_verdict


def test_verdict_conditions_favorable():
    """Test case: 3/4 bullish, confluence matches, no divergence, no momentum/zone contradiction."""
    verdict_label, reason = _build_verdict(
        agree_count=3,
        overall_bias="bullish",
        confluence_text="Bullish OB + Bullish FVG near 2410",
        divergence_text=None,
        premium_discount="Equilibrium",
        momentum_label="Bullish Momentum",
    )
    assert verdict_label == "✅ Conditions Favorable"
    assert "3/4" in reason
    assert "бычьим смещением" in reason


def test_verdict_favorable_bias_wait_for_confirmation():
    """Test case: 3/4 bullish, confluence matches, but price in Premium Zone + Bearish momentum.
    Expected: ⚠️ Favorable Bias, Wait for Confirmation (not ✅ Conditions Favorable).
    """
    verdict_label, reason = _build_verdict(
        agree_count=3,
        overall_bias="bullish",
        confluence_text="Bullish OB + Bullish FVG near 2410",
        divergence_text=None,
        premium_discount="Premium Zone",
        momentum_label="Strong Bearish Momentum",
    )
    assert verdict_label == "⚠️ Favorable Bias, Wait for Confirmation"
    assert "дождитесь" in reason.lower()


def test_verdict_favorable_bias_wait_reason_has_no_english_leftovers():
    """Caught live: the reason string embedded the raw English
    premium_discount/momentum_label values ("цена в Discount Zone при
    моментуме «Strong Bearish»") even though the rest of the sentence is
    Russian. Must use the translated dicts instead."""
    _, reason = _build_verdict(
        agree_count=3,
        overall_bias="bullish",
        confluence_text="Bullish OB + Bullish FVG near 2410",
        divergence_text=None,
        premium_discount="Premium Zone",
        momentum_label="Strong Bearish",
    )
    assert "Premium Zone" not in reason
    assert "Strong Bearish" not in reason
    assert "премиум" in reason
    assert "медвежий (сильный)" in reason


def test_verdict_bearish_wait_premium():
    """Test case: 3/4 bearish, confluence matches, but price in Discount Zone (wrong for bearish).
    Expected: Wait (contradiction between bearish bias and discount zone).
    """
    verdict_label, reason = _build_verdict(
        agree_count=3,
        overall_bias="bearish",
        confluence_text="Bearish OB + Bearish FVG near 2390",
        divergence_text=None,
        premium_discount="Discount Zone",
        momentum_label="Bullish Momentum",  # contradicts bearish
    )
    assert verdict_label == "⚠️ Favorable Bias, Wait for Confirmation"


# ---------------------------------------------------------------------------
# verdict_reason only names what actually contradicts the bias — zone-only,
# momentum-only, both, for bullish and bearish bias.
# ---------------------------------------------------------------------------


def test_verdict_reason_bearish_discount_zone_only_no_momentum_mention():
    """Bearish bias + Discount Zone, momentum agrees (Bearish) -> only the
    zone contradiction is named, momentum is never mentioned."""
    _, reason = _build_verdict(
        agree_count=3,
        overall_bias="bearish",
        confluence_text="Bearish OB + Bearish FVG near 2390",
        divergence_text=None,
        premium_discount="Discount Zone",
        momentum_label="Strong Bearish",
    )
    assert "цена в дисконте — невыгодное место для продаж, дождитесь отката вверх/подтверждения" in reason
    assert "моментум" not in reason


def test_verdict_reason_bullish_premium_zone_only_no_momentum_mention():
    """Bullish bias + Premium Zone, momentum agrees (Bullish) -> only the
    zone contradiction is named, momentum is never mentioned."""
    _, reason = _build_verdict(
        agree_count=3,
        overall_bias="bullish",
        confluence_text="Bullish OB + Bullish FVG near 2410",
        divergence_text=None,
        premium_discount="Premium Zone",
        momentum_label="Strong Bullish",
    )
    assert "цена в премиуме — невыгодное место для покупок, дождитесь отката вниз" in reason
    assert "моментум" not in reason


def test_verdict_reason_bearish_momentum_only_no_zone_mention():
    """Bearish bias, zone is Equilibrium (no zone contradiction), but
    momentum is Bullish (contradicts) -> only momentum is named."""
    _, reason = _build_verdict(
        agree_count=3,
        overall_bias="bearish",
        confluence_text="Bearish OB + Bearish FVG near 2390",
        divergence_text=None,
        premium_discount="Equilibrium",
        momentum_label="Strong Bullish",
    )
    assert "моментум против смещения" in reason
    assert "дисконт" not in reason
    assert "премиум" not in reason


def test_verdict_reason_bullish_momentum_only_no_zone_mention():
    """Bullish bias, zone is Equilibrium, but momentum is Bearish
    (contradicts) -> only momentum is named."""
    _, reason = _build_verdict(
        agree_count=3,
        overall_bias="bullish",
        confluence_text="Bullish OB + Bullish FVG near 2410",
        divergence_text=None,
        premium_discount="Equilibrium",
        momentum_label="Weak Bearish",
    )
    assert "моментум против смещения" in reason
    assert "дисконт" not in reason
    assert "премиум" not in reason


def test_verdict_reason_bearish_both_zone_and_momentum_contradict():
    """Bearish bias, Discount Zone AND Bullish momentum both contradict ->
    both are named in the reason."""
    _, reason = _build_verdict(
        agree_count=3,
        overall_bias="bearish",
        confluence_text="Bearish OB + Bearish FVG near 2390",
        divergence_text=None,
        premium_discount="Discount Zone",
        momentum_label="Strong Bullish",
    )
    assert "цена в дисконте — невыгодное место для продаж" in reason
    assert "моментум против смещения" in reason


def test_verdict_reason_bullish_both_zone_and_momentum_contradict():
    """Bullish bias, Premium Zone AND Bearish momentum both contradict ->
    both are named in the reason."""
    _, reason = _build_verdict(
        agree_count=3,
        overall_bias="bullish",
        confluence_text="Bullish OB + Bullish FVG near 2410",
        divergence_text=None,
        premium_discount="Premium Zone",
        momentum_label="Strong Bearish",
    )
    assert "цена в премиуме — невыгодное место для покупок" in reason
    assert "моментум против смещения" in reason


def test_verdict_divergence_wait():
    """Test case: alignment good, confluence good, but bullish divergence contradicts bearish bias."""
    verdict_label, reason = _build_verdict(
        agree_count=3,
        overall_bias="bearish",
        confluence_text="Bearish OB + Bearish FVG",
        divergence_text="Bullish Divergence detected",
        premium_discount="Equilibrium",
        momentum_label="Neutral",
    )
    assert verdict_label == "⏳ Better to Wait"
    assert "дивергенция" in reason.lower()


def test_verdict_no_confluence_wait():
    """Test case: good alignment but no confluence matching bias."""
    verdict_label, reason = _build_verdict(
        agree_count=3,
        overall_bias="bullish",
        confluence_text="Bearish OB + Bearish FVG near 2400",  # does NOT match bullish
        divergence_text=None,
        premium_discount="Equilibrium",
        momentum_label="Bullish Momentum",
    )
    assert verdict_label == "⏳ Better to Wait"
    assert "confluence" in reason.lower()


def test_verdict_low_alignment_wait():
    """Test case: only 2/4 alignment (below threshold)."""
    verdict_label, reason = _build_verdict(
        agree_count=2,
        overall_bias="bullish",
        confluence_text="Bullish OB + Bullish FVG",
        divergence_text=None,
        premium_discount="Equilibrium",
        momentum_label="Bullish Momentum",
    )
    assert verdict_label == "⏳ Better to Wait"
    assert "недостаточно согласованы" in reason.lower()


def test_verdict_neutral_bias_reason_in_russian():
    """A neutral (tied) overall_bias must still render a Russian reason
    without crashing on bias-label lookup."""
    verdict_label, reason = _build_verdict(
        agree_count=2,
        overall_bias="neutral",
        confluence_text=None,
        divergence_text=None,
        premium_discount="Equilibrium",
        momentum_label="Neutral",
    )
    assert verdict_label == "⏳ Better to Wait"
    assert reason  # non-empty, no crash
