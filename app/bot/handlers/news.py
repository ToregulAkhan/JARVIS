"""
News handlers — latest news, gold news analysis with period filtering.
"""
import asyncio
import html
import json
import logging
from typing import NamedTuple

from telegram import Update, ReplyKeyboardMarkup
from telegram.ext import ContextTypes

from app.bot.keyboards import BTN_BACK, build_gold_dashboard_keyboard
from app.bot.formatters import (
    _truncate, _detect_country_flag, _score_news_priority,
    format_news_period_report_parts, _asset_header,
)
from app.ai_analyzer import (
    _call_completion as _ai_completion,
    _AI_COMBINED_PROMPT,
)
from app.async_helpers import async_fetch_all_feeds, async_generate_news_period_report, run_blocking
from app.models import db_session, GoldNewsCache, News
from app.assets import normalize_ticker
from app.signal_engine import filter_news_for_asset
from app.bot.utils import _safe_delete_message
from app.bot.handlers.menu import handle_back


class _GoldEntrySnapshot(NamedTuple):
    severity: str
    translated_title: str

logger = logging.getLogger(__name__)

TELEGRAM_MESSAGE_LIMIT = 4000


async def show_latest_news(
    update: Update, context: ContextTypes.DEFAULT_TYPE, asset: str
) -> None:
    ticker = normalize_ticker(asset)
    status_msg = await update.message.reply_text("⏳ Загружаю последние новости...")
    with db_session() as db:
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

    MAX_NEWS = 3
    MAX_NEWS_IF_MAJOR = 5

    # First, fetch fresh news from all RSS sources
    with db_session() as db:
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
        except Exception:
            logger.exception("show_gold_news_handler: fetch news failed")
            await update.message.reply_text("⚠️ Error fetching news.")
            return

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

    with db_session() as db2:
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
            "📰 <b>Gold News</b>",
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
        logger.warning("AI returned missing/invalid translated_title — excluding")
        return {"relevant_to_gold": False, "severity": "HIGH", "translated_title": None}
    if severity not in {"CRITICAL", "HIGH"}:
        logger.warning(f"AI returned missing/invalid severity={severity!r} — defaulting to HIGH")
        severity = "HIGH"

    return {
        "relevant_to_gold": relevant,
        "severity": severity,
        "translated_title": translated.strip(),
    }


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
    try:
        with db_session() as db:
            result = await async_generate_news_period_report(db, hours)
            if result.get("empty"):
                await status_msg.edit_text(result.get("message", "Новостей за выбранный период не найдено."))
                await update.message.reply_text(
                    "Выберите действие:",
                    reply_markup=build_gold_dashboard_keyboard(),
                )
                context.user_data["nav"] = "dashboard"
                return

            # Развёрнутый разбор не влезает в одно сообщение Telegram (4096
            # символов), поэтому шлём частями вместо обрезания анализа.
            report_parts = format_news_period_report_parts(
                result["report"],
                period_labels.get(hours, f"Последние {hours} часов"),
                result.get("selected_count", 0),
                selected=result.get("selected_news"),
                hours=hours,
            )
            await status_msg.edit_text(report_parts[0], parse_mode="HTML")
            for extra_part in report_parts[1:]:
                await update.message.reply_text(extra_part, parse_mode="HTML")
            await update.message.reply_text(
            "Выберите действие:",
            reply_markup=build_gold_dashboard_keyboard(),
            )
            context.user_data["nav"] = "dashboard"
    except asyncio.CancelledError:
        raise
