"""
Keyboard builders for the Telegram bot.

All BTN_* constants used by keyboard functions live here.
Handlers import BTN_* from this module when they need to check user input.
"""
from telegram import ReplyKeyboardMarkup

from app.assets import (
    BTN_AI_ANALYSIS,
    BTN_BACK,
    BTN_JARVIS_HOME,
    BTN_LATEST_NEWS,
    BTN_LATEST_SIGNAL,
    BTN_PORTFOLIO,
    BTN_REFRESH,
    BTN_RSI,
    BTN_SIGNAL_HISTORY,
    BTN_TECHNICAL,
    BTN_TRADE_HISTORY,
)

# ---------------------------------------------------------------------------
# Button labels defined here (not in app.assets)
# ---------------------------------------------------------------------------

BTN_JARVIS = "🤖 JARVIS"
BTN_MORNING_BRIEFING = "🧠 Morning Briefing"
BTN_MARKET_OVERVIEW = "📊 Market Overview"
BTN_AI_JARVIS = "💬 AI JARVIS"
BTN_MARKET_ANALYSIS = "📈 Market Analysis"
BTN_ECONOMIC_CALENDAR = "📅 Economic Calendar"
BTN_TRADES = "📈 Trades"
BTN_CHART_ANALYSIS = "📷 Chart Analysis"
BTN_CROWD_SENTIMENT = "👥 Crowd Sentiment"
BTN_MARKET_HISTORY = "📚 Market History"
BTN_SIMILAR_SITUATIONS = "🧠 Похожие ситуации"

BTN_NEW_TRADE = "➕ New Trade"
BTN_TRADE_STATS = "📊 Statistics"
BTN_ANALYZE_SCREENSHOT = "📷 Analyze Screenshot"

BTN_STATS_OVERVIEW = "📊 Общее"
BTN_STATS_BY_STRATEGY = "🏷 По стратегиям"
BTN_STATS_BY_TIME = "🕒 По времени"

BTN_NEWS = "📰 News"

BTN_HISTORY_PREV = "⬅️ Prev"
BTN_HISTORY_NEXT = "➡️ Next"

BTN_CANCEL = "❌ Cancel"
BTN_CONFIRM = "✅ Save"
BTN_PROFIT = "✅ Profit"
BTN_LOSS = "❌ Loss"
BTN_BUY = "Buy"
BTN_SELL = "Sell"
BTN_SKIP = "Skip"
BTN_DEPOSIT = "💰 Пополнить"
BTN_WITHDRAW = "💸 Снять"


# ---------------------------------------------------------------------------
# Keyboard builders
# ---------------------------------------------------------------------------


def build_main_keyboard() -> ReplyKeyboardMarkup:
    return ReplyKeyboardMarkup(
        [
            [BTN_JARVIS],
            [BTN_MARKET_OVERVIEW],
            [BTN_AI_JARVIS],
            [BTN_NEWS],
            [BTN_MARKET_ANALYSIS],
            [BTN_ECONOMIC_CALENDAR],
            [BTN_TRADES],
            [BTN_CHART_ANALYSIS],
            [BTN_CROWD_SENTIMENT],
            [BTN_MARKET_HISTORY],
        ],
        resize_keyboard=True,
    )


def build_dashboard_keyboard() -> ReplyKeyboardMarkup:
    return ReplyKeyboardMarkup(
        [
            [BTN_LATEST_SIGNAL, BTN_LATEST_NEWS],
            [BTN_AI_ANALYSIS, BTN_RSI],
            [BTN_TECHNICAL, BTN_SIGNAL_HISTORY],
            [BTN_REFRESH],
            [BTN_SIMILAR_SITUATIONS],
            [BTN_BACK],
        ],
        resize_keyboard=True,
    )


def build_gold_dashboard_keyboard() -> ReplyKeyboardMarkup:
    return ReplyKeyboardMarkup(
        [
            [BTN_JARVIS_HOME],
            [BTN_AI_ANALYSIS, BTN_AI_JARVIS],
            [BTN_MARKET_ANALYSIS, BTN_ECONOMIC_CALENDAR],
            [BTN_SIMILAR_SITUATIONS],
            [BTN_PORTFOLIO, BTN_TRADES],
        ],
        resize_keyboard=True,
    )


def pick_dashboard_keyboard(asset: str) -> ReplyKeyboardMarkup:
    """Return the correct dashboard keyboard for the given asset ticker."""
    if asset == "XAUUSD":
        return build_gold_dashboard_keyboard()
    return build_dashboard_keyboard()


def build_statistics_keyboard() -> ReplyKeyboardMarkup:
    """Keyboard for the statistics views: switch between the overview and the
    per-strategy / per-open-time breakdowns."""
    return ReplyKeyboardMarkup(
        [
            [BTN_STATS_OVERVIEW, BTN_STATS_BY_STRATEGY],
            [BTN_STATS_BY_TIME],
            [BTN_BACK],
        ],
        resize_keyboard=True,
    )


def build_trades_menu_keyboard() -> ReplyKeyboardMarkup:
    return ReplyKeyboardMarkup(
        [
            [BTN_NEW_TRADE],
            [BTN_TRADE_HISTORY],
            [BTN_TRADE_STATS],
            [BTN_ANALYZE_SCREENSHOT],
            [BTN_BACK],
        ],
        resize_keyboard=True,
    )


def build_portfolio_actions_keyboard() -> ReplyKeyboardMarkup:
    """Keyboard for deposit/withdrawal actions."""
    return ReplyKeyboardMarkup(
        [[BTN_DEPOSIT, BTN_WITHDRAW], [BTN_CANCEL]],
        resize_keyboard=True,
    )


def build_placeholder_keyboard() -> ReplyKeyboardMarkup:
    return ReplyKeyboardMarkup([[BTN_BACK]], resize_keyboard=True)


def build_skip_keyboard() -> ReplyKeyboardMarkup:
    """Keyboard with Skip and Cancel options."""
    return ReplyKeyboardMarkup(
        [[BTN_SKIP, BTN_CANCEL]],
        resize_keyboard=True,
    )


def build_trade_history_keyboard(has_prev: bool, has_next: bool) -> ReplyKeyboardMarkup:
    nav_row = []
    if has_prev:
        nav_row.append(BTN_HISTORY_PREV)
    if has_next:
        nav_row.append(BTN_HISTORY_NEXT)
    rows = [nav_row] if nav_row else []
    rows.append([BTN_BACK])
    return ReplyKeyboardMarkup(rows, resize_keyboard=True)


def build_trade_direction_keyboard() -> ReplyKeyboardMarkup:
    """Keyboard for direction selection."""
    return ReplyKeyboardMarkup(
        [[BTN_BUY, BTN_SELL], [BTN_CANCEL]],
        resize_keyboard=True,
    )


def build_trade_result_keyboard() -> ReplyKeyboardMarkup:
    """Keyboard for result selection."""
    return ReplyKeyboardMarkup(
        [[BTN_PROFIT, BTN_LOSS], [BTN_CANCEL]],
        resize_keyboard=True,
    )


def build_trade_confirm_keyboard() -> ReplyKeyboardMarkup:
    """Keyboard for confirmation."""
    return ReplyKeyboardMarkup(
        [[BTN_CONFIRM, BTN_CANCEL]],
        resize_keyboard=True,
    )


def build_close_trade_keyboard(trades: list) -> ReplyKeyboardMarkup:
    """Keyboard for selecting a trade to close."""
    rows = []
    for trade in trades:
        button_text = f"{trade.direction} @{trade.entry_price}"
        rows.append([button_text])
    rows.append([BTN_CANCEL])
    return ReplyKeyboardMarkup(rows, resize_keyboard=True)