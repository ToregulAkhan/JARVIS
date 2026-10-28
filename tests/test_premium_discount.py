"""Tests for the current impulse-range API, without removed stateful zone helpers."""
import pandas as pd
import pytest
from app import market_analysis as ma


@pytest.mark.parametrize("price,zone,percent", [
    (2400, "equilibrium", 50), (2380, "discount", 0), (2420, "premium", 100),
    (2430, "premium", 125), (2370, "discount", -25),
    (2392, "discount", 30), (2408, "premium", 70),
    (2398, "discount", 45), (2402, "premium", 55),
    (2399, "equilibrium", 47.5), (2401, "equilibrium", 52.5),
])
def test_zone(price, zone, percent):
    result = ma.get_premium_discount_zone(2420, 2380, price)
    assert result["zone"] == zone
    assert result["percent"] == pytest.approx(percent)


@pytest.mark.parametrize("high,low,price", [(2400,2400,2400), (2380,2420,2400), (float("inf"),2380,2400), (2420,2380,float("nan"))])
def test_invalid_range(high, low, price):
    result = ma.get_premium_discount_zone(high, low, price)
    assert result == {"zone": "equilibrium", "percent": None, "invalid_range": True}


@pytest.mark.parametrize("price,label", [(2400,"Equilibrium"),(2380,"Discount Zone"),(2420,"Premium Zone")])
def test_build_uses_impulse_zone(monkeypatch, price, label):
    frame = pd.DataFrame({"Open":[2400.]*60,"High":[2420.]*60,"Low":[2380.]*60,"Close":[float(price)]*60})
    monkeypatch.setattr(ma, "_download_ohlc", lambda *a, **k: (frame, "test"))
    monkeypatch.setattr(ma, "_find_impulse_leg_range", lambda *a, **k: (2420,2380))
    monkeypatch.setattr(ma, "_news_risk_block", lambda: "")
    payloads = []
    def summarize(data, fallback):
        payloads.append(data)
        return fallback
    monkeypatch.setattr(ma, "_ai_summarize", summarize)
    result = ma.build_market_analysis()
    assert result["premium_discount"] == label
    # The AI payload carries the Russian translation (same one Telegram
    # shows), not the internal English label — see _PREMIUM_DISCOUNT_RU.
    assert payloads[0]["premium_discount"] == ma._PREMIUM_DISCOUNT_RU[label]
    assert result["asset"] == "XAUUSD"
