"""
Screenshot analysis handlers — analyze, route, save.
"""
import logging

from telegram import Update, ReplyKeyboardMarkup
from telegram.ext import ContextTypes

from app.bot.auth import _is_authorized
from app.bot.keyboards import BTN_BACK, build_trade_result_keyboard
from app.bot.formatters import _format_screenshot_analysis, _truncate
from app.async_helpers import run_blocking
from app.ai_analyzer import analyze_chart_screenshot, extract_pattern_signature
from app.file_storage import save_screenshot_file
from app.market_history_engine import (
    save_screenshot_analysis,
    cached_screenshot_analysis,
    compute_image_hash,
)
from app.models import ScreenshotAnalysis, db_session
from app.bot.utils import _safe_delete_message
from app.bot.handlers.market import handle_market_history_query
from app.bot.handlers.ai_chat import handle_ai_chat_screenshot
from app.bot.handlers.similar_situations import handle_similar_situations_query

logger = logging.getLogger(__name__)

TELEGRAM_MESSAGE_LIMIT = 4000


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

        with db_session() as db:
            cached = cached_screenshot_analysis(db, image_bytes)
        data = cached[0] if cached else await run_blocking(analyze_chart_screenshot, image_bytes)

        if data is None:
            try:
                await status_msg.edit_text("⚠️ Не удалось проанализировать скриншот, попробуйте позже.")
            except Exception:
                await _safe_delete_message(status_msg)
                await update.message.reply_text("⚠️ Не удалось проанализировать скриншот, попробуйте позже.")
            return

        signature = cached[1] if cached and cached[1] else await run_blocking(extract_pattern_signature, {"screenshot_analysis": data})
        pattern_tags = signature["tags"] if signature else None
        pattern_summary = signature["summary"] if signature else None

        with db_session() as db:
            await _save_screenshot_analysis_record(
                db,
                image_bytes,
                "image/jpeg",
                data,
                pattern_tags=pattern_tags,
                pattern_summary=pattern_summary,
                pattern_direction=signature.get("direction") if signature else None,
            )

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
    if nav == "similar_situations":
        if not update.message.photo:
            return
        photo = update.message.photo[-1]
        photo_file = await photo.get_file()
        image_bytes = bytes(await photo_file.download_as_bytearray())
        caption = (update.message.caption or "").strip() or None
        await handle_similar_situations_query(update, context, image_bytes=image_bytes, text=caption)
        return
    # Photos received outside recognized flows are silently ignored,
    # matching the existing behaviour for unrecognized input.


# ---------------------------------------------------------------------------
# Economic Calendar handler
# ---------------------------------------------------------------------------


async def _handle_log_trade_photo(update: Update, context: ContextTypes.DEFAULT_TYPE, image_bytes: bytes) -> None:
    step = context.user_data.get("log_trade_step")
    if step != "screenshot":
        return

    trade_data = context.user_data.get("log_trade_data", {})
    status_msg = await update.message.reply_text("⏳ Анализирую скриншот для сделки...")
    try:
        with db_session() as db:
            cached = cached_screenshot_analysis(db, image_bytes)
        analysis = cached[0] if cached else await run_blocking(analyze_chart_screenshot, image_bytes)
        if analysis is None:
            try:
                await status_msg.edit_text("⚠️ Не удалось проанализировать скриншот, пожалуйста, попробуйте снова или нажмите Skip.")
            except Exception:
                await _safe_delete_message(status_msg)
                await update.message.reply_text("⚠️ Не удалось проанализировать скриншот, пожалуйста, попробуйте снова или нажмите Skip.")
            return

        with db_session() as db:
            signature = cached[1] if cached and cached[1] else await run_blocking(extract_pattern_signature, {"screenshot_analysis": analysis})
            pattern_tags = signature["tags"] if signature else None
            pattern_summary = signature["summary"] if signature else None
            screenshot = save_screenshot_analysis(
                db,
                image_path=save_screenshot_file(image_bytes, "image/jpeg"),
                raw_analysis=analysis,
                image_hash=compute_image_hash(image_bytes),
                pattern_direction=signature.get("direction") if signature else None,
                source="trade_journal",
                pattern_tags=pattern_tags,
                pattern_summary=pattern_summary,
            )
            trade_data["screenshot_analysis_id"] = screenshot.id
            context.user_data["log_trade_data"] = trade_data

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


async def _save_screenshot_analysis_record(
    db,
    image_bytes,
    mime_type,
    raw_analysis,
    source="analyze_screenshot",
    trade_id=None,
    pattern_tags=None,
    pattern_summary=None,
    pattern_direction=None,
):
    if source == "analyze_screenshot":
        cached = cached_screenshot_analysis(db, image_bytes)
        if cached and cached[1]:
            return cached[2]
    image_path = save_screenshot_file(image_bytes, mime_type)
    try:
        save_screenshot_analysis(
            db,
            image_path=image_path,
            raw_analysis=raw_analysis,
            image_hash=compute_image_hash(image_bytes),
            pattern_direction=pattern_direction,
            source=source,
            trade_id=trade_id,
            pattern_tags=pattern_tags,
            pattern_summary=pattern_summary,
        )
    except Exception:
        logger.exception("Failed to save screenshot analysis record")


# ---------------------------------------------------------------------------
# Chart Analysis history display
# ---------------------------------------------------------------------------


async def show_chart_analysis_handler(
    update: Update, context: ContextTypes.DEFAULT_TYPE, asset: str
) -> None:
    """Display recent ScreenshotAnalysis history records."""
    status_msg = await update.message.reply_text("⏳ Загружаю историю анализов...")

    with db_session() as db:
        try:
            records = (
                db.query(ScreenshotAnalysis)
                .order_by(ScreenshotAnalysis.created_at.desc())
                .limit(5)
                .all()
            )

            if not records:
                await status_msg.edit_text(
                    "📷 <b>Chart Analysis</b>\n\n"
                    "У вас пока нет сохранённых анализов графиков. "
                    "Используйте <b>Analyze Screenshot</b> в меню Trades, "
                    "чтобы проанализировать скриншот графика.",
                    parse_mode="HTML",
                )
                return

            lines = ["📷 <b>Chart Analysis History</b>\n"]
            for r in records:
                created = r.created_at.strftime("%d.%m %H:%M") if r.created_at else "—"
                asset_str = r.asset or "—"
                source_label = "📸 Analyze" if r.source == "analyze_screenshot" else "📊 Trade Journal"
                summary = _truncate(r.pattern_summary or "", width=100)

                lines.append(
                    f"━━━━━━━━━━━━━━━━━━━━\n"
                    f"#{r.id} | <b>{asset_str}</b> | {created}\n"
                    f"  {source_label}\n"
                    f"  🏷 {summary}\n"
                )

            text = _truncate("\n".join(lines))
            try:
                await status_msg.edit_text(text, parse_mode="HTML")
            except Exception:
                await _safe_delete_message(status_msg)
                await update.message.reply_text(text, parse_mode="HTML")

        except Exception as e:
            logger.exception("show_chart_analysis_handler failed")
            try:
                await status_msg.edit_text("⚠️ Не удалось загрузить историю анализов, попробуйте позже.")
            except Exception:
                await _safe_delete_message(status_msg)
                await update.message.reply_text(f"⚠️ Не удалось загрузить историю анализов: {e}")
