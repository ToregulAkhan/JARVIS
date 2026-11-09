"""CALENDAR_ACTUALS_ENABLED=False (opt-in; the default is True = facts as before): no fact extraction (regex/AI),
no price reaction for released events, no AI spent on the calendar at all.
RSS collection and the calendar archive keep working."""
from __future__ import annotations

import asyncio
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import Mock

import numpy as np
import pandas as pd
import pytest

import app.calendar_engine as ce
import app.market_analysis as ma
from app import ai_analyzer, async_helpers, background_jobs, calendar_actuals
from app.config import settings

ROOT = Path(__file__).resolve().parents[1]
NOW = datetime.now(timezone.utc).replace(second=0, microsecond=0)


def _boom(name):
    return Mock(side_effect=AssertionError(f"{name} must not be called when CALENDAR_ACTUALS_ENABLED=False"))


def _feed():
    released = NOW - timedelta(hours=2)
    upcoming = NOW + timedelta(hours=20)
    return [
        {"title": "Core CPI m/m", "country": "USD", "date": released.isoformat(), "impact": "High",
         "forecast": "0.3%", "previous": "0.2%", "actual": ""},
        {"title": "Non-Farm Employment Change", "country": "USD", "date": upcoming.isoformat(), "impact": "High",
         "forecast": "63K", "previous": "29K", "actual": ""},
    ]


def _m15():
    idx = pd.date_range(NOW - timedelta(hours=8), periods=40, freq="15min", tz="UTC")
    close = np.linspace(2600.0, 2590.0, 40)
    return pd.DataFrame({"Open": close, "High": close + 1, "Low": close - 1, "Close": close}, index=idx)


@pytest.fixture
def actuals_off(monkeypatch):
    monkeypatch.setattr(settings, "CALENDAR_ACTUALS_ENABLED", False)
    monkeypatch.setattr(ce, "_fetch_calendar_raw", lambda *a, **k: _feed())  # ForexFactory network
    mocks = {
        "measure_reaction": _boom("measure_reaction"),
        "extract": _boom("extract_actual_from_news"),
        "ai_extract": _boom("ai_extract_actual"),
        "ai": _boom("OpenRouter _call_completion"),
        "fill": _boom("fill_pending_week_actuals"),
    }
    monkeypatch.setattr(ma, "measure_reaction", mocks["measure_reaction"])
    monkeypatch.setattr(calendar_actuals, "extract_actual_from_news", mocks["extract"])
    monkeypatch.setattr(calendar_actuals, "ai_extract_actual", mocks["ai_extract"])
    monkeypatch.setattr(ai_analyzer, "_call_completion", mocks["ai"])
    monkeypatch.setattr(calendar_actuals, "fill_pending_week_actuals", mocks["fill"])
    return mocks


def test_setting_declared_default_true():
    from app.config import Settings
    assert isinstance(Settings.CALENDAR_ACTUALS_ENABLED, bool)
    src = (ROOT / "app" / "config.py").read_text(encoding="utf-8")
    assert 'os.getenv("CALENDAR_ACTUALS_ENABLED", "true")' in src
    assert "CALENDAR_ACTUALS_ENABLED=true" in (ROOT / ".env.example").read_text(encoding="utf-8")
    assert "CALENDAR_ACTUALS_ENABLED" in (ROOT / "README.md").read_text(encoding="utf-8")


def test_block_build_measures_no_reaction(actuals_off, monkeypatch):
    # Even with a fact already archived, no reaction is measured.
    monkeypatch.setattr(ce, "_fetch_calendar_raw", lambda *a, **k: [{**_feed()[0], "actual": "0.4%"}, _feed()[1]])
    block = ma.build_calendar_impact_block(db=None, m15_frame=_m15(), h1_frame=None, now_utc=NOW)
    assert block["events"]
    for mock in actuals_off.values():
        mock.assert_not_called()
    assert all(e.get("reaction") is None for e in block["events"])


def test_block_build_with_switch_on_still_measures(monkeypatch):
    monkeypatch.setattr(settings, "CALENDAR_ACTUALS_ENABLED", True)
    monkeypatch.setattr(ce, "_fetch_calendar_raw", lambda *a, **k: [{**_feed()[0], "actual": "0.4%"}])
    spy = Mock(wraps=ma.measure_reaction)
    monkeypatch.setattr(ma, "measure_reaction", spy)
    ma.build_calendar_impact_block(db=None, m15_frame=_m15(), h1_frame=None, now_utc=NOW)
    assert spy.called


def test_full_market_analysis_spends_nothing_on_calendar(actuals_off, db_session, monkeypatch):
    from app.models import News
    db_session.add(News(title="US Core CPI m/m comes in hot at +0.5% vs +0.3% expected",
                        source="FXStreet", link="https://example.com/cpi",
                        published_at=(NOW - timedelta(hours=1)).replace(tzinfo=None)))
    db_session.commit()
    async_helpers._market_analysis_full_pending = None
    monkeypatch.setattr(ma, "build_market_analysis",
                        lambda: {"asset": "XAUUSD", "ai_summary": "x", "_charts_data": {"m15_df": _m15(), "h1_df": None}})

    async def no_rss(db):
        return None

    monkeypatch.setattr(async_helpers, "_maybe_refresh_rss", no_rss)            # RSS network
    import app.cot_service as cot
    monkeypatch.setattr(cot, "latest_cot_summary", lambda db: None)

    result = asyncio.run(async_helpers.build_market_analysis_async(db_session))
    async_helpers._market_analysis_full_pending = None

    assert result["calendar_impact"]["events"]
    for mock in actuals_off.values():
        mock.assert_not_called()
    assert not any(e.get("crowd_sentiment") for e in result["calendar_impact"]["events"])


def test_background_job_collects_rss_but_does_not_fill(actuals_off, db_session, monkeypatch):
    @contextmanager
    def session():
        yield db_session

    fetched = []
    monkeypatch.setattr(background_jobs, "db_session", session)
    monkeypatch.setattr(background_jobs, "fetch_all_feeds", lambda db: fetched.append(1) or [])
    background_jobs._fetch_rss_and_fill_actuals_job()
    assert fetched == [1]
    actuals_off["fill"].assert_not_called()
