from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from app import ai_analyzer, async_helpers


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

    class FakeDB:
        def query(self, _model):
            return FakeQuery()

    result = asyncio.run(async_helpers.async_generate_news_period_report(FakeDB(), 24))

    assert result["empty"] is True
    assert "Новостей" in result["message"]
