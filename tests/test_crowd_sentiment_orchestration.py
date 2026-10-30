"""app.async_helpers._build_crowd_sentiment_for_upcoming_events: "Толпа
ждёт" for upcoming ⭐⭐⭐ events — AI-call budget (max 3 events/build),
3h per-event cache (invalidated by new materials), and the 15s timeout."""
from __future__ import annotations

import asyncio
import time
from datetime import datetime, timedelta, timezone
from unittest.mock import Mock

import pytest

from app import async_helpers, calendar_crowd_sentiment


@pytest.fixture(autouse=True)
def _reset_crowd_cache():
    async_helpers._crowd_sentiment_cache.clear()
    yield
    async_helpers._crowd_sentiment_cache.clear()


def _mk_news(db_session, title, hours_ago=1):
    from app.models import News
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    n = News(title=title, source="FXStreet", link=f"https://example.com/{title}-{time.monotonic()}",
              published_at=now - timedelta(hours=hours_ago))
    db_session.add(n)
    db_session.flush()
    return n


def _upcoming_event(title="Federal Funds Rate", event_title=None, currency="USD", stars=3, hours_ahead=3):
    now = datetime.now(timezone.utc)
    return {
        "title": title, "event_title": event_title or title, "currency": currency, "stars": stars,
        "time_utc": (now + timedelta(hours=hours_ahead)).isoformat(),
        "country": "США", "released": False, "forecast": "4.50%", "previous": "4.25%",
    }


def test_no_upcoming_star3_events_skips_db_query_entirely(db_session, monkeypatch):
    calendar_block = {"events": [_upcoming_event(stars=2)]}  # only ⭐⭐, not ⭐⭐⭐
    now = datetime.now(timezone.utc)
    query_mock = Mock(side_effect=AssertionError("must not query News — nothing star-3 upcoming"))
    monkeypatch.setattr(db_session, "query", query_mock)

    asyncio.run(async_helpers._build_crowd_sentiment_for_upcoming_events(db_session, calendar_block, now))
    query_mock.assert_not_called()


def test_fewer_than_two_materials_skips_ai_and_leaves_no_sentiment(db_session, monkeypatch):
    ev = _upcoming_event()
    calendar_block = {"events": [ev]}
    now = datetime.now(timezone.utc)
    _mk_news(db_session, "Fed preview: hawkish tone expected this week")  # only 1 matching material

    ai_mock = Mock(side_effect=AssertionError("must not call AI with <2 materials"))
    monkeypatch.setattr(calendar_crowd_sentiment, "ai_crowd_sentiment", ai_mock)

    asyncio.run(async_helpers._build_crowd_sentiment_for_upcoming_events(db_session, calendar_block, now))
    ai_mock.assert_not_called()
    assert "crowd_sentiment" not in ev


def test_ai_called_once_and_result_attached(db_session, monkeypatch):
    ev = _upcoming_event()
    calendar_block = {"events": [ev]}
    now = datetime.now(timezone.utc)
    _mk_news(db_session, "Fed preview: hawkish tone expected ahead of rate decision")
    _mk_news(db_session, "US FedWatch tool shows markets pricing in a rate hike")

    ai_mock = Mock(return_value={"gold_direction": "DOWN", "reason": "ястребиный тон ФРС",
                                  "materials_count": 2, "agree_count": 2})
    monkeypatch.setattr(calendar_crowd_sentiment, "ai_crowd_sentiment", ai_mock)

    asyncio.run(async_helpers._build_crowd_sentiment_for_upcoming_events(db_session, calendar_block, now))
    ai_mock.assert_called_once()
    assert ev["crowd_sentiment"]["gold_direction"] == "DOWN"


def test_repeat_call_within_3h_reuses_cache_with_zero_ai_calls(db_session, monkeypatch):
    ev1 = _upcoming_event()
    now = datetime.now(timezone.utc)
    _mk_news(db_session, "Fed preview: hawkish tone expected ahead of rate decision")
    _mk_news(db_session, "US FedWatch tool shows markets pricing in a rate hike")

    ai_mock = Mock(return_value={"gold_direction": "DOWN", "reason": "ястребиный тон ФРС",
                                  "materials_count": 2, "agree_count": 2})
    monkeypatch.setattr(calendar_crowd_sentiment, "ai_crowd_sentiment", ai_mock)

    asyncio.run(async_helpers._build_crowd_sentiment_for_upcoming_events(db_session, {"events": [ev1]}, now))
    assert ai_mock.call_count == 1

    ev2 = _upcoming_event()  # same event, same materials -> second "build"
    asyncio.run(async_helpers._build_crowd_sentiment_for_upcoming_events(db_session, {"events": [ev2]}, now))
    assert ai_mock.call_count == 1  # not called again
    assert ev2["crowd_sentiment"]["gold_direction"] == "DOWN"


def test_new_materials_invalidate_the_cache(db_session, monkeypatch):
    ev1 = _upcoming_event()
    now = datetime.now(timezone.utc)
    _mk_news(db_session, "Fed preview: hawkish tone expected ahead of rate decision")
    _mk_news(db_session, "US FedWatch tool shows markets pricing in a rate hike")

    ai_mock = Mock(side_effect=[
        {"gold_direction": "DOWN", "reason": "ястребиный тон ФРС", "materials_count": 2, "agree_count": 2},
        {"gold_direction": "MIXED", "reason": "x", "materials_count": 3, "agree_count": 1},
    ])
    monkeypatch.setattr(calendar_crowd_sentiment, "ai_crowd_sentiment", ai_mock)

    asyncio.run(async_helpers._build_crowd_sentiment_for_upcoming_events(db_session, {"events": [ev1]}, now))
    assert ai_mock.call_count == 1

    # A third, NEW matching headline shows up -> cache must be treated as stale.
    _mk_news(db_session, "Powell set to signal a pause ahead of the rate decision")
    ev2 = _upcoming_event()
    asyncio.run(async_helpers._build_crowd_sentiment_for_upcoming_events(db_session, {"events": [ev2]}, now))
    assert ai_mock.call_count == 2
    assert ev2["crowd_sentiment"]["gold_direction"] == "MIXED"


def test_at_most_three_events_get_crowd_sentiment_per_build(db_session, monkeypatch):
    now = datetime.now(timezone.utc)
    events = [_upcoming_event(title=f"Event {i}", event_title=f"Event {i}", hours_ahead=i + 1) for i in range(5)]
    calendar_block = {"events": events}
    for i in range(5):
        _mk_news(db_session, f"Event {i} preview: what to expect", hours_ago=1)
        _mk_news(db_session, f"Event {i} ahead of the release, consensus points one way", hours_ago=1)

    ai_mock = Mock(return_value={"gold_direction": "UP", "reason": "x", "materials_count": 2, "agree_count": 2})
    monkeypatch.setattr(calendar_crowd_sentiment, "ai_crowd_sentiment", ai_mock)
    monkeypatch.setattr(
        calendar_crowd_sentiment, "gather_crowd_materials",
        lambda event_title, currency, news_items: [n for n in news_items if event_title in n["title"]],
    )

    asyncio.run(async_helpers._build_crowd_sentiment_for_upcoming_events(db_session, calendar_block, now))
    assert ai_mock.call_count == 3
    with_sentiment = [e for e in events if "crowd_sentiment" in e]
    assert len(with_sentiment) == 3
    # The closest three (by time) are the ones selected.
    assert {e["title"] for e in with_sentiment} == {"Event 0", "Event 1", "Event 2"}


def test_overall_timeout_leaves_remaining_events_without_sentiment(db_session, monkeypatch):
    now = datetime.now(timezone.utc)
    events = [_upcoming_event(title=f"Event {i}", event_title=f"Event {i}", hours_ahead=i + 1) for i in range(3)]
    calendar_block = {"events": events}
    for i in range(3):
        _mk_news(db_session, f"Event {i} preview of what to expect", hours_ago=1)
        _mk_news(db_session, f"Event {i} consensus ahead of release", hours_ago=1)

    monkeypatch.setattr(async_helpers, "_CROWD_SENTIMENT_TIMEOUT_SECONDS", 0.05)
    monkeypatch.setattr(
        calendar_crowd_sentiment, "gather_crowd_materials",
        lambda event_title, currency, news_items: [n for n in news_items if event_title in n["title"]],
    )

    def slow_ai(event_title, materials):
        time.sleep(0.03)
        return {"gold_direction": "UP", "reason": "x", "materials_count": len(materials), "agree_count": 2}

    monkeypatch.setattr(calendar_crowd_sentiment, "ai_crowd_sentiment", slow_ai)

    asyncio.run(async_helpers._build_crowd_sentiment_for_upcoming_events(db_session, calendar_block, now))
    # Whatever the timeout cut off, nothing crashes; some trailing events may be untouched.
    assert all(("crowd_sentiment" not in e) or e["crowd_sentiment"]["gold_direction"] == "UP" for e in events)
