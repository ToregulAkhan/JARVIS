"""build_market_analysis_async() must coalesce concurrent callers (Telegram
+ web asking at the same moment) into ONE run of the technical engine AND
ONE run of each enrichment step — never two independent collections racing."""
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

    crowd_calls = []

    async def fake_crowd_sentiment(db, calendar_block, now):
        crowd_calls.append(1)

    actuals_calls = []

    async def fake_fill_actuals(db, calendar_block, m15, h1, now):
        actuals_calls.append(1)

    cot_calls = []

    def fake_cot_summary(db):
        cot_calls.append(1)
        return None

    async def fake_refresh_rss(db):
        return None

    import app.market_analysis as ma_module
    monkeypatch.setattr(ma_module, "build_market_analysis", fake_build_market_analysis)
    monkeypatch.setattr(ma_module, "build_calendar_impact_block", fake_calendar_block)
    monkeypatch.setattr(async_helpers, "_build_crowd_sentiment_for_upcoming_events", fake_crowd_sentiment)
    monkeypatch.setattr(async_helpers, "_fill_calendar_actuals_from_news", fake_fill_actuals)
    monkeypatch.setattr(async_helpers, "_maybe_refresh_rss", fake_refresh_rss)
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
    assert len(crowd_calls) == 1
    assert len(actuals_calls) == 1
    assert len(cot_calls) == 1
    assert result_a is result_b
