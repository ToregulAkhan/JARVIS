"""
Test that show_market_analysis_handler sends a chart photo after the text message.
"""

from __future__ import annotations

import asyncio
from io import BytesIO
from unittest.mock import AsyncMock, patch

import pytest

from app.bot.handlers.market import show_market_analysis_handler


def _make_update(message_text: str = "📈 Market Analysis"):
    """Create a minimal Update object with a mock message."""
    message = AsyncMock()
    message.reply_text = AsyncMock(return_value=AsyncMock(edit_text=AsyncMock()))
    update = AsyncMock()
    update.message = message
    return update


def _make_context():
    """Create a minimal ContextTypes.DEFAULT_TYPE mock."""
    context = AsyncMock()
    context.user_data = {}
    return context


@pytest.mark.asyncio
async def test_show_market_analysis_handler_sends_photo():
    """Handler should call reply_photo with chart after sending text."""
    update = _make_update()
    context = _make_context()

    # Mock the analysis data
    mock_analysis = {
        "emoji": "🟢",
        "name": "Gold",
        "asset": "XAUUSD",
        "price": 2650.50,
    }

    # Mock chart bytes (minimal valid PNG header)
    mock_chart_bytes = b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR"

    with patch("app.bot.handlers.market.build_market_analysis", return_value=mock_analysis), \
         patch("app.bot.handlers.market.format_market_analysis", return_value="Analysis text"), \
         patch("app.bot.handlers.market.generate_overview_chart", return_value=mock_chart_bytes), \
         patch("app.bot.handlers.market.run_blocking", side_effect=lambda f, *args: f(*args)):

        await show_market_analysis_handler(update, context, asset="XAUUSD")

    # Verify reply_photo was called
    update.message.reply_photo.assert_called_once()

    # Verify the call arguments
    call_kwargs = update.message.reply_photo.call_args.kwargs
    assert "photo" in call_kwargs
    assert "caption" in call_kwargs
    assert call_kwargs["parse_mode"] == "HTML"

    # Verify caption content
    caption = call_kwargs["caption"]
    assert "📈" in caption
    assert "Market Analysis" in caption
    assert "🟢" in caption
    assert "Gold" in caption
    assert "XAUUSD" in caption
    assert "2650.50" in caption

    # Verify photo is BytesIO with correct content
    photo = call_kwargs["photo"]
    assert isinstance(photo, BytesIO)
    assert photo.getvalue() == mock_chart_bytes


@pytest.mark.asyncio
async def test_show_market_analysis_rejects_non_gold():
    """Handler should pass the asset parameter to generate_overview_chart."""
    update = _make_update()
    context = _make_context()

    mock_analysis = {
        "emoji": "🔴",
        "name": "EUR/USD",
        "asset": "EURUSD",
        "price": 1.0850,
    }

    mock_chart_bytes = b"\x89PNG\r\n\x1a\n"

    captured_assets = []

    def mock_generate_chart(asset):
        captured_assets.append(asset)
        return mock_chart_bytes

    def mock_run_blocking(func, *args):
        """Mock run_blocking to call the function with its arguments."""
        if args:
            return func(*args)
        return func()

    with patch("app.bot.handlers.market.build_market_analysis", return_value=mock_analysis), \
         patch("app.bot.handlers.market.format_market_analysis", return_value="Analysis"), \
         patch("app.bot.handlers.market.generate_overview_chart", side_effect=mock_generate_chart), \
         patch("app.bot.handlers.market.run_blocking", side_effect=mock_run_blocking):

        await show_market_analysis_handler(update, context, asset="EURUSD")

    assert captured_assets == []
    update.message.reply_photo.assert_not_called()
    assert "XAUUSD" in update.message.reply_text.call_args.args[0]


@pytest.mark.asyncio
async def test_show_market_analysis_handler_handles_chart_error_gracefully():
    """Handler should still complete even if chart generation fails."""
    update = _make_update()
    context = _make_context()

    mock_analysis = {
        "emoji": "⚪️",
        "name": "Bitcoin",
        "asset": "BTCUSD",
        "price": 50000.0,
    }

    with patch("app.bot.handlers.market.build_market_analysis", return_value=mock_analysis), \
         patch("app.bot.handlers.market.format_market_analysis", return_value="Analysis text"), \
         patch("app.bot.handlers.market.generate_overview_chart", side_effect=Exception("Chart error")), \
         patch("app.bot.handlers.market.run_blocking", side_effect=lambda f, *args: f(*args)):

        # Should not raise - error is handled internally
        await show_market_analysis_handler(update, context, asset="XAUUSD")

    # Text message should still be sent
    update.message.reply_text.assert_called_once()
    # Photo should NOT be sent due to error
    update.message.reply_photo.assert_not_called()