"""app.async_helpers._fill_calendar_actuals_from_news: the orchestration
that fills missing calendar "actual" values from already-fetched RSS
headlines, recomputes the verdict + gold reaction once found, respects the
AI-call budget (6/run) and the overall 10s timeout, and persists into the
EconomicEvent archive."""
from __future__ import annotations

import asyncio
import time
from datetime import datetime, timedelta, timezone
from unittest.mock import Mock

import numpy as np
import pandas as pd
import pytest

from app import async_helpers, calendar_actuals


def _mk_news(db_session, title, hours_ago=1):
    from app.models import News
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    n = News(title=title, source="FXStreet Forex & Commodities News",
              link=f"https://example.com/{title}-{time.monotonic()}",
              published_at=now - timedelta(hours=hours_ago))
    db_session.add(n)
    db_session.flush()
    return n


def _event(title="Core PCE Price Index m/m", currency="USD", country="США",
           forecast="0.3%", previous="0.2%", actual="", released_hours_ago=1):
    now = datetime.now(timezone.utc)
    return {
        "title": title, "country": country, "currency": currency,
        "time_utc": (now - timedelta(hours=released_hours_ago)).isoformat(),
        "time_local": "18:00", "date_local": "28.10",
        "forecast": forecast, "previous": previous, "actual": actual,
        "released": True, "verdict_emoji": None, "verdict_text": "факт ещё не доступен",
        "mechanism": None, "surprise": None, "available": False, "reaction": None,
        "actual_source": None, "actual_source_title": None,
    }


def _m15_frame(now):
    idx = pd.date_range(now - timedelta(hours=6), periods=30, freq="15min", tz="UTC")
    close = np.linspace(2600.0, 2595.0, 30)
    return pd.DataFrame({"Open": close + .1, "High": close + .3, "Low": close - .3, "Close": close}, index=idx)


def test_regex_match_fills_verdict_and_reaction(db_session, monkeypatch):
    now = datetime.now(timezone.utc)
    ev = _event(released_hours_ago=2)
    calendar_block = {"events": [ev]}
    _mk_news(db_session, "US September PCE core inflation +0.5% m/m vs +0.3% expected", hours_ago=2)

    ai_mock = Mock(side_effect=AssertionError("regex found it — AI must not run"))
    monkeypatch.setattr(calendar_actuals, "ai_extract_actual", ai_mock)

    m15 = _m15_frame(now)
    asyncio.run(async_helpers._fill_calendar_actuals_from_news(db_session, calendar_block, m15, None, now))

    assert ev["actual"] == "+0.5%"
    assert ev["actual_source"] == "news_regex"
    assert ev["verdict_emoji"] == "🔴"  # above forecast, higher_bad
    assert ev["available"] is True
    assert ev["reaction"] is not None
    ai_mock.assert_not_called()

    from app.models import EconomicEvent
    row = db_session.query(EconomicEvent).filter_by(currency="USD", title="Core PCE Price Index m/m").first()
    assert row is not None
    assert row.actual == "+0.5%"
    assert row.actual_source == "news_regex"


def test_ai_fallback_used_only_when_regex_finds_nothing(db_session, monkeypatch):
    now = datetime.now(timezone.utc)
    # No period token in the title -> the period guard doesn't apply, so a
    # headline without a parseable "vs X expected" pattern still passes the
    # country/keyword/core filters and reaches the AI fallback.
    ev = _event(title="Initial Jobless Claims", forecast="199K", previous="206K", released_hours_ago=2)
    calendar_block = {"events": [ev]}
    _mk_news(db_session, "US initial jobless claims data comes in higher than expected", hours_ago=2)

    ai_mock = Mock(return_value={"actual": "212K", "source": "news_ai", "source_title": "FXStreet: higher claims"})
    monkeypatch.setattr(calendar_actuals, "ai_extract_actual", ai_mock)

    asyncio.run(async_helpers._fill_calendar_actuals_from_news(db_session, calendar_block, None, None, now))

    ai_mock.assert_called_once()
    assert ev["actual"] == "212K"
    assert ev["actual_source"] == "news_ai"


def test_ai_call_budget_capped_at_6(db_session, monkeypatch):
    now = datetime.now(timezone.utc)
    events = []
    for i in range(8):
        ev = _event(title=f"GDP q/q #{i}", released_hours_ago=2)
        events.append(ev)
        _mk_news(db_session, f"US GDP #{i} data comes in for the quarter, mixed reaction", hours_ago=2)
    calendar_block = {"events": events}

    ai_calls = []

    def fake_ai(event_title, currency, forecast, previous, candidates):
        ai_calls.append(event_title)
        return None  # never resolves -> every event stays pending, exercising the budget cap

    monkeypatch.setattr(calendar_actuals, "ai_extract_actual", fake_ai)

    asyncio.run(async_helpers._fill_calendar_actuals_from_news(db_session, calendar_block, None, None, now))
    assert len(ai_calls) == 6


def test_overall_timeout_leaves_remaining_events_unresolved(db_session, monkeypatch):
    now = datetime.now(timezone.utc)
    events = [_event(title=f"GDP q/q #{i}", released_hours_ago=2) for i in range(5)]
    calendar_block = {"events": events}
    for i in range(5):
        _mk_news(db_session, f"US GDP #{i} grows 3.4% vs 3.2% estimate for the quarter", hours_ago=2)

    monkeypatch.setattr(async_helpers, "_CALENDAR_ACTUALS_TIMEOUT_SECONDS", 0.05)

    def slow_extract(*args, **kwargs):
        time.sleep(0.03)
        return None

    monkeypatch.setattr(calendar_actuals, "extract_actual_from_news", slow_extract)
    monkeypatch.setattr(calendar_actuals, "ai_extract_actual", lambda *a, **k: None)

    asyncio.run(async_helpers._fill_calendar_actuals_from_news(db_session, calendar_block, None, None, now))
    # Whatever the timeout cut off, nothing crashes and unresolved events simply stay "факт ещё не доступен".
    assert all(ev["available"] is False for ev in events)


def test_no_pending_events_skips_news_query_entirely(db_session, monkeypatch):
    now = datetime.now(timezone.utc)
    calendar_block = {"events": [_event(actual="0.4%")]}  # already has a fact
    extract_mock = Mock(side_effect=AssertionError("must not run — nothing is pending"))
    monkeypatch.setattr(calendar_actuals, "extract_actual_from_news", extract_mock)

    asyncio.run(async_helpers._fill_calendar_actuals_from_news(db_session, calendar_block, None, None, now))
    extract_mock.assert_not_called()


def test_merged_combo_row_persists_and_classifies_by_real_event_title(db_session, monkeypatch):
    """A merged combo row's "title" is a display label ("CPI m/m + Core
    CPI m/m") that must never be used for news-matching/classification or
    persisted as an EconomicEvent title — "event_title" (the real
    ForexFactory title of the combo's main member) is what matters."""
    now = datetime.now(timezone.utc)
    ev = _event(title="CPI m/m + Core CPI m/m", released_hours_ago=2)
    ev["event_title"] = "Core CPI m/m"
    calendar_block = {"events": [ev]}
    _mk_news(db_session, "US Core CPI m/m comes in hot at +0.5% vs +0.3% expected", hours_ago=2)

    asyncio.run(async_helpers._fill_calendar_actuals_from_news(db_session, calendar_block, None, None, now))

    assert ev["actual"] == "+0.5%"
    assert ev["title"] == "CPI m/m + Core CPI m/m"  # display label untouched

    from app.models import EconomicEvent
    row = db_session.query(EconomicEvent).filter_by(title="Core CPI m/m").first()
    assert row is not None
    assert row.actual == "+0.5%"
    assert db_session.query(EconomicEvent).filter_by(title="CPI m/m + Core CPI m/m").first() is None
