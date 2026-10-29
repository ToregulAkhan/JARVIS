"""build_market_analysis_async() must coalesce concurrent callers (Telegram
+ web asking at the same moment) into ONE run of the technical engine AND
ONE run of news classification — never two independent collections racing."""
from __future__ import annotations

import asyncio
import time

import pytest

from app import async_helpers


@pytest.fixture(autouse=True)
def _reset_singleflight_state():
    async_helpers._market_analysis_full_pending = None
    yield
    async_helpers._market_analysis_full_pending = None


def test_concurrent_calls_run_the_technical_engine_and_classification_once(db_session, monkeypatch):
    build_calls = []

    def fake_build_market_analysis():
        build_calls.append(1)
        time.sleep(0.05)  # simulate real work, giving the second caller time to arrive
        return {"asset": "XAUUSD", "ai_summary": "x", "_charts_data": {"m15_df": None, "h1_df": None}}

    calendar_calls = []

    def fake_calendar_block(db, m15, h1, now):
        calendar_calls.append(1)
        return {"events": []}

    sentiment_calls = []

    async def fake_sentiment_block(db, now=None):
        sentiment_calls.append(1)
        return {"overall_emoji": "⚪", "overall_text": "x", "counts": {"UP": 0, "DOWN": 0, "NEUTRAL": 0},
                "top_news": [], "last_news_time": None, "partial": False}

    cot_calls = []

    def fake_cot_summary(db):
        cot_calls.append(1)
        return None

    import app.market_analysis as ma_module
    monkeypatch.setattr(ma_module, "build_market_analysis", fake_build_market_analysis)
    monkeypatch.setattr(ma_module, "build_calendar_impact_block", fake_calendar_block)
    monkeypatch.setattr(async_helpers, "build_news_sentiment_block", fake_sentiment_block)
    import app.cot_service as cot_module
    monkeypatch.setattr(cot_module, "latest_cot_summary", fake_cot_summary)

    async def run_two_concurrent():
        return await asyncio.gather(
            async_helpers.build_market_analysis_async(db_session),
            async_helpers.build_market_analysis_async(db_session),
        )

    result_a, result_b = asyncio.run(run_two_concurrent())

    assert len(build_calls) == 1
    assert len(calendar_calls) == 1
    assert len(sentiment_calls) == 1
    assert len(cot_calls) == 1
    assert result_a is result_b
