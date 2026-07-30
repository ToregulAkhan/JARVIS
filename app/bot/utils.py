"""
Shared utility functions for bot handlers.
"""
import logging

from telegram import Update
from telegram.ext import ContextTypes

from app.models import get_db

logger = logging.getLogger(__name__)


def _open_db():
    """Open a database session and return (session, generator)."""
    gen = get_db()
    return next(gen), gen


async def _safe_delete_message(message) -> None:
    if message is None:
        return
    try:
        await message.delete()
    except Exception:
        pass


async def _safe_delete_message_by_id(bot, chat_id: int, message_id: int) -> None:
    try:
        await bot.delete_message(chat_id=chat_id, message_id=message_id)
    except Exception:
        pass