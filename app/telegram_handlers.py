"""
Interactive Telegram bot — multi-asset navigation.

Navigation levels:
  Main menu → Category → Asset dashboard

Selected asset is stored in context.user_data["asset"].
Current screen in context.user_data["nav"]: main | category | dashboard | settings

All dashboard actions are handled by reusable functions parameterized by asset ticker.

Responsiveness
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
import logging
import threading
from io import BytesIO

from telegram import Update, ReplyKeyboardMarkup
from telegram.ext import (
    Application,
    CommandHandler,
    ContextTypes,
    MessageHandler,
    filters,
)

from app.assets import (
    BTN_AI_ANALYSIS,
    BTN_ACCURACY,
    BTN_BACK,
    BTN_LATEST_NEWS,
    BTN_LATEST_SIGNAL,
    BTN_REFRESH,
    BTN_RSI,
    BTN_SETTINGS,
    BTN_SIGNAL_HISTORY,
    BTN_TECHNICAL,
    CATEGORIES,
    asset_from_button,
    category_from_button,
    get_asset,
    get_asset_button_label,
    get_assets_by_category,
    get_category,
    is_relevant_to_asset,
    normalize_ticker,
)
from app.async_helpers import (
    async_fetch_all_feeds,
    async_generate_asset_report,
    async_generate_rsi_chart,
    async_get_technical_summary,
    async_process_unprocessed_news,
    async_send_signals_to_telegram,
)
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

# Dashboard actions expensive enough that they must run as a cancellable
# background task instead of being awaited directly in the handler.
LONG_RUNNING_ACTIONS: set[str] = {BTN_AI_ANALYSIS, BTN_REFRESH, BTN_RSI, BTN_TECHNICAL}

# ---------------------------------------------------------------------------
# Keyboards
# ---------------------------------------------------------------------------


def build_main_keyboard() -> ReplyKeyboardMarkup:
    return ReplyKeyboardMarkup(
        [
            [CATEGORIES["gold"]["button"], CATEGORIES["forex"]["button"]],
            [CATEGORIES["indices"]["button"], CATEGORIES["crypto"]["button"]],
            [CATEGORIES["oil"]["button"], BTN_SETTINGS],
        ],
        resize_keyboard=True,
    )


def build_category_keyboard(category_id: str) -> ReplyKeyboardMarkup:
    assets = get_assets_by_category(category_id)
    rows = [[get_asset_button_label(ticker)] for ticker, _ in assets]
    rows.append([BTN_BACK])
    return ReplyKeyboardMarkup(rows, resize_keyboard=True)


def build_dashboard_keyboard() -> ReplyKeyboardMarkup:
    return ReplyKeyboardMarkup(
        [
            [BTN_LATEST_SIGNAL, BTN_LATEST_NEWS],
            [BTN_AI_ANALYSIS, BTN_RSI],
            [BTN_TECHNICAL, BTN_SIGNAL_HISTORY],
            [BTN_REFRESH, BTN_BACK],
        ],
        resize_keyboard=True,
    )


def build_settings_keyboard() -> ReplyKeyboardMarkup:
    return ReplyKeyboardMarkup([[BTN_BACK]], resize_keyboard=True)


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


def _asset_header(ticker: str) -> str:
    cfg = get_asset(ticker)
    if not cfg:
        return ticker
    return f"{cfg['emoji']} {cfg['name']} ({ticker})"


def _task_key(update: Update) -> int:
    """One background-task slot per Telegram chat."""
    return update.effective_chat.id if update.effective_chat else 0


async def _is_authorized(update: Update) -> bool:
    if not settings.TELEGRAM_CHAT_ID:
        logger.error("TELEGRAM_CHAT_ID is required for bot startup")
        if update.message:
            await update.message.reply_text("⚠️ Bot is not configured correctly.")
        return False

    chat_id = str(update.effective_chat.id) if update.effective_chat else None
    if chat_id != str(settings.TELEGRAM_CHAT_ID):
        logger.warning(f"Access denied for chat_id={chat_id}")
        if update.message:
            await update.message.reply_text("⛔ Access denied.")
        return False
    return True


def _require_asset(context: ContextTypes.DEFAULT_TYPE) -> str | None:
    return context.user_data.get("asset")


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
    context.user_data["nav"] = "main"
    context.user_data.pop("category", None)
    context.user_data.pop("asset", None)

    text = "📊 <b>Select Market</b>\n\nChoose an asset class:"
    if hint:
        text = "Use the buttons below to select a market.\n\n" + text

    await update.message.reply_text(
        text,
        parse_mode="HTML",
        reply_markup=build_main_keyboard(),
    )


async def show_category_menu(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
    category_id: str,
    *,
    hint: bool = False,
) -> None:
    cat = get_category(category_id)
    if not cat:
        await show_main_menu(update, context)
        return

    context.user_data["nav"] = "category"
    context.user_data["category"] = category_id
    context.user_data.pop("asset", None)

    text = f"{cat['emoji']} <b>{cat['name']}</b>\n\nSelect an instrument:"
    if hint:
        text = "Pick an asset from the list.\n\n" + text

    await update.message.reply_text(
        text,
        parse_mode="HTML",
        reply_markup=build_category_keyboard(category_id),
    )


async def show_dashboard(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
    asset: str,
    *,
    hint: bool = False,
) -> None:
    ticker = normalize_ticker(asset)
    cfg = get_asset(ticker)
    if not cfg:
        await show_main_menu(update, context)
        return

    context.user_data["nav"] = "dashboard"
    context.user_data["asset"] = ticker
    context.user_data["category"] = cfg["category"]

    text = f"📈 <b>{_asset_header(ticker)}</b>\n\nChoose an action:"
    if hint:
        text = "Use the dashboard buttons below.\n\n" + text

    await update.message.reply_text(
        text,
        parse_mode="HTML",
        reply_markup=build_dashboard_keyboard(),
    )


async def show_settings(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    context.user_data["nav"] = "settings"
    text = (
        "⚙️ <b>Settings</b>\n\n"
        f"Signal threshold: <b>{settings.SIGNAL_THRESHOLD}</b>\n"
        f"AI model: <code>{html.escape(settings.OPENROUTER_MODEL)}</code>\n"
        f"RSI cache TTL: {settings.RSI_CACHE_TTL_SECONDS}s\n"
        f"Raw news digest: {'on' if settings.SEND_RAW_NEWS_DIGEST else 'off'}\n"
        f"Admin API key: {'set' if settings.ADMIN_API_KEY else 'not set'}"
    )
    await update.message.reply_text(
        text,
        parse_mode="HTML",
        reply_markup=build_settings_keyboard(),
    )


async def handle_back(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    await task_manager.cancel(_task_key(update), reason="navigated back")

    nav = context.user_data.get("nav", "main")

    if nav == "dashboard":
        category = context.user_data.get("category")
        if category:
            await show_category_menu(update, context, category)
        else:
            await show_main_menu(update, context)
    elif nav in ("category", "settings"):
        await show_main_menu(update, context)
    else:
        await show_main_menu(update, context)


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
    db, gen = _open_db()
    try:
        signal = get_latest_signal(db, ticker)
        if not signal:
            await update.message.reply_text(
                f"No signals yet for {_asset_header(ticker)}."
            )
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
        await update.message.reply_text(_truncate(text), parse_mode="HTML")
    except Exception as e:
        logger.exception("show_latest_signal failed")
        await update.message.reply_text(f"⚠️ Error: {e}")
    finally:
        db.close()
        gen.close()


async def show_latest_news(
    update: Update, context: ContextTypes.DEFAULT_TYPE, asset: str
) -> None:
    ticker = normalize_ticker(asset)
    db, gen = _open_db()
    try:
        news_items = filter_news_for_asset(db, ticker, limit=10)
        if not news_items:
            await update.message.reply_text(
                f"No recent news for {_asset_header(ticker)}."
            )
            return

        lines = [f"📰 <b>Latest News — {_asset_header(ticker)}</b>\n"]
        for n in news_items:
            title = html.escape(n.title or "")
            link = html.escape(n.link or "", quote=True)
            source = html.escape(n.source or "")
            lines.append(f'• <a href="{link}">{title}</a>\n  <i>{source}</i>')

        await update.message.reply_text(
            _truncate("\n\n".join(lines)),
            parse_mode="HTML",
            disable_web_page_preview=True,
        )
    except Exception as e:
        logger.exception("show_latest_news failed")
        await update.message.reply_text(f"⚠️ Error: {e}")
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
    ticker = normalize_ticker(asset)
    await update.message.reply_text(
        f"⏳ Running AI analysis for {_asset_header(ticker)}..."
    )

    db, gen = _open_db()
    try:
        report = await async_generate_asset_report(db, ticker)

        if report is None:
            await update.message.reply_text(
                f"No important news found for {_asset_header(ticker)} right now — "
                "nothing to report."
            )
            return

        await update.message.reply_text(format_asset_report(report), parse_mode="HTML")
        await show_rsi(update, context, ticker)
    except asyncio.CancelledError:
        logger.info(f"analyze_asset cancelled for {ticker}")
        raise
    except Exception as e:
        logger.exception("analyze_asset failed")
        await update.message.reply_text(f"⚠️ Error: {e}")
    finally:
        db.close()
        gen.close()


async def show_rsi(
    update: Update, context: ContextTypes.DEFAULT_TYPE, asset: str
) -> None:
    ticker = normalize_ticker(asset)
    try:
        image_bytes, rsi_value, status = await async_generate_rsi_chart(ticker)
    except asyncio.CancelledError:
        logger.info(f"show_rsi cancelled for {ticker}")
        raise
    except Exception as e:
        logger.warning(f"RSI failed for {ticker}: {e}")
        await update.message.reply_text(f"⚠️ Could not build RSI chart: {e}")
        return

    caption = (
        f"📈 <b>RSI (4H) — {html.escape(_asset_header(ticker))}</b>\n\n"
        f"Value: <b>{rsi_value:.1f}</b>\n"
        f"Status: {status}"
    )
    await update.message.reply_photo(
        photo=BytesIO(image_bytes),
        caption=caption,
        parse_mode="HTML",
    )


async def show_technical_analysis(
    update: Update, context: ContextTypes.DEFAULT_TYPE, asset: str
) -> None:
    ticker = normalize_ticker(asset)
    try:
        ta = await async_get_technical_summary(ticker)
    except asyncio.CancelledError:
        logger.info(f"show_technical_analysis cancelled for {ticker}")
        raise
    except Exception as e:
        logger.warning(f"TA failed for {ticker}: {e}")
        await update.message.reply_text(f"⚠️ Technical analysis error: {e}")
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
    await update.message.reply_text(_truncate(text), parse_mode="HTML")


async def show_accuracy(
    update: Update, context: ContextTypes.DEFAULT_TYPE, asset: str
) -> None:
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
        await update.message.reply_text(_truncate(text), parse_mode="HTML")
    except Exception as e:
        logger.exception("show_accuracy failed")
        await update.message.reply_text(f"⚠️ Error: {e}")
    finally:
        db.close()
        gen.close()


async def show_signal_history(
    update: Update, context: ContextTypes.DEFAULT_TYPE, asset: str
) -> None:
    ticker = normalize_ticker(asset)
    db, gen = _open_db()
    try:
        signals = get_signal_history(db, ticker, limit=10)
        if not signals:
            await update.message.reply_text(
                f"No signal history for {_asset_header(ticker)}."
            )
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

        await update.message.reply_text(_truncate("\n".join(lines)), parse_mode="HTML")
    except Exception as e:
        logger.exception("show_signal_history failed")
        await update.message.reply_text(f"⚠️ Error: {e}")
    finally:
        db.close()
        gen.close()


async def refresh_asset(
    update: Update, context: ContextTypes.DEFAULT_TYPE, asset: str
) -> None:
    ticker = normalize_ticker(asset)
    await update.message.reply_text(
        f"🔄 Refreshing data for {_asset_header(ticker)}..."
    )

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

        await update.message.reply_text(
            f"✅ <b>{html.escape(_asset_header(ticker))}</b>\n\n"
            f"New articles (all feeds): {len(new_news)}\n"
            f"Relevant to {ticker}: {len(relevant_new)}\n"
            f"New signals: {len(new_signals)}\n"
            f"Strong signals sent (≥{settings.SIGNAL_THRESHOLD}): {len(strong)}",
            parse_mode="HTML",
        )
        await show_rsi(update, context, ticker)
    except asyncio.CancelledError:
        logger.info(f"refresh_asset cancelled for {ticker}")
        raise
    except Exception as e:
        logger.exception("refresh_asset failed")
        await update.message.reply_text(f"⚠️ Error: {e}")
    finally:
        db.close()
        gen.close()


# ---------------------------------------------------------------------------
# Message router (single entry point — no duplicated handlers)
# ---------------------------------------------------------------------------

_DASHBOARD_ACTIONS: dict[str, object] = {
    BTN_LATEST_SIGNAL: show_latest_signal,
    BTN_LATEST_NEWS: show_latest_news,
    BTN_AI_ANALYSIS: analyze_asset,
    BTN_RSI: show_rsi,
    BTN_TECHNICAL: show_technical_analysis,
    BTN_SIGNAL_HISTORY: show_signal_history,
    BTN_REFRESH: refresh_asset,
    BTN_ACCURACY: show_accuracy,
}


async def start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await _is_authorized(update):
        return
    await update.message.reply_text(
        "👋 Welcome to <b>Trading AI Assistant</b>.\n"
        "Multi-asset news analysis & signals.",
        parse_mode="HTML",
    )
    await show_main_menu(update, context)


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

    if nav == "main":
        if text == BTN_SETTINGS:
            await task_manager.cancel(_task_key(update), reason="opened settings")
            await show_settings(update, context)
            return
        cat_id = category_from_button(text)
        if cat_id:
            await task_manager.cancel(_task_key(update), reason="changed category")
            await show_category_menu(update, context, cat_id)
            return
        await show_main_menu(update, context, hint=True)
        return

    if nav == "category":
        category = context.user_data.get("category")
        ticker = asset_from_button(text, category)
        if ticker:
            await task_manager.cancel(_task_key(update), reason="changed asset")
            await show_dashboard(update, context, ticker)
            return
        await show_category_menu(update, context, category, hint=True)
        return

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

    if nav == "settings":
        await show_settings(update, context)
        return

    await show_main_menu(update, context, hint=True)


async def on_error(update: object, context: ContextTypes.DEFAULT_TYPE) -> None:
    logger.error(f"Unhandled bot error: {context.error}", exc_info=context.error)


def build_bot_app() -> Application:
    if not settings.TELEGRAM_BOT_TOKEN:
        raise RuntimeError("TELEGRAM_BOT_TOKEN not set in .env")

    application = Application.builder().token(settings.TELEGRAM_BOT_TOKEN).build()
    application.add_handler(CommandHandler("start", start))
    application.add_handler(
        MessageHandler(filters.TEXT & ~filters.COMMAND, route_message)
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