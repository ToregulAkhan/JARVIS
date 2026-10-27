"""Тесты на глубину period-отчёта по новостям.

Проверяем три вещи, которые раньше убивали развёрнутый анализ:
1. RSS-описание терялось при парсинге (теперь news.summary).
2. В модель шёл только заголовок (теперь article_text + content_level).
3. Длинный ответ обрезался на 3900 символах Telegram (теперь частями).
"""
from __future__ import annotations

import asyncio
import json
from datetime import datetime, timedelta, timezone

from app import ai_analyzer, article_fetcher, async_helpers, news_fetcher
from app.bot import formatters
from app.models import News


# ---------------------------------------------------------------------------
# article_fetcher
# ---------------------------------------------------------------------------


def test_strip_html_keeps_numbers_and_drops_scripts():
    raw = (
        "<html><head><style>body{color:red}</style></head><body>"
        "<script>var x = 1;</script>"
        "<p>Gold rose 2.4% to $2,415 an ounce.</p>"
        "<div>We use cookies</div></body></html>"
    )
    text = article_fetcher.strip_html(raw)

    assert "2.4%" in text
    assert "$2,415" in text
    assert "var x" not in text
    assert "cookies" not in text.lower()


def test_cap_text_never_exceeds_budget():
    assert article_fetcher.cap_text("short", 100) == "short"
    capped = article_fetcher.cap_text("слово " * 200, 120)
    assert len(capped) <= 120
    assert capped.endswith("...")


def test_fetch_article_text_rejects_non_http_links():
    assert article_fetcher.fetch_article_text(None) is None
    assert article_fetcher.fetch_article_text("javascript:alert(1)") is None


# ---------------------------------------------------------------------------
# news_fetcher: RSS summary больше не выбрасывается
# ---------------------------------------------------------------------------


def test_extract_entry_summary_prefers_longest_clean_text():
    entry = {
        "summary": "<p>Short one</p>",
        "content": [{"value": "<p>Much longer body with numbers: 4.25% and $2,415.</p>"}],
    }
    result = news_fetcher.extract_entry_summary(entry)

    assert result is not None
    assert "4.25%" in result
    assert "<p>" not in result


def test_extract_entry_summary_returns_none_when_empty():
    assert news_fetcher.extract_entry_summary({}) is None


def test_async_fetch_preserves_rss_summary(db_session, monkeypatch):
    feed = b'''<rss version="2.0"><channel><title>Test feed</title>
      <item><title>Gold update</title><link>https://example.com/async-summary</link>
      <description><![CDATA[<p>Gold rose <b>2.4%</b> after the announcement.</p>]]></description>
      </item></channel></rss>'''
    monkeypatch.setattr(async_helpers.settings, "RSS_FEEDS", ["https://example.com/feed"])
    monkeypatch.setattr(async_helpers, "_fetch_feed_bytes", lambda url: feed)
    saved = asyncio.run(async_helpers.async_fetch_all_feeds(db_session))
    assert len(saved) == 1
    db_session.expire_all()
    stored = db_session.query(News).one()
    assert stored.summary == "Gold rose 2.4% after the announcement."
    parsed_entry = news_fetcher.feedparser.parse(feed).entries[0]
    assert stored.summary == news_fetcher.extract_entry_summary(parsed_entry)


def test_news_model_stores_summary_and_full_text(db_session):
    item = News(
        source="Reuters",
        title="Gold hits record",
        link="https://example.com/1",
        published_at=datetime.now(timezone.utc).replace(tzinfo=None),
        summary="RSS description",
    )
    db_session.add(item)
    db_session.commit()

    stored = db_session.query(News).first()
    assert stored.summary == "RSS description"
    # Новые колонки nullable - старые строки остаются валидными.
    assert stored.full_text is None
    assert stored.full_text_fetched_at is None


# ---------------------------------------------------------------------------
# ai_analyzer: контекст для модели и спасение обрезанного JSON
# ---------------------------------------------------------------------------


def test_build_period_news_context_marks_content_level():
    items = [
        {"news_id": 1, "title": "A", "severity": "MEDIUM", "summary": "Короткое описание"},
        {"news_id": 2, "title": "B", "severity": "CRITICAL", "article_text": "Тело статьи " * 20},
        {"news_id": 3, "title": "C", "severity": "HIGH"},
    ]

    prepared, levels = ai_analyzer._build_period_news_context(items)

    assert [entry["content_level"] for entry in prepared] == [
        "rss_summary",
        "full_article",
        "headline_only",
    ]
    # IDs now ground structured factors in measured news reactions.
    assert [entry["news_id"] for entry in prepared] == [1, 2, 3]
    assert levels == {"full_article": 1, "rss_summary": 1, "headline_only": 1}
    empty_prepared, empty_levels = ai_analyzer._build_period_news_context([])
    assert empty_prepared == []
    assert empty_levels == {"full_article": 0, "rss_summary": 0, "headline_only": 0}


def test_build_period_news_context_respects_char_budget(monkeypatch):
    monkeypatch.setattr(ai_analyzer.settings, "PERIOD_REPORT_ITEM_CONTEXT_CHARS", 100, raising=False)
    monkeypatch.setattr(ai_analyzer.settings, "PERIOD_REPORT_CONTEXT_BUDGET_CHARS", 250, raising=False)

    items = [
        {"title": f"T{index}", "severity": "HIGH", "article_text": "x" * 500}
        for index in range(10)
    ]

    prepared, _levels = ai_analyzer._build_period_news_context(items)
    total = sum(len(entry.get("article_text", "")) for entry in prepared)

    assert total <= 250


def test_build_period_news_context_shrinks_per_item_allowance_past_fifteen_items(monkeypatch):
    monkeypatch.setattr(ai_analyzer.settings, "PERIOD_REPORT_ITEM_CONTEXT_CHARS", 1000, raising=False)
    monkeypatch.setattr(ai_analyzer.settings, "PERIOD_REPORT_CONTEXT_BUDGET_CHARS", 15000, raising=False)
    items = [{"title": f"T{i}", "severity": "HIGH", "article_text": "x" * 2000} for i in range(20)]

    prepared, levels = ai_analyzer._build_period_news_context(items)

    # Without proportional shrinking, 1000 chars/item * 15 items == 15000 exhausts the
    # budget, leaving the remaining 5 items headline_only. Shrunk to 1000*15/20=750/item,
    # the same budget covers all 20 with SOME body text instead of starving the tail.
    assert levels["headline_only"] == 0
    assert levels["full_article"] == 20
    assert all(len(entry["article_text"]) <= 750 for entry in prepared)


def test_build_period_news_context_prioritises_critical(monkeypatch):
    monkeypatch.setattr(ai_analyzer.settings, "PERIOD_REPORT_ITEM_CONTEXT_CHARS", 100, raising=False)
    monkeypatch.setattr(ai_analyzer.settings, "PERIOD_REPORT_CONTEXT_BUDGET_CHARS", 100, raising=False)

    items = [
        {"title": "medium", "severity": "MEDIUM", "article_text": "m" * 500},
        {"title": "critical", "severity": "CRITICAL", "article_text": "c" * 500},
    ]

    prepared, _levels = ai_analyzer._build_period_news_context(items)

    # Бюджета хватает только на одну новость - её должен получить CRITICAL.
    assert prepared[1]["content_level"] == "full_article"
    assert prepared[0]["content_level"] == "headline_only"


def test_salvage_truncated_json_recovers_partial_answer():
    complete = json.dumps(
        {
            "main_reasons": ["раз", "два", "три"],
            "positive_factors": ["плюс"],
            "negative_factors": ["минус"],
            "general_analysis": "Длинный анализ",
            "sentiment": "BULLISH",
        },
        ensure_ascii=False,
    )
    truncated = complete[: complete.index('"general_analysis"') + 30]

    recovered = ai_analyzer._salvage_truncated_json(truncated)

    assert isinstance(recovered, dict)
    assert recovered["main_reasons"] == ["раз", "два", "три"]
    assert ai_analyzer._salvage_truncated_json("совсем не json") is None


def test_period_report_prompt_no_longer_caps_length():
    prompt = ai_analyzer._build_period_report_prompt("XAUUSD")

    assert "2-5 sentence" not in prompt
    assert "4-5" in prompt
    assert "content_level" in prompt


# ---------------------------------------------------------------------------
# async_helpers: дотягивание текстов + кэш + тихие fallback’и
# ---------------------------------------------------------------------------


def _make_news(db_session, link: str = "https://example.com/a") -> News:
    item = News(
        source="Reuters",
        title="Gold hits record",
        link=link,
        published_at=datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(hours=1),
        summary="RSS description",
    )
    db_session.add(item)
    db_session.commit()
    return item


def test_enrich_selected_fetches_once_then_uses_cache(db_session, monkeypatch):
    item = _make_news(db_session)
    calls: list[str] = []

    def fake_fetch(link, **kwargs):
        calls.append(link)
        return "Полный текст статьи с цифрами 2,4% и $2415. " * 10

    monkeypatch.setattr(async_helpers, "fetch_article_text", fake_fetch)

    first = asyncio.run(
        async_helpers._enrich_selected_with_article_text(
            db_session, [{"news_id": item.id, "title": item.title, "link": item.link}]
        )
    )
    assert "2,4%" in first[0]["article_text"]
    assert first[0]["article_text_source"] == "fetch"
    assert db_session.query(News).first().full_text

    second = asyncio.run(
        async_helpers._enrich_selected_with_article_text(
            db_session, [{"news_id": item.id, "title": item.title, "link": item.link}]
        )
    )
    assert second[0]["article_text_source"] == "cache"
    assert len(calls) == 1, "повторный отчёт не должен снова ходить на сайт"


def test_enrich_selected_survives_fetch_failure(db_session, monkeypatch):
    item = _make_news(db_session, link="https://paywalled.example.com/a")
    calls: list[str] = []

    def failing_fetch(link, **kwargs):
        calls.append(link)
        raise RuntimeError("403 Forbidden")

    monkeypatch.setattr(async_helpers, "fetch_article_text", failing_fetch)

    entry = {"news_id": item.id, "title": item.title, "link": item.link, "summary": "RSS description"}
    result = asyncio.run(async_helpers._enrich_selected_with_article_text(db_session, [entry]))

    # Сайт упал - отчёт всё равно строится на summary/заголовке.
    assert "article_text" not in result[0]
    assert result[0]["summary"] == "RSS description"
    assert db_session.query(News).first().full_text_failed is True

    # Повторно в ту же стену не бьёмся.
    asyncio.run(async_helpers._enrich_selected_with_article_text(db_session, [dict(entry)]))
    assert len(calls) == 1


def test_enrich_selected_can_be_disabled(db_session, monkeypatch):
    item = _make_news(db_session)

    def unexpected_fetch(link, **kwargs):  # pragma: no cover - не должно вызваться
        raise AssertionError("full-text должен быть выключен")

    monkeypatch.setattr(async_helpers, "fetch_article_text", unexpected_fetch)
    monkeypatch.setattr(async_helpers.settings, "NEWS_FULLTEXT_ENABLED", False, raising=False)

    entry = {"news_id": item.id, "title": item.title, "link": item.link}
    result = asyncio.run(async_helpers._enrich_selected_with_article_text(db_session, [entry]))

    assert result == [entry]


# ---------------------------------------------------------------------------
# formatters: развёрнутый отчёт уезжает частями, а не обрезается
# ---------------------------------------------------------------------------


def _long_report() -> dict:
    return {
        "main_reasons": ["Причина " + "x" * 400 for _ in range(5)],
        "positive_factors": ["Плюс " + "y" * 700 for _ in range(5)],
        "negative_factors": ["Минус " + "z" * 700 for _ in range(5)],
        "general_analysis": "Развёрнутый анализ. " * 200,
        "sentiment": "BULLISH",
    }


def test_split_for_telegram_respects_limit():
    chunks = formatters.split_for_telegram(("слово " * 3000).strip())

    assert len(chunks) > 1
    assert all(len(chunk) <= 3600 for chunk in chunks)


def test_period_report_parts_do_not_truncate_analysis():
    selected = [
        {
            "title": f"T{index}",
            "translated_title": f"Заголовок {index}",
            "source": "Reuters",
            "link": "https://example.com/a",
            "severity": "HIGH",
        }
        for index in range(10)
    ]

    parts = formatters.format_news_period_report_parts(
        _long_report(), "Последние 24 часа", 10, selected=selected, hours=24
    )

    assert len(parts) > 1
    assert all(len(part) <= formatters.TELEGRAM_MESSAGE_LIMIT for part in parts)
    assert "Продолжение (2/" in parts[1]
    assert "сообщение сокращено" not in "".join(parts)
    # Настроение рынка - самый хвост отчёта, раньше его срезало.
    assert "Настроение рынка" in parts[-1]


def test_period_report_single_message_still_works():
    short_report = {
        "main_reasons": ["раз", "два", "три"],
        "positive_factors": ["плюс"],
        "negative_factors": ["минус"],
        "general_analysis": "Короткий анализ.",
        "sentiment": "NEUTRAL",
    }

    parts = formatters.format_news_period_report_parts(short_report, "24ч", 1, selected=[], hours=24)
    legacy = formatters.format_news_period_report(short_report, "24ч", 1, selected=[], hours=24)

    assert len(parts) == 1
    assert parts[0] == legacy


def test_rss_duplicate_does_not_discard_batch(db_session, monkeypatch):
    feed = b"""<rss version="2.0"><channel><title>Test</title>
    <item><title>Gold first</title><link>https://example.com/one</link></item>
    <item><title>Gold first</title><link>https://example.com/duplicate-title</link></item>
    <item><title>Gold second</title><link>https://example.com/two</link></item>
    <item><title>Different title</title><link>https://example.com/two</link></item>
    </channel></rss>"""
    monkeypatch.setattr(async_helpers.settings, "RSS_FEEDS", ["https://example.com/feed"])
    monkeypatch.setattr(async_helpers, "_fetch_feed_bytes", lambda url: feed)
    assert len(asyncio.run(async_helpers.async_fetch_all_feeds(db_session))) == 2
    assert {row.title for row in db_session.query(News)} == {"Gold first", "Gold second"}
