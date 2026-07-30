"""
Regression test: verify the bot application builder registers handlers
without NameError / ImportError.

Catches regressions where handler functions or symbols referenced in
CommandHandler / MessageHandler registration go missing during refactoring
but aren't caught by unit tests (which test handlers individually rather
than exercising the full application builder).
"""

from unittest.mock import MagicMock, patch

from app.bot.bot import build_bot_app


@patch("app.bot.bot.settings")
@patch("app.bot.bot.Application.builder")
def test_build_bot_app_no_import_errors(mock_builder, mock_settings):
    """build_bot_app() must not raise NameError/ImportError when
    TELEGRAM_BOT_TOKEN is set. Catches missing handler-function references
    (like the ``start`` function) that go missing during refactoring."""
    mock_settings.TELEGRAM_BOT_TOKEN = "test-token"
    mock_builder_instance = MagicMock()
    mock_builder_instance.request.return_value = mock_builder_instance
    mock_builder_instance.token.return_value = mock_builder_instance
    mock_app = MagicMock()
    mock_builder_instance.build.return_value = mock_app
    mock_builder.return_value = mock_builder_instance

    result = build_bot_app()

    assert result is mock_app
