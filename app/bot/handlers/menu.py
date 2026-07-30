"""
Menu navigation handlers — main menu, dashboard, settings, back navigation.
"""
import logging

from telegram import Update
from telegram.ext import ContextTypes

from app.bot.auth import _task_key, _is_authorized, _require_asset
from app.bot.keyboards import (
    BTN_BACK, BTN_JARVIS, BTN_MORNING_BRIEFING, BTN_MARKET_OVERVIEW,
    BTN_AI_JARVIS, BTN_NEWS, BTN_MARKET_ANALYSIS, BTN_ECONOMIC_CALENDAR,
    BTN_TRADES, BTN_CHART_ANALYSIS, BTN_CROWD_SENTIMENT, BTN_MARKET_HISTORY,
    BTN_SETTINGS, BTN_PORTFOLIO, BTN_JARVIS_HOME, BTN_AI_ANALYSIS, BTN_RSI,
    BTN_TECHNICAL, BTN_SIGNAL_HISTORY, BTN_REFRESH, BTN_LATEST_SIGNAL, BTN_LATEST_NEWS,
    build_main_keyboard, build_dashboard_keyboard, build_gold_dashboard_keyboard,
    pick_dashboard_keyboard, build_trades_menu_keyboard, build_settings_keyboard,
    build_placeholder_keyboard,
)
from app.bot.formatters import format_portfolio_for_telegram
from app.async_helpers import async_build_morning_briefing, async_portfolio_summary
from app.config import settings
from app.models import get_db, GoldNewsCache
from app.task_manager import task_manager
from app.assets import (
    BTN_ACCURACY, BTN_TRADE_HISTORY, BTN_ECONOMIC_CALENDAR,
    asset_from_button, get_asset, get_asset_button_label,
    get_assets_by_category, get_category, is_relevant_to_asset, normalize_ticker,
)
from app.telegram_bot import send_telegram_message
from app.morning_briefing import format_briefing_for_telegram
from app.market_overview import build_market_overview, format_market_overview, generate_overview_chart
from app.market_analysis import build_market_analysis, format_market_analysis
from app.bot.utils import _safe_delete_message, _safe_delete_message_by_id

logger = logging.getLogger(__name__)

TELEGRAM_MESSAGE_LIMIT = 4000
DIRECTION_LABEL = {"UP": "\U0001f7e0 Up", "DOWN": "\U0001f534 Down", "NEUTRAL": "\u26aa\ufe0f Neutral"}


async def show_main_menu(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
    *,
    hint: bool = False,
) -> None:
    await show_dashboard(update, context, "XAUUSD", hint=hint)


async def show_dashboard(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
    asset: str,
    *,
    hint: bool = False,
) -> None:
    ticker = normalize_ticker(asset)
    cfg = get_asset(ticker)
    logger.info(f"[DASHBOARD_DEBUG] input_asset={asset!r} normalized_ticker={ticker!r} cfg_found={cfg is not None}")
    if not cfg:
        await show_main_menu(update, context)
        return

    context.user_data["nav"] = "dashboard"
    context.user_data["asset"] = ticker
    context.user_data["category"] = cfg["category"]
    context.user_data.setdefault("return_nav", "main")

    text = "Choose an action:"
    if hint:
        text = "Use the dashboard buttons below.\n\n" + text

    # XAUUSD (Gold) has its own keyboard with trade buttons
    if ticker == "XAUUSD":
        keyboard = build_gold_dashboard_keyboard()
    else:
        keyboard = build_dashboard_keyboard()

    await update.message.reply_text(
        text,
        parse_mode="HTML",
        reply_markup=keyboard,
    )


async def show_trades_menu(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
    asset: str = "XAUUSD",
    *,
    hint: bool = False,
) -> None:
    """Dedicated submenu grouping everything trading-related."""
    context.user_data["nav"] = "trades_menu"
    context.user_data["asset"] = asset
    text = "📈 <b>Trades</b>"
    if hint:
        text = "Use the buttons below.\n\n" + text
    await update.message.reply_text(
        text,
        parse_mode="HTML",
        reply_markup=build_trades_menu_keyboard(),
    )


_JARVIS_MOTIVATIONAL_QUOTES = [
    "🤖 Ты справишься. Не спеши — думай головой, а не эмоциями.",
    "🤖 Дисциплина важнее любого прогноза. Следуй своему плану.",
    "🤖 Рынок никуда не убежит. Дождись своего сетапа.",
    "🤖 Лучшая сделка — та, из которой ты вышел по стопу без сожалений.",
    "🤖 Один плохой день не отменяет хорошую стратегию.",
    "🤖 Не торгуй, чтобы отыграться. Торгуй, потому что это твой план.",
    "🤖 Маленькие стабильные шаги важнее одной большой ставки.",
    "🤖 Терпение — это тоже позиция.",
    "🤖 Ты не обязан ловить каждое движение рынка.",
    "🤖 Сначала риск-менеджмент, потом прибыль.",
]


async def show_jarvis_motivation(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Top-level JARVIS button: a short motivational line instead of a generic placeholder."""
    context.user_data["nav"] = "placeholder"
    context.user_data["return_nav"] = "main"
    await update.message.reply_text(
        random.choice(_JARVIS_MOTIVATIONAL_QUOTES),
        reply_markup=build_placeholder_keyboard(),
    )


async def show_placeholder(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
    title: str,
) -> None:
    context.user_data["nav"] = "placeholder"
    context.user_data["return_nav"] = "main"
    text = (
        f"🚧 <b>{html.escape(title)}</b>\n\n"
        "This feature will be implemented in a future version of JARVIS."
    )
    await update.message.reply_text(
        text,
        parse_mode="HTML",
        reply_markup=build_placeholder_keyboard(),
    )


async def show_morning_briefing_handler(
    update: Update, context: ContextTypes.DEFAULT_TYPE, asset: str
) -> None:
    """Build and send the morning briefing for the selected asset."""
    ticker = normalize_ticker(asset)
    status_msg = await update.message.reply_text("⏳ Собираю утренний брифинг...")

    with db_session() as db:
        try:
            briefing = await async_build_morning_briefing(db, ticker)
            text = format_briefing_for_telegram(briefing)
            try:
                await status_msg.edit_text(_truncate(text), parse_mode="HTML")
            except Exception:
                await _safe_delete_message(status_msg)
                await update.message.reply_text(_truncate(text), parse_mode="HTML")
        except asyncio.CancelledError:
            logger.info(f"show_morning_briefing_handler cancelled for {ticker}")
            raise
        except Exception as e:
            logger.exception("show_morning_briefing_handler failed")
            try:
                await status_msg.edit_text("⚠️ Не удалось загрузить брифинг, попробуйте позже.")
            except Exception:
                await _safe_delete_message(status_msg)
                await update.message.reply_text(f"⚠️ Не удалось загрузить брифинг: {e}")


async def show_settings(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    context.user_data["nav"] = "placeholder"
    context.user_data["return_nav"] = "main"
    text = (
        "⚙ <b>Settings</b>\n\n"
        "This feature will be implemented in a future version of JARVIS."
    )
    await update.message.reply_text(
        text,
        parse_mode="HTML",
        reply_markup=build_placeholder_keyboard(),
    )


async def handle_back(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    await task_manager.cancel(_task_key(update), reason="navigated back")

    nav = context.user_data.get("nav", "main")

    if nav == "dashboard":
        asset = context.user_data.get("asset")
        # For XAUUSD (Gold) dashboard, re-show the Gold dashboard itself
        if asset == "XAUUSD":
            await show_dashboard(update, context, "XAUUSD")
            return
        # For non-XAUUSD assets, go to main menu (category/other_assets paths are unreachable)
        await show_main_menu(update, context)
    elif nav == "trades_menu":
        # Back from the Trades submenu returns to the main dashboard
        await show_dashboard(update, context, "XAUUSD")
    elif nav == "trade_history":
        old_msg_id = context.user_data.pop("trade_history_msg_id", None)
        if old_msg_id:
            try:
                await _safe_delete_message_by_id(context.bot, update.effective_chat.id, old_msg_id)
            except Exception:
                pass
        try:
            await _safe_delete_message(update.message)
        except Exception:
            pass
        context.user_data.pop("trade_history_page", None)
        await show_trades_menu(update, context, "XAUUSD")
    elif nav == "analyze_screenshot":
        await show_trades_menu(update, context, "XAUUSD")
    elif nav in ("settings", "placeholder", "log_trade", "ai_chat"):
        # For log_trade, clear state and return to the Trades submenu
        if nav == "log_trade":
            asset = context.user_data.pop("log_trade_asset", None)
            context.user_data.pop("log_trade_step", None)
            context.user_data.pop("log_trade_data", None)
            await show_trades_menu(update, context, asset or "XAUUSD")
        elif nav == "ai_chat":
            context.user_data.pop("ai_chat_history", None)
            await show_dashboard(update, context, "XAUUSD")
        else:
            await show_dashboard(update, context, "XAUUSD")
    else:
        await show_dashboard(update, context, "XAUUSD")


# ---------------------------------------------------------------------------
# Dashboard actions (asset-parameterized)
# ---------------------------------------------------------------------------
# show_latest_signal / show_latest_news / show_signal_history only read from
# the local DB — fast, so they run directly (no background task needed).
# analyze_asset / show_rsi / show_technical_analysis / refresh_asset call
# out to the AI, yfinance, matplotlib or RSS feeds — those are the ones
# wrapped by task_manager in route_message() below.


def get_main_menu_action(button_text: str) -> str | None:
    return {
        BTN_JARVIS: "placeholder:JARVIS",
        BTN_MORNING_BRIEFING: "morning_briefing",
        BTN_MARKET_OVERVIEW: "market_overview",
        BTN_AI_JARVIS: "placeholder:AI JARVIS",
        BTN_NEWS: "placeholder:News",
        BTN_MARKET_ANALYSIS: "market_analysis",
        BTN_ECONOMIC_CALENDAR: "placeholder:Economic Calendar",
        BTN_TRADES: "placeholder:Trades",
        BTN_CHART_ANALYSIS: "placeholder:Chart Analysis",
        BTN_CROWD_SENTIMENT: "placeholder:Crowd Sentiment",
        BTN_MARKET_HISTORY: "market_history",
        BTN_PORTFOLIO: "portfolio",
        BTN_SETTINGS: "placeholder:Settings",
    }.get(button_text)