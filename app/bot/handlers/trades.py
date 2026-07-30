"""
Trade journal handlers — log trade, close trade, history, statistics.
"""
import logging
from datetime import datetime, timedelta, timezone

from telegram import Update, ReplyKeyboardMarkup
from telegram.ext import ContextTypes

from app.bot.auth import _task_key, _is_authorized, _require_asset
from app.bot.keyboards import (
    BTN_BACK, BTN_CANCEL, BTN_CONFIRM, BTN_PROFIT, BTN_LOSS,
    BTN_BUY, BTN_SELL, BTN_SKIP, BTN_DEPOSIT, BTN_WITHDRAW,
    BTN_HISTORY_PREV, BTN_HISTORY_NEXT, BTN_NEW_TRADE, BTN_TRADE_HISTORY,
    BTN_TRADE_STATS, BTN_ANALYZE_SCREENSHOT,
    build_trade_history_keyboard, build_trade_direction_keyboard,
    build_trade_result_keyboard, build_trade_confirm_keyboard,
    build_close_trade_keyboard, pick_dashboard_keyboard,
)
from app.bot.formatters import _truncate
from app.config import settings
from app.models import get_db, GoldNewsCache
from app.journal_engine import (
    close_trade as journal_close_trade,
    compute_trade_stats as journal_compute_trade_stats,
    get_open_trades as journal_get_open_trades,
    get_recent_trades as journal_get_recent_trades,
    get_trades_count as journal_get_trades_count,
    get_trades_page as journal_get_trades_page,
    log_trade as journal_log_trade,
)
from app.portfolio_engine import get_portfolio_stats
from app.assets import get_asset, normalize_ticker
from app.task_manager import task_manager
from app.bot.utils import _safe_delete_message, _safe_delete_message_by_id

logger = logging.getLogger(__name__)

TELEGRAM_MESSAGE_LIMIT = 4000
TRADE_HISTORY_PAGE_SIZE = 5
DIRECTION_LABEL = {"UP": "\U0001f7e0 Up", "DOWN": "\U0001f534 Down", "NEUTRAL": "\u26aa\ufe0f Neutral"}


async def start_log_trade(
    update: Update, context: ContextTypes.DEFAULT_TYPE, asset: str
) -> None:
    """Start the unified log trade conversation flow."""
    context.user_data["nav"] = "log_trade"
    context.user_data["log_trade_asset"] = asset
    context.user_data["log_trade_step"] = "direction"
    context.user_data["log_trade_data"] = {}

    await update.message.reply_text(
        "📈 <b>Log New Trade</b>\n\nStep 1/7: Direction?",
        parse_mode="HTML",
        reply_markup=build_trade_direction_keyboard(),
    )


async def handle_log_trade_message(
    update: Update, context: ContextTypes.DEFAULT_TYPE
) -> None:
    """Handle messages during the log trade conversation flow."""
    text = (update.message.text or "").strip()

    if text == BTN_CANCEL or text == BTN_BACK:
        # Clear state and return to the Trades submenu
        asset = context.user_data.pop("log_trade_asset", None)
        context.user_data.pop("log_trade_step", None)
        context.user_data.pop("log_trade_data", None)
        await update.message.reply_text("❌ Trade logging cancelled.")
        await show_trades_menu(update, context, asset or "XAUUSD")
        return

    step = context.user_data.get("log_trade_step", "direction")
    trade_data = context.user_data.get("log_trade_data", {})

    if step == "direction":
        if text not in (BTN_BUY, BTN_SELL):
            await update.message.reply_text(
                "❌ Please select Buy or Sell.",
                reply_markup=build_trade_direction_keyboard(),
            )
            return
        trade_data["direction"] = text.upper()
        context.user_data["log_trade_step"] = "entry_price"
        context.user_data["log_trade_data"] = trade_data
        await update.message.reply_text(
            "📝 Step 2/7: Entry price?",
            reply_markup=ReplyKeyboardMarkup([[BTN_CANCEL]], resize_keyboard=True),
        )
        return

    if step == "entry_price":
        try:
            entry_price = float(text)
            if entry_price <= 0:
                raise ValueError("Price must be positive")
            trade_data["entry_price"] = entry_price
            context.user_data["log_trade_step"] = "exit_price"
            context.user_data["log_trade_data"] = trade_data
            await update.message.reply_text(
                "📝 Step 3/7: Exit price?",
                reply_markup=ReplyKeyboardMarkup([[BTN_CANCEL]], resize_keyboard=True),
            )
        except ValueError:
            await update.message.reply_text(
                "❌ Invalid entry price. Please enter a valid number.",
                reply_markup=ReplyKeyboardMarkup([[BTN_CANCEL]], resize_keyboard=True),
            )
        return

    if step == "exit_price":
        try:
            exit_price = float(text)
            if exit_price <= 0:
                raise ValueError("Price must be positive")
            trade_data["exit_price"] = exit_price
            context.user_data["log_trade_step"] = "lot_size"
            context.user_data["log_trade_data"] = trade_data
            await update.message.reply_text(
                "📝 Step 4/7: Lot size?",
                reply_markup=ReplyKeyboardMarkup([[BTN_CANCEL]], resize_keyboard=True),
            )
        except ValueError:
            await update.message.reply_text(
                "❌ Invalid exit price. Please enter a valid number.",
                reply_markup=ReplyKeyboardMarkup([[BTN_CANCEL]], resize_keyboard=True),
            )
        return

    if step == "lot_size":
        try:
            lot_size = float(text)
            if lot_size <= 0:
                raise ValueError("Lot size must be positive")
            trade_data["lot_size"] = lot_size
            context.user_data["log_trade_step"] = "reason"
            context.user_data["log_trade_data"] = trade_data
            await update.message.reply_text(
                "📝 Step 5/7: Reason for entering the trade?\n"
                "(Why did you enter? What was your analysis?)",
                reply_markup=ReplyKeyboardMarkup([[BTN_SKIP, BTN_CANCEL]], resize_keyboard=True),
            )
        except ValueError:
            await update.message.reply_text(
                "❌ Invalid lot size. Please enter a valid number.",
                reply_markup=ReplyKeyboardMarkup([[BTN_CANCEL]], resize_keyboard=True),
            )
        return

    if step == "reason":
        if text.lower() == BTN_SKIP.lower() or text.lower() == "skip":
            trade_data["reason"] = None
        else:
            trade_data["reason"] = text
        context.user_data["log_trade_step"] = "screenshot"
        context.user_data["log_trade_data"] = trade_data
        await update.message.reply_text(
            "📝 Step 6/8: Пришлите скриншот графика для сделки или нажмите Skip.",
            reply_markup=ReplyKeyboardMarkup([[BTN_SKIP, BTN_CANCEL]], resize_keyboard=True),
        )
        return

    if step == "screenshot":
        if text.lower() == BTN_SKIP.lower() or text.lower() == "skip":
            trade_data["screenshot_analysis_id"] = None
            context.user_data["log_trade_step"] = "result"
            context.user_data["log_trade_data"] = trade_data
            await update.message.reply_text(
                "📝 Step 7/8: Result?",
                reply_markup=build_trade_result_keyboard(),
            )
            return
        await update.message.reply_text(
            "❌ Пожалуйста, пришлите фото или нажмите Skip.",
            reply_markup=ReplyKeyboardMarkup([[BTN_SKIP, BTN_CANCEL]], resize_keyboard=True),
        )
        return

    if step == "result":
        if text == BTN_PROFIT:
            trade_data["is_profit"] = True
        elif text == BTN_LOSS:
            trade_data["is_profit"] = False
        else:
            await update.message.reply_text(
                "❌ Please select Profit or Loss.",
                reply_markup=build_trade_result_keyboard(),
            )
            return
        context.user_data["log_trade_step"] = "result_amount"
        context.user_data["log_trade_data"] = trade_data
        await update.message.reply_text(
            "📝 Step 8/8: Result amount?\n"
            "(How much profit/loss in currency units?)",
            reply_markup=ReplyKeyboardMarkup([[BTN_CANCEL]], resize_keyboard=True),
        )
        return

    if step == "result_amount":
        try:
            result_amount = float(text)
            trade_data["result_amount"] = result_amount
            context.user_data["log_trade_step"] = "confirm"
            context.user_data["log_trade_data"] = trade_data

            # Show summary for confirmation
            summary = (
                f"📋 <b>Trade Summary</b>\n"
                f"━━━━━━━━━━━━━━\n"
                f"📊 Direction: {'🟢 ' + trade_data['direction'] if trade_data['direction'] == 'BUY' else '🔴 ' + trade_data['direction']}\n"
                f"💰 Entry Price: <b>{trade_data['entry_price']}</b>\n"
                f"💵 Exit Price: <b>{trade_data['exit_price']}</b>\n"
                f"📏 Lot Size: <b>{trade_data.get('lot_size', 'N/A')}</b>\n"
            )
            if trade_data.get("reason"):
                summary += f"💡 Reason: {trade_data['reason']}\n"
            result_label = "✅ Profit" if trade_data["is_profit"] else "❌ Loss"
            summary += f"📊 Result: {result_label}\n"
            summary += f"💵 Amount: <b>{trade_data['result_amount']}</b>\n"
            summary += f"━━━━━━━━━━━━━━\n"
            summary += "Save this trade?"

            await update.message.reply_text(
                summary,
                parse_mode="HTML",
                reply_markup=build_trade_confirm_keyboard(),
            )
        except ValueError:
            await update.message.reply_text(
                "❌ Invalid result amount. Please enter a valid number.",
                reply_markup=ReplyKeyboardMarkup([[BTN_CANCEL]], resize_keyboard=True),
            )
        return

    if step == "confirm":
        if text == BTN_CONFIRM:
            # Save the trade
            asset_ticker = context.user_data.get("log_trade_asset", "XAUUSD")
            with db_session() as db:
                try:
                    trade = journal_log_trade(
                        db,
                        asset=asset_ticker,
                        direction=trade_data["direction"],
                        entry_price=trade_data["entry_price"],
                        exit_price=trade_data.get("exit_price"),
                        stop_loss=trade_data.get("stop_loss"),
                        take_profit=trade_data.get("take_profit"),
                        strategy_tag=trade_data.get("strategy_tag"),
                        notes=trade_data.get("notes"),
                        reason=trade_data.get("reason"),
                        result_amount=trade_data.get("result_amount"),
                        is_profit=trade_data.get("is_profit"),
                        status="CLOSED",
                        lot_size=trade_data.get("lot_size"),
                    )
                    if trade_data.get("screenshot_analysis_id"):
                        screenshot = db.query(ScreenshotAnalysis).filter(
                            ScreenshotAnalysis.id == trade_data["screenshot_analysis_id"]
                        ).first()
                        if screenshot:
                            screenshot.trade_id = trade.id
                            db.commit()

                    # Clear state
                    context.user_data.pop("log_trade_asset", None)
                    context.user_data.pop("log_trade_step", None)
                    context.user_data.pop("log_trade_data", None)

                    result_emoji = "🟢" if trade.is_profit else "🔴"
                    result_text = "Profit" if trade.is_profit else "Loss"

                    lines = [
                        "✅ <b>Trade Added to History</b>",
                        "━━━━━━━━━━━━━━",
                        f"🆔 Trade ID: <b>{trade.id}</b>",
                        f"📊 Asset: {trade.asset}",
                        f"📈 Direction: {'🟢 BUY' if trade.direction == 'BUY' else '🔴 SELL'}",
                        f"💰 Entry Price: <b>{trade.entry_price}</b>",
                        f"💵 Exit Price: <b>{trade.exit_price}</b>",
                        f"📏 Lot Size: <b>{trade_data.get('lot_size', 'N/A')}</b>",
                    ]
                    if trade.reason:
                        lines.append(f"💡 Reason: {html.escape(trade.reason)}")
                    lines.append(f"{result_emoji} Result: {result_text}")
                    lines.append(f"💵 Amount: <b>{trade.result_amount}</b>")
                    lines.append(f"📊 Return: <b>{trade.result_pct:.2f}%</b>")
                    lines.append("━━━━━━━━━━━━━━")

                    await update.message.reply_text(
                        "\n".join(lines),
                        parse_mode="HTML",
                    )

                    # Return to the Trades submenu instead of intermediate buttons
                    asset_ticker = context.user_data.get("log_trade_asset", "XAUUSD")
                    await show_trades_menu(update, context, asset_ticker)
                except Exception as e:
                    logger.exception("log_trade failed")
                    context.user_data.pop("log_trade_asset", None)
                    context.user_data.pop("log_trade_step", None)
                    context.user_data.pop("log_trade_data", None)
                    await update.message.reply_text(
                        f"⚠️ Error saving trade: {e}",
                    )
                    asset = context.user_data.get("log_trade_asset", "XAUUSD")
                    await show_trades_menu(update, context, asset)
            return
        else:
            await update.message.reply_text(
                "❌ Please select Save or Cancel.",
                reply_markup=build_trade_confirm_keyboard(),
            )
            return

    return


async def handle_open_trade_message(
    update: Update, context: ContextTypes.DEFAULT_TYPE
) -> None:
    """Handle messages during the open trade conversation flow."""
    text = (update.message.text or "").strip()

    if text == BTN_CANCEL or text == BTN_BACK:
        # Clear state and return to dashboard
        asset = context.user_data.pop("open_trade_asset", None)
        context.user_data.pop("open_trade_step", None)
        context.user_data.pop("open_trade_data", None)
        if asset:
            await show_dashboard(update, context, asset)
        else:
            await show_dashboard(update, context, "XAUUSD")
        return

    step = context.user_data.get("open_trade_step", "direction")
    trade_data = context.user_data.get("open_trade_data", {})

    if step == "direction":
        if text not in (BTN_BUY, BTN_SELL):
            await update.message.reply_text(
                "❌ Invalid direction. Please select BUY or SELL.",
                reply_markup=build_direction_keyboard(),
            )
            return
        trade_data["direction"] = text
        context.user_data["open_trade_step"] = "entry_price"
        context.user_data["open_trade_data"] = trade_data
        await update.message.reply_text(
            "Entry price?",
            reply_markup=ReplyKeyboardMarkup([["Cancel"]], resize_keyboard=True),
        )
        return

    if step == "entry_price":
        try:
            entry_price = float(text)
            trade_data["entry_price"] = entry_price
            context.user_data["open_trade_step"] = "stop_loss"
            context.user_data["open_trade_data"] = trade_data
            await update.message.reply_text(
                "Stop Loss? (or type 'skip')",
                reply_markup=build_skip_keyboard(),
            )
        except ValueError:
            await update.message.reply_text(
                "❌ Invalid entry price. Must be a number.",
                reply_markup=ReplyKeyboardMarkup([["Cancel"]], resize_keyboard=True),
            )
        return

    if step == "stop_loss":
        if text.lower() == "skip":
            trade_data["stop_loss"] = None
        else:
            try:
                trade_data["stop_loss"] = float(text)
            except ValueError:
                await update.message.reply_text(
                    "❌ Invalid stop loss. Must be a number or 'skip'.",
                    reply_markup=build_skip_keyboard(),
                )
                return
        context.user_data["open_trade_step"] = "take_profit"
        context.user_data["open_trade_data"] = trade_data
        await update.message.reply_text(
            "Take Profit? (or type 'skip')",
            reply_markup=build_skip_keyboard(),
        )
        return

    if step == "take_profit":
        if text.lower() == "skip":
            trade_data["take_profit"] = None
        else:
            try:
                trade_data["take_profit"] = float(text)
            except ValueError:
                await update.message.reply_text(
                    "❌ Invalid take profit. Must be a number or 'skip'.",
                    reply_markup=build_skip_keyboard(),
                )
                return
        context.user_data["open_trade_step"] = "strategy_tag"
        context.user_data["open_trade_data"] = trade_data
        await update.message.reply_text(
            "Strategy tag? (optional, or 'skip')",
            reply_markup=build_skip_keyboard(),
        )
        return

    if step == "strategy_tag":
        if text.lower() == "skip":
            trade_data["strategy_tag"] = None
        else:
            trade_data["strategy_tag"] = text
        context.user_data["open_trade_step"] = "notes"
        context.user_data["open_trade_data"] = trade_data
        await update.message.reply_text(
            "Notes? (optional, or 'skip')",
            reply_markup=build_skip_keyboard(),
        )
        return

    if step == "notes":
        if text.lower() == "skip":
            trade_data["notes"] = None
        else:
            trade_data["notes"] = text

        # All data collected, create the trade
        asset = context.user_data.get("open_trade_asset", "XAUUSD")
        with db_session() as db:
            try:
                trade = journal_log_trade(
                    db,
                    asset=asset,
                    direction=trade_data["direction"],
                    entry_price=trade_data["entry_price"],
                    stop_loss=trade_data.get("stop_loss"),
                    take_profit=trade_data.get("take_profit"),
                    strategy_tag=trade_data.get("strategy_tag"),
                    notes=trade_data.get("notes"),
                )
                # Clear state after successful creation
                context.user_data.pop("open_trade_asset", None)
                context.user_data.pop("open_trade_step", None)
                context.user_data.pop("open_trade_data", None)

                lines = [
                    "✅ Trade successfully created",
                    "━━━━━━━━━━━━━━",
                    f"🆔 Trade ID: <b>{trade.id}</b>",
                    f"📊 Asset: {trade.asset}",
                    f"📈 Direction: {'🟢 BUY' if trade.direction == 'BUY' else '🔴 SELL'}",
                    f"💰 Entry Price: <b>{trade.entry_price}</b>",
                ]
                if trade.stop_loss is not None:
                    lines.append(f"🛑 Stop Loss: {trade.stop_loss}")
                if trade.take_profit is not None:
                    lines.append(f"🎯 Take Profit: {trade.take_profit}")
                if trade.strategy_tag is not None:
                    lines.append(f"🏷 Strategy Tag: {trade.strategy_tag}")
                lines.append(f"📌 Status: <b>{trade.status}</b>")
                if trade.notes is not None:
                    lines.append(f"📝 Notes: {trade.notes}")

                await update.message.reply_text(
                    "\n".join(lines),
                    parse_mode="HTML",
                )
                await show_dashboard(update, context, asset)
            except Exception as e:
                logger.exception("open_trade failed")
                # Clear state on failure
                context.user_data.pop("open_trade_asset", None)
                context.user_data.pop("open_trade_step", None)
                context.user_data.pop("open_trade_data", None)
                await update.message.reply_text(
                    f"⚠️ Error creating trade: {e}",
                )
                await show_dashboard(update, context, asset)
        return


# ---------------------------------------------------------------------------
# Close Trade conversation flow
# ---------------------------------------------------------------------------


async def start_close_trade(
    update: Update, context: ContextTypes.DEFAULT_TYPE, asset: str
) -> None:
    """Start the close trade conversation flow."""
    context.user_data["nav"] = "close_trade"
    context.user_data["close_trade_asset"] = asset
    context.user_data["close_trade_step"] = "select_trade"

    with db_session() as db:
        open_trades = journal_get_open_trades(db, asset=asset)

    if not open_trades:
        context.user_data.pop("close_trade_asset", None)
        context.user_data.pop("close_trade_step", None)
        context.user_data.pop("close_trade_data", None)
        await update.message.reply_text(
            "No open trades.",
        )
        await show_dashboard(update, context, asset)
        return

    await update.message.reply_text(
        "Select a trade to close:",
        reply_markup=build_close_trade_keyboard(open_trades),
    )


async def show_trade_history_handler(
    update: Update, context: ContextTypes.DEFAULT_TYPE, asset: str, page: int = 0
) -> None:
    """Build and send a page of trade history for XAUUSD (Direction/Entry/Exit/Lot/PnL/Date).

    Each page replaces the previous one: the last-shown history message is
    deleted before the new page is sent, so paging with Prev/Next doesn't
    stack up messages in the chat.
    """
    context.user_data["nav"] = "trade_history"
    context.user_data["trade_history_page"] = page

    old_msg_id = context.user_data.pop("trade_history_msg_id", None)
    if old_msg_id:
        try:
            await _safe_delete_message_by_id(context.bot, update.effective_chat.id, old_msg_id)
        except Exception:
            pass

    status_msg = await update.message.reply_text("⏳ Загружаю историю сделок...")
    with db_session() as db:
        try:
            total = journal_get_trades_count(db, asset="XAUUSD")
            trades = journal_get_trades_page(
                db, asset="XAUUSD", offset=page * TRADE_HISTORY_PAGE_SIZE, limit=TRADE_HISTORY_PAGE_SIZE
            )

            if not trades:
                text = "ℹ️ Пока нет сделок." if page == 0 else "ℹ️ Больше сделок нет."
                has_prev = page > 0
                try:
                    await _safe_delete_message(status_msg)
                except Exception:
                    pass
                sent = await update.message.reply_text(
                    text, reply_markup=build_trade_history_keyboard(has_prev, False)
                )
                context.user_data["trade_history_msg_id"] = sent.message_id
                return

            lines = ["<b>📜 Trade History</b>"]
            for t in trades:
                date_str = (t.closed_at or t.opened_at).strftime("%d.%m.%Y")
                lot_str = f"{t.lot_size}" if t.lot_size is not None else "—"
                if t.status == "OPEN":
                    lines.append(f"🟡 {t.direction} (OPEN)")
                    lines.append(f"Entry: {t.entry_price}  •  Exit: —  •  Lot: {lot_str}")
                    lines.append(f"P/L: —  •  {date_str}")
                else:
                    if t.result_pct is not None and t.result_pct > 0:
                        emoji, sign = "🟢", "+"
                    else:
                        emoji, sign = "🔴", ""
                    pnl = f"{sign}{t.result_pct:.2f}%" if t.result_pct is not None else "—"
                    if t.result_amount is not None:
                        pnl += f" ({sign}{t.result_amount})"
                    lines.append(f"{emoji} {t.direction}")
                    lines.append(f"Entry: {t.entry_price}  •  Exit: {t.exit_price}  •  Lot: {lot_str}")
                    lines.append(f"P/L: {pnl}  •  {date_str}")
                lines.append("")  # spacer between trades

            if lines and lines[-1] == "":
                lines = lines[:-1]

            has_prev = page > 0
            has_next = (page + 1) * TRADE_HISTORY_PAGE_SIZE < total
            lines.append("")
            lines.append(f"Page {page + 1} / {max(1, -(-total // TRADE_HISTORY_PAGE_SIZE))}")

            try:
                await _safe_delete_message(status_msg)
            except Exception:
                pass
            sent = await update.message.reply_text(
                _truncate("\n".join(lines)),
                parse_mode="HTML",
                reply_markup=build_trade_history_keyboard(has_prev, has_next),
            )
            context.user_data["trade_history_msg_id"] = sent.message_id
        except Exception as e:
            logger.exception("show_trade_history_handler failed")
            try:
                await status_msg.edit_text(f"⚠️ Не удалось загрузить историю сделок: {e}")
            except Exception:
                await _safe_delete_message(status_msg)
                await update.message.reply_text(f"⚠️ Не удалось загрузить историю сделок: {e}")


async def show_trade_statistics_handler(
    update: Update, context: ContextTypes.DEFAULT_TYPE, asset: str
) -> None:
    """Build and send journal statistics computed from existing trade history."""
    status_msg = await update.message.reply_text("⏳ Считаю статистику...")
    with db_session() as db:
        try:
            stats = journal_compute_trade_stats(db, asset="XAUUSD")

        def _pct(v):
            return "—" if v is None else f"{v:+.2f}%" if v != 0 else "0.00%"

        def _val(v):
            return "—" if v is None else str(v)

        lines = [
            "<b>📊 Trade Statistics</b>",
            "━━━━━━━━━━━━━━",
            f"• Total Trades: <b>{stats['total_trades']}</b>",
            f"• Win Rate: <b>{_val(stats['win_rate_pct'])}{'%' if stats['win_rate_pct'] is not None else ''}</b>",
            f"• Wins: <b>{stats['wins']}</b>",
            f"• Losses: <b>{stats['losses']}</b>",
            f"• Total Profit: <b>{_pct(stats['total_profit_pct'])}</b>",
            f"• Total Loss: <b>{_pct(stats['total_loss_pct'])}</b>",
            f"• Net Profit: <b>{_pct(stats['net_profit_pct'])}</b>",
            f"• Average RR: <b>{_val(stats['avg_rr'])}</b>",
            f"• Average Trade: <b>{_pct(stats['avg_trade_pct'])}</b>",
            f"• Best Trade: <b>{_pct(stats['best_trade_pct'])}</b>",
            f"• Worst Trade: <b>{_pct(stats['worst_trade_pct'])}</b>",
            f"• Current Streak: <b>{stats['current_streak']}</b>",
            "━━━━━━━━━━━━━━",
        ]

        try:
            await status_msg.edit_text("\n".join(lines), parse_mode="HTML")
        except Exception:
            await _safe_delete_message(status_msg)
            await update.message.reply_text("\n".join(lines), parse_mode="HTML")
        except Exception as e:
            logger.exception("show_trade_statistics_handler failed")
            try:
                await status_msg.edit_text(f"⚠️ Не удалось посчитать статистику: {e}")
            except Exception:
                await _safe_delete_message(status_msg)
                await update.message.reply_text(f"⚠️ Не удалось посчитать статистику: {e}")


# ---------------------------------------------------------------------------
# Analyze Screenshot (independent from New Trade)
# ---------------------------------------------------------------------------


async def handle_close_trade_message(
    update: Update, context: ContextTypes.DEFAULT_TYPE
) -> None:
    """Handle messages during the close trade conversation flow."""
    text = (update.message.text or "").strip()

    if text == BTN_CANCEL or text == BTN_BACK:
        # Clear state and return to dashboard
        asset = context.user_data.pop("close_trade_asset", None)
        context.user_data.pop("close_trade_step", None)
        context.user_data.pop("close_trade_data", None)
        if asset:
            await show_dashboard(update, context, asset)
        else:
            await show_dashboard(update, context, "XAUUSD")
        return

    step = context.user_data.get("close_trade_step", "select_trade")
    trade_data = context.user_data.get("close_trade_data", {})

    if step == "select_trade":
        # Parse the selected trade from button text like "BUY @4010" or "SELL @4045"
        # Extract entry price from the button text
        if "@" not in text:
            with db_session() as db:
                open_trades = journal_get_open_trades(db, asset=context.user_data.get("close_trade_asset"))
            await update.message.reply_text(
                "❌ Invalid selection. Please select a trade from the list.",
                reply_markup=build_close_trade_keyboard(open_trades),
            )
            return

        try:
            entry_price_str = text.split("@")[1].strip()
            entry_price = float(entry_price_str)
        except (IndexError, ValueError):
            with db_session() as db:
                open_trades = journal_get_open_trades(db, asset=context.user_data.get("close_trade_asset"))
            await update.message.reply_text(
                "❌ Invalid selection. Please select a trade from the list.",
                reply_markup=build_close_trade_keyboard(open_trades),
            )
            return

        asset = context.user_data.get("close_trade_asset", "XAUUSD")
        with db_session() as db:
            open_trades = journal_get_open_trades(db, asset=asset)
            # Find the trade with matching entry price
            selected_trade = None
            for trade in open_trades:
                if trade.entry_price == entry_price:
                    selected_trade = trade
                    break

            if selected_trade is None:
                context.user_data.pop("close_trade_asset", None)
                context.user_data.pop("close_trade_step", None)
                context.user_data.pop("close_trade_data", None)
                await update.message.reply_text(
                    "Trade not found or already closed.",
                )
                await show_dashboard(update, context, asset)
                return

            trade_data["trade_id"] = selected_trade.id
            context.user_data["close_trade_step"] = "exit_price"
            context.user_data["close_trade_data"] = trade_data
            await update.message.reply_text(
                "Exit price?",
                reply_markup=ReplyKeyboardMarkup([["Cancel"]], resize_keyboard=True),
            )
        return

    if step == "exit_price":
        try:
            exit_price = float(text)
            trade_data["exit_price"] = exit_price
            context.user_data["close_trade_step"] = "notes"
            context.user_data["close_trade_data"] = trade_data
            await update.message.reply_text(
                "Notes? (optional, or type 'skip')",
                reply_markup=build_skip_keyboard(),
            )
        except ValueError:
            await update.message.reply_text(
                "❌ Invalid exit price. Must be a number.",
                reply_markup=ReplyKeyboardMarkup([["Cancel"]], resize_keyboard=True),
            )
        return

    if step == "notes":
        if text.lower() == "skip":
            trade_data["notes"] = None
        else:
            trade_data["notes"] = text

        trade_id = trade_data.get("trade_id")
        exit_price = trade_data.get("exit_price")
        notes = trade_data.get("notes")
        # FIX: `asset` was previously only defined in the "select_trade" step,
        # so this step raised "cannot access local variable 'asset'" as soon
        # as it needed it (in the success path, the not-found path, and the
        # except block below). Re-derive it here from the same place every
        # other step in this flow already reads it from.
        asset = context.user_data.get("close_trade_asset", "XAUUSD")

        with db_session() as db:
            try:
                trade = journal_close_trade(db, trade_id=trade_id, exit_price=exit_price, notes=notes)
                if trade is None:
                    context.user_data.pop("close_trade_asset", None)
                    context.user_data.pop("close_trade_step", None)
                    context.user_data.pop("close_trade_data", None)
                    await update.message.reply_text(
                        "Trade not found or already closed.",
                    )
                    await show_dashboard(update, context, asset)
                    return

                # Clear state after successful close
                context.user_data.pop("close_trade_asset", None)
                context.user_data.pop("close_trade_step", None)
                context.user_data.pop("close_trade_data", None)

                result_emoji = "🟢 Profit" if trade.result_pct > 0 else "🔴 Loss"
                lines = [
                    "✅ Trade Closed",
                    "━━━━━━━━━━━━━━",
                    f"🆔 Trade ID: <b>{trade.id}</b>",
                    f"📊 Direction: {'🟢 BUY' if trade.direction == 'BUY' else '🔴 SELL'}",
                    f"💰 Entry Price: <b>{trade.entry_price}</b>",
                    f"💵 Exit Price: <b>{trade.exit_price}</b>",
                    f"📊 Result: <b>{trade.result_pct:.2f}%</b>",
                    f"📌 Status: <b>{trade.status}</b>",
                    f"{result_emoji}",
                ]
                await update.message.reply_text(
                    "\n".join(lines),
                    parse_mode="HTML",
                )
                await show_dashboard(update, context, asset)
            except Exception as e:
                logger.exception("close_trade failed")
                context.user_data.pop("close_trade_asset", None)
                context.user_data.pop("close_trade_step", None)
                context.user_data.pop("close_trade_data", None)
                await update.message.reply_text(
                    f"⚠️ Error closing trade: {e}",
                )
                await show_dashboard(update, context, asset)
        return


# ---------------------------------------------------------------------------
# Message router (single entry point — no duplicated handlers)
# ---------------------------------------------------------------------------

_DASHBOARD_ACTIONS: dict[str, object] = {
    BTN_JARVIS_HOME: show_jarvis_home_handler,
    BTN_MORNING_BRIEFING: show_morning_briefing_handler,
    BTN_LATEST_SIGNAL: show_latest_signal,
    BTN_LATEST_NEWS: show_latest_news,
    BTN_AI_ANALYSIS: analyze_asset,
    BTN_RSI: show_rsi,
    BTN_TECHNICAL: show_technical_analysis,
    BTN_SIGNAL_HISTORY: show_signal_history,
    BTN_REFRESH: refresh_asset,
    BTN_ACCURACY: show_accuracy,
    BTN_PORTFOLIO: show_portfolio_handler,
    BTN_ECONOMIC_CALENDAR: show_economic_calendar_handler,
    BTN_TRADES: show_trades_menu,
    BTN_MARKET_OVERVIEW: show_market_overview_handler,
    BTN_AI_JARVIS: start_ai_chat,
    BTN_NEWS: show_gold_news_handler,  # replaced placeholder with live Gold news feed
    BTN_MARKET_ANALYSIS: show_market_analysis_handler,
    BTN_CHART_ANALYSIS: show_chart_analysis_placeholder,
    BTN_CROWD_SENTIMENT: show_crowd_sentiment_placeholder,
    BTN_MARKET_HISTORY: show_market_history_placeholder,
}