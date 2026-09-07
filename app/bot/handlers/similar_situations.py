"""
Similar situations handlers — a separate entry point that searches the
Trade/Signal/Outcome history for setups like the current one.

The flow mirrors the existing Market History flow (extract_pattern_signature →
rank_similar_market_situations) but draws its candidate pool from closed trades
and signals with checked outcomes instead of ScreenshotAnalysis records only.
"""
import logging

from telegram import Update, ReplyKeyboardMarkup
from telegram.ext import ContextTypes

from app.bot.auth import _is_authorized
from app.bot.keyboards import BTN_BACK
from app.bot.formatters import _format_similar_situations_result
from app.async_helpers import run_blocking
from app.ai_analyzer import (
    analyze_chart_screenshot,
    extract_pattern_signature,
    rank_similar_market_situations,
)
from app.market_history_engine import (
    build_history_candidates,
    count_completed_situations,
    insufficient_history_message,
    merge_ranked_candidates,
    score_tag_overlap,
    similarity_percent,
)
from app.models import db_session
from app.bot.utils import _safe_delete_message

logger = logging.getLogger(__name__)


async def start_similar_situations(
    update: Update, context: ContextTypes.DEFAULT_TYPE, asset: str
) -> None:
    """Prompt the user for a screenshot or a short text description."""
    context.user_data["nav"] = "similar_situations"
    context.user_data["asset"] = asset
    await update.message.reply_text(
        "🧠 <b>Похожие ситуации</b>\n\n"
        "Пришлите скриншот текущего графика или коротко опишите ситуацию "
        "текстом — я найду похожие моменты в вашей истории торгов.",
        parse_mode="HTML",
        reply_markup=ReplyKeyboardMarkup([[BTN_BACK]], resize_keyboard=True),
    )


async def handle_similar_situations_query(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
    image_bytes: bytes | None = None,
    text: str | None = None,
) -> None:
    """Build a pattern signature from the screenshot/text and rank the past
    Trade/Signal/Outcome situations against it."""
    if not await _is_authorized(update):
        return

    status_msg = await update.message.reply_text("⏳ Ищу похожие ситуации в истории...")
    try:
        if image_bytes is not None:
            from app.api.service import get_similar_situations_service
            with db_session() as db:
                result = await get_similar_situations_service(db, context.user_data.get("asset", "XAUUSD"), text or "", image_bytes)
            items = result.get("situations") or []
            for item in items:
                item["trade_context"] = {k: item.get(k) for k in (
                    "date", "direction", "result_pct", "is_profit", "was_correct", "notes")}
            output = _format_similar_situations_result(items) if items else result.get("message", "Похожих ситуаций нет.")
            await status_msg.edit_text(output, parse_mode="HTML")
            return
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

        signature_input: dict = {}
        if screenshot_analysis is not None:
            signature_input["screenshot_analysis"] = screenshot_analysis
        if text is not None:
            signature_input["user_text"] = text

        signature = await run_blocking(extract_pattern_signature, signature_input)
        if signature is None or not signature.get("tags") or not signature.get("summary"):
            try:
                await status_msg.edit_text("⚠️ Не удалось определить ситуацию, попробуйте позже.")
            except Exception:
                await _safe_delete_message(status_msg)
                await update.message.reply_text("⚠️ Не удалось определить ситуацию, попробуйте позже.")
            return

        with db_session() as db:
            total = count_completed_situations(db)
            insufficient = insufficient_history_message(total)
            if insufficient is not None:
                try:
                    await status_msg.edit_text(insufficient, parse_mode="HTML")
                except Exception:
                    await _safe_delete_message(status_msg)
                    await update.message.reply_text(insufficient, parse_mode="HTML")
                return

            candidates = build_history_candidates(db, limit=20)
            ranked = await run_blocking(
                rank_similar_market_situations,
                signature["summary"],
                signature["tags"],
                candidates,
            )
            if not ranked:
                text_result = _format_similar_situations_result([])
                try:
                    await status_msg.edit_text(text_result, parse_mode="HTML")
                except Exception:
                    await _safe_delete_message(status_msg)
                    await update.message.reply_text(text_result, parse_mode="HTML")
                return

            merged = merge_ranked_candidates(ranked, candidates)
            for item in merged:
                _, item["matched_tags"] = score_tag_overlap(signature["tags"], item.get("tags", []))
                item["similarity_pct"] = similarity_percent(
                    signature["tags"], item.get("tags", []),
                    signature.get("direction"), (item.get("trade_context") or {}).get("direction"),
                )
            text_result = _format_similar_situations_result(merged)
            try:
                await status_msg.edit_text(text_result, parse_mode="HTML")
            except Exception:
                await _safe_delete_message(status_msg)
                await update.message.reply_text(text_result, parse_mode="HTML")
    except Exception as e:
        logger.exception("handle_similar_situations_query failed")
        try:
            await status_msg.edit_text(f"⚠️ Не удалось найти похожие ситуации: {e}")
        except Exception:
            await _safe_delete_message(status_msg)
            await update.message.reply_text(f"⚠️ Не удалось найти похожие ситуации: {e}")
