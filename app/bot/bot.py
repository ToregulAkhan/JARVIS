"""
Bot setup and routing — build_bot_app, start_bot_in_background, stop_bot,
and the main route_message dispatcher.
"""
import asyncio
import logging
import random
import threading

from telegram import InlineKeyboardButton, InlineKeyboardMarkup, ReplyKeyboardMarkup, Update
from telegram.ext import Application, CallbackQueryHandler, CommandHandler, ContextTypes, MessageHandler, filters
from telegram.request import HTTPXRequest

from app.bot.auth import _is_authorized, _require_asset, _task_key
from app.assets import BTN_ACCURACY
from app.bot.keyboards import (
    BTN_BACK, BTN_MORNING_BRIEFING, BTN_MARKET_OVERVIEW,
    BTN_AI_JARVIS, BTN_NEWS, BTN_MARKET_ANALYSIS, BTN_ECONOMIC_CALENDAR,
    BTN_TRADES, BTN_CHART_ANALYSIS, BTN_CROWD_SENTIMENT, BTN_MARKET_HISTORY,
    BTN_PORTFOLIO,
    BTN_LATEST_SIGNAL, BTN_LATEST_NEWS,
    BTN_AI_ANALYSIS, BTN_RSI, BTN_TECHNICAL, BTN_SIGNAL_HISTORY, BTN_REFRESH,
    BTN_TRADE_HISTORY, BTN_JARVIS_HOME,
    BTN_HISTORY_NEXT, BTN_HISTORY_PREV,
    BTN_ANALYZE_SCREENSHOT, BTN_TRADE_STATS, BTN_NEW_TRADE,
    BTN_STATS_OVERVIEW, BTN_STATS_BY_STRATEGY, BTN_STATS_BY_TIME,
    BTN_SIMILAR_SITUATIONS,
)
from app.bot.utils import _safe_delete_message
from app.config import settings
from app.models import db_session
from app.task_manager import task_manager
from app.journal_engine import (
    get_recent_trades as journal_get_recent_trades,
    log_trade as journal_log_trade,
    close_trade as journal_close_trade,
)

# Import handler modules
from app.bot.handlers.menu import (
    show_main_menu, show_dashboard, show_trades_menu, show_placeholder,
    show_morning_briefing_handler, handle_back, get_main_menu_action,
    _JARVIS_MOTIVATIONAL_QUOTES,
)
from app.bot.handlers.signals import (
    show_latest_signal, analyze_asset, refresh_asset,
    show_accuracy, show_signal_history, show_rsi, show_technical_analysis,
    show_crowd_sentiment_handler,
)
from app.bot.handlers.market import (
    show_market_overview_handler, show_market_analysis_handler,
    handle_market_history_query, show_economic_calendar_handler,
)
from app.bot.handlers.portfolio import (
    show_portfolio_handler, handle_portfolio_actions_message, handle_balance_tx_message,
)
from app.bot.handlers.trades import (
    start_log_trade, handle_log_trade_message,
    show_trade_history_handler, show_trade_statistics_handler,
)
from app.bot.handlers.screenshots import (
    start_analyze_screenshot, route_photo_message,
    show_chart_analysis_handler,
)
from app.bot.handlers.similar_situations import (
    start_similar_situations, handle_similar_situations_query,
)
from app.bot.handlers.ai_chat import (
    start_ai_chat, handle_ai_chat_message,
)
from app.bot.handlers.news import (
    show_latest_news, show_gold_news_handler,
    _handle_gold_period_selection,
)
from app.voice_helpers import transcribe_voice_message

logger = logging.getLogger(__name__)

TELEGRAM_MESSAGE_LIMIT = 4000
TRADE_HISTORY_PAGE_SIZE = 5

# ---------------------------------------------------------------------------
# Placeholder / JARVIS Home handler
# ---------------------------------------------------------------------------


async def show_jarvis_home_handler(
    update: Update, context: ContextTypes.DEFAULT_TYPE, asset: str
) -> None:
    """Send a motivational quote (no keyboard flicker) then re-show the Gold dashboard."""
    await update.message.reply_text(random.choice(_JARVIS_MOTIVATIONAL_QUOTES))
    await show_dashboard(update, context, "XAUUSD")


# ---------------------------------------------------------------------------
# Gold News handler (for the Gold dashboard News button)
# ---------------------------------------------------------------------------

# Financial keywords that must remain in English during translation
_GOLD_NEWS_ENGLISH_KEYWORDS = [
    "Fed", "FOMC", "ECB", "BOJ", "BOE", "SNB",
    "USD", "EUR", "GBP", "JPY", "CHF", "AUD", "CAD", "NZD",
    "CPI", "PPI", "NFP", "GDP", "PCE", "PMI",
    "Gold", "XAUUSD", "XAU",
    "ETF", "Treasury", "Treasuries",
    "NYSE", "NASDAQ", "S&P 500", "SPX",
    "OPEC", "WTO", "IMF",
]

# Map common source names to country flags
_GOLD_NEWS_SOURCE_COUNTRY: dict[str, str] = {
    "investing": "🇺🇸",
    "reuters": "🇬🇧",
    "forexlive": "🇺🇸",
    "cointelegraph": "🇺🇸",
    "bloomberg": "🇺🇸",
    "cnbc": "🇺🇸",
    "marketwatch": "🇺🇸",
    "financial times": "🇬🇧",
    "ft": "🇬🇧",
    "bbc": "🇬🇧",
    "wsj": "🇺🇸",
    "zero hedge": "🇺🇸",
    "dailyfx": "🇺🇸",
    "fxstreet": "🇪🇸",
}

_AI_COMBINED_PROMPT = (
    "You are filtering financial news for a Gold (XAUUSD) trading terminal. "
    "Given this headline: '{title}' — determine whether it has a DIRECT, "
    "MATERIAL impact on Gold/XAUUSD price specifically (not just because it "
    "mentions USD, EUR, GBP, or a generic macro topic — the news must actually "
    "matter for Gold). If relevant_to_gold is true, also classify the severity "
    "of this news for Gold trading as either \"CRITICAL\" (major, market-moving "
    "event — e.g. central bank rate decisions, war/conflict escalation, major "
    "CPI/NFP surprises, extreme volatility triggers) or \"HIGH\" (clearly "
    "relevant and worth knowing, but not an extreme market mover — e.g. routine "
    "data releases in line with expectations, minor central bank commentary, "
    "moderate technical levels). Only these two values are allowed for severity "
    "when relevant_to_gold is true. Then translate the headline into natural Russian. Keep "
    "these terms unchanged in the translation: "
    f"{', '.join(_GOLD_NEWS_ENGLISH_KEYWORDS)}. "
    "Respond with ONLY this JSON, no other text: "
    '{{"relevant_to_gold": true or false, "severity": "CRITICAL" or "HIGH", "translated_title": "..."}}. '
    "Respond with ONLY the JSON object below. Do not include any explanation, preamble, safety notice, or text before or after the JSON. Do not use markdown code fences."
)


async def show_market_history_placeholder(
    update: Update, context: ContextTypes.DEFAULT_TYPE, asset: str
) -> None:
    context.user_data["nav"] = "market_history"
    await update.message.reply_text(
        "🧠 <b>Market History</b>\n\n"
        "Что вы хотите узнать?\n\n"
        "• Пришлите скриншот графика\n"
        "• Или опишите ситуацию текстом\n"
        "• Или пришлите и то, и другое вместе",
        parse_mode="HTML",
        reply_markup=ReplyKeyboardMarkup([[BTN_BACK]], resize_keyboard=True),
    )


# ---------------------------------------------------------------------------
# /start command
# ---------------------------------------------------------------------------


async def start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await _is_authorized(update):
        return
    await update.message.reply_text(
        "🤖 Welcome to <b>JARVIS</b>.\n"
        "Your AI-powered market command center.",
        parse_mode="HTML",
    )
    # Go directly to XAUUSD (Gold) dashboard
    await show_dashboard(update, context, "XAUUSD")


# Long-running dashboard actions that run via task_manager (background)
# so the bot stays responsive. Quick DB-only actions run inline.
LONG_RUNNING_ACTIONS: set[str] = {
    BTN_MORNING_BRIEFING,
    BTN_AI_ANALYSIS,
    BTN_REFRESH,
    BTN_MARKET_OVERVIEW,
    BTN_MARKET_ANALYSIS,
    BTN_AI_JARVIS,
    BTN_NEWS,
    BTN_PORTFOLIO,
}

# Dashboard action router: maps button text -> handler(update, context, asset)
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
    BTN_NEWS: show_gold_news_handler,
    BTN_MARKET_ANALYSIS: show_market_analysis_handler,
    BTN_CHART_ANALYSIS: show_chart_analysis_handler,
    BTN_CROWD_SENTIMENT: show_crowd_sentiment_handler,
    BTN_MARKET_HISTORY: show_market_history_placeholder,
    BTN_SIMILAR_SITUATIONS: start_similar_situations,
}



# ---------------------------------------------------------------------------
# Main message router
# ---------------------------------------------------------------------------


async def route_message(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await _is_authorized(update):
        return

    text = (update.message.text or "").strip()
    if not text:
        return

    if text == BTN_BACK:
        await handle_back(update, context)
        return

    nav = context.user_data.get("nav", "main")

    if nav == "gold_period_menu":
        await task_manager.start(
            _task_key(update),
            lambda: _handle_gold_period_selection(update, context),
            label=f"AI News Analysis [{text}]",
        )
        return

    if nav == "main":
        action = get_main_menu_action(text)
        if action == "morning_briefing":
            await show_morning_briefing_handler(update, context, "XAUUSD")
            return
        if action == "market_overview":
            await show_market_overview_handler(update, context, "XAUUSD")
            return
        if action == "market_analysis":
            await show_market_analysis_handler(update, context, "XAUUSD")
            return
        if action == "portfolio":
            await show_portfolio_handler(update, context, "XAUUSD")
            return
        if action == "market_history":
            await show_market_history_placeholder(update, context, "XAUUSD")
            return
        if action and action.startswith("placeholder:"):
            await show_placeholder(update, context, action.split(":", 1)[1])
            return
        await show_main_menu(update, context, hint=True)
        return

    # nav == "category" is now unreachable since /start goes directly to XAUUSD dashboard

    if nav == "dashboard":
        asset = _require_asset(context)
        if not asset:
            await show_main_menu(update, context)
            return

        action = _DASHBOARD_ACTIONS.get(text)
        if action:
            key = _task_key(update)
            if text in LONG_RUNNING_ACTIONS:
                # Cancels whatever was previously running for this chat
                # (long or otherwise) and starts this one in the
                # background — the handler returns immediately, so the
                # bot stays responsive to the very next button press.
                await task_manager.start(
                    key,
                    lambda: action(update, context, asset),
                    label=f"{text} [{asset}]",
                )
            else:
                # Quick, DB-only action: still cancel any long task that
                # might be running (per the requirement that switching
                # screens always interrupts prior work), then just run it.
                await task_manager.cancel(key, reason=f"switched to {text}")
                await action(update, context, asset)
            return

        await show_dashboard(update, context, asset, hint=True)
        return

    # nav == "other_assets" is now unreachable since /start goes directly to XAUUSD dashboard

    if nav == "trades_menu":
        asset = _require_asset(context) or "XAUUSD"
        key = _task_key(update)

        if text == BTN_NEW_TRADE:
            await task_manager.cancel(key, reason="switched to New Trade")
            await start_log_trade(update, context, asset)
            return
        if text == BTN_TRADE_HISTORY:
            await task_manager.cancel(key, reason="switched to Trade History")
            await show_trade_history_handler(update, context, asset, page=0)
            return
        if text == BTN_TRADE_STATS:
            await task_manager.cancel(key, reason="switched to Statistics")
            await show_trade_statistics_handler(update, context, asset, view="overview")
            return
        if text == BTN_STATS_OVERVIEW:
            await task_manager.cancel(key, reason="switched to Statistics overview")
            await show_trade_statistics_handler(update, context, asset, view="overview")
            return
        if text == BTN_STATS_BY_STRATEGY:
            await task_manager.cancel(key, reason="switched to Statistics by strategy")
            await show_trade_statistics_handler(update, context, asset, view="by_strategy")
            return
        if text == BTN_STATS_BY_TIME:
            await task_manager.cancel(key, reason="switched to Statistics by time")
            await show_trade_statistics_handler(update, context, asset, view="by_time")
            return
        if text == BTN_ANALYZE_SCREENSHOT:
            await task_manager.cancel(key, reason="switched to Analyze Screenshot")
            await start_analyze_screenshot(update, context, asset)
            return

        await show_trades_menu(update, context, asset, hint=True)
        return

    if nav == "trade_history":
        asset = _require_asset(context) or "XAUUSD"
        page = context.user_data.get("trade_history_page", 0)

        if text == BTN_HISTORY_NEXT:
            await show_trade_history_handler(update, context, asset, page=page + 1)
            try:
                await _safe_delete_message(update.message)
            except Exception:
                pass
            return
        if text == BTN_HISTORY_PREV:
            await show_trade_history_handler(update, context, asset, page=max(0, page - 1))
            try:
                await _safe_delete_message(update.message)
            except Exception:
                pass
            return

        await show_trades_menu(update, context, asset, hint=True)
        return

    if nav == "analyze_screenshot":
        # Only BTN_BACK is meaningful here as text; it's handled above.
        # Any other text while waiting for a photo gets a gentle nudge.
        await update.message.reply_text(
            "📷 Пришлите скриншот графика (фото), чтобы получить анализ.",
            reply_markup=ReplyKeyboardMarkup([[BTN_BACK]], resize_keyboard=True),
        )
        return

    if nav == "market_history":
        await handle_market_history_query(update, context, text=text)
        return

    if nav == "similar_situations":
        await handle_similar_situations_query(update, context, text=text)
        return

    if nav == "log_trade":
        await handle_log_trade_message(update, context)
        return

    if nav == "portfolio_actions":
        await handle_portfolio_actions_message(update, context)
        return

    if nav == "balance_tx":
        await handle_balance_tx_message(update, context)
        return

    if nav == "ai_chat":
        await handle_ai_chat_message(update, context)
        return

    await show_main_menu(update, context, hint=True)


# ---------------------------------------------------------------------------
# Voice messages — transcription as an alternate text input
# ---------------------------------------------------------------------------


# Nav flows where a voice message is meaningful. Everywhere else a voice
# message is silently ignored, matching the existing behaviour for photos
# sent outside recognized flows.
_VOICE_ENABLED_NAVS = ("ai_chat", "similar_situations", "log_trade")

_VOICE_STATUS_TEXT = "🎙 Распознаю голосовое..."
_VOICE_FAIL_TEXT = (
    "⚠️ Не удалось распознать голосовое сообщение, "
    "попробуйте ещё раз или напишите текстом."
)


async def route_voice_message(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Entry point for incoming voice messages.

    Voice is just an alternative input channel: we transcribe the message and
    then feed the resulting text through the SAME route_message dispatcher as a
    typed message. So the behaviour depends on the user's current nav state
    (ai_chat / similar_situations / log_trade) exactly like text does — no
    separate per-flow logic here.
    """
    if not await _is_authorized(update):
        return
    if update.message.voice is None:
        return

    nav = context.user_data.get("nav", "main")
    if nav not in _VOICE_ENABLED_NAVS:
        return

    status_msg = await update.message.reply_text(_VOICE_STATUS_TEXT)
    transcribed = await transcribe_voice_message(update, context)

    if not transcribed:
        try:
            await status_msg.edit_text(_VOICE_FAIL_TEXT)
        except Exception:
            await _safe_delete_message(status_msg)
        return

    # User feedback: replace the status with what was actually recognized.
    try:
        await status_msg.edit_text(f"🎙 {transcribed}")
    except Exception:
        await _safe_delete_message(status_msg)

    # Feed the transcribed text into the same dispatcher the text path uses.
    # telegram.Message freezes its attributes after construction; unfreezing
    # lets us inject the transcript so the shared handlers read it from
    # update.message.text like any typed message.
    update.message._frozen = False
    update.message.text = transcribed
    await route_message(update, context)


# ---------------------------------------------------------------------------
# Trade journal slash commands
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# /logtrade command
# ---------------------------------------------------------------------------


async def cmd_logtrade(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Usage: /logtrade <asset> <BUY|SELL> <entry_price> [stop_loss] [take_profit]"""
    if not await _is_authorized(update):
        return

    args = context.args
    if len(args) < 3:
        await update.message.reply_text(
            "Usage:\n"
            "<code>/logtrade <asset> <BUY|SELL> <entry_price> "
            "[stop_loss] [take_profit]</code>\n\n"
            "Example:\n"
            "<code>/logtrade XAUUSD BUY 4010 3990 4050</code>",
            parse_mode="HTML",
        )
        return

    asset = args[0].upper()
    direction = args[1].upper()
    if direction not in ("BUY", "SELL"):
        await update.message.reply_text(
            "❌ Direction must be <b>BUY</b> or <b>SELL</b>.", parse_mode="HTML"
        )
        return

    try:
        entry_price = float(args[2])
    except ValueError:
        await update.message.reply_text(
            "❌ Invalid entry price. Must be a number.", parse_mode="HTML"
        )
        return

    stop_loss: float | None = None
    take_profit: float | None = None
    if len(args) >= 4:
        try:
            stop_loss = float(args[3])
        except ValueError:
            await update.message.reply_text(
                "❌ Invalid stop loss. Must be a number.", parse_mode="HTML"
            )
            return
    if len(args) >= 5:
        try:
            take_profit = float(args[4])
        except ValueError:
            await update.message.reply_text(
                "❌ Invalid take profit. Must be a number.", parse_mode="HTML"
            )
            return

    status_msg = await update.message.reply_text("⏳ Создаю сделку...")

    with db_session() as db:
        try:
            trade = journal_log_trade(
                db,
                asset=asset,
                direction=direction,
                entry_price=entry_price,
                stop_loss=stop_loss,
                take_profit=take_profit,
            )
            lines = [
                "✅ <b>Trade Logged</b>",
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
            lines.append(f"📌 Status: <b>{trade.status}</b>")
            try:
                await status_msg.edit_text("\n".join(lines), parse_mode="HTML")
            except Exception:
                await _safe_delete_message(status_msg)
                await update.message.reply_text("\n".join(lines), parse_mode="HTML")
        except Exception as e:
            logger.exception("cmd_logtrade failed")
            try:
                await status_msg.edit_text(f"⚠️ Не удалось создать сделку: {e}")
            except Exception:
                await _safe_delete_message(status_msg)
                await update.message.reply_text(f"⚠️ Не удалось создать сделку: {e}")


# ---------------------------------------------------------------------------
# /closetrade command
# ---------------------------------------------------------------------------


async def cmd_closetrade(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Usage: /closetrade <trade_id> <exit_price>"""
    if not await _is_authorized(update):
        return

    args = context.args
    if len(args) < 2:
        await update.message.reply_text(
            "Usage:\n"
            "<code>/closetrade <trade_id> <exit_price></code>\n\n"
            "Example:\n"
            "<code>/closetrade 15 4025</code>",
            parse_mode="HTML",
        )
        return

    try:
        trade_id = int(args[0])
    except ValueError:
        await update.message.reply_text(
            "❌ Invalid trade ID. Must be a number.", parse_mode="HTML"
        )
        return

    try:
        exit_price = float(args[1])
    except ValueError:
        await update.message.reply_text(
            "❌ Invalid exit price. Must be a number.", parse_mode="HTML"
        )
        return

    notes = " ".join(args[2:]) if len(args) > 2 else None

    status_msg = await update.message.reply_text("⏳ Закрываю сделку...")

    with db_session() as db:
        try:
            trade = journal_close_trade(db, trade_id=trade_id, exit_price=exit_price, notes=notes)
            if trade is None:
                try:
                    await status_msg.edit_text("❌ Сделка не найдена или уже закрыта.", parse_mode="HTML")
                except Exception:
                    await _safe_delete_message(status_msg)
                    await update.message.reply_text("❌ Сделка не найдена или уже закрыта.", parse_mode="HTML")
                return

            win = trade.result_pct is not None and trade.result_pct > 0
            emoji = "✅" if win else "❌"
            lines = [
                f"{emoji} <b>Trade Closed</b>",
                "━━━━━━━━━━━━━━",
                f"🆔 Trade ID: <b>{trade.id}</b>",
                f"📊 Asset: {trade.asset}",
                f"📈 Direction: {'🟢 BUY' if trade.direction == 'BUY' else '🔴 SELL'}",
                f"💰 Entry Price: {trade.entry_price}",
                f"💵 Exit Price: <b>{trade.exit_price}</b>",
                f"📊 Result: <b>{trade.result_pct:.2f}%</b>",
                f"📌 Status: <b>{trade.status}</b>",
            ]
            try:
                await status_msg.edit_text("\n".join(lines), parse_mode="HTML")
            except Exception:
                await _safe_delete_message(status_msg)
                await update.message.reply_text("\n".join(lines), parse_mode="HTML")
        except Exception as e:
            logger.exception("cmd_closetrade failed")
            try:
                await status_msg.edit_text(f"⚠️ Не удалось закрыть сделку: {e}")
            except Exception:
                await _safe_delete_message(status_msg)
                await update.message.reply_text(f"⚠️ Не удалось закрыть сделку: {e}")


# ---------------------------------------------------------------------------
# /trades command
# ---------------------------------------------------------------------------


async def cmd_trades(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Usage: /trades"""
    if not await _is_authorized(update):
        return

    status_msg = await update.message.reply_text("⏳ Загружаю историю сделок...")

    with db_session() as db:
        try:
            trades = journal_get_recent_trades(db, limit=10)
            if not trades:
                try:
                    await status_msg.edit_text("📭 В журнале пока нет сделок.", parse_mode="HTML")
                except Exception:
                    await _safe_delete_message(status_msg)
                    await update.message.reply_text("📭 В журнале пока нет сделок.", parse_mode="HTML")
                return

            lines = ["📋 <b>Recent Trades</b>", "━━━━━━━━━━━━━━"]
            for t in trades:
                direction_emoji = "🟢" if t.direction == "BUY" else "🔴"
                status_emoji = "🟢" if t.status == "OPEN" else "🔵"
                result_str = ""
                if t.result_pct is not None:
                    sign = "+" if t.result_pct >= 0 else ""
                    result_str = f" | {sign}{t.result_pct:.2f}%"
                lines.append(
                    f"#{t.id} {t.asset} {direction_emoji} {t.direction} "
                    f"{status_emoji} {t.status}{result_str}"
                )

            try:
                await status_msg.edit_text("\n".join(lines), parse_mode="HTML")
            except Exception:
                await _safe_delete_message(status_msg)
                await update.message.reply_text("\n".join(lines), parse_mode="HTML")
        except Exception as e:
            logger.exception("cmd_trades failed")
            try:
                await status_msg.edit_text(f"⚠️ Не удалось загрузить историю сделок: {e}")
            except Exception:
                await _safe_delete_message(status_msg)
                await update.message.reply_text(f"⚠️ Не удалось загрузить историю сделок: {e}")


# ---------------------------------------------------------------------------
# Inline callback: Zone-to-Zone signal «Вошёл в сделку»
# ---------------------------------------------------------------------------


async def handle_zone_signal_callback(
    update: Update, context: ContextTypes.DEFAULT_TYPE
) -> None:
    """Record a ZoneSignal into the JARVIS trade journal when the user taps «Вошёл в сделку»."""
    query = update.callback_query
    if query is None:
        return

    if not await _is_authorized(update):
        try:
            await query.answer("⛔ Access denied.", show_alert=True)
        except Exception:
            pass
        return

    data = (query.data or "").strip()
    if not data.startswith("zone_enter:"):
        await query.answer()
        return

    try:
        zone_signal_id = int(data.split(":", 1)[1])
    except ValueError:
        await query.answer("❌ Неверный ID сигнала.", show_alert=True)
        return

    from app.zone_signal_engine import record_zone_signal_trade

    with db_session() as db:
        trade, created, message = record_zone_signal_trade(db, zone_signal_id)

    if trade is None:
        await query.answer("Сигнал не найден.", show_alert=True)
        return

    toast = f"Сделка #{trade.id} записана в журнал!" if created else f"Уже в журнале (#{trade.id})"
    try:
        await query.answer(toast, show_alert=False)
    except Exception:
        pass

    try:
        done_markup = InlineKeyboardMarkup(
            [[InlineKeyboardButton(f"📌 В журнале (Trade #{trade.id})", callback_data=f"zone_entered:{trade.id}")]]
        )
        await query.edit_message_reply_markup(reply_markup=done_markup)
    except Exception:
        pass

    if query.message is not None:
        try:
            await query.message.reply_text(message, parse_mode="HTML")
        except Exception:
            pass


# ---------------------------------------------------------------------------
# Inline callback: Zone Strategy Version activation / rejection (Stage 3)
# ---------------------------------------------------------------------------


async def handle_zone_version_callback(
    update: Update, context: ContextTypes.DEFAULT_TYPE
) -> None:
    """Handle «✅ Активировать v2» / «❌ Отклонить» buttons for Challenger proposals."""
    query = update.callback_query
    if query is None:
        return

    if not await _is_authorized(update):
        try:
            await query.answer("⛔ Access denied.", show_alert=True)
        except Exception:
            pass
        return

    data = (query.data or "").strip()
    from app.zone_evolution import (
        VERSION_ACTIVATE_PREFIX,
        VERSION_REJECT_PREFIX,
        activate_strategy_version,
        reject_strategy_version,
    )

    if data.startswith(VERSION_ACTIVATE_PREFIX):
        ver_name = data[len(VERSION_ACTIVATE_PREFIX) :].strip()
        with db_session() as db:
            ver, msg = activate_strategy_version(db, ver_name)
        done_label = f"✅ Активирована {ver.version_name}" if ver else "⚠️ Ошибка активации"
    elif data.startswith(VERSION_REJECT_PREFIX):
        ver_name = data[len(VERSION_REJECT_PREFIX) :].strip()
        with db_session() as db:
            ver, msg = reject_strategy_version(db, ver_name, reason="USER_REJECTED")
        done_label = f"🚫 Отклонена {ver.version_name}" if ver else "⚠️ Ошибка отклонения"
    else:
        await query.answer()
        return

    try:
        await query.answer(done_label, show_alert=False)
    except Exception:
        pass

    try:
        done_markup = InlineKeyboardMarkup(
            [[InlineKeyboardButton(done_label, callback_data="zone_ver_done")]]
        )
        await query.edit_message_reply_markup(reply_markup=done_markup)
    except Exception:
        pass

    if query.message is not None:
        try:
            await query.message.reply_text(msg, parse_mode="HTML")
        except Exception:
            pass


# ---------------------------------------------------------------------------
# Error handler
# ---------------------------------------------------------------------------


async def on_error(update: object, context: ContextTypes.DEFAULT_TYPE) -> None:
    logger.error(f"Unhandled bot error: {context.error}", exc_info=context.error)


# ---------------------------------------------------------------------------
# Application builder
# ---------------------------------------------------------------------------


def build_bot_app() -> Application:
    if not settings.TELEGRAM_BOT_TOKEN:
        raise RuntimeError("TELEGRAM_BOT_TOKEN not set in .env")

    request = HTTPXRequest(
        connect_timeout=30,
        read_timeout=60,
        write_timeout=60,
        pool_timeout=60,
    )
    application = (
        Application.builder()
        .request(request)
        .token(settings.TELEGRAM_BOT_TOKEN)
        .build()
    )
    application.add_handler(CommandHandler("start", start))
    application.add_handler(CommandHandler("logtrade", cmd_logtrade))
    application.add_handler(CommandHandler("closetrade", cmd_closetrade))
    application.add_handler(CommandHandler("trades", cmd_trades))
    application.add_handler(
        CallbackQueryHandler(handle_zone_signal_callback, pattern=r"^zone_enter:\d+$")
    )
    application.add_handler(
        CallbackQueryHandler(
            handle_zone_version_callback,
            pattern=r"^zone_ver_(activate|reject):[A-Za-z0-9_.-]+$",
        )
    )
    application.add_handler(
        MessageHandler(filters.TEXT & ~filters.COMMAND, route_message)
    )
    application.add_handler(
        MessageHandler(filters.PHOTO, route_photo_message)
    )
    application.add_handler(
        MessageHandler(filters.VOICE, route_voice_message)
    )
    application.add_error_handler(on_error)
    return application


_bot_thread: threading.Thread | None = None
_bot_loop: asyncio.AbstractEventLoop | None = None
_bot_app: Application | None = None


# ---------------------------------------------------------------------------
# Background bot lifecycle
# ---------------------------------------------------------------------------


def start_bot_in_background() -> None:
    global _bot_thread

    def _run():
        global _bot_loop, _bot_app

        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        _bot_loop = loop

        _bot_app = build_bot_app()
        loop.run_until_complete(_bot_app.initialize())
        loop.run_until_complete(_bot_app.start())
        loop.run_until_complete(_bot_app.updater.start_polling())

        logger.info("Multi-asset bot started")
        loop.run_forever()

    _bot_thread = threading.Thread(target=_run, daemon=True, name="telegram-bot")
    _bot_thread.start()


def stop_bot() -> None:

    if _bot_loop is None or _bot_app is None:
        return

    async def _shutdown():
        await task_manager.cancel_all()
        try:
            await _bot_app.updater.stop()
        except Exception:
            pass
        try:
            await _bot_app.stop()
        except Exception:
            pass
        try:
            await _bot_app.shutdown()
        except Exception:
            pass
        _bot_loop.stop()

    future = asyncio.run_coroutine_threadsafe(_shutdown(), _bot_loop)
    try:
        future.result(timeout=10)
    except Exception as e:
        logger.warning(f"Bot shutdown error: {e}")
        try:
            _bot_loop.call_soon_threadsafe(_bot_loop.stop)
        except Exception:
            pass
