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
