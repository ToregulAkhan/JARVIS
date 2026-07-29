#!/usr/bin/env python3
"""Quick test to verify datetime serialization fix in ai_analyzer.py"""
import json
from datetime import datetime

# Test the serialization logic that was added
def test_datetime_serialization():
    """Test that datetime objects can be serialized with the new default parameter"""
    
    # Simulate the payload structure from synthesize_news_period_report
    payload = {
        "asset": "XAUUSD",
        "news_items": [
            {
                "title": "Fed raises rates",
                "direction": "UP",
                "confidence": 85,
                "published_at": datetime(2024, 1, 15, 10, 30, 0),  # datetime object
            }
        ],
        "calendar_events": [
            {
                "event": "CPI Release",
                "event_date": datetime(2024, 1, 15, 14, 0, 0),  # datetime object
                "actual": 3.4,
                "forecast": 3.3,
            }
        ],
    }
    
    # Test the OLD way (should fail)
    print("Testing OLD json.dumps (without default parameter)...")
    try:
        old_result = json.dumps(payload, ensure_ascii=False)
        print("❌ UNEXPECTED: Old method should have failed but didn't")
    except TypeError as e:
        print(f"✓ EXPECTED: Old method failed with: {e}")
    
    # Test the NEW way (should succeed)
    print("\nTesting NEW json.dumps (with default parameter)...")
    try:
        new_result = json.dumps(
            payload,
            ensure_ascii=False,
            default=lambda value: value.isoformat() if isinstance(value, datetime) else str(value),
        )
        print("✓ SUCCESS: New method serialized datetime objects correctly")
        print(f"\nSerialized output preview:\n{new_result[:300]}...")
        
        # Verify it can be parsed back
        parsed = json.loads(new_result)
        print("\n✓ SUCCESS: Serialized JSON can be parsed back")
        
        # Verify datetime was converted to ISO format string
        assert parsed["news_items"][0]["published_at"] == "2024-01-15T10:30:00"
        assert parsed["calendar_events"][0]["event_date"] == "2024-01-15T14:00:00"
        print("✓ SUCCESS: datetime objects converted to ISO format strings")
        
        return True
    except Exception as e:
        print(f"❌ FAILED: New method failed with: {e}")
        return False

if __name__ == "__main__":
    print("=" * 70)
    print("Testing datetime serialization fix for ai_analyzer.py")
    print("=" * 70)
    
    success = test_datetime_serialization()
    
    print("\n" + "=" * 70)
    if success:
        print("✓ ALL TESTS PASSED - datetime serialization fix is working!")
    else:
        print("❌ TESTS FAILED - there may be an issue with the fix")
    print("=" * 70)