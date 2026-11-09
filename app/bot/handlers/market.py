"""
Market analysis and history handlers — overview, analysis, history, calendar.
"""
import asyncio
import html
import logging
import time
from io import BytesIO

from telegram import InputMediaPhoto, Update
from telegram.ext import ContextTypes

from app.bot.auth import _is_authorized
from app.bot.formatters import _format_market_history_result, _truncate
from app.async_helpers import run_blocking, build_market_analysis_async
from app.config import settings
from app.models import db_session
from app.ai_analyzer import (
    analyze_chart_screenshot,
    extract_pattern_signature,
    rank_similar_market_situations,
)
from app.market_history_engine import (
    build_candidate_payload, find_candidate_situations,
    get_trading_pattern_stats,
    cached_screenshot_analysis,
)
from app.market_overview import (
    build_market_overview, format_market_overview, generate_overview_chart,
)
from app.market_analysis import (
    finish_timings,
    format_market_analysis,
    generate_market_analysis_chart,
    _TG_SPLIT_MARKER,
)
from app.calendar_engine import explain_gold_impact
from app.bot.utils import _safe_delete_message

logger = logging.getLogger(__name__)

TELEGRAM_MESSAGE_LIMIT = 4000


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


async def show_market_analysis_handler(
    update: Update, context: ContextTypes.DEFAULT_TYPE, asset: str
) -> None:
    """Build and send the deep-dive Market Analysis for XAUUSD."""
    from app.assets import normalize_ticker
    if normalize_ticker(asset) != "XAUUSD":
        await update.message.reply_text("Глубокий анализ рынка поддерживает только XAUUSD (золото).")
        return
    status_msg = await update.message.reply_text("⏳ Провожу глубокий анализ рынка...")

    try:
        with db_session() as db:
            analysis = await build_market_analysis_async(db)
        text = format_market_analysis(analysis)
        text, _, extra_text = text.partition(_TG_SPLIT_MARKER)

        try:
            await status_msg.edit_text(text, parse_mode="HTML")
        except Exception:
            await _safe_delete_message(status_msg)
            await update.message.reply_text(text, parse_mode="HTML")

        if extra_text:
            await update.message.reply_text(extra_text, parse_mode="HTML")

        charts_started = time.monotonic()
        chart_4h, chart_d1 = await run_blocking(generate_market_analysis_chart, analysis)
        finish_timings(analysis, charts=time.monotonic() - charts_started)  # one INFO line
        caption = (
            f"📈 <b>Анализ рынка — {analysis['emoji']} {analysis['name']} ({analysis['asset']})</b>\n"
            f"Price: <b>{analysis['price']:.2f}</b>\n"
            f"{analysis['verdict_label']}"
        )
        charts = [c for c in (chart_4h, chart_d1) if c]
        if len(charts) >= 2:
            # Both charts as one album — Telegram requires 2+ items for a
            # media group; caption only shows on the first item.
            media = [
                InputMediaPhoto(media=BytesIO(charts[0]), caption=caption, parse_mode="HTML"),
                InputMediaPhoto(media=BytesIO(charts[1])),
            ]
            await update.message.reply_media_group(media=media)
        elif len(charts) == 1:
            await update.message.reply_photo(
                photo=BytesIO(charts[0]),
                caption=caption,
                parse_mode="HTML",
            )

    except asyncio.CancelledError:
        logger.info("show_market_analysis_handler cancelled")
        raise
    except Exception as e:
        logger.exception("show_market_analysis_handler failed")
        try:
            await status_msg.edit_text("⚠️ Не удалось получить анализ рынка, попробуйте позже.")
        except Exception:
            await _safe_delete_message(status_msg)
            await update.message.reply_text(f"⚠️ Не удалось получить анализ рынка: {e}")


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
        cached = None
        if image_bytes is not None:
            with db_session() as db:
                cached = cached_screenshot_analysis(db, image_bytes)
            screenshot_analysis = cached[0] if cached else await run_blocking(analyze_chart_screenshot, image_bytes)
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

        signature = cached[1] if cached and cached[1] and not text else await run_blocking(extract_pattern_signature, signature_input)
        if signature is None or not signature.get("tags") or not signature.get("summary"):
            try:
                await status_msg.edit_text("⚠️ Не удалось проанализировать ситуацию, попробуйте позже.")
            except Exception:
                await _safe_delete_message(status_msg)
                await update.message.reply_text("⚠️ Не удалось проанализировать ситуацию, попробуйте позже.")
            return

        with db_session() as db:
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


async def show_economic_calendar_handler(
    update: Update, context: ContextTypes.DEFAULT_TYPE, asset: str
) -> None:
    """Build and send today's economic events."""
    from app.calendar_engine import get_today_events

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
