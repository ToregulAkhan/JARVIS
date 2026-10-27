from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from app import ai_analyzer, async_helpers


def test_stratify_by_published_day_round_robins_oldest_day_first():
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    items = (
        [SimpleNamespace(id=f"old-{i}", published_at=now - timedelta(days=5, hours=i)) for i in range(3)]
        + [SimpleNamespace(id=f"new-{i}", published_at=now - timedelta(hours=i)) for i in range(5)]
    )
    result = async_helpers._stratify_by_published_day(items)
    days_in_order = [item.published_at.date() for item in result]
    # First two entries must come from DIFFERENT days (old day, then new day),
    # not two "new" items in a row — that's the newest-day-dominates bug.
    assert days_in_order[0] != days_in_order[1]
    assert {item.id for item in result} == {item.id for item in items}


def test_async_generate_news_period_report_distributes_selection_across_days(db_session, monkeypatch):
    """A 30-day window with more candidates than the query cap must still
    surface news from early/middle/late in the period, not just the newest
    day — the bug a flat ORDER BY published_at DESC LIMIT N would cause."""
    from app.models import News, GoldNewsCache

    async def no_feeds(db):
        return []
    monkeypatch.setattr(async_helpers, "async_fetch_all_feeds", no_feeds)
    monkeypatch.setattr(async_helpers.settings, "NEWS_FULLTEXT_ENABLED", False)
    full_classification = Mock(side_effect=AssertionError("All items are pre-cached; AI must not be called"))
    monkeypatch.setattr(async_helpers, "classify_gold_news_item", full_classification)
    direction = Mock(return_value=None)
    monkeypatch.setattr(async_helpers, "classify_gold_news_direction", direction)

    now = datetime.now(timezone.utc).replace(tzinfo=None)
    for day in range(30):
        for i in range(35):  # 30 * 35 = 1050 > the 900-candidate cap for 720h
            n = News(title=f"Headline day{day} #{i}", link=f"https://example.com/{day}-{i}",
                      published_at=now - timedelta(days=day, hours=i % 20))
            db_session.add(n)
            db_session.flush()
            db_session.add(GoldNewsCache(news_id=n.id, relevant_to_gold=True, severity="CRITICAL",
                                           translated_title=f"Новость {day}-{i}"))
    db_session.commit()

    result = asyncio.run(async_helpers.async_generate_news_period_report(db_session, 720))
    full_classification.assert_not_called()
    selected_days = {item["published_at"].date() if hasattr(item["published_at"], "date")
                      else item["published_at"] for item in result["selected_news"]}
    oldest_third = {(now - timedelta(days=day)).date() for day in range(20, 30)}
    newest_third = {(now - timedelta(days=day)).date() for day in range(0, 10)}
    assert selected_days & oldest_third, "oldest third of the 30-day window has no selected news"
    assert selected_days & newest_third, "newest third of the 30-day window has no selected news"


def test_classify_gold_news_item_supports_medium(monkeypatch):
    def fake_call_completion(system_prompt, user_content, *, label, **kwargs):
        return '{"relevant_to_gold": true, "severity": "MEDIUM", "translated_title": "Рутинные данные по инфляции"}'

    monkeypatch.setattr(ai_analyzer, "_call_completion", fake_call_completion)

    result = ai_analyzer.classify_gold_news_item("US CPI stays in line")

    assert result["relevant_to_gold"] is True
    assert result["severity"] == "MEDIUM"
    assert "инфляции" in result["translated_title"]


@pytest.mark.parametrize(
    ("hours", "expected_ids"),
    [
        (24, [1, 2]),
        (120, [3]),
        (360, [3]),
        (720, [3]),
    ],
)
def test_select_news_for_period_respects_period_rules(hours, expected_ids):
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    items = [
        SimpleNamespace(id=1, published_at=now - timedelta(hours=2), severity="MEDIUM", relevant_to_gold=True),
        SimpleNamespace(id=2, published_at=now - timedelta(hours=6), severity="HIGH", relevant_to_gold=True),
        SimpleNamespace(id=3, published_at=now - timedelta(hours=72), severity="CRITICAL", relevant_to_gold=True),
        SimpleNamespace(id=4, published_at=now - timedelta(hours=30), severity="LOW", relevant_to_gold=True),
    ]

    selected = async_helpers.select_news_for_period(items, hours)

    assert [item.id for item in selected] == expected_ids


def test_select_news_for_period_falls_back_to_high_when_no_critical_exist():
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    items = [
        SimpleNamespace(id=1, published_at=now - timedelta(days=20), severity="HIGH", relevant_to_gold=True),
        SimpleNamespace(id=2, published_at=now - timedelta(days=10), severity="MEDIUM", relevant_to_gold=True),
    ]

    selected = async_helpers.select_news_for_period(items, 360)

    assert [item.id for item in selected] == [1]


@pytest.mark.parametrize("hours,expected", [(24, [1, 2, 3]), (120, [1]), (360, [1]), (720, [1])])
def test_selector_reads_dictionary_severity_and_relevance(hours, expected):
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    items = [dict(id=i, published_at=now - timedelta(hours=i), severity=severity,
                  relevant_to_gold=i != 4)
             for i, severity in enumerate(["CRITICAL", "HIGH", "MEDIUM", "CRITICAL"], 1)]
    assert [n["id"] for n in async_helpers.select_news_for_period(items, hours)] == expected
    without_critical = [n for n in items if n["severity"] != "CRITICAL"]
    if hours > 24:
        assert [n["id"] for n in async_helpers.select_news_for_period(without_critical, hours)] == [2]


def test_select_news_for_period_caps_dominant_source_when_alternatives_exist():
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    items = (
        [SimpleNamespace(id=i, published_at=now - timedelta(hours=i), severity="HIGH",
                          relevant_to_gold=True, source="FXStreet") for i in range(1, 7)]
        + [SimpleNamespace(id=100 + i, published_at=now - timedelta(hours=i), severity="HIGH",
                            relevant_to_gold=True, source="Reuters") for i in range(1, 3)]
    )
    selected = async_helpers.select_news_for_period(items, 24)
    sources = [item.source for item in selected]
    assert sources.count("FXStreet") <= len(sources) // 2
    assert sources.count("Reuters") == 2  # no alternative-source item was dropped
    assert [item.id for item in selected] == [1, 101, 2, 102]  # newest FXStreet pair kept, rest capped


def test_select_news_for_period_keeps_single_source_when_no_alternative():
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    items = [SimpleNamespace(id=i, published_at=now - timedelta(hours=i), severity="HIGH",
                              relevant_to_gold=True, source="FXStreet") for i in range(1, 7)]
    selected = async_helpers.select_news_for_period(items, 24)
    assert len(selected) == 6  # nothing to diversify into, so nothing is dropped


def test_synthesize_news_period_report_falls_back_when_ai_unavailable(monkeypatch):
    monkeypatch.setattr(ai_analyzer, "_call_completion", lambda *args, **kwargs: None)

    report = ai_analyzer.synthesize_news_period_report(
        [
            {
                "title": "Fed keeps rates unchanged",
                "translated_title": "ФРС оставила ставки без изменения",
                "source": "Reuters",
                "severity": "CRITICAL",
                "published_at": datetime.now(timezone.utc).replace(tzinfo=None),
            }
        ],
        asset="XAUUSD",
    )

    # sources field was removed from the AI response — only main_reasons,
    # positive_factors, negative_factors, general_analysis, sentiment remain
    assert report["general_analysis"]
    assert report["sentiment"] in {"BULLISH", "NEUTRAL", "BEARISH"}


def test_async_generate_news_period_report_returns_empty_report_when_no_data(monkeypatch):
    async def fake_fetch_all_feeds(_db):
        return []

    monkeypatch.setattr(async_helpers, "async_fetch_all_feeds", fake_fetch_all_feeds)

    class FakeQuery:
        def filter(self, *args, **kwargs):
            return self

        def order_by(self, *args, **kwargs):
            return self

        def all(self):
            return []

        def count(self):
            return 0

    class FakeDB:
        def query(self, _model):
            return FakeQuery()

    result = asyncio.run(async_helpers.async_generate_news_period_report(FakeDB(), 24))

    assert result["empty"] is True
    assert "Новостей" in result["message"]
