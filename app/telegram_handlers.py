"""
Interactive Telegram bot — multi-asset navigation.

Navigation levels:
  Main menu → Category → Asset dashboard

Selected asset is stored in context.user_data["asset"].
Current screen in context.user_data["nav"]: main | category | dashboard | settings

All dashboard actions are handled by reusable functions parameterized by asset ticker.

Responsivenessё
--------------
Four dashboard actions are expensive (AI Analysis, Refresh, RSI, Technical
Analysis). They run as background asyncio.Tasks via `task_manager` instead
of being awaited directly in the handler, so pressing a button never blocks
the bot. Pressing ANY other dashboard button while one of them is running
cancels it immediately and starts (or runs) the newly requested action —
see app/task_manager.py and app/async_helpers.py for how cancellation is
made to actually take effect quickly around blocking libraries.
"""

from __future__ import annotations

import asyncio
import html
import json
import logging
import random
import threading
from datetime import datetime, timedelta, timezone
from io import BytesIO
from typing import NamedTuple

# Snapshot type for GoldNewsCache fields that must survive session close.
# Storing live ORM objects in a list is unsafe because _save_gold_cache() calls
# db.commit() which expires all loaded attributes, and the session is closed
# before those attributes are read again. Capturing plain values avoids DetachedInstanceError.
class _GoldEntrySnapshot(NamedTuple):
    """Immutable snapshot of GoldNewsCache fields needed after session close."""
    severity: str
    translated_title: str | None

from telegram import Update, ReplyKeyboardMarkup
from telegram.ext import (
    Application,
    CommandHandler,
    ContextTypes,
    MessageHandler,
    filters,
)
from telegram.request import HTTPXRequest

from app.ai_analyzer import (
    _call_completion as _ai_completion,
    analyze_chart_screenshot,
    extract_pattern_signature,
    rank_similar_market_situations,
    _process_gold_news_item,
)
from app.file_storage import save_screenshot_file
from app.market_history_engine import (
    build_candidate_payload,
    find_candidate_situations,
    get_overall_pattern_stats_summary,
    get_trading_pattern_stats,
    save_screenshot_analysis,
)
from app.models import GoldNewsCache, News, ScreenshotAnalysis
from app.assets import (
    BTN_AI_ANALYSIS,
    BTN_ACCURACY,
    BTN_BACK,
    BTN_ECONOMIC_CALENDAR,
    BTN_JARVIS_HOME,
    BTN_LATEST_NEWS,
    BTN_LATEST_SIGNAL,
    BTN_MORNING_BRIEFING,
    BTN_PORTFOLIO,
    BTN_REFRESH,
    BTN_RSI,
    BTN_SETTINGS,
    BTN_SIGNAL_HISTORY,
    BTN_TECHNICAL,
    BTN_TRADE_HISTORY,
    asset_from_button,
    get_asset,
    get_asset_button_label,
    get_assets_by_category,
    get_category,
    is_relevant_to_asset,
    normalize_ticker,
)
from app.async_helpers import (
    async_build_morning_briefing,
    async_fetch_all_feeds,
    async_generate_asset_report,
    async_generate_news_period_report,
    async_generate_rsi_chart,
    async_get_technical_summary,
    async_portfolio_summary,
    async_process_unprocessed_news,
    async_send_signals_to_telegram,
    run_blocking,
)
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
from app.morning_briefing import format_briefing_for_telegram
from app.market_overview import build_market_overview, format_market_overview, generate_overview_chart
from app.market_analysis import build_market_analysis, format_market_analysis
from app.config import settings
from app.models import get_db
from app.outcomes import get_outcome_stats
from app.signal_engine import (
    filter_news_for_asset,
    get_latest_signal,
    get_signal_history,
)
from app.task_manager import task_manager
from app.technical_analysis import get_technical_summary  # noqa: F401 (kept for type parity)

logger = logging.getLogger(__name__)

TELEGRAM_MESSAGE_LIMIT = 4000

DIRECTION_LABEL = {
    "UP": "🟢 Up",
    "DOWN": "🔴 Down",
    "NEUTRAL": "⚪️ Neutral",
}

BTN_NEWS = "📰 News"

# ---------------------------------------------------------------------------
# Keyboards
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

# Trades submenu (everything trading-related lives here, off the main dashboard)
BTN_NEW_TRADE = "➕ New Trade"
BTN_TRADE_STATS = "📊 Statistics"
BTN_ANALYZE_SCREENSHOT = "📷 Analyze Screenshot"
# BTN_PORTFOLIO is imported from app.assets

# Dashboard actions expensive enough that they must run as a cancellable
# background task instead of being awaited directly in the handler.
LONG_RUNNING_ACTIONS: set[str] = {BTN_AI_ANALYSIS, BTN_REFRESH, BTN_RSI, BTN_TECHNICAL, BTN_PORTFOLIO, BTN_MORNING_BRIEFING, BTN_NEWS, BTN_MARKET_OVERVIEW, BTN_MARKET_ANALYSIS}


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
            [BTN_SETTINGS],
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
            [BTN_BACK],
        ],
        resize_keyboard=True,
    )


def build_gold_dashboard_keyboard() -> ReplyKeyboardMarkup:
    return ReplyKeyboardMarkup(
        [
            [BTN_JARVIS_HOME],
            [BTN_AI_ANALYSIS, BTN_AI_JARVIS],
            [BTN_MARKET_ANALYSIS,BTN_ECONOMIC_CALENDAR],
            [BTN_PORTFOLIO, BTN_TRADES]
        ],
        resize_keyboard=True,
    )


def pick_dashboard_keyboard(asset: str):
    """Return the correct dashboard keyboard for the given asset ticker."""
    if asset == "XAUUSD":
        return build_gold_dashboard_keyboard()
    return build_dashboard_keyboard()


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


def build_settings_keyboard() -> ReplyKeyboardMarkup:
    return ReplyKeyboardMarkup([[BTN_BACK]], resize_keyboard=True)


def build_portfolio_actions_keyboard() -> ReplyKeyboardMarkup:
    """Keyboard for deposit/withdrawal actions."""
    return ReplyKeyboardMarkup(
        [[BTN_DEPOSIT, BTN_WITHDRAW], [BTN_CANCEL]],
        resize_keyboard=True,
    )


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _truncate(text: str, limit: int = TELEGRAM_MESSAGE_LIMIT) -> str:
    if len(text) <= limit:
        return text
    return text[: limit - 1].rstrip() + "…"


def _open_db():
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


def _asset_header(ticker: str) -> str:
    cfg = get_asset(ticker)
    if not cfg:
        return ticker
    return f"{cfg['emoji']} {cfg['name']} ({ticker})"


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


def format_portfolio_for_telegram(data: dict) -> str:
    """Format portfolio stats + balance + mentor message into HTML."""
    portfolio = data["portfolio"]
    balance = data.get("balance", {})
    mentor = data["mentor"]

    def _val(v, suffix=""):
        if v is None:
            return "—"
        if isinstance(v, float):
            return f"{v:.2f}{suffix}"
        return str(v)

    current_balance = balance.get("current_balance", 0.0)
    today_pnl = balance.get("today_pnl", 0.0)
    week_pnl = balance.get("week_pnl", 0.0)

    lines = [
        "📊 <b>Portfolio Statistics</b>",
        f"💰 <b>Balance: {current_balance:.2f}$</b>",
        "━━━━━━━━━━━━━━",
        f"• Total Trades: <b>{portfolio['total_trades']}</b>",
        f"• Win Rate: <b>{_val(portfolio.get('win_rate_pct'), '%')}</b>",
        f"• Today's P&L: <b>{'+' if today_pnl >= 0 else ''}{today_pnl:.2f}$</b>",
        f"• Weekly P&L: <b>{'+' if week_pnl >= 0 else ''}{week_pnl:.2f}$</b>",
        #f"• Average Result: <b>{_val(portfolio.get('avg_result_pct'), '%')}</b>",
        #f"• Best Trade: <b>{_val(portfolio.get('best_trade_pct'), '%')}</b>",
        #f"• Worst Trade: <b>{_val(portfolio.get('worst_trade_pct'), '%')}</b>",
        #f"• Maximum Drawdown: <b>{_val(portfolio.get('max_drawdown_pct'), '%')}</b>",
        #f"• Best Strategy: <b>{_val(portfolio.get('best_strategy_tag'))}</b>",
        f"• Best Hour (UTC): <b>{_val(portfolio.get('best_hour_utc'))}</b>",
        "",
        "━━━━━━━━━━━━━━",
        "",
        "<b>🤖 JARVIS Mentor</b>",
    ]

    msg = mentor.get("message")
    if msg:
        lines.append(html.escape(msg))
    else:
        lines.append("No discipline issues detected today.")

    return _truncate("\n".join(lines))


_MAX_RENDERED_SOURCES = 12


def _render_sources(selected: list[dict], hours: int) -> list[str]:
    """Render news sources with clickable links for 24h, or just names for longer periods.
    
    For 24h period: shows source name + link for each news item (limited to _MAX_RENDERED_SOURCES).
    For 5d/15d/30d periods: shows only unique source names without links.
    
    `selected` is expected to be sorted by descending severity (CRITICAL → HIGH → MEDIUM) 
    so the top entries are the most significant news.
    """
    if not selected:
        return ["• —"]

    if hours <= 24:
        # 24 часа — источник + ссылка на конкретную новость, с лимитом
        lines: list[str] = []
        for item in selected[:_MAX_RENDERED_SOURCES]:
            source_name = html.escape(str(item.get("source") or "Источник"))
            link = item.get("link")
            lines.append(f"• {source_name}")
            if link:
                lines.append(f"  {html.escape(str(link))}")
        remaining = len(selected) - _MAX_RENDERED_SOURCES
        if remaining > 0:
            lines.append(f"• …и ещё {remaining} источник(ов)")
        return lines

    # 5/15/30 дней — только уникальные названия источников, без ссылок
    unique_sources = list(dict.fromkeys(
        str(item.get("source") or "Источник") for item in selected
    ))
    return [f"• {html.escape(name)}" for name in unique_sources]


_SEVERITY_ORDER = {"CRITICAL": 0, "HIGH": 1, "MEDIUM": 2}


def format_news_period_report(report: dict, period_label: str, news_count: int, selected: list[dict] | None = None, hours: int = 24) -> str:
    """Render a Gold-news period report as a Telegram-safe HTML message."""
    def _render_bullets(items: list[str]) -> list[str]:
        if not items:
            return ["• —"]
        return [f"• {html.escape(str(item))}" for item in items]

    sentiment = str(report.get("sentiment") or "NEUTRAL").upper()
    sentiment_emoji = {"BULLISH": "🟢", "NEUTRAL": "🟡", "BEARISH": "🔴"}.get(sentiment, "🟡")
    sentiment_label = {
        "BULLISH": "Бычье",
        "NEUTRAL": "Нейтральное",
        "BEARISH": "Медвежье",
    }.get(sentiment, "Нейтральное")

    analyzed_at = datetime.now(timezone.utc).astimezone(timezone(timedelta(hours=5)))

    # Sort selected by descending severity (CRITICAL → HIGH → MEDIUM) so the
    # top entries in _render_sources are the most significant news.
    sorted_selected = list(selected or [])
    sorted_selected.sort(
        key=lambda item: _SEVERITY_ORDER.get(item.get("severity", "MEDIUM"), 99)
    )

    lines = [
        "📰 <b>AI News Analysis</b>",
        "",
        "📅 <b>Период анализа:</b>",
        html.escape(period_label),
        "",
        "📊 <b>Проанализировано:</b>",
        f"• {news_count} новостей",
        "",
        "🕒 <b>Время анализа:</b>",
        f"{analyzed_at.strftime('%d.%m.%Y %H:%M')} GMT+5",
        "",
        "🤖 AI собрал и проанализировал все важные новости, влияющие на рынок золота (XAUUSD).",
        "",
        "━━━━━━━━━━━━━━━━━━━━━━",
        "",
        "🔗 <b>Источники</b>",
        *(_render_sources(sorted_selected, hours)),
        "",
        "━━━━━━━━━━━━━━━━━━━━━━",
        "",
        "📌 <b>Основные причины</b>",
        *(_render_bullets(report.get("main_reasons") or [])),
        "",
        "🟢 <b>Позитивные факторы</b>",
        *(_render_bullets(report.get("positive_factors") or [])),
        "",
        "🔴 <b>Негативные факторы</b>",
        *(_render_bullets(report.get("negative_factors") or [])),
        "",
        "━━━━━━━━━━━━━━━━━━━━━━",
        "",
        "🧠 <b>Общий анализ новостей</b>",
        html.escape(str(report.get("general_analysis") or "Недостаточно данных для развёрнутого анализа.")),
        "",
        "━━━━━━━━━━━━━━━━━━━━━━",
        "",
        "📈 <b>Настроение рынка</b>",
        f"{sentiment_emoji} {sentiment_label}",
    ]

    text = "\n".join(lines)
    # Safety net: if the whole message exceeds ~3900 chars, truncate it
    # to stay within Telegram's 4096 hard limit.
    if len(text) > 3900:
        text = text[:3900].rstrip() + "\n\n… (сообщение сокращено)"
    return _truncate(text)


def format_asset_report(report: dict) -> str:
    """Render the single consolidated AI Analysis report as HTML.

    Every field that can contain free-form/AI-generated text is passed
    through html.escape — Telegram's HTML parser treats a raw '<' or '>'
    (e.g. "price < SMA20") as the start of a tag and rejects the whole
    message, so nothing user- or model-generated goes in unescaped.
    """
    ticker = report["ticker"]
    cfg = get_asset(ticker)
    asset_label = f"{cfg['emoji']} {cfg['name']} ({ticker})" if cfg else ticker

    direction_emoji = {"UP": "🟢", "DOWN": "🔴", "NEUTRAL": "⚪️"}.get(report["direction"], "⚪️")
    direction_text = {"UP": "Bullish", "DOWN": "Bearish", "NEUTRAL": "Neutral"}.get(
        report["direction"], report["direction"]
    )
    rec_emoji = {"BUY": "🟢", "SELL": "🔴", "HOLD": "🟡"}.get(report["recommendation"], "🟡")
    risk_emoji = {"LOW": "🟢", "MEDIUM": "🟡", "HIGH": "🔴"}.get(report["risk_level"], "🟡")

    lines = [
        f"📑 <b>MARKET REPORT — {html.escape(asset_label)}</b>",
        "━━━━━━━━━━━━━━",
        "",
        f"{direction_emoji} <b>Overall Direction:</b> {direction_text}",
        f"🎯 <b>Overall Confidence:</b> {report['confidence']}/100",
        "",
    ]

    ta = report.get("technical")
    if ta:
        lines += [
            "📊 <b>Technical Snapshot</b>",
            f"Price: <b>{ta['last_price']:.4f}</b> "
            f"({'+' if ta['change_pct'] >= 0 else ''}{ta['change_pct']}%)",
            f"RSI (daily): <b>{ta['rsi_daily']}</b> — {html.escape(str(ta['rsi_status']))}",
            f"SMA20: {ta['sma20']}  •  SMA50: {ta['sma50']}",
            f"Trend: {html.escape(str(ta['trend']))}",
            "",
        ]

    if report["news_summary"]:
        lines.append("📰 <b>Key News</b>")
        for bullet in report["news_summary"]:
            lines.append(f"• {html.escape(bullet)}")
        lines.append("")

    if report["reasoning"]:
        lines += ["💡 <b>Analyst Reasoning</b>", html.escape(report["reasoning"]), ""]

    lines += [
        f"{rec_emoji} <b>Recommendation:</b> {report['recommendation']}",
        f"{risk_emoji} <b>Risk Level:</b> {report['risk_level']}",
        "",
        f"📚 Based on {report['news_count']} analyzed article(s)",
        f"🕒 {report['generated_at'].strftime('%d.%m.%Y %H:%M')} UTC",
        "━━━━━━━━━━━━━━",
    ]

    return _truncate("\n".join(lines))


# ---------------------------------------------------------------------------
# Navigation screens
# ---------------------------------------------------------------------------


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

    db, gen = _open_db()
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
    finally:
        db.close()
        gen.close()


def build_placeholder_keyboard() -> ReplyKeyboardMarkup:
    return ReplyKeyboardMarkup([[BTN_BACK]], resize_keyboard=True)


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


async def show_latest_signal(
    update: Update, context: ContextTypes.DEFAULT_TYPE, asset: str
) -> None:
    ticker = normalize_ticker(asset)
    status_msg = await update.message.reply_text("⏳ Загружаю последний сигнал...")
    db, gen = _open_db()
    try:
        signal = get_latest_signal(db, ticker)
        if not signal:
            try:
                await status_msg.edit_text(f"ℹ️ Пока нет сигналов по {_asset_header(ticker)}.")
            except Exception:
                await _safe_delete_message(status_msg)
                await update.message.reply_text(f"ℹ️ Пока нет сигналов по {_asset_header(ticker)}.")
            return

        reasoning = html.escape(signal.reasoning or "")
        text = (
            f"📊 <b>Latest Signal — {_asset_header(ticker)}</b>\n\n"
            f"Direction: {DIRECTION_LABEL.get(signal.direction, signal.direction)}\n"
            f"AI confidence: {signal.confidence}/100\n"
            f"Signal strength: {signal.signal_strength}/100\n"
            f"Time: {signal.created_at.strftime('%d.%m.%Y %H:%M')}\n\n"
            f"💡 {reasoning}"
        )
        try:
            await status_msg.edit_text(_truncate(text), parse_mode="HTML")
        except Exception:
            await _safe_delete_message(status_msg)
            await update.message.reply_text(_truncate(text), parse_mode="HTML")
    except Exception as e:
        logger.exception("show_latest_signal failed")
        try:
            await status_msg.edit_text(f"⚠️ Не удалось загрузить сигнал: {e}")
        except Exception:
            await _safe_delete_message(status_msg)
            await update.message.reply_text(f"⚠️ Не удалось загрузить сигнал: {e}")
    finally:
        db.close()
        gen.close()


async def show_latest_news(
    update: Update, context: ContextTypes.DEFAULT_TYPE, asset: str
) -> None:
    ticker = normalize_ticker(asset)
    status_msg = await update.message.reply_text("⏳ Загружаю последние новости...")
    db, gen = _open_db()
    try:
        news_items = filter_news_for_asset(db, ticker, limit=10)
        if not news_items:
            try:
                await status_msg.edit_text(f"ℹ️ Пока нет новостей по {_asset_header(ticker)}.")
            except Exception:
                await _safe_delete_message(status_msg)
                await update.message.reply_text(f"ℹ️ Пока нет новостей по {_asset_header(ticker)}.")
            return

        lines = [f"📰 <b>Latest News — {_asset_header(ticker)}</b>\n"]
        for n in news_items:
            title = html.escape(n.title or "")
            link = html.escape(n.link or "", quote=True)
            source = html.escape(n.source or "")
            lines.append(f'• <a href="{link}">{title}</a>\n  <i>{source}</i>')

        try:
            await status_msg.edit_text(
                _truncate("\n\n".join(lines)),
                parse_mode="HTML",
                disable_web_page_preview=True,
            )
        except Exception:
            await _safe_delete_message(status_msg)
            await update.message.reply_text(
                _truncate("\n\n".join(lines)),
                parse_mode="HTML",
                disable_web_page_preview=True,
            )
    except Exception as e:
        logger.exception("show_latest_news failed")
        try:
            await status_msg.edit_text(f"⚠️ Не удалось загрузить новости: {e}")
        except Exception:
            await _safe_delete_message(status_msg)
            await update.message.reply_text(f"⚠️ Не удалось загрузить новости: {e}")
    finally:
        db.close()
        gen.close()


async def _show_gold_period_menu(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    context.user_data["nav"] = "gold_period_menu"
    keyboard = ReplyKeyboardMarkup(
        [["24h", "5d"], ["15d", "30d"], [BTN_BACK]],
        resize_keyboard=True,
    )
    await update.message.reply_text(
        "🧠 Выберите период для AI-анализа новостей по Gold:",
        reply_markup=keyboard,
    )


async def _handle_gold_period_selection(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    text = (update.message.text or "").strip()
    if text == BTN_BACK:
        await handle_back(update, context)
        return

    periods = {"24h": 24, "5d": 120, "15d": 360, "30d": 720}
    period_labels = {
        24: "Последние 24 часа",
        120: "Последние 5 дней",
        360: "Последние 15 дней",
        720: "Последние 30 дней",
    }
    hours = periods.get(text)
    if hours is None:
        await update.message.reply_text("⚠️ Выберите один из предложенных периодов.")
        return

    context.user_data["gold_period_hours"] = hours
    status_msg = await update.message.reply_text("⏳ Генерирую AI-анализ по новостям Gold...")
    db, gen = _open_db()
    try:
        result = await async_generate_news_period_report(db, hours)
        if result.get("empty"):
            await status_msg.edit_text(result.get("message", "Новостей за выбранный период не найдено."))
            await update.message.reply_text(
                "Выберите действие:",
                reply_markup=build_gold_dashboard_keyboard(),
            )
            context.user_data["nav"] = "dashboard"
            return

        await status_msg.edit_text(
            format_news_period_report(
                result["report"],
                period_labels.get(hours, f"Последние {hours} часов"),
                result.get("selected_count", 0),
                selected=result.get("selected_news"),
                hours=hours,
            ),
            parse_mode="HTML",
        )
        await update.message.reply_text(
            "Выберите действие:",
            reply_markup=build_gold_dashboard_keyboard(),
        )
        context.user_data["nav"] = "dashboard"
    except asyncio.CancelledError:
        raise
    except Exception as exc:
        logger.exception("gold period AI analysis failed")
        await status_msg.edit_text(f"⚠️ Не удалось получить данные: {exc}")
        await update.message.reply_text(
            "Выберите действие:",
            reply_markup=build_gold_dashboard_keyboard(),
        )
        context.user_data["nav"] = "dashboard"
    finally:
        db.close()
        gen.close()


async def analyze_asset(
    update: Update, context: ContextTypes.DEFAULT_TYPE, asset: str
) -> None:
    """
    Collects every relevant news item for `asset`, analyzes whatever hasn't
    been analyzed yet (reusing cached results for anything already
    processed — never re-calling the AI for the same news item twice), then
    sends exactly ONE consolidated market report. No per-article messages.
    """
    if asset == "XAUUSD":
        await _show_gold_period_menu(update, context)
        return

    ticker = normalize_ticker(asset)
    status_msg = await update.message.reply_text("⏳ Генерирую AI-анализ...")

    db, gen = _open_db()
    try:
        report = await async_generate_asset_report(db, ticker)

        if report is None:
            try:
                await status_msg.edit_text(
                    f"ℹ️ Пока нет важных новостей по {_asset_header(ticker)} для анализа."
                )
            except Exception:
                await _safe_delete_message(status_msg)
                await update.message.reply_text(
                    f"ℹ️ Пока нет важных новостей по {_asset_header(ticker)} для анализа."
                )
            return

        try:
            await status_msg.edit_text(format_asset_report(report), parse_mode="HTML")
        except Exception:
            await _safe_delete_message(status_msg)
            await update.message.reply_text(format_asset_report(report), parse_mode="HTML")
        await show_rsi(update, context, ticker)
    except asyncio.CancelledError:
        logger.info(f"analyze_asset cancelled for {ticker}")
        raise
    except Exception as e:
        logger.exception("analyze_asset failed")
        try:
            await status_msg.edit_text("⚠️ Не удалось получить данные, попробуйте позже.")
        except Exception:
            await _safe_delete_message(status_msg)
            await update.message.reply_text(f"⚠️ Не удалось получить данные: {e}")
    finally:
        db.close()
        gen.close()


async def show_rsi(
    update: Update, context: ContextTypes.DEFAULT_TYPE, asset: str
) -> None:
    ticker = normalize_ticker(asset)
    status_msg = await update.message.reply_text("⏳ Считаю RSI...")

    try:
        image_bytes, rsi_value, status = await async_generate_rsi_chart(ticker)
    except asyncio.CancelledError:
        logger.info(f"show_rsi cancelled for {ticker}")
        raise
    except Exception as e:
        logger.warning(f"RSI failed for {ticker}: {e}")
        try:
            await status_msg.edit_text("⚠️ Не удалось построить RSI-график, попробуйте позже.")
        except Exception:
            await _safe_delete_message(status_msg)
            await update.message.reply_text(f"⚠️ Не удалось построить RSI-график: {e}")
        return

    caption = (
        f"📈 <b>RSI (4H) — {html.escape(_asset_header(ticker))}</b>\n\n"
        f"Value: <b>{rsi_value:.1f}</b>\n"
        f"Status: {status}"
    )
    try:
        await update.message.reply_photo(
            photo=BytesIO(image_bytes),
            caption=caption,
            parse_mode="HTML",
        )
        try:
            await _safe_delete_message(status_msg)
        except Exception:
            pass
    except Exception as e:
        logger.warning(f"RSI photo send failed for {ticker}: {e}")
        try:
            await status_msg.edit_text(f"⚠️ Ошибка отправки графика: {e}")
        except Exception:
            await _safe_delete_message(status_msg)
            await update.message.reply_text(f"⚠️ Ошибка отправки графика: {e}")


async def show_technical_analysis(
    update: Update, context: ContextTypes.DEFAULT_TYPE, asset: str
) -> None:
    ticker = normalize_ticker(asset)
    status_msg = await update.message.reply_text("⏳ Считаю технический анализ...")

    try:
        ta = await async_get_technical_summary(ticker)
    except asyncio.CancelledError:
        logger.info(f"show_technical_analysis cancelled for {ticker}")
        raise
    except Exception as e:
        logger.warning(f"TA failed for {ticker}: {e}")
        try:
            await status_msg.edit_text("⚠️ Не удалось получить технический анализ, попробуйте позже.")
        except Exception:
            await _safe_delete_message(status_msg)
            await update.message.reply_text(f"⚠️ Не удалось получить технический анализ: {e}")
        return

    text = (
        f"📉 <b>Technical Analysis — {_asset_header(ticker)}</b>\n\n"
        f"Price: <b>{ta['last_price']:.4f}</b> "
        f"({'+' if ta['change_pct'] >= 0 else ''}{ta['change_pct']}%)\n"
        f"RSI (daily): <b>{ta['rsi_daily']}</b> — {html.escape(ta['rsi_status'])}\n"
        f"SMA 20: {ta['sma20']}\n"
        f"SMA 50: {ta['sma50']}\n"
        f"Trend: {html.escape(ta['trend'])}"
    )
    try:
        await status_msg.edit_text(_truncate(text), parse_mode="HTML")
    except Exception:
        await _safe_delete_message(status_msg)
        await update.message.reply_text(_truncate(text), parse_mode="HTML")


async def show_accuracy(
    update: Update, context: ContextTypes.DEFAULT_TYPE, asset: str
) -> None:
    status_msg = await update.message.reply_text("⏳ Загружаю статистику точности...")
    db, gen = _open_db()
    try:
        stats = get_outcome_stats(db)
        text = (
            "📈 <b>Accuracy Overview</b>\n\n"
            f"Total outcomes: <b>{stats['total_outcomes']}</b>\n"
            f"Overall accuracy: <b>{stats['accuracy']:.2f}%</b>\n"
            f"Average confidence: <b>{stats['average_confidence']:.2f}</b>\n\n"
            "By asset:\n"
        )
        if stats["accuracy_by_asset"]:
            for asset_name, accuracy in stats["accuracy_by_asset"].items():
                text += f"• {asset_name}: <b>{accuracy:.2f}%</b>\n"
        else:
            text += "• No completed outcomes yet."
        try:
            await status_msg.edit_text(_truncate(text), parse_mode="HTML")
        except Exception:
            await _safe_delete_message(status_msg)
            await update.message.reply_text(_truncate(text), parse_mode="HTML")
    except Exception as e:
        logger.exception("show_accuracy failed")
        try:
            await status_msg.edit_text(f"⚠️ Не удалось загрузить статистику: {e}")
        except Exception:
            await _safe_delete_message(status_msg)
            await update.message.reply_text(f"⚠️ Не удалось загрузить статистику: {e}")
    finally:
        db.close()
        gen.close()


async def show_signal_history(
    update: Update, context: ContextTypes.DEFAULT_TYPE, asset: str
) -> None:
    ticker = normalize_ticker(asset)
    status_msg = await update.message.reply_text("⏳ Загружаю историю сигналов...")
    db, gen = _open_db()
    try:
        signals = get_signal_history(db, ticker, limit=10)
        if not signals:
            try:
                await status_msg.edit_text(f"ℹ️ Пока нет истории сигналов по {_asset_header(ticker)}.")
            except Exception:
                await _safe_delete_message(status_msg)
                await update.message.reply_text(f"ℹ️ Пока нет истории сигналов по {_asset_header(ticker)}.")
            return

        lines = [f"📜 <b>Signal History — {_asset_header(ticker)}</b>\n"]
        for s in signals:
            emoji = {"UP": "🟢", "DOWN": "🔴", "NEUTRAL": "⚪️"}.get(
                s.direction, "⚪️"
            )
            lines.append(
                f"{emoji} {s.created_at.strftime('%d.%m %H:%M')} — "
                f"{s.direction}, strength {s.signal_strength}/100"
            )

        try:
            await status_msg.edit_text(_truncate("\n".join(lines)), parse_mode="HTML")
        except Exception:
            await _safe_delete_message(status_msg)
            await update.message.reply_text(_truncate("\n".join(lines)), parse_mode="HTML")
    except Exception as e:
        logger.exception("show_signal_history failed")
        try:
            await status_msg.edit_text(f"⚠️ Не удалось загрузить историю сигналов: {e}")
        except Exception:
            await _safe_delete_message(status_msg)
            await update.message.reply_text(f"⚠️ Не удалось загрузить историю сигналов: {e}")
    finally:
        db.close()
        gen.close()


async def refresh_asset(
    update: Update, context: ContextTypes.DEFAULT_TYPE, asset: str
) -> None:
    ticker = normalize_ticker(asset)
    status_msg = await update.message.reply_text("⏳ Обновляю данные...")

    db, gen = _open_db()
    try:
        new_news = await async_fetch_all_feeds(db)
        relevant_new = [
            n for n in new_news
            if is_relevant_to_asset(n.title or "", ticker)
        ]

        new_signals = await async_process_unprocessed_news(db, ticker)
        await async_send_signals_to_telegram(new_signals, db, asset=ticker)

        strong = [
            s for s in new_signals
            if (s.signal_strength or 0) >= settings.SIGNAL_THRESHOLD
        ]

        text = (
            f"✅ <b>{html.escape(_asset_header(ticker))}</b>\n\n"
            f"New articles (all feeds): {len(new_news)}\n"
            f"Relevant to {ticker}: {len(relevant_new)}\n"
            f"New signals: {len(new_signals)}\n"
            f"Strong signals sent (≥{settings.SIGNAL_THRESHOLD}): {len(strong)}"
        )
        try:
            await status_msg.edit_text(text, parse_mode="HTML")
        except Exception:
            await _safe_delete_message(status_msg)
            await update.message.reply_text(text, parse_mode="HTML")
        await show_rsi(update, context, ticker)
    except asyncio.CancelledError:
        logger.info(f"refresh_asset cancelled for {ticker}")
        raise
    except Exception as e:
        logger.exception("refresh_asset failed")
        try:
            await status_msg.edit_text("⚠️ Не удалось обновить данные, попробуйте позже.")
        except Exception:
            await _safe_delete_message(status_msg)
            await update.message.reply_text(f"⚠️ Не удалось обновить данные: {e}")
    finally:
        db.close()
        gen.close()


# ---------------------------------------------------------------------------
# Portfolio handler
# ---------------------------------------------------------------------------


async def show_portfolio_handler(
    update: Update, context: ContextTypes.DEFAULT_TYPE, asset: str
) -> None:
    """Build and send portfolio statistics + mentor message for the selected asset."""
    ticker = normalize_ticker(asset)
    status_msg = await update.message.reply_text("⏳ Считаю статистику портфеля...")

    db, gen = _open_db()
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
    finally:
        db.close()
        gen.close()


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

    db, gen = _open_db()
    try:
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
    finally:
        db.close()
        gen.close()


# ---------------------------------------------------------------------------
# Trade History handler
# ---------------------------------------------------------------------------


TRADE_HISTORY_PAGE_SIZE = 5

BTN_HISTORY_PREV = "⬅️ Prev"
BTN_HISTORY_NEXT = "➡️ Next"


def build_trade_history_keyboard(has_prev: bool, has_next: bool) -> ReplyKeyboardMarkup:
    nav_row = []
    if has_prev:
        nav_row.append(BTN_HISTORY_PREV)
    if has_next:
        nav_row.append(BTN_HISTORY_NEXT)
    rows = [nav_row] if nav_row else []
    rows.append([BTN_BACK])
    return ReplyKeyboardMarkup(rows, resize_keyboard=True)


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
    db, gen = _open_db()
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
    finally:
        db.close()
        gen.close()


async def show_trade_statistics_handler(
    update: Update, context: ContextTypes.DEFAULT_TYPE, asset: str
) -> None:
    """Build and send journal statistics computed from existing trade history."""
    status_msg = await update.message.reply_text("⏳ Считаю статистику...")
    db, gen = _open_db()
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
    finally:
        db.close()
        gen.close()


# ---------------------------------------------------------------------------
# Analyze Screenshot (independent from New Trade)
# ---------------------------------------------------------------------------


async def start_analyze_screenshot(
    update: Update, context: ContextTypes.DEFAULT_TYPE, asset: str
) -> None:
    """Prompt the user to send a chart screenshot for AI analysis."""
    context.user_data["nav"] = "analyze_screenshot"
    await update.message.reply_text(
        "📷 <b>Analyze Screenshot</b>\n\nSend a chart screenshot and I'll analyze it.",
        parse_mode="HTML",
        reply_markup=ReplyKeyboardMarkup([[BTN_BACK]], resize_keyboard=True),
    )


def _format_screenshot_analysis(data: dict) -> str:
    def _f(key: str) -> str:
        return html.escape(str(data.get(key) or "не определено"))

    return _truncate(
        "\n".join(
            [
                "📷 <b>Chart Screenshot Analysis</b>",
                "━━━━━━━━━━━━━━",
                f"📈 <b>Trend:</b> {_f('trend')}",
                f"🏗 <b>Market Structure:</b> {_f('market_structure')}",
                f"💧 <b>Liquidity:</b> {_f('liquidity')}",
                f"🧱 <b>Order Blocks:</b> {_f('order_blocks')}",
                f"⚡ <b>Fair Value Gaps:</b> {_f('fair_value_gaps')}",
                "",
                f"🎯 <b>Entry Idea:</b> {_f('entry_idea')}",
                f"🛑 <b>Stop Loss:</b> {_f('stop_loss')}",
                f"✅ <b>Take Profit:</b> {_f('take_profit')}",
                f"⚠️ <b>Risk:</b> {_f('risk')}",
                "━━━━━━━━━━━━━━",
            ]
        )
    )


async def _save_screenshot_analysis_record(
    db,
    image_bytes,
    mime_type,
    raw_analysis,
    source="analyze_screenshot",
    trade_id=None,
    pattern_tags=None,
    pattern_summary=None,
):
    image_path = save_screenshot_file(image_bytes, mime_type)
    try:
        save_screenshot_analysis(
            db,
            image_path=image_path,
            raw_analysis=raw_analysis,
            source=source,
            trade_id=trade_id,
            pattern_tags=pattern_tags,
            pattern_summary=pattern_summary,
        )
    except Exception:
        logger.exception("Failed to save screenshot analysis record")


async def handle_screenshot_message(
    update: Update, context: ContextTypes.DEFAULT_TYPE
) -> None:
    """Handle a photo sent while in the Analyze Screenshot flow."""
    if not await _is_authorized(update):
        return

    if context.user_data.get("nav") != "analyze_screenshot":
        # Not currently in the screenshot flow — ignore stray photos.
        return

    status_msg = await update.message.reply_text("⏳ Анализирую скриншот...")
    try:
        photo = update.message.photo[-1]
        photo_file = await photo.get_file()
        image_bytes = bytes(await photo_file.download_as_bytearray())

        data = await run_blocking(analyze_chart_screenshot, image_bytes)

        if data is None:
            try:
                await status_msg.edit_text("⚠️ Не удалось проанализировать скриншот, попробуйте позже.")
            except Exception:
                await _safe_delete_message(status_msg)
                await update.message.reply_text("⚠️ Не удалось проанализировать скриншот, попробуйте позже.")
            return

        signature = await run_blocking(extract_pattern_signature, {"screenshot_analysis": data})
        pattern_tags = signature["tags"] if signature else None
        pattern_summary = signature["summary"] if signature else None

        db, gen = _open_db()
        try:
            await _save_screenshot_analysis_record(
                db,
                image_bytes,
                "image/jpeg",
                data,
                pattern_tags=pattern_tags,
                pattern_summary=pattern_summary,
            )
        finally:
            db.close()
            gen.close()

        text = _format_screenshot_analysis(data)
        try:
            await status_msg.edit_text(text, parse_mode="HTML")
        except Exception:
            await _safe_delete_message(status_msg)
            await update.message.reply_text(text, parse_mode="HTML")
    except Exception as e:
        logger.exception("handle_screenshot_message failed")
        try:
            await status_msg.edit_text(f"⚠️ Ошибка анализа скриншота: {e}")
        except Exception:
            await _safe_delete_message(status_msg)
            await update.message.reply_text(f"⚠️ Ошибка анализа скриншота: {e}")


def _format_market_history_result(results: list[dict], stats: dict | None) -> str:
    lines = ["🧠 <b>Market History</b>", "━━━━━━━━━━━━━━"]
    if not results:
        lines.append("ℹ️ Похожих ситуаций в истории пока не найдено.")
        return _truncate("\n".join(lines))

    for item in results:
        lines.append(f"• <b>Id:</b> {item['id']}")
        lines.append(f"  <b>Почему похоже:</b> {html.escape(item['similarity_reason'])}")
        summary = item.get("summary") or "—"
        lines.append(f"  <b>Summary:</b> {html.escape(summary)}")
        trade_context = item.get("trade_context")
        if trade_context:
            result_pct = trade_context.get("result_pct")
            profit_label = "прибыль" if trade_context.get("is_profit") else "убыток"
            pct_display = f"{result_pct:+.2f}%" if isinstance(result_pct, float) else "—"
            reason = trade_context.get("reason") or trade_context.get("notes") or "—"
            lines.append(f"  <b>Trade:</b> {profit_label}, {pct_display}")
            lines.append(f"  <b>Reason:</b> {html.escape(_truncate(reason, limit=120))}")
        lines.append("")

    if stats and stats.get("total"):
        lines.append("━━━━━━━━━━━━━━")
        lines.append(
            f"📊 Статистика по похожим ситуациям: {stats['total']} сделок, win rate {stats['win_rate_pct']}%"
        )

    return _truncate("\n".join(lines))


async def handle_market_history_query(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
    image_bytes: bytes | None = None,
    text: str | None = None,
) -> None:
    if not await _is_authorized(update):
        return

    status_msg = await update.message.reply_text("⏳ Ищу похожие ситуации в истории...")
    try:
        screenshot_analysis = None
        if image_bytes is not None:
            screenshot_analysis = await run_blocking(analyze_chart_screenshot, image_bytes)
            if screenshot_analysis is None:
                try:
                    await status_msg.edit_text("⚠️ Не удалось проанализировать ситуацию, попробуйте позже.")
                except Exception:
                    await _safe_delete_message(status_msg)
                    await update.message.reply_text("⚠️ Не удалось проанализировать ситуацию, попробуйте позже.")
                return

        signature_input = {}
        if screenshot_analysis is not None:
            signature_input["screenshot_analysis"] = screenshot_analysis
        if text is not None:
            signature_input["user_text"] = text

        signature = await run_blocking(extract_pattern_signature, signature_input)
        if signature is None or not signature.get("tags") or not signature.get("summary"):
            try:
                await status_msg.edit_text("⚠️ Не удалось проанализировать ситуацию, попробуйте позже.")
            except Exception:
                await _safe_delete_message(status_msg)
                await update.message.reply_text("⚠️ Не удалось проанализировать ситуацию, попробуйте позже.")
            return

        db, gen = _open_db()
        try:
            candidates = find_candidate_situations(db, signature["tags"], limit=20)
            payload = build_candidate_payload(candidates)
            ranked = await run_blocking(
                rank_similar_market_situations,
                signature["summary"],
                signature["tags"],
                payload,
            )

            if not ranked:
                text_result = _format_market_history_result([], None)
                try:
                    await status_msg.edit_text(text_result, parse_mode="HTML")
                except Exception:
                    try:
                        await _safe_delete_message(status_msg)
                    except Exception:
                        pass
                    await update.message.reply_text(text_result, parse_mode="HTML")
                return

            ranked_ids = {item["id"] for item in ranked}
            selected_payload = [item for item in payload if item["id"] in ranked_ids]
            merged_results = []
            for item in ranked:
                payload_item = next((p for p in selected_payload if p["id"] == item["id"]), None)
                if payload_item:
                    merged = {
                        "id": item["id"],
                        "similarity_reason": item["similarity_reason"],
                        "summary": payload_item.get("summary"),
                        "trade_context": payload_item.get("trade_context"),
                        "tags": payload_item.get("tags", []),
                    }
                    merged_results.append(merged)

            stats = None
            if any(item.get("trade_context") for item in merged_results):
                combined_tags = set()
                for item in merged_results:
                    combined_tags.update(item.get("tags", []))
                stats = get_trading_pattern_stats(db, list(combined_tags))

            text_result = _format_market_history_result(merged_results, stats)
            try:
                await status_msg.edit_text(text_result, parse_mode="HTML")
            except Exception:
                try:
                    await _safe_delete_message(status_msg)
                except Exception:
                    pass
                await update.message.reply_text(text_result, parse_mode="HTML")
        finally:
            db.close()
            gen.close()
    except Exception as e:
        logger.exception("handle_market_history_query failed")
        try:
            await status_msg.edit_text(f"⚠️ Не удалось проанализировать ситуацию: {e}")
        except Exception:
            try:
                await _safe_delete_message(status_msg)
            except Exception:
                pass
            await update.message.reply_text(f"⚠️ Не удалось проанализировать ситуацию: {e}")


async def _handle_log_trade_photo(update: Update, context: ContextTypes.DEFAULT_TYPE, image_bytes: bytes) -> None:
    step = context.user_data.get("log_trade_step")
    if step != "screenshot":
        return

    trade_data = context.user_data.get("log_trade_data", {})
    status_msg = await update.message.reply_text("⏳ Анализирую скриншот для сделки...")
    try:
        analysis = await run_blocking(analyze_chart_screenshot, image_bytes)
        if analysis is None:
            try:
                await status_msg.edit_text("⚠️ Не удалось проанализировать скриншот, пожалуйста, попробуйте снова или нажмите Skip.")
            except Exception:
                await _safe_delete_message(status_msg)
                await update.message.reply_text("⚠️ Не удалось проанализировать скриншот, пожалуйста, попробуйте снова или нажмите Skip.")
            return

        db, gen = _open_db()
        signature = await run_blocking(extract_pattern_signature, {"screenshot_analysis": analysis})
        pattern_tags = signature["tags"] if signature else None
        pattern_summary = signature["summary"] if signature else None
        try:
            screenshot = save_screenshot_analysis(
                db,
                image_path=save_screenshot_file(image_bytes, "image/jpeg"),
                raw_analysis=analysis,
                source="trade_journal",
                pattern_tags=pattern_tags,
                pattern_summary=pattern_summary,
            )
            trade_data["screenshot_analysis_id"] = screenshot.id
            context.user_data["log_trade_data"] = trade_data
        finally:
            db.close()
            gen.close()

        context.user_data["log_trade_step"] = "result"
        await status_msg.edit_text(
            "✅ Скриншот сохранён. Теперь выберите результат сделки.",
            parse_mode="HTML",
        )
        await update.message.reply_text(
            "📝 Step 7/8: Result?",
            reply_markup=build_trade_result_keyboard(),
        )
    except Exception as e:
        logger.exception("handle_log_trade_photo failed")
        try:
            await status_msg.edit_text(f"⚠️ Ошибка анализа скриншота: {e}")
        except Exception:
            await _safe_delete_message(status_msg)
            await update.message.reply_text(f"⚠️ Ошибка анализа скриншота: {e}")


async def route_photo_message(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Entry point for incoming photo messages."""
    if not await _is_authorized(update):
        return
    nav = context.user_data.get("nav")
    if nav == "analyze_screenshot":
        await handle_screenshot_message(update, context)
        return
    if nav == "market_history":
        if not update.message.photo:
            return
        photo = update.message.photo[-1]
        photo_file = await photo.get_file()
        image_bytes = bytes(await photo_file.download_as_bytearray())
        caption = (update.message.caption or "").strip() or None
        await handle_market_history_query(update, context, image_bytes=image_bytes, text=caption)
        return
    if nav == "log_trade" and context.user_data.get("log_trade_step") == "screenshot":
        if not update.message.photo:
            return
        photo = update.message.photo[-1]
        photo_file = await photo.get_file()
        image_bytes = bytes(await photo_file.download_as_bytearray())
        await _handle_log_trade_photo(update, context, image_bytes)
        return
    if nav == "ai_chat":
        if not update.message.photo:
            return
        photo = update.message.photo[-1]
        photo_file = await photo.get_file()
        image_bytes = bytes(await photo_file.download_as_bytearray())
        caption = (update.message.caption or "").strip() or None
        await handle_ai_chat_screenshot(update, context, image_bytes, caption)
        return
    # Photos received outside recognized flows are silently ignored,
    # matching the existing behaviour for unrecognized input.


# ---------------------------------------------------------------------------
# Economic Calendar handler
# ---------------------------------------------------------------------------


async def show_market_overview_handler(
    update: Update, context: ContextTypes.DEFAULT_TYPE, asset: str
) -> None:
    """Build and send the Market Overview for XAUUSD."""
    status_msg = await update.message.reply_text("⏳ Собираю Market Overview...")

    try:
        overview = await run_blocking(build_market_overview)
        text = format_market_overview(overview)

        try:
            await status_msg.edit_text(text, parse_mode="HTML")
        except Exception:
            await _safe_delete_message(status_msg)
            await update.message.reply_text(text, parse_mode="HTML")

        image_bytes = await run_blocking(generate_overview_chart, "XAUUSD")
        caption = (
            f"📊 <b>Market Overview — {overview['emoji']} {overview['name']} ({overview['asset']})</b>\n"
            f"Price: <b>{overview['price']:.2f}</b>"
        )
        await update.message.reply_photo(
            photo=BytesIO(image_bytes),
            caption=caption,
            parse_mode="HTML",
        )
    except asyncio.CancelledError:
        logger.info("show_market_overview_handler cancelled")
        raise
    except Exception as e:
        logger.exception("show_market_overview_handler failed")
        try:
            await status_msg.edit_text("⚠️ Не удалось получить Market Overview, попробуйте позже.")
        except Exception:
            await _safe_delete_message(status_msg)
            await update.message.reply_text(f"⚠️ Не удалось получить Market Overview: {e}")


async def show_ai_jarvis_placeholder(
    update: Update, context: ContextTypes.DEFAULT_TYPE, asset: str
) -> None:
    """Placeholder handler for AI JARVIS button."""
    await show_placeholder(update, context, "AI JARVIS")


async def show_news_placeholder(
    update: Update, context: ContextTypes.DEFAULT_TYPE, asset: str
) -> None:
    """Placeholder handler for News button."""
    await show_placeholder(update, context, "News")


async def show_market_analysis_handler(
    update: Update, context: ContextTypes.DEFAULT_TYPE, asset: str
) -> None:
    """Build and send the deep-dive Market Analysis for XAUUSD."""
    status_msg = await update.message.reply_text("⏳ Провожу глубокий анализ рынка...")

    try:
        analysis = await run_blocking(build_market_analysis)
        text = format_market_analysis(analysis)

        try:
            await status_msg.edit_text(text, parse_mode="HTML")
        except Exception:
            await _safe_delete_message(status_msg)
            await update.message.reply_text(text, parse_mode="HTML")

        image_bytes = await run_blocking(generate_overview_chart, asset)
        caption = (
            f"📈 <b>Market Analysis — {analysis['emoji']} {analysis['name']} ({analysis['asset']})</b>\n"
            f"Price: <b>{analysis['price']:.2f}</b>"
        )
        await update.message.reply_photo(
            photo=BytesIO(image_bytes),
            caption=caption,
            parse_mode="HTML",
        )

    except asyncio.CancelledError:
        logger.info("show_market_analysis_handler cancelled")
        raise
    except Exception as e:
        logger.exception("show_market_analysis_handler failed")
        try:
            await status_msg.edit_text("⚠️ Не удалось получить Market Analysis, попробуйте позже.")
        except Exception:
            await _safe_delete_message(status_msg)
            await update.message.reply_text(f"⚠️ Не удалось получить Market Analysis: {e}")


async def show_chart_analysis_placeholder(
    update: Update, context: ContextTypes.DEFAULT_TYPE, asset: str
) -> None:
    """Placeholder handler for Chart Analysis button."""
    await show_placeholder(update, context, "Chart Analysis")


async def show_crowd_sentiment_placeholder(
    update: Update, context: ContextTypes.DEFAULT_TYPE, asset: str
) -> None:
    """Placeholder handler for Crowd Sentiment button."""
    await show_placeholder(update, context, "Crowd Sentiment")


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


async def show_economic_calendar_handler(
    update: Update, context: ContextTypes.DEFAULT_TYPE, asset: str
) -> None:
    """Build and send today's economic events."""
    from app.calendar_engine import get_today_events, explain_gold_impact

    status_msg = await update.message.reply_text("⏳ Загружаю экономический календарь...")
    offset = settings.USER_TIMEZONE_OFFSET_HOURS
    events = await run_blocking(get_today_events, offset_hours=offset)
    if not events:
        try:
            await status_msg.edit_text("📅 Сегодня важных экономических событий нет.")
        except Exception:
            await _safe_delete_message(status_msg)
            await update.message.reply_text("📅 Сегодня важных экономических событий нет.")
        return

    tz_label = f"GMT{offset:+d}"

    # Currency -> emoji flag map
    _CURRENCY_FLAG = {
        "USD": "🇺🇸", "EUR": "🇪🇺", "GBP": "🇬🇧", "JPY": "🇯🇵",
        "CNY": "🇨🇳", "CAD": "🇨🇦", "AUD": "🇦🇺", "NZD": "🇳🇿",
        "CHF": "🇨🇭", "RUB": "🇷🇺",
    }

    lines = ["📅 <b>Экономический календарь</b>"]
    for e in events:
        time_local = e.get("time", "")
        currency = e.get("currency", "")
        flag = _CURRENCY_FLAG.get(currency, "")
        event = e.get("event", "")
        importance = e.get("importance", "")
        importance_label = "🔴 High" if importance == "High" else "🟡 Medium"
        lines.append("")
        lines.append(f"🕐 {time_local} ({tz_label})")
        lines.append(f"{flag} {event}")
        lines.append(importance_label)

        impact = explain_gold_impact(event, currency)
        if impact:
            lines.append(f"💡 Влияет на золото: {html.escape(impact)}")

    try:
        await status_msg.edit_text(_truncate("\n".join(lines)), parse_mode="HTML")
    except Exception:
        await _safe_delete_message(status_msg)
        await update.message.reply_text(_truncate("\n".join(lines)), parse_mode="HTML")


# ---------------------------------------------------------------------------
# JARVIS Home handler (for Gold dashboard)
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


def _detect_country_flag(title: str, source: str) -> str:
    """Attempt to detect a country flag from the source name or title keywords."""
    source_lower = source.lower()
    for key, flag in _GOLD_NEWS_SOURCE_COUNTRY.items():
        if key in source_lower:
            return flag
    title_lower = title.lower()
    country_map: dict[str, str] = {
        "usa": "🇺🇸", "us ": "🇺🇸", "america": "🇺🇸",
        "uk ": "🇬🇧", "britain": "🇬🇧", "england": "🇬🇧",
        "eurozone": "🇪🇺", "european": "🇪🇺", "eu ": "🇪🇺",
        "china": "🇨🇳", "japan": "🇯🇵", "germany": "🇩🇪",
        "france": "🇫🇷", "switzerland": "🇨🇭", "russia": "🇷🇺",
        "canada": "🇨🇦", "australia": "🇦🇺", "india": "🇮🇳",
        "saudi": "🇸🇦", "iran": "🇮🇷", "ukraine": "🇺🇦",
    }
    for key, flag in country_map.items():
        if key in title_lower:
            return flag
    return "🌍"


# Priority keywords for Gold-impact classification
_GOLD_CRITICAL_KEYWORDS = [
    "fed", "fomc", "federal reserve", "powell",
    "interest rate", "rate decision", "rate cut", "rate hike",
    "cpi", "consumer price", "inflation",
    "nfp", "nonfarm payroll", "non-farm",
    "gold price", "xauusd",
    "nuclear", "war", "military strike", "invasion",
]

_GOLD_HIGH_KEYWORDS = [
    "ppi", "producer price",
    "treasury yield", "treasury", "10-year", "bond yield",
    "usd", "dollar index", "dxy",
    "central bank", "ecb", "boj", "boe", "snb",
    "gdp", "gross domestic",
    "retail sales",
    "unemployment", "jobless claims", "payrolls",
    "geopolitical", "sanctions",
    "safe haven",
    "gold demand", "gold supply", "gold reserve",
    "recession", "economic slowdown",
]

_GOLD_MEDIUM_KEYWORDS = [
    "pmi", "manufacturing", "services",
    "consumer confidence", "consumer sentiment",
    "trade deficit", "trade war",
    "china", "tariff",
    "iran", "israel", "ukraine", "russia",
    "stimulus", "fiscal",
    "dollar weakness", "dollar strength",
    "precious metal", "bullion",
    "stock market", "equities",
]


def _score_news_priority(title: str) -> int:
    """Score a news title by impact on Gold.
    Returns: 2 = CRITICAL, 1 = HIGH, 0 = MEDIUM, -1 = LOW (ignored).
    """
    text = (title or "").lower()
    for kw in _GOLD_CRITICAL_KEYWORDS:
        if kw in text:
            return 2
    for kw in _GOLD_HIGH_KEYWORDS:
        if kw in text:
            return 1
    for kw in _GOLD_MEDIUM_KEYWORDS:
        if kw in text:
            return 0
    return -1


_PRIORITY_LABEL = {2: "🔴 CRITICAL", 1: "🟠 HIGH IMPACT", 0: "🟡 MEDIUM IMPACT"}


def _check_gold_cache(db, news_id: int) -> GoldNewsCache | None:
    """Look up cached AI result for a news item in the Gold News pipeline."""
    return (
        db.query(GoldNewsCache)
        .filter(GoldNewsCache.news_id == news_id)
        .first()
    )


def _save_gold_cache(
    db, news_id: int, relevant: bool, severity: str, translated_title: str | None
) -> None:
    """Persist AI result so the same headline is never sent to the AI twice."""
    from app.models import _utc_now as _model_utc_now
    existing = _check_gold_cache(db, news_id)
    if existing:
        existing.relevant_to_gold = relevant
        existing.severity = severity
        existing.translated_title = translated_title
        existing.processed_at = _model_utc_now()
    else:
        db.add(GoldNewsCache(
            news_id=news_id,
            relevant_to_gold=relevant,
            severity=severity,
            translated_title=translated_title,
        ))
    db.commit()


def _process_gold_news_item(title: str) -> dict:
    """
    Send ONE request to the AI asking for relevance-to-gold, severity, and
    translation in a single JSON response.  Reuses the existing
    _call_completion helper from app/ai_analyzer.py.
    
    Returns {"relevant_to_gold": bool, "severity": str, "translated_title": str}
    On failure / invalid JSON — returns relevance False, severity HIGH, and no title.
    (fail closed — exclude the item from display entirely).
    """
    if not title:
        return {"relevant_to_gold": False, "severity": "HIGH", "translated_title": None}

    prompt = _AI_COMBINED_PROMPT.format(title=title)
    reply = _ai_completion(prompt, title, label="gold_news_relevance_translate")

    if reply is None:
        logger.warning(f"AI call failed for Gold news item: {title[:60]!r} — excluding")
        return {"relevant_to_gold": False, "severity": "HIGH", "translated_title": None}

    try:
        data = json.loads(reply)
    except json.JSONDecodeError:
        logger.warning(f"AI returned invalid JSON for Gold news: {reply[:120]!r} — attempt 1 failed, retrying")
        reply2 = _ai_completion(prompt, title, label="gold_news_relevance_translate")
        if reply2 is None:
            logger.warning(f"AI call failed for Gold news item on retry: {title[:60]!r} — excluding after 2 failed attempts")
            return {"relevant_to_gold": False, "severity": "HIGH", "translated_title": None}
        try:
            data = json.loads(reply2)
        except json.JSONDecodeError:
            logger.warning(f"AI returned invalid JSON for Gold news on retry: {reply2[:120]!r} — excluding after 2 failed attempts")
            return {"relevant_to_gold": False, "severity": "HIGH", "translated_title": None}
        reply = reply2

    relevant = data.get("relevant_to_gold", False)
    severity = data.get("severity")
    translated = data.get("translated_title")
    if not isinstance(relevant, bool):
        logger.warning(f"AI returned non-bool relevant_to_gold={relevant!r} — excluding")
        return {"relevant_to_gold": False, "severity": "HIGH", "translated_title": None}
    if not translated or not isinstance(translated, str):
        logger.warning(f"AI returned missing/invalid translated_title — excluding")
        return {"relevant_to_gold": False, "severity": "HIGH", "translated_title": None}
    if severity not in {"CRITICAL", "HIGH"}:
        logger.warning(f"AI returned missing/invalid severity={severity!r} — defaulting to HIGH")
        severity = "HIGH"

    return {
        "relevant_to_gold": relevant,
        "severity": severity,
        "translated_title": translated.strip(),
    }


async def show_gold_news_handler(
    update: Update, context: ContextTypes.DEFAULT_TYPE, asset: str
) -> None:
    """Fetch the latest RSS feeds and display only the most important Gold news.

    Each news item is sent to the AI ONCE for a combined relevance+translation
    check.  The result is cached in the gold_news_cache table so re-displaying
    the same news later does not re-call the AI.  Items not DIRECTLY relevant
    to Gold are excluded.  Displayed items show only the Russian translation.
    """
    status_msg = await update.message.reply_text("⏳ Проверяю новости по золоту...")

    TICKER = "XAUUSD"
    MAX_NEWS = 3
    MAX_NEWS_IF_MAJOR = 5
    CACHE_LABEL = "gold_news_cache"

    # First, fetch fresh news from all RSS sources
    db, gen = _open_db()
    try:
        await async_fetch_all_feeds(db)
    except Exception as e:
        logger.warning(f"show_gold_news_handler: feed fetch error (continuing): {e}")

    # Get the most recent news from the database (use broader fetch, we'll
    # filter by AI relevance instead of loose keyword match)
    try:
        news_items = (
            db.query(News)
            .order_by(News.fetched_at.desc())
            .limit(150)
            .all()
        )
    except Exception as e:
        logger.exception("show_gold_news_handler: fetch news failed")
        await update.message.reply_text("⚠️ Error fetching news.")
        return
    finally:
        db.close()
        gen.close()

    if not news_items:
        try:
            await status_msg.edit_text("📰 Новых важных новостей по Gold пока нет.")
        except Exception:
            await _safe_delete_message(status_msg)
            await update.message.reply_text("📰 Новых важных новостей по Gold пока нет.")
        return

    # Duplicate prevention: compare with previously sent news IDs
    sent_ids: set[int] = set(context.user_data.get("last_gold_news_ids", []))
    new_items = [n for n in news_items if n.id not in sent_ids]

    if not new_items:
        try:
            await status_msg.edit_text("📰 Новых важных новостей по Gold пока нет.")
        except Exception:
            await _safe_delete_message(status_msg)
            await update.message.reply_text("📰 Новых важных новостей по Gold пока нет.")
        return

    # Process each item: check cache first, otherwise call AI
    processed_items: list[tuple[int, _GoldEntrySnapshot, News]] = []  # (score, cache_entry_snapshot, news_item)
    uncached: list[tuple[int, News]] = []

    db2, gen2 = _open_db()
    try:
        for n in new_items:
            cached = _check_gold_cache(db2, n.id)
            if cached is not None:
                # Already processed — use cached result
                if cached.relevant_to_gold and cached.translated_title:
                    # Score based on cached translated title for priority
                    score = _score_news_priority(cached.translated_title)
                    if score >= 0:
                        # Capture values immediately to avoid DetachedInstanceError after commit/close
                        severity = cached.severity
                        translated_title = cached.translated_title
                        processed_items.append((score, _GoldEntrySnapshot(severity, translated_title), n))
            else:
                uncached.append((_score_news_priority(n.title or ""), n))

        # Process uncached items — one AI call per item (relevance + severity + translation)
        for score, n in uncached:
            result = await run_blocking(_process_gold_news_item, n.title or "")
            # Only cache genuine AI answers; leave technical failures uncached
            # so they are retried on the next refresh instead of being
            # permanently marked as "not relevant".
            if result.get("translated_title") is not None:
                _save_gold_cache(
                    db2,
                    n.id,
                    result["relevant_to_gold"],
                    result["severity"],
                    result["translated_title"],
                )
            if result["relevant_to_gold"] and result["translated_title"]:
                if score >= 0:
                    processed_items.append((score, _GoldEntrySnapshot(
                        result["severity"],
                        result["translated_title"],
                    ), n))

    except Exception as e:
        logger.exception("show_gold_news_handler: AI processing failed")
        try:
            await status_msg.edit_text("⚠️ Не удалось обработать новости, попробуйте позже.")
        except Exception:
            await _safe_delete_message(status_msg)
            await update.message.reply_text("⚠️ Не удалось обработать новости, попробуйте позже.")
        return
    finally:
        db2.close()
        gen2.close()

    if not processed_items:
        try:
            await status_msg.edit_text("📰 Новых важных новостей по Gold пока нет.")
        except Exception:
            await _safe_delete_message(status_msg)
            await update.message.reply_text("📰 Новых важных новостей по Gold пока нет.")
        return

    # Sort by priority score descending, then by published_at descending
    processed_items.sort(key=lambda x: (-x[0], -(x[2].published_at.timestamp() if x[2].published_at else 0)))

    # Determine max items: if there are CRITICAL items, allow up to 5; otherwise 3
    has_critical = any(entry.severity == "CRITICAL" for _, entry, _ in processed_items)
    max_items = MAX_NEWS_IF_MAJOR if has_critical else MAX_NEWS

    # Take top priority items
    selected = processed_items[:max_items]

    # Update stored IDs with selected items only
    selected_ids = {n.id for _, _, n in selected}
    all_ids = sent_ids | selected_ids
    context.user_data["last_gold_news_ids"] = list(all_ids)[-50:]

    # Status message replaced by first news item
    try:
        await _safe_delete_message(status_msg)
    except Exception:
        pass

    # Format and send each news item
    for score, cache_entry, n in selected:
        priority_label = (
            "🔴 CRITICAL"
            if cache_entry.severity == "CRITICAL"
            else "🟠 HIGH IMPACT"
        )
        country_flag = _detect_country_flag(cache_entry.translated_title or n.title or "", n.source or "")
        title_ru = cache_entry.translated_title or n.title or ""
        source_name = html.escape(n.source or "")
        link = html.escape(n.link or "", quote=True)
        time_str = n.published_at.strftime("%d.%m.%Y %H:%M") if n.published_at else "—"

        lines = [
            "",
            "━━━━━━━━━━━━━━━━━━━━",
            f"📰 <b>Gold News</b>",
            f"{priority_label}",
            f"{country_flag}",
            f"<b>{html.escape(title_ru)}</b>",
            f"📡 {source_name}",
            f'🔗 <a href="{link}">Читать полностью</a>',
            f"🕐 {time_str} UTC",
        ]

        await update.message.reply_text(
            "\n".join(lines),
            parse_mode="HTML",
            disable_web_page_preview=True,
        )


# ---------------------------------------------------------------------------
# AI Chat conversation flow
# ---------------------------------------------------------------------------

AI_CHAT_SYSTEM_PROMPT = (
    "You are JARVIS, a personal trading assistant focused on "
    "XAUUSD (Gold). Respond professionally, concisely, and analytically — no "
    "filler, no generic disclaimers repeated every message. You have access to "
    "the user's real trade history and portfolio stats provided in the context "
    "below. Base your analysis ONLY on this real data — never invent trades, "
    "numbers, or stats that aren't present in the provided context. If the "
    "context shows no trades, say so plainly instead of guessing. "
    "You are not a general-purpose assistant — decline unrelated topics "
    "briefly and redirect to trading."
)

# FUTURE INTEGRATION POINT: To inject additional context (portfolio stats,
# trade history, latest news, technical summary, economic calendar) into the
# AI chat, prepend the relevant data as additional system/context messages
# or as a context block inserted between the system prompt and the user's
# message in the _call_completion invocation inside handle_ai_chat_message.
# Do NOT change the chat loop structure — only the context building above
# the call needs to be extended.


async def start_ai_chat(
    update: Update, context: ContextTypes.DEFAULT_TYPE, asset: str
) -> None:
    """Start the AI JARVIS persistent chat mode."""
    context.user_data["nav"] = "ai_chat"
    context.user_data["ai_chat_history"] = []

    greeting = (
        "🤖 JARVIS\n\n"
        "Hello. I am your personal trading assistant.\n"
        "Ask me anything about trading, markets or your activity.\n\n"
        "Type your message below."
    )
    await update.message.reply_text(
        greeting,
        reply_markup=ReplyKeyboardMarkup([[BTN_BACK]], resize_keyboard=True),
    )


async def handle_ai_chat_message(
    update: Update, context: ContextTypes.DEFAULT_TYPE
) -> None:
    """Handle messages during the AI JARVIS chat mode."""
    text = (update.message.text or "").strip()

    # Back button returns to dashboard
    if text == BTN_BACK:
        context.user_data.pop("ai_chat_history", None)
        await show_dashboard(update, context, "XAUUSD")
        return

    # Ensure chat history exists
    history: list[dict] = context.user_data.setdefault("ai_chat_history", [])

    # Append user message
    history.append({"role": "user", "content": text})

    # Keep only last 10 messages (5 exchanges) to bound token cost
    if len(history) > 10:
        history = history[-10:]
        context.user_data["ai_chat_history"] = history

    # Build messages for the AI: system prompt + conversation history
    messages = [{"role": "system", "content": AI_CHAT_SYSTEM_PROMPT}]
    for msg in history:
        messages.append({"role": msg["role"], "content": msg["content"]})

    # --- Build user context block from DB ---
    db, gen = _open_db()
    try:
        recent_trades = journal_get_recent_trades(db, asset="XAUUSD", limit=10)
        trade_stats = journal_compute_trade_stats(db, asset="XAUUSD")
        portfolio_stats = get_portfolio_stats(db, asset="XAUUSD", days=30)
    finally:
        db.close()
        gen.close()

    context_lines: list[str] = []

    if trade_stats and trade_stats.get("total_trades", 0) > 0:
        ts = trade_stats
        context_lines.append(
            f"Trade stats: total {ts['total_trades']}, "
            f"win rate {ts.get('win_rate_pct', 'N/A')}%, "
            f"net profit {ts.get('net_profit_pct', 'N/A')}%, "
            f"wins {ts.get('wins', 0)}, losses {ts.get('losses', 0)}, "
            f"avg RR {ts.get('avg_rr', 'N/A')}, "
            f"current streak {ts.get('current_streak', 0)}."
        )

    if portfolio_stats and portfolio_stats.get("total_trades", 0) > 0:
        ps = portfolio_stats
        context_lines.append(
            f"Portfolio (30d): total {ps['total_trades']} trades, "
            f"win rate {ps.get('win_rate_pct', 0)}%, "
            f"avg result {ps.get('avg_result_pct', 'N/A')}%, "
            f"best trade {ps.get('best_trade_pct', 'N/A')}%, "
            f"worst trade {ps.get('worst_trade_pct', 'N/A')}%, "
            f"max drawdown {ps.get('max_drawdown_pct', 'N/A')}%."
        )

    # Part A: Always include aggregated Market History pattern stats
    pattern_stats_summary = get_overall_pattern_stats_summary(db, top_n=5)
    if pattern_stats_summary:
        lines = "; ".join(
            f"{p['tag']} ({p['total']} случаев, {p['win_rate']}% win rate)"
            for p in pattern_stats_summary
        )
        context_lines.append(f"Market History pattern stats: {lines}")

    # Part B: Check if user is asking about similar past situations
    _MARKET_HISTORY_TRIGGER_WORDS = (
        "похож", "похожая", "похожую", "было ли такое", "такое было",
        "раньше был", "аналогич", "history", "similar", "such setup",
    )

    def _looks_like_market_history_query(text: str) -> bool:
        lowered = text.lower()
        return any(word in lowered for word in _MARKET_HISTORY_TRIGGER_WORDS)

    if _looks_like_market_history_query(text):
        # User is asking about similar past situations - search market history
        signature = await run_blocking(extract_pattern_signature, text)
        if signature and signature.get("tags") and signature.get("summary"):
            db, gen = _open_db()
            try:
                candidates = find_candidate_situations(db, signature["tags"], limit=20)
                payload = build_candidate_payload(candidates)
                ranked = await run_blocking(
                    rank_similar_market_situations,
                    signature["summary"],
                    signature["tags"],
                    payload,
                )
                if ranked:
                    ranked_ids = {item["id"] for item in ranked}
                    selected = [p for p in payload if p["id"] in ranked_ids]
                    history_lines = ["Найденные похожие прошлые ситуации (используй это в ответе, если уместно):"]
                    for item in ranked:
                        match = next((p for p in selected if p["id"] == item["id"]), None)
                        if match:
                            trade_note = ""
                            if match.get("trade_context"):
                                tc = match["trade_context"]
                                trade_note = f" (результат сделки: {tc.get('result_pct', '—')}%)"
                            history_lines.append(f"- {match.get('summary', '')}{trade_note} — {item['similarity_reason']}")
                    context_lines.append("\n".join(history_lines))
            finally:
                db.close()
                gen.close()

    if recent_trades:
        trade_lines = ["Recent trades:"]
        for t in recent_trades:
            entry = t.entry_price or "—"
            exit_ = t.exit_price or "—"
            pnl = f"{t.result_pct:+.2f}%" if t.result_pct is not None else "—"
            date = (t.closed_at or t.opened_at).strftime("%d.%m") if (t.closed_at or t.opened_at) else "—"
            trade_lines.append(f"  {t.direction} entry={entry} exit={exit_} P/L={pnl} ({date})")
        context_lines.append("\n".join(trade_lines))
    else:
        context_lines.append("No trades logged yet.")

    if context_lines:
        context_block = "=== USER DATA ===\n" + "\n".join(context_lines)
        messages.insert(1, {"role": "system", "content": context_block})

    # Call the AI via the existing OpenRouter helper — we flatten messages
    # into the two-param shape _call_completion expects by using the system
    # prompt as the first arg and concatenating the conversation as the second.
    # This reuses the exact same retry/fallback/error-handling as every other
    # AI call in the project.
    conversation_text = "\n".join(
        f"{'User' if m['role'] == 'user' else 'Assistant'}: {m['content']}"
        for m in messages[1:]  # skip system prompt
    )
    reply = await run_blocking(
        _ai_completion,
        AI_CHAT_SYSTEM_PROMPT,
        conversation_text,
        label="ai_chat",
    )

    if reply is None:
        await update.message.reply_text(
            "⚠️ Sorry, I'm having trouble reaching my AI service right now. "
            "Please try again.",
        )
        return

    # Append JARVIS reply to history
    history.append({"role": "assistant", "content": reply})

    # Trim again after adding reply
    if len(history) > 10:
        history = history[-10:]
        context.user_data["ai_chat_history"] = history

    await update.message.reply_text(reply)


async def handle_ai_chat_screenshot(
    update: Update, context: ContextTypes.DEFAULT_TYPE, image_bytes: bytes, caption: str | None
) -> None:
    """Handle a screenshot sent in AI JARVIS chat - analyze it and search for similar situations."""
    if not await _is_authorized(update):
        return

    status_msg = await update.message.reply_text("⏳ Анализирую график и ищу похожие ситуации...")
    try:
        # Analyze the screenshot
        screenshot_analysis = await run_blocking(analyze_chart_screenshot, image_bytes)
        if screenshot_analysis is None:
            try:
                await status_msg.edit_text("⚠️ Не удалось проанализировать скриншот, попробуйте позже.")
            except Exception:
                await _safe_delete_message(status_msg)
                await update.message.reply_text("⚠️ Не удалось проанализировать скриншот, попробуйте позже.")
            return

        # Extract pattern signature from the screenshot
        signature_input = {"screenshot_analysis": screenshot_analysis}
        if caption:
            signature_input["user_text"] = caption

        signature = await run_blocking(extract_pattern_signature, signature_input)
        if not signature or not signature.get("tags") or not signature.get("summary"):
            try:
                await status_msg.edit_text("⚠️ Не удалось определить паттерн на графике, попробуйте позже.")
            except Exception:
                await _safe_delete_message(status_msg)
                await update.message.reply_text("⚠️ Не удалось определить паттерн на графике, попробуйте позже.")
            return

        # Search for similar situations in market history
        db, gen = _open_db()
        try:
            candidates = find_candidate_situations(db, signature["tags"], limit=20)
            payload = build_candidate_payload(candidates)
            ranked = await run_blocking(
                rank_similar_market_situations,
                signature["summary"],
                signature["tags"],
                payload,
            )

            if not ranked:
                history_lines = ["Похожих ситуаций в истории не найдено."]
            else:
                ranked_ids = {item["id"] for item in ranked}
                selected = [p for p in payload if p["id"] in ranked_ids]
                history_lines = ["📚 Найденные похожие прошлые ситуации (используй это в ответе, если уместно):"]
                for item in ranked:
                    match = next((p for p in selected if p["id"] == item["id"]), None)
                    if match:
                        trade_note = ""
                        if match.get("trade_context"):
                            tc = match["trade_context"]
                            trade_note = f" (результат сделки: {tc.get('result_pct', '—')}%)"
                        history_lines.append(f"- {match.get('summary', '')}{trade_note} — {item['similarity_reason']}")

            # Add the market history results to context
            context_lines = [f"Market History (from screenshot): {line}" for line in history_lines]

            # Get user context (same as in handle_ai_chat_message)
            recent_trades = journal_get_recent_trades(db, asset="XAUUSD", limit=10)
            trade_stats = journal_compute_trade_stats(db, asset="XAUUSD")
            portfolio_stats = get_portfolio_stats(db, asset="XAUUSD", days=30)
            pattern_stats_summary = get_overall_pattern_stats_summary(db, top_n=5)

        finally:
            db.close()
            gen.close()

        # Build context for AI
        ai_context_lines: list[str] = []

        if trade_stats and trade_stats.get("total_trades", 0) > 0:
            ts = trade_stats
            ai_context_lines.append(
                f"Trade stats: total {ts['total_trades']}, "
                f"win rate {ts.get('win_rate_pct', 'N/A')}%, "
                f"net profit {ts.get('net_profit_pct', 'N/A')}%, "
                f"wins {ts.get('wins', 0)}, losses {ts.get('losses', 0)}, "
                f"avg RR {ts.get('avg_rr', 'N/A')}, "
                f"current streak {ts.get('current_streak', 0)}."
            )

        if portfolio_stats and portfolio_stats.get("total_trades", 0) > 0:
            ps = portfolio_stats
            ai_context_lines.append(
                f"Portfolio (30d): total {ps['total_trades']} trades, "
                f"win rate {ps.get('win_rate_pct', 0)}%, "
                f"avg result {ps.get('avg_result_pct', 'N/A')}%, "
                f"best trade {ps.get('best_trade_pct', 'N/A')}%, "
                f"worst trade {ps.get('worst_trade_pct', 'N/A')}%, "
                f"max drawdown {ps.get('max_drawdown_pct', 'N/A')}%."
            )

        if pattern_stats_summary:
            lines = "; ".join(
                f"{p['tag']} ({p['total']} случаев, {p['win_rate']}% win rate)"
                for p in pattern_stats_summary
            )
            ai_context_lines.append(f"Market History pattern stats: {lines}")

        # Add market history results from screenshot
        ai_context_lines.extend(context_lines)

        if recent_trades:
            trade_lines = ["Recent trades:"]
            for t in recent_trades:
                entry = t.entry_price or "—"
                exit_ = t.exit_price or "—"
                pnl = f"{t.result_pct:+.2f}%" if t.result_pct is not None else "—"
                date = (t.closed_at or t.opened_at).strftime("%d.%m") if (t.closed_at or t.opened_at) else "—"
                trade_lines.append(f"  {t.direction} entry={entry} exit={exit_} P/L={pnl} ({date})")
            ai_context_lines.append("\n".join(trade_lines))
        else:
            ai_context_lines.append("No trades logged yet.")

        # Build AI prompt
        user_question = caption or "Проанализируй этот график и дай рекомендацию"
        context_block = "=== USER DATA ===\n" + "\n".join(ai_context_lines)
        conversation_text = f"User: {user_question}\n\n{context_block}"

        reply = await run_blocking(
            _ai_completion,
            AI_CHAT_SYSTEM_PROMPT,
            conversation_text,
            label="ai_chat_screenshot",
        )

        if reply is None:
            try:
                await status_msg.edit_text(
                    "⚠️ Sorry, I'm having trouble reaching my AI service right now. "
                    "Please try again."
                )
            except Exception:
                await _safe_delete_message(status_msg)
                await update.message.reply_text(
                    "⚠️ Sorry, I'm having trouble reaching my AI service right now. "
                    "Please try again."
                )
            return

        try:
            await status_msg.edit_text(reply)
        except Exception:
            await _safe_delete_message(status_msg)
            await update.message.reply_text(reply)

        # Add to chat history
        history.append({"role": "user", "content": f"[Screenshot] {user_question}"})
        history.append({"role": "assistant", "content": reply})

        if len(history) > 10:
            history = history[-10:]
            context.user_data["ai_chat_history"] = history

    except Exception as e:
        logger.exception("handle_ai_chat_screenshot failed")
        try:
            await status_msg.edit_text(f"⚠️ Ошибка анализа скриншота: {e}")
        except Exception:
            await _safe_delete_message(status_msg)
            await update.message.reply_text(f"⚠️ Ошибка анализа скриншота: {e}")


# ---------------------------------------------------------------------------
# Unified Log Trade conversation flow (replaces Open/Close Trade)
# ---------------------------------------------------------------------------

BTN_CANCEL = "❌ Cancel"
BTN_CONFIRM = "✅ Save"
BTN_PROFIT = "✅ Profit"
BTN_LOSS = "❌ Loss"
BTN_BUY = "Buy"
BTN_SELL = "Sell"
BTN_SKIP = "Skip"
BTN_DEPOSIT = "💰 Пополнить"
BTN_WITHDRAW = "💸 Снять"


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
            db, gen = _open_db()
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
            finally:
                db.close()
                gen.close()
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
        db, gen = _open_db()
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
        finally:
            db.close()
            gen.close()
        return


# ---------------------------------------------------------------------------
# Close Trade conversation flow
# ---------------------------------------------------------------------------


def build_close_trade_keyboard(trades: list) -> ReplyKeyboardMarkup:
    """Keyboard for selecting a trade to close."""
    rows = []
    for trade in trades:
        button_text = f"{trade.direction} @{trade.entry_price}"
        rows.append([button_text])
    rows.append([BTN_CANCEL])
    return ReplyKeyboardMarkup(rows, resize_keyboard=True)


async def start_close_trade(
    update: Update, context: ContextTypes.DEFAULT_TYPE, asset: str
) -> None:
    """Start the close trade conversation flow."""
    context.user_data["nav"] = "close_trade"
    context.user_data["close_trade_asset"] = asset
    context.user_data["close_trade_step"] = "select_trade"

    db, gen = _open_db()
    try:
        open_trades = journal_get_open_trades(db, asset=asset)
    finally:
        db.close()
        gen.close()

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
            db, gen = _open_db()
            try:
                open_trades = journal_get_open_trades(db, asset=context.user_data.get("close_trade_asset"))
            finally:
                db.close()
                gen.close()
            await update.message.reply_text(
                "❌ Invalid selection. Please select a trade from the list.",
                reply_markup=build_close_trade_keyboard(open_trades),
            )
            return

        try:
            entry_price_str = text.split("@")[1].strip()
            entry_price = float(entry_price_str)
        except (IndexError, ValueError):
            db, gen = _open_db()
            try:
                open_trades = journal_get_open_trades(db, asset=context.user_data.get("close_trade_asset"))
            finally:
                db.close()
                gen.close()
            await update.message.reply_text(
                "❌ Invalid selection. Please select a trade from the list.",
                reply_markup=build_close_trade_keyboard(open_trades),
            )
            return

        asset = context.user_data.get("close_trade_asset", "XAUUSD")
        db, gen = _open_db()
        try:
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
        finally:
            db.close()
            gen.close()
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

        db, gen = _open_db()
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
        finally:
            db.close()
            gen.close()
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
            await show_trade_statistics_handler(update, context, asset)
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

    if nav == "settings":
        await show_settings(update, context)
        return

    await show_main_menu(update, context, hint=True)


# ---------------------------------------------------------------------------
# Trade journal slash commands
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

    db, gen = _open_db()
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
    finally:
        db.close()
        gen.close()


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

    db, gen = _open_db()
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
    finally:
        db.close()
        gen.close()


async def cmd_trades(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Usage: /trades"""
    if not await _is_authorized(update):
        return

    status_msg = await update.message.reply_text("⏳ Загружаю историю сделок...")

    db, gen = _open_db()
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
    finally:
        db.close()
        gen.close()


async def on_error(update: object, context: ContextTypes.DEFAULT_TYPE) -> None:
    logger.error(f"Unhandled bot error: {context.error}", exc_info=context.error)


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
        MessageHandler(filters.TEXT & ~filters.COMMAND, route_message)
    )
    application.add_handler(
        MessageHandler(filters.PHOTO, route_photo_message)
    )
    application.add_error_handler(on_error)
    return application


_bot_thread: threading.Thread | None = None
_bot_loop: asyncio.AbstractEventLoop | None = None
_bot_app: Application | None = None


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
    global _bot_loop, _bot_app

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