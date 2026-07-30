"""
Portfolio handlers — balance display, deposit, withdrawal.
"""
import logging

from telegram import Update
from telegram.ext import ContextTypes

from app.bot.auth import _task_key, _is_authorized, _require_asset
from app.bot.keyboards import (
    BTN_BACK, BTN_DEPOSIT, BTN_WITHDRAW, BTN_CANCEL,
    build_portfolio_actions_keyboard, pick_dashboard_keyboard,
)
from app.bot.formatters import format_portfolio_for_telegram
from app.async_helpers import async_portfolio_summary
from app.config import settings
from app.models import get_db, GoldNewsCache
from app.assets import normalize_ticker
from app.task_manager import task_manager
from app.bot.utils import _safe_delete_message

logger = logging.getLogger(__name__)

TELEGRAM_MESSAGE_LIMIT = 4000


async def show_portfolio_handler(
    update: Update, context: ContextTypes.DEFAULT_TYPE, asset: str
) -> None:
    """Build and send portfolio statistics + mentor message for the selected asset."""
    ticker = normalize_ticker(asset)
    status_msg = await update.message.reply_text("⏳ Считаю статистику портфеля...")

    with db_session() as db:
        try:
            data = await async_portfolio_summary(db, ticker)
            text = format_portfolio_for_telegram(data)
            try:
                await status_msg.edit_text(_truncate(text), parse_mode="HTML")
            except Exception:
                await _safe_delete_message(status_msg)
                await update.message.reply_text(_truncate(text), parse_mode="HTML")

            # Show portfolio actions keyboard
            context.user_data["nav"] = "portfolio_actions"
            context.user_data["portfolio_asset"] = ticker
            await update.message.reply_text(
                "Выберите действие:",
                reply_markup=build_portfolio_actions_keyboard(),
            )
        except asyncio.CancelledError:
            logger.info(f"show_portfolio_handler cancelled for {ticker}")
            raise
        except Exception as e:
            logger.exception("show_portfolio_handler failed")
            try:
                await status_msg.edit_text("⚠️ Не удалось получить статистику портфеля, попробуйте позже.")
            except Exception:
                await _safe_delete_message(status_msg)
                await update.message.reply_text(f"⚠️ Не удалось получить статистику портфеля: {e}")


async def handle_portfolio_actions_message(
    update: Update, context: ContextTypes.DEFAULT_TYPE
) -> None:
    """Handle messages in the portfolio_actions state."""
    text = (update.message.text or "").strip()

    if text == BTN_CANCEL or text == BTN_BACK:
        # Clear state and return to dashboard
        context.user_data.pop("nav", None)
        context.user_data.pop("portfolio_asset", None)
        await update.message.reply_text("❌ Отменено.")
        await show_dashboard(update, context, "XAUUSD")
        return

    if text == BTN_DEPOSIT:
        context.user_data["nav"] = "balance_tx"
        context.user_data["balance_tx_type"] = "DEPOSIT"
        await update.message.reply_text(
            "💰 Введите сумму пополнения:",
            reply_markup=ReplyKeyboardMarkup([[BTN_CANCEL]], resize_keyboard=True),
        )
        return

    if text == BTN_WITHDRAW:
        context.user_data["nav"] = "balance_tx"
        context.user_data["balance_tx_type"] = "WITHDRAWAL"
        await update.message.reply_text(
            "💸 Введите сумму снятия:",
            reply_markup=ReplyKeyboardMarkup([[BTN_CANCEL]], resize_keyboard=True),
        )
        return

    # Unknown input
    await update.message.reply_text(
        "❌ Please select an action from the keyboard.",
        reply_markup=build_portfolio_actions_keyboard(),
    )


async def handle_balance_tx_message(
    update: Update, context: ContextTypes.DEFAULT_TYPE
) -> None:
    """Handle messages in the balance_tx state (entering deposit/withdrawal amount)."""
    text = (update.message.text or "").strip()

    if text == BTN_CANCEL or text == BTN_BACK:
        # Clear state and return to portfolio actions
        context.user_data.pop("nav", None)
        context.user_data.pop("balance_tx_type", None)
        context.user_data.pop("portfolio_asset", None)
        await update.message.reply_text("❌ Отменено.")
        await show_dashboard(update, context, "XAUUSD")
        return

    # Parse amount
    try:
        amount = float(text)
        if amount <= 0:
            raise ValueError("Amount must be positive")
    except ValueError:
        tx_type = context.user_data.get("balance_tx_type", "DEPOSIT")
        prompt = "💰 Введите сумму пополнения:" if tx_type == "DEPOSIT" else "💸 Введите сумму снятия:"
        await update.message.reply_text(
            "❌ Invalid amount. Please enter a positive number.",
            reply_markup=ReplyKeyboardMarkup([[BTN_CANCEL]], resize_keyboard=True),
        )
        return

    # Process the transaction
    tx_type = context.user_data.get("balance_tx_type", "DEPOSIT")
    asset = context.user_data.get("portfolio_asset", "XAUUSD")

    with db_session() as db:
        from app.portfolio_engine import record_balance_transaction, get_balance_stats
        from app.async_helpers import async_portfolio_summary

        # Record the transaction
        tx = await run_blocking(record_balance_transaction, db, asset, tx_type, amount)
        
        # Get updated stats
        data = await async_portfolio_summary(db, asset)
        text = format_portfolio_for_telegram(data)
        
        # Show success message and updated portfolio
        action_label = "Пополнение" if tx_type == "DEPOSIT" else "Снятие"
        await update.message.reply_text(
            f"✅ {action_label} выполнено: {amount:.2f}$",
            parse_mode="HTML",
        )
        
        # Send updated portfolio stats
        await update.message.reply_text(
            _truncate(text),
            parse_mode="HTML",
        )
        
        # Return to portfolio actions state
        context.user_data["nav"] = "portfolio_actions"
        context.user_data["portfolio_asset"] = asset
        await update.message.reply_text(
            "Выберите действие:",
            reply_markup=build_portfolio_actions_keyboard(),
        )
    except Exception as e:
        logger.exception("handle_balance_tx_message failed")
        await update.message.reply_text(
            f"⚠️ Ошибка выполнения операции: {e}",
            reply_markup=build_portfolio_actions_keyboard(),
        )
    except Exception as e:
        logger.exception("handle_balance_tx_message failed")
        await update.message.reply_text(
            f"⚠️ Ошибка выполнения операции: {e}",
            reply_markup=build_portfolio_actions_keyboard(),
        )


# ---------------------------------------------------------------------------
# Trade History handler
# ---------------------------------------------------------------------------


TRADE_HISTORY_PAGE_SIZE = 5

BTN_HISTORY_PREV = "⬅️ Prev"
BTN_HISTORY_NEXT = "➡️ Next"