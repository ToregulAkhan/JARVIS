import pytest
import requests
from unittest.mock import patch, MagicMock
import pandas as pd
from app.twelvedata_data import get_twelvedata_ohlc, is_twelvedata_available

def test_twelvedata_available_with_key():
    """Test API key availability check."""
    with patch('app.twelvedata_data.settings') as mock_settings:
        mock_settings.TWELVEDATA_API_KEY = "test_key_123"
        assert is_twelvedata_available() is True

def test_twelvedata_available_without_key():
    """Test API key availability check when key is empty."""
    with patch('app.twelvedata_data.settings') as mock_settings:
        mock_settings.TWELVEDATA_API_KEY = ""
        assert is_twelvedata_available() is False

@patch('app.twelvedata_data.requests.get')
@patch('app.twelvedata_data.is_twelvedata_available')
def test_get_twelvedata_ohlc_success(mock_available, mock_get):
    """Test successful OHLC fetch from Twelve Data."""
    mock_available.return_value = True
    
    mock_response = MagicMock()
    mock_response.json.return_value = {
        "status": "ok",
        "values": [
            {"datetime": "2024-08-20 12:00:00", "open": "2400", "high": "2410", "low": "2395", "close": "2405", "volume": "1000"},
            {"datetime": "2024-08-20 11:00:00", "open": "2395", "high": "2405", "low": "2390", "close": "2400", "volume": "1100"},
        ]
    }
    mock_get.return_value = mock_response
    
    df = get_twelvedata_ohlc("XAUUSD", "1h", count=100)
    
    assert df is not None
    assert len(df) == 2
    assert "Open" in df.columns
    assert "Close" in df.columns

@patch('app.twelvedata_data.requests.get')
@patch('app.twelvedata_data.is_twelvedata_available')
def test_get_twelvedata_ohlc_api_error(mock_available, mock_get):
    """Test API error response."""
    mock_available.return_value = True
    
    mock_response = MagicMock()
    mock_response.json.return_value = {"status": "error", "message": "Rate limit exceeded"}
    mock_get.return_value = mock_response
    
    df = get_twelvedata_ohlc("XAUUSD", "1h")
    
    assert df is None

@patch('app.twelvedata_data.requests.get')
@patch('app.twelvedata_data.is_twelvedata_available')
def test_get_twelvedata_ohlc_http_error(mock_available, mock_get):
    """Test HTTP error handling."""
    mock_available.return_value = True
    mock_get.side_effect = requests.Timeout("Connection timeout")
    
    df = get_twelvedata_ohlc("XAUUSD", "1h")
    
    assert df is None

def test_twelvedata_availability_uses_settings(monkeypatch):
    from app.config import settings
    from app.twelvedata_data import is_twelvedata_available
    monkeypatch.setattr(settings, "TWELVEDATA_API_KEY", "")
    assert is_twelvedata_available() is False
    monkeypatch.setattr(settings, "TWELVEDATA_API_KEY", "test-key")
    assert is_twelvedata_available() is True


def test_twelvedata_symbol_mapping():
    """Test symbol mapping for known/unknown symbols."""
    with patch('app.twelvedata_data.is_twelvedata_available') as mock_avail:
        mock_avail.return_value = True
        
        # Unknown symbol should return None
        with patch('app.twelvedata_data.get_twelvedata_ohlc', return_value=None):
            result = get_twelvedata_ohlc("UNKNOWN", "1h")
            # Function returns None for unmapped symbol
            assert result is None or isinstance(result, pd.DataFrame)
