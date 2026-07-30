"""
Signal display handlers — latest signal, AI analysis, RSI, technical analysis, accuracy, history.
"""
import logging

from telegram import Update
from telegram.ext import ContextTypes

from app.bot.auth import _task_key, _is_authorized, _require_asset
from app.bot.keyboards import (
    BTN_BACK, BTN_AI_ANALYSIS, BTN_RSI, BTN_TECHNICAL, BTN_SIGNAL_HISTORY,
    BTN_REFRESH, BTN_LATEST_SIGNAL, BTN_LATEST_NEWS, BTN_ACCURACY,
    pick_dashboard_keyboard,
)
from app.bot.formatters import format_asset_report, _asset_header
from app.async_helpers import (
    async_generate_asset_report, async_generate_rsi_chart,
    async_get_technical_summary, run_blocking,
)
from app.config import settings
from app.models import get_db, GoldNewsCache, db_session
from app.signal_engine import get_latest_signal, get_signal_history, filter_news_for_asset
from app.outcomes import get_outcome_stats
from app.assets import get_asset, normalize_ticker
from app.technical_analysis import get_technical_summary
from app.task_manager import task_manager
from app.bot.utils import _safe_delete_message
from app.sentiment_engine import get_sentiment_summary

logger = logging.getLogger(__name__)

TELEGRAM_MESSAGE_LIMIT = 4000


async def show_latest_signal(
    update: Update, context: ContextTypes.DEFAULT_TYPE, asset: str
) -> None:
    ticker = normalize_ticker(asset)
    status_msg = await update.message.reply_text("⏳ Загружаю последний сигнал...")
    with db_session() as db:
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

    with db_session() as db:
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
    with db_session() as db:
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


async def show_signal_history(
    update: Update, context: ContextTypes.DEFAULT_TYPE, asset: str
) -> None:
    ticker = normalize_ticker(asset)
    status_msg = await update.message.reply_text("⏳ Загружаю историю сигналов...")
    with db_session() as db:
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


async def refresh_asset(
    update: Update, context: ContextTypes.DEFAULT_TYPE, asset: str
) -> None:
    ticker = normalize_ticker(asset)
    status_msg = await update.message.reply_text("⏳ Обновляю данные...")

    with db_session() as db:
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


# ---------------------------------------------------------------------------
# Crowd Sentiment handler
# ---------------------------------------------------------------------------


async def show_crowd_sentiment_handler(
    update: Update, context: ContextTypes.DEFAULT_TYPE, asset: str
) -> None:
    """Compute and display weighted crowd sentiment based on recent signals."""
    ticker = normalize_ticker(asset)
    status_msg = await update.message.reply_text("⏳ Считаю сентимент...")

    with db_session() as db:
        try:
            sentiment = get_sentiment_summary(db, ticker, hours=24)

            if sentiment["based_on_signals"] == 0:
                await status_msg.edit_text(
                    f"📊 <b>Crowd Sentiment — {_asset_header(ticker)}</b>\n\n"
                    f"Недостаточно сигналов для расчёта сентимента за последние 24 часа.",
                    parse_mode="HTML",
                )
                return

            sent = sentiment["sentiment"]
            if sent == "Bullish":
                emoji = "🟢"
            elif sent == "Bearish":
                emoji = "🔴"
            else:
                emoji = "⚪️"

            text = (
                f"📊 <b>Crowd Sentiment — {_asset_header(ticker)}</b>\n\n"
                f"{emoji} Sentiment: <b>{sent}</b>\n\n"
                f"🟢 Bullish: <b>{sentiment['bullish_pct']}%</b>\n"
                f"🔴 Bearish: <b>{sentiment['bearish_pct']}%</b>\n"
                f"⚪️ Neutral: <b>{sentiment['neutral_pct']}%</b>\n\n"
                f"📡 Based on <b>{sentiment['based_on_signals']}</b> signals (24h)"
            )

            try:
                await status_msg.edit_text(text, parse_mode="HTML")
            except Exception:
                await _safe_delete_message(status_msg)
                await update.message.reply_text(text, parse_mode="HTML")

        except Exception as e:
            logger.exception(f"show_crowd_sentiment_handler failed for {ticker}")
            try:
                await status_msg.edit_text("⚠️ Не удалось получить сентимент, попробуйте позже.")
            except Exception:
                await _safe_delete_message(status_msg)
                await update.message.reply_text(f"⚠️ Не удалось получить сентимент: {e}")


# ---------------------------------------------------------------------------
# Portfolio handler
# ---------------------------------------------------------------------------