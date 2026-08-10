#!/usr/bin/env python3
"""
Manual test to verify _aggregate_period_report_fallback works correctly
when all AI models are unavailable.
"""

from unittest.mock import patch, MagicMock
from datetime import datetime, timezone
from app.ai_analyzer import _aggregate_period_report_fallback, _call_completion
from app.config import settings


def test_fallback_with_realistic_data():
    """Test fallback with realistic news items from async_generate_news_period_report."""
    
    # Simulate realistic news items as they come from async_generate_news_period_report
    # These have: title, translated_title, source, link, severity, published_at
    # NO direction/confidence/reasoning fields!
    news_items = [
        {
            "title": "Fed Raises Interest Rates by 25 Basis Points",
            "translated_title": "ФРС повышает процентные ставки на 25 базисных пунктов",
            "source": "Reuters",
            "link": "https://example.com/1",
            "severity": "CRITICAL",
            "published_at": datetime(2024, 1, 15, 10, 30, 0),
        },
        {
            "title": "Gold Prices Rally on Safe Haven Demand",
            "translated_title": "Цены на золото растут из-за спроса на безопасные активы",
            "source": "Bloomberg",
            "link": "https://example.com/2",
            "severity": "HIGH",
            "published_at": datetime(2024, 1, 15, 9, 15, 0),
        },
        {
            "title": "Dollar Weakens Against Major Currencies",
            "translated_title": "Доллар слабеет против основных валют",
            "source": "CNBC",
            "link": "https://example.com/3",
            "severity": "MEDIUM",
            "published_at": datetime(2024, 1, 15, 8, 0, 0),
        },
        {
            "title": "Inflation Data Shows Cooling Trend",
            "translated_title": "Данные по инфляции показывают охлаждение",
            "source": "Financial Times",
            "link": "https://example.com/4",
            "severity": "HIGH",
            "published_at": datetime(2024, 1, 14, 16, 45, 0),
        },
    ]
    
    print("=" * 80)
    print("TEST 1: Fallback with realistic news items (no direction/confidence/reasoning)")
    print("=" * 80)
    
    result = _aggregate_period_report_fallback(news_items)
    
    print("\nInput news items:")
    for i, item in enumerate(news_items, 1):
        print(f"{i}. [{item['severity']}] {item['translated_title']}")
    
    print("\nFallback result:")
    print(f"  sentiment: {result['sentiment']}")
    print(f"  main_reasons ({len(result['main_reasons'])} items):")
    for reason in result['main_reasons']:
        print(f"    - {reason}")
    print(f"  positive_factors: {result['positive_factors']}")
    print(f"  negative_factors: {result['negative_factors']}")
    print(f"  general_analysis: {result['general_analysis']}")
    
    # Assertions
    assert result['sentiment'] == 'NEUTRAL', "Sentiment should always be NEUTRAL without AI"
    assert len(result['positive_factors']) == 0, "positive_factors should be empty"
    assert len(result['negative_factors']) == 0, "negative_factors should be empty"
    assert len(result['main_reasons']) <= 5, "Should have at most 5 main reasons"
    assert len(result['main_reasons']) == 4, "Should have all 4 news items as reasons"
    
    # Verify ordering: CRITICAL first, then HIGH (sorted by published_at), then MEDIUM
    assert "ФРС" in result['main_reasons'][0], "CRITICAL item should be first"
    # Within HIGH severity, items are sorted by published_at ascending (oldest first)
    assert "инфляции" in result['main_reasons'][1], "Older HIGH item should be second"
    assert "Цены на золото" in result['main_reasons'][2], "Newer HIGH item should be third"
    assert "Доллар" in result['main_reasons'][3], "MEDIUM item should be fourth"
    
    # Verify general_analysis contains counts
    assert "Всего новостей за период: 4" in result['general_analysis']
    assert "критичных: 1" in result['general_analysis']
    assert "важных: 2" in result['general_analysis']
    assert "средних: 1" in result['general_analysis']
    
    print("\n✅ TEST 1 PASSED: Fallback correctly handles realistic data without direction/confidence/reasoning")


def test_fallback_empty_list():
    """Test fallback with empty news list."""
    print("\n" + "=" * 80)
    print("TEST 2: Fallback with empty news list")
    print("=" * 80)
    
    result = _aggregate_period_report_fallback([])
    
    print("\nFallback result:")
    print(f"  sentiment: {result['sentiment']}")
    print(f"  main_reasons: {result['main_reasons']}")
    print(f"  general_analysis: {result['general_analysis']}")
    
    assert result['sentiment'] == 'NEUTRAL'
    # PeriodReport requires 3-5 main_reasons (min_length=3); the fallback must
    # pad the empty case to at least 3 instead of returning a single item that
    # would fail response_model validation and 500 the /api/news/period route.
    assert len(result['main_reasons']) >= 3
    assert result['main_reasons'][0] == "Нет данных для анализа"
    assert "не найдено" in result['general_analysis']

    print("\n✅ TEST 2 PASSED: Empty list handled correctly")


def test_fallback_missing_severity():
    """Test fallback when severity field is missing (defaults to HIGH)."""
    print("\n" + "=" * 80)
    print("TEST 3: Fallback with missing severity field")
    print("=" * 80)
    
    news_items = [
        {
            "title": "Test News 1",
            "translated_title": "Тестовая новость 1",
            "source": "Test",
            "link": "https://example.com/1",
            # No severity field - should default to HIGH
            "published_at": datetime(2024, 1, 15, 10, 0, 0),
        },
        {
            "title": "Test News 2",
            "translated_title": "Тестовая новость 2",
            "source": "Test",
            "link": "https://example.com/2",
            "severity": "CRITICAL",
            "published_at": datetime(2024, 1, 15, 9, 0, 0),
        },
    ]
    
    result = _aggregate_period_report_fallback(news_items)
    
    print("\nFallback result:")
    print(f"  main_reasons: {result['main_reasons']}")
    print(f"  general_analysis: {result['general_analysis']}")
    
    # CRITICAL should come first, then the one with missing severity (defaults to HIGH)
    assert "Тестовая новость 2" in result['main_reasons'][0]
    assert "Тестовая новость 1" in result['main_reasons'][1]
    
    print("\n✅ TEST 3 PASSED: Missing severity defaults to HIGH correctly")


def test_no_nameerror_without_normalize_direction():
    """Verify that the function doesn't reference normalize_direction at all."""
    print("\n" + "=" * 80)
    print("TEST 4: Verify no NameError for normalize_direction")
    print("=" * 80)
    
    # This should work without any import of normalize_direction
    news_items = [
        {
            "title": "Test",
            "translated_title": "Тест",
            "source": "Test",
            "link": "https://example.com",
            "severity": "HIGH",
            "published_at": datetime.now(timezone.utc),
        }
    ]
    
    try:
        result = _aggregate_period_report_fallback(news_items)
        print(f"\n✅ TEST 4 PASSED: No NameError - function works without normalize_direction")
        print(f"   Result sentiment: {result['sentiment']}")
    except NameError as e:
        print(f"\n❌ TEST 4 FAILED: NameError occurred: {e}")
        raise


def test_full_period_report_flow():
    """Test the full flow: simulate all models failing and fallback being used."""
    print("\n" + "=" * 80)
    print("TEST 5: Full period report flow with all models failing")
    print("=" * 80)
    
    from app.ai_analyzer import synthesize_news_period_report
    
    news_items = [
        {
            "title": "Critical Gold News",
            "translated_title": "Критическая новость о золоте",
            "source": "Reuters",
            "link": "https://example.com/1",
            "severity": "CRITICAL",
            "published_at": datetime(2024, 1, 15, 10, 0, 0),
        },
    ]
    
    # Mock _call_completion to always return None (simulating all models failing)
    with patch('app.ai_analyzer._call_completion', return_value=None):
        result = synthesize_news_period_report(news_items, asset="XAUUSD")
    
    print("\nFull flow result:")
    print(f"  sentiment: {result['sentiment']}")
    print(f"  main_reasons: {result['main_reasons']}")
    print(f"  general_analysis: {result['general_analysis']}")
    
    assert result['sentiment'] == 'NEUTRAL'
    assert len(result['main_reasons']) > 0
    assert "AI-синтез временно недоступен" in result['general_analysis']
    
    print("\n✅ TEST 5 PASSED: Full flow works correctly with all models failing")


if __name__ == "__main__":
    print("\n" + "=" * 80)
    print("MANUAL TESTING: _aggregate_period_report_fallback")
    print("=" * 80)
    
    try:
        test_fallback_with_realistic_data()
        test_fallback_empty_list()
        test_fallback_missing_severity()
        test_no_nameerror_without_normalize_direction()
        test_full_period_report_flow()
        
        print("\n" + "=" * 80)
        print("ALL TESTS PASSED ✅")
        print("=" * 80)
        print("\nSummary:")
        print("- Fallback correctly uses severity field (not direction/confidence/reasoning)")
        print("- No NameError for normalize_direction (it's not imported or used)")
        print("- Sentiment is always NEUTRAL (honest fallback, no guessing)")
        print("- News items are ordered by severity (CRITICAL > HIGH > MEDIUM)")
        print("- General analysis includes counts by severity level")
        print("- Full period report flow works when all AI models fail")
        
    except Exception as e:
        print(f"\n❌ TEST FAILED: {e}")
        import traceback
        traceback.print_exc()
        exit(1)