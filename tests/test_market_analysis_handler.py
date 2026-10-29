"""
Test that show_market_analysis_handler sends the 4H+D1 chart album after
the text message (and the extra Zones & Scenarios message, when present).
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
async def test_show_market_analysis_handler_sends_photo_album():
    """Handler should call reply_media_group with both charts after sending text."""
    update = _make_update()
    context = _make_context()

    mock_analysis = {
        "emoji": "🟢",
        "name": "Gold",
        "asset": "XAUUSD",
        "price": 2650.50,
        "verdict_label": "✅ Conditions Favorable",
    }

    chart_4h_bytes = b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR4H"
    chart_d1_bytes = b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDRD1"

    with patch("app.bot.handlers.market.build_market_analysis_async", new=AsyncMock(return_value=mock_analysis)), \
         patch("app.bot.handlers.market.format_market_analysis", return_value="Analysis text"), \
         patch("app.bot.handlers.market.generate_market_analysis_chart",
               return_value=(chart_4h_bytes, chart_d1_bytes)), \
         patch("app.bot.handlers.market.run_blocking", side_effect=lambda f, *args: f(*args)):

        await show_market_analysis_handler(update, context, asset="XAUUSD")

    update.message.reply_media_group.assert_called_once()
    update.message.reply_photo.assert_not_called()

    media = update.message.reply_media_group.call_args.kwargs["media"]
    assert len(media) == 2
    assert media[0].media.input_file_content == chart_4h_bytes
    assert media[1].media.input_file_content == chart_d1_bytes

    caption = media[0].caption
    assert "📈" in caption
    assert "Анализ рынка" in caption
    assert "🟢" in caption
    assert "Gold" in caption
    assert "XAUUSD" in caption
    assert "2650.50" in caption
    assert "Conditions Favorable" in caption
    assert media[1].caption is None


@pytest.mark.asyncio
async def test_show_market_analysis_handler_sends_single_photo_when_one_chart_missing():
    """If only one of the two charts has data, fall back to a single reply_photo."""
    update = _make_update()
    context = _make_context()

    mock_analysis = {
        "emoji": "🟢",
        "name": "Gold",
        "asset": "XAUUSD",
        "price": 2650.50,
        "verdict_label": "⏳ Better to Wait",
    }
    chart_4h_bytes = b"\x89PNG\r\n\x1a\n4H-ONLY"

    with patch("app.bot.handlers.market.build_market_analysis_async", new=AsyncMock(return_value=mock_analysis)), \
         patch("app.bot.handlers.market.format_market_analysis", return_value="Analysis text"), \
         patch("app.bot.handlers.market.generate_market_analysis_chart",
               return_value=(chart_4h_bytes, b"")), \
         patch("app.bot.handlers.market.run_blocking", side_effect=lambda f, *args: f(*args)):

        await show_market_analysis_handler(update, context, asset="XAUUSD")

    update.message.reply_media_group.assert_not_called()
    update.message.reply_photo.assert_called_once()
    call_kwargs = update.message.reply_photo.call_args.kwargs
    assert isinstance(call_kwargs["photo"], BytesIO)
    assert call_kwargs["photo"].getvalue() == chart_4h_bytes


@pytest.mark.asyncio
async def test_show_market_analysis_rejects_non_gold():
    """Handler should not attempt chart generation for non-XAUUSD assets."""
    update = _make_update()
    context = _make_context()

    mock_analysis = {
        "emoji": "🔴",
        "name": "EUR/USD",
        "asset": "EURUSD",
        "price": 1.0850,
        "verdict_label": "⏳ Better to Wait",
    }

    captured_calls = []

    def mock_generate_chart(analysis):
        captured_calls.append(analysis)
        return (b"4h", b"d1")

    def mock_run_blocking(func, *args):
        """Mock run_blocking to call the function with its arguments."""
        if args:
            return func(*args)
        return func()

    with patch("app.bot.handlers.market.build_market_analysis_async", new=AsyncMock(return_value=mock_analysis)), \
         patch("app.bot.handlers.market.format_market_analysis", return_value="Analysis"), \
         patch("app.bot.handlers.market.generate_market_analysis_chart", side_effect=mock_generate_chart), \
         patch("app.bot.handlers.market.run_blocking", side_effect=mock_run_blocking):

        await show_market_analysis_handler(update, context, asset="EURUSD")

    assert captured_calls == []
    update.message.reply_media_group.assert_not_called()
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
        "verdict_label": "⏳ Better to Wait",
    }

    with patch("app.bot.handlers.market.build_market_analysis_async", new=AsyncMock(return_value=mock_analysis)), \
         patch("app.bot.handlers.market.format_market_analysis", return_value="Analysis text"), \
         patch("app.bot.handlers.market.generate_market_analysis_chart", side_effect=Exception("Chart error")), \
         patch("app.bot.handlers.market.run_blocking", side_effect=lambda f, *args: f(*args)):

        # Should not raise - error is handled internally
        await show_market_analysis_handler(update, context, asset="XAUUSD")

    # Text message should still be sent
    update.message.reply_text.assert_called_once()
    # No photo/album sent due to error
    update.message.reply_photo.assert_not_called()
    update.message.reply_media_group.assert_not_called()
