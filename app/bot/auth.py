"""
Authorization helpers for the Telegram bot.
"""
import logging

from telegram import Update
from telegram.ext import ContextTypes

from app.config import settings

logger = logging.getLogger(__name__)


def _task_key(update: Update) -> int:
    """One background-task slot per Telegram chat."""
    return update.effective_chat.id if update.effective_chat else 0


async def _is_authorized(update: Update) -> bool:
    allowed_chat_ids = settings.telegram_allowed_chat_ids
    if not allowed_chat_ids:
        logger.error("TELEGRAM_CHAT_ID is required for bot startup")
        if update.message:
            await update.message.reply_text("⚠️ Bot is not configured correctly.")
        return False

    chat_id = str(update.effective_chat.id) if update.effective_chat else None
    if chat_id not in allowed_chat_ids:
        logger.warning(f"Access denied for chat_id={chat_id}")
        if update.message:
            await update.message.reply_text("⛔ Access denied.")
        return False
    return True


def _require_asset(context: ContextTypes.DEFAULT_TYPE) -> str | None:
    return context.user_data.get("asset")