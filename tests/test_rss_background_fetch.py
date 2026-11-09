"""Bug 3: RSS was only collected when someone opened the site/bot, so
calendar actuals were never filled once headlines rotated out of the feed."""
from __future__ import annotations

import asyncio
import time
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from unittest.mock import Mock

import pytest

from app import background_jobs, calendar_actuals, worker
from app.config import settings


# ---------------------------------------------------------------- helpers

def _news(db, title, hours_ago=0.5):
    from app.models import News
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    db.add(News(title=title, source="FXStreet Forex & Commodities News",
                link=f"https://example.com/{time.monotonic()}", published_at=now - timedelta(hours=hours_ago)))
    db.flush()


def _ff_item(title, when, forecast, previous, impact="High"):
    return {"title": title, "country": "USD", "date": when.isoformat(), "impact": impact,
            "forecast": forecast, "previous": previous, "actual": ""}


@pytest.fixture(autouse=True)
def _reset_ai_throttle():
    calendar_actuals._ai_attempts.clear()
    yield
    calendar_actuals._ai_attempts.clear()


@pytest.fixture
def ff_feed(monkeypatch):
    """Patch only the ForexFactory network fetch."""
    import app.calendar_engine as ce
    items: list[dict] = []
    monkeypatch.setattr(ce, "_fetch_calendar_raw", lambda *a, **k: list(items))
    return items


# ------------------------------------------------- fill_pending_week_actuals

def test_fill_uses_regex_and_never_calls_ai_when_regex_finds(db_session, monkeypatch, ff_feed):
    now = datetime.now(timezone.utc)
    released = now - timedelta(minutes=40)
    ff_feed.append(_ff_item("ISM Services PMI", released, "50.8", "50.0"))
    _news(db_session, "US ISM Services PMI rises to 54.5 vs 50.8 expected")
    ai = Mock(side_effect=AssertionError("regex found it, AI must not run"))
    monkeypatch.setattr("app.ai_analyzer._call_completion", ai)

    filled = calendar_actuals.fill_pending_week_actuals(db_session, now_utc=now)

    assert filled == 1
    ai.assert_not_called()
    from app.models import EconomicEvent
    row = db_session.query(EconomicEvent).filter_by(title="ISM Services PMI").one()
    assert row.actual == "54.5"
    assert row.actual_source == "news_regex"


def test_ai_called_at_most_once_per_event_per_30_minutes(db_session, monkeypatch, ff_feed):
    now = datetime.now(timezone.utc)
    ff_feed.append(_ff_item("JOLTS Job Openings", now - timedelta(minutes=30), "7.2M", "7.1M"))
    _news(db_session, "US JOLTS job openings data comes in higher than expected")
    ai = Mock(return_value=None)  # OpenRouter answers "nothing found"
    monkeypatch.setattr("app.ai_analyzer._call_completion", ai)

    calendar_actuals.fill_pending_week_actuals(db_session, now_utc=now)
    calendar_actuals.fill_pending_week_actuals(db_session, now_utc=now)
    assert ai.call_count == 1

    # After 30 minutes the event may try AI once more.
    monotonic_now = time.monotonic()
    monkeypatch.setattr(calendar_actuals.time, "monotonic", lambda: monotonic_now + 31 * 60)
    calendar_actuals.fill_pending_week_actuals(db_session, now_utc=now)
    assert ai.call_count == 2


def test_fill_skips_future_and_already_filled_events(db_session, monkeypatch, ff_feed):
    now = datetime.now(timezone.utc)
    ff_feed.append(_ff_item("Retail Sales m/m", now + timedelta(hours=2), "0.3%", "0.2%"))
    extract = Mock(side_effect=AssertionError("future events must not be searched"))
    monkeypatch.setattr(calendar_actuals, "extract_actual_from_news", extract)
    _news(db_session, "anything")
    assert calendar_actuals.fill_pending_week_actuals(db_session, now_utc=now) == 0


# ---------------------------------------------------------- background job

def _session_cm(db):
    @contextmanager
    def cm():
        yield db
    return cm


def test_job_fetches_rss_then_fills(db_session, monkeypatch):
    calls = []
    monkeypatch.setattr(background_jobs, "db_session", _session_cm(db_session))
    monkeypatch.setattr(background_jobs, "fetch_all_feeds", lambda db: calls.append("fetch") or [])
    monkeypatch.setattr(calendar_actuals, "fill_pending_week_actuals", lambda db, **k: calls.append("fill") or 0)
    background_jobs._fetch_rss_and_fill_actuals_job()
    assert calls == ["fetch", "fill"]


def test_job_swallows_exceptions_and_still_fills(db_session, monkeypatch):
    calls = []
    monkeypatch.setattr(background_jobs, "db_session", _session_cm(db_session))
    monkeypatch.setattr(background_jobs, "fetch_all_feeds", Mock(side_effect=RuntimeError("feed down")))

    def boom(db, **k):
        calls.append("fill")
        raise RuntimeError("fill failed")

    monkeypatch.setattr(calendar_actuals, "fill_pending_week_actuals", boom)
    background_jobs._fetch_rss_and_fill_actuals_job()  # must not raise
    assert calls == ["fill"]


def test_job_never_runs_ai_news_processing(monkeypatch, db_session):
    monkeypatch.setattr(background_jobs, "db_session", _session_cm(db_session))
    monkeypatch.setattr(background_jobs, "fetch_all_feeds", lambda db: [])
    monkeypatch.setattr(calendar_actuals, "fill_pending_week_actuals", lambda db, **k: 0)
    monkeypatch.setattr(background_jobs, "process_unprocessed_news",
                        Mock(side_effect=AssertionError("paid AI processing must not run")))
    background_jobs._fetch_rss_and_fill_actuals_job()


# ------------------------------------------------------------ worker wiring

class _FakeScheduler:
    instances: list["_FakeScheduler"] = []

    def __init__(self, *a, **k):
        self.jobs = []
        self.started = self.stopped = False
        _FakeScheduler.instances.append(self)

    def add_job(self, func, trigger, **kwargs):
        self.jobs.append({"func": func, "trigger": trigger, **kwargs})

    def start(self):
        self.started = True

    def shutdown(self, wait=True):
        self.stopped = True


def _run_lifespan(monkeypatch, *, enabled):
    import app.api.auth as auth
    _FakeScheduler.instances = []
    monkeypatch.setattr(worker, "BackgroundScheduler", _FakeScheduler)
    for name in ("_validate_startup_config", "init_db", "start_bot_in_background", "stop_bot", "disconnect_mt5"):
        monkeypatch.setattr(worker, name, Mock())
    monkeypatch.setattr(auth, "warn_auth_configuration", Mock())
    for flag in ("CALENDAR_ARCHIVE_ENABLED", "CLEANUP_ENABLED", "AUTO_MORNING_BRIEFING_ENABLED",
                 "OUTCOME_TRACKING_ENABLED", "MT5_SYNC_ENABLED"):
        monkeypatch.setattr(settings, flag, False)
    monkeypatch.setattr(settings, "TELEGRAM_BOT_TOKEN", "")
    monkeypatch.setattr(settings, "RSS_BACKGROUND_FETCH_ENABLED", enabled, raising=False)
    monkeypatch.setattr(settings, "FETCH_INTERVAL_MINUTES", 7)

    async def go():
        async with worker.background_lifespan():
            pass

    asyncio.run(go())
    return [(s, j) for s in _FakeScheduler.instances for j in s.jobs if j.get("id") == "rss-fetch"]


def test_worker_registers_rss_job_with_interval(monkeypatch):
    found = _run_lifespan(monkeypatch, enabled=True)
    assert len(found) == 1
    sched, job = found[0]
    assert job["func"] is background_jobs._fetch_rss_and_fill_actuals_job
    assert job["trigger"] == "interval" and job["minutes"] == 7
    assert job["max_instances"] == 1 and job["coalesce"] is True
    assert sched.started and sched.stopped  # shut down in finally


def test_worker_skips_rss_job_when_disabled(monkeypatch):
    assert _run_lifespan(monkeypatch, enabled=False) == []
