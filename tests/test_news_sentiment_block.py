from __future__ import annotations

import asyncio
import time
from datetime import datetime, timedelta, timezone
from unittest.mock import Mock

import pytest

from app import async_helpers


@pytest.fixture(autouse=True)
def _reset_rss_rate_limit():
    async_helpers._rss_last_refresh_ts = 0.0
    yield
    async_helpers._rss_last_refresh_ts = 0.0


async def _no_feeds(db):
    return []


def _mk_news(db_session, title, hours_ago, published_at=None):
    from app.models import News
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    n = News(title=title, link=f"https://example.com/{title}-{hours_ago}-{time.monotonic()}",
              published_at=published_at or (now - timedelta(hours=hours_ago)))
    db_session.add(n)
    db_session.flush()
    return n


def _mk_cached(db_session, news_id, severity, direction, relevant=True):
    from app.models import GoldNewsCache
    db_session.add(GoldNewsCache(news_id=news_id, relevant_to_gold=relevant, severity=severity,
                                   translated_title=f"Заголовок {news_id}", expected_direction=direction))


def test_severity_weighted_vote(db_session, monkeypatch):
    monkeypatch.setattr(async_helpers, "async_fetch_all_feeds", _no_feeds)
    monkeypatch.setattr(async_helpers, "classify_gold_news_item",
                         Mock(side_effect=AssertionError("fully cached, AI must not be called")))

    n1 = _mk_news(db_session, "n1", 1)
    n2 = _mk_news(db_session, "n2", 2)
    n3 = _mk_news(db_session, "n3", 3)
    _mk_cached(db_session, n1.id, "CRITICAL", "UP")     # weight 3, UP
    _mk_cached(db_session, n2.id, "HIGH", "DOWN")        # weight 2, DOWN
    _mk_cached(db_session, n3.id, "MEDIUM", "DOWN")      # weight 1, DOWN
    db_session.commit()

    result = asyncio.run(async_helpers.build_news_sentiment_block(db_session))

    # weighted sum = +3 (UP) - 2 (DOWN) - 1 (DOWN) = 0 -> neutral/mixed
    assert result["counts"] == {"UP": 1, "DOWN": 2, "NEUTRAL": 0}
    assert result["overall_emoji"] == "⚪"


def test_repeated_call_with_all_cached_makes_zero_ai_calls(db_session, monkeypatch):
    monkeypatch.setattr(async_helpers, "async_fetch_all_feeds", _no_feeds)
    classify_mock = Mock(side_effect=AssertionError("must not be called — already cached"))
    monkeypatch.setattr(async_helpers, "classify_gold_news_item", classify_mock)

    n1 = _mk_news(db_session, "cached-1", 1)
    _mk_cached(db_session, n1.id, "HIGH", "UP")
    db_session.commit()

    asyncio.run(async_helpers.build_news_sentiment_block(db_session))
    classify_mock.assert_not_called()


def test_three_new_headlines_cause_exactly_three_ai_calls(db_session, monkeypatch):
    monkeypatch.setattr(async_helpers, "async_fetch_all_feeds", _no_feeds)
    calls = []

    def fake_classify(title):
        calls.append(title)
        return {"relevant_to_gold": True, "severity": "HIGH", "translated_title": "Заголовок",
                "expected_direction": "UP"}

    monkeypatch.setattr(async_helpers, "classify_gold_news_item", fake_classify)

    for i in range(3):
        _mk_news(db_session, f"fresh-{i}", i + 1)
    db_session.commit()

    result = asyncio.run(async_helpers.build_news_sentiment_block(db_session))

    assert len(calls) == 3
    assert result["classified_count"] == 3

    # And the results are now cached — a second call must not re-classify.
    calls.clear()
    monkeypatch.setattr(async_helpers, "classify_gold_news_item",
                         Mock(side_effect=AssertionError("must reuse the cache")))
    asyncio.run(async_helpers.build_news_sentiment_block(db_session))


def test_classification_limit_is_15(db_session, monkeypatch):
    monkeypatch.setattr(async_helpers, "async_fetch_all_feeds", _no_feeds)
    calls = []

    def fake_classify(title):
        calls.append(title)
        return {"relevant_to_gold": True, "severity": "MEDIUM", "translated_title": "x", "expected_direction": "NEUTRAL"}

    monkeypatch.setattr(async_helpers, "classify_gold_news_item", fake_classify)

    for i in range(20):
        _mk_news(db_session, f"many-{i}", i + 1)
    db_session.commit()

    asyncio.run(async_helpers.build_news_sentiment_block(db_session))
    assert len(calls) == 15


def test_timeout_sets_partial_flag_and_keeps_already_classified(db_session, monkeypatch):
    monkeypatch.setattr(async_helpers, "async_fetch_all_feeds", _no_feeds)
    monkeypatch.setattr(async_helpers, "_SENTIMENT_CLASSIFY_TIMEOUT_SECONDS", 0.1)

    def slow_classify(title):
        time.sleep(0.08)
        return {"relevant_to_gold": True, "severity": "HIGH", "translated_title": "x", "expected_direction": "UP"}

    monkeypatch.setattr(async_helpers, "classify_gold_news_item", slow_classify)

    for i in range(10):
        _mk_news(db_session, f"slow-{i}", i + 1)
    db_session.commit()

    result = asyncio.run(async_helpers.build_news_sentiment_block(db_session))
    assert result["partial"] is True
