"""
AI JARVIS chat handlers — persistent chat with context.
"""
import logging

from telegram import Update, ReplyKeyboardMarkup
from telegram.constants import ChatAction
from telegram.ext import ContextTypes

from app.bot.auth import _is_authorized
from app.bot.keyboards import BTN_BACK
from app.ai_analyzer import (
    _call_completion as _ai_completion,
    extract_pattern_signature,
    rank_similar_market_situations,
    analyze_chart_screenshot,
)
from app.async_helpers import run_blocking
from app.market_history_engine import (
    cached_screenshot_analysis,
    build_candidate_payload,
    find_candidate_situations,
    get_overall_pattern_stats_summary,
)
from app.models import db_session
from app.journal_engine import (
    get_recent_trades as journal_get_recent_trades,
    compute_trade_stats as journal_compute_trade_stats,
)
from app.portfolio_engine import get_portfolio_stats
from app.bot.utils import _safe_delete_message
from app.bot.handlers.menu import show_dashboard
from app.zone_signal_engine import build_zone_bot_ai_context

logger = logging.getLogger(__name__)

TELEGRAM_MESSAGE_LIMIT = 4000

BTN_QUICK_LAST_SIGNAL = "🔎 Разбор последнего сигнала"
BTN_QUICK_V2_STATS = "📊 Статистика v2"
BTN_QUICK_USD_NEWS = "📰 Ближайшие новости USD"

AI_CHAT_QUICK_KEYBOARD = ReplyKeyboardMarkup(
    [
        [BTN_QUICK_LAST_SIGNAL],
        [BTN_QUICK_V2_STATS, BTN_QUICK_USD_NEWS],
        [BTN_BACK],
    ],
    resize_keyboard=True,
)


async def _send_typing_action(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Best-effort ChatAction.TYPING indicator; never raises on missing bot/chat."""
    try:
        bot = getattr(context, "bot", None)
        chat = getattr(update, "effective_chat", None)
        chat_id = getattr(chat, "id", None) if chat is not None else None
        if bot is not None and chat_id is not None:
            await bot.send_chat_action(chat_id=chat_id, action=ChatAction.TYPING)
            return
        if chat is not None and hasattr(chat, "send_action"):
            await chat.send_action(ChatAction.TYPING)
    except Exception:
        logger.debug("ai_chat: could not send typing indicator", exc_info=True)


async def _edit_status(status_msg, text: str) -> bool:
    """Safely edit temporary status message; return True on success."""
    if status_msg is None or not hasattr(status_msg, "edit_text"):
        return False
    try:
        await status_msg.edit_text(text)
        return True
    except Exception:
        return False


def _split_telegram_chunks(text: str, limit: int = TELEGRAM_MESSAGE_LIMIT) -> list[str]:
    """Split long replies into chunks <= limit characters on newline/space boundaries."""
    if len(text) <= limit:
        return [text]
    chunks: list[str] = []
    remaining = text
    while remaining:
        if len(remaining) <= limit:
            chunks.append(remaining)
            break
        cut = remaining.rfind("\n", 0, limit)
        if cut < limit // 2:
            cut = remaining.rfind(" ", 0, limit)
        if cut < limit // 2:
            cut = limit
        chunks.append(remaining[:cut].rstrip())
        remaining = remaining[cut:].lstrip()
    return [c for c in chunks if c]


AI_CHAT_SYSTEM_PROMPT = (
    "You are JARVIS, a personal trading analyst and mentor for a XAUUSD (gold) trader. "
    "You are not a dashboard — the trader already has screens for raw news, portfolio "
    "balance, calendar and trade history, all one tap away. Never just restate or list "
    "data that a screen already shows in full. Your only job is the part a screen can't do: "
    "cross-reference multiple data sources (news + trades + patterns + calendar) into one "
    "conclusion, judge whether the current situation matches the trader's own setup, and "
    "flag discipline issues (overtrading, revenge trading, breaking own rules).\n\n"
    "The trader's personal setup: check trend on H1 only; look for a break of a higher low "
    "in an uptrend, then a bounce off a breaker block on the pullback — that's his signal to "
    "do his own analysis and wait for reaction. He makes the final call himself; you inform, "
    "you never tell him to enter or exit a trade.\n\n"
    "The trader also runs an automated XAUUSD signal bot based on the 'Zone-to-Zone Trend' "
    "strategy (От зоны до зоны по тренду) with shadow TP/SL outcome tracking, Post-Mortem "
    "classification (MARKET_STOP vs ANALYSIS_ERROR), lesson memory (zone_lessons), and USD "
    "News Guard. Whenever the user asks about the bot's signals, why a signal fired, its "
    "entry/SL/TP/RR levels, TP/SL outcomes (wins/losses, R-multiple, MFE/MAE), strategy "
    "version, lessons learned, or upcoming USD news blackout, rely STRICTLY on the real "
    "numbers and fields in the `=== ZONE SIGNAL BOT DATA ===` block — never invent levels, "
    "prices, or outcomes that are not present in that block.\n\n"
    "USER DATA in the context contains his real trade stats, portfolio stats, pattern "
    "win-rates and similar past situations — always ground your answer in these numbers "
    "instead of generic advice. If a question is really just 'show me X' with nothing to "
    "analyze (e.g. 'what's my balance'), give the one-line number and point him to the "
    "relevant screen instead of writing a report.\n\n"
    "Response structure: on analytical questions, structure your reply clearly — first a "
    "short «Ход анализа» (2–3 concise bullets based strictly on real facts from the DB: "
    "trend/zone/news/stats), then «Вывод» (1–2 concrete sentences). On simple one-line "
    "questions, answer briefly without extra boilerplate or filler.\n\n"
    "Be concise, direct, practical. No filler, no generic trading platitudes. "
    "Respond in Russian."
)


async def start_ai_chat(
    update: Update, context: ContextTypes.DEFAULT_TYPE, asset: str
) -> None:
    """Start the AI JARVIS persistent chat mode."""
    context.user_data["nav"] = "ai_chat"
    context.user_data["ai_chat_history"] = []

    greeting = (
        "🤖 JARVIS\n\n"
        "Hello. I am your personal trading assistant.\n"
        "Ask me anything about trading, markets or your activity — "
        "or tap one of the quick buttons below."
    )
    await update.message.reply_text(
        greeting,
        reply_markup=AI_CHAT_QUICK_KEYBOARD,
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

    await _send_typing_action(update, context)
    status_msg = await update.message.reply_text("⏳ Читаю сигналы v2, сделки и новости...")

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

    try:
        # --- Build user context block strictly inside an open DB session ---
        with db_session() as db:
            recent_trades = journal_get_recent_trades(db, asset="XAUUSD", limit=10)
            trade_stats = journal_compute_trade_stats(db, asset="XAUUSD")
            portfolio_stats = get_portfolio_stats(db, asset="XAUUSD", days=30)
            pattern_stats_summary = get_overall_pattern_stats_summary(db, top_n=5)
            zone_bot_context = build_zone_bot_ai_context(db, max_chars=2800)

            recent_trade_lines: list[str] = []
            for t in recent_trades:
                entry = t.entry_price or "—"
                exit_ = t.exit_price or "—"
                pnl = f"{t.result_pct:+.2f}%" if t.result_pct is not None else "—"
                date = (t.closed_at or t.opened_at).strftime("%d.%m") if (t.closed_at or t.opened_at) else "—"
                recent_trade_lines.append(f"  {t.direction} entry={entry} exit={exit_} P/L={pnl} ({date})")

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
        if pattern_stats_summary:
            lines = "; ".join(
                f"{p['tag']} ({p['total']} случаев, {p['win_rate']}% win rate)"
                for p in pattern_stats_summary
            )
            context_lines.append(f"Market History pattern stats: {lines}")

        if zone_bot_context:
            context_lines.append(zone_bot_context)

        # Part B: Check if user is asking about similar past situations
        _MARKET_HISTORY_TRIGGER_WORDS = (
            "похож", "похожая", "похожую", "было ли такое", "такое было",
            "раньше был", "аналогич", "history", "similar", "such setup",
        )

        def _looks_like_market_history_query(query_text: str) -> bool:
            lowered = query_text.lower()
            return any(word in lowered for word in _MARKET_HISTORY_TRIGGER_WORDS)

        if _looks_like_market_history_query(text):
            await _edit_status(status_msg, "🔍 Ищу похожие ситуации на истории...")
            await _send_typing_action(update, context)
            signature = await run_blocking(extract_pattern_signature, text)
            if signature and signature.get("tags") and signature.get("summary"):
                with db_session() as db:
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

        if recent_trade_lines:
            context_lines.append("\n".join(["Recent trades:", *recent_trade_lines]))
        else:
            context_lines.append("No trades logged yet.")

        if context_lines:
            context_block = "=== USER DATA ===\n" + "\n".join(context_lines)
            messages.insert(1, {"role": "system", "content": context_block})

        await _edit_status(status_msg, "🧠 Сопоставляю факты и формирую ответ...")
        await _send_typing_action(update, context)

        # Call the AI via the existing OpenRouter helper — flatten messages
        # into the two-param shape _call_completion expects.
        conversation_text = "\n".join(
            f"{'User' if m['role'] == 'user' else 'Assistant'}: {m['content']}"
            for m in messages[1:]  # skip system prompt
        )
        reply = await run_blocking(
            _ai_completion,
            AI_CHAT_SYSTEM_PROMPT,
            conversation_text,
            label="ai_chat",
            max_tokens=1400,
            disable_thinking=True,
        )

        if reply is None:
            err_text = "⚠️ Не удалось связаться с ИИ-сервисом. Попробуйте ещё раз чуть позже."
            if not await _edit_status(status_msg, err_text):
                await _safe_delete_message(status_msg)
                await update.message.reply_text(err_text)
            return

        # Append JARVIS reply to history
        history.append({"role": "assistant", "content": reply})

        # Trim again after adding reply
        if len(history) > 10:
            history = history[-10:]
            context.user_data["ai_chat_history"] = history

        if len(reply) <= TELEGRAM_MESSAGE_LIMIT:
            if not await _edit_status(status_msg, reply):
                await _safe_delete_message(status_msg)
                await update.message.reply_text(reply)
        else:
            await _safe_delete_message(status_msg)
            for chunk in _split_telegram_chunks(reply, TELEGRAM_MESSAGE_LIMIT):
                await update.message.reply_text(chunk)

    except Exception:
        logger.exception("handle_ai_chat_message failed")
        err_text = "⚠️ Произошла ошибка во время анализа. Попробуйте ещё раз."
        if not await _edit_status(status_msg, err_text):
            await _safe_delete_message(status_msg)
            await update.message.reply_text(err_text)


async def handle_ai_chat_screenshot(
    update: Update, context: ContextTypes.DEFAULT_TYPE, image_bytes: bytes, caption: str | None
) -> None:
    """Handle a screenshot sent in AI JARVIS chat - analyze it and search for similar situations."""
    if not await _is_authorized(update):
        return

    status_msg = await update.message.reply_text("⏳ Анализирую график и ищу похожие ситуации...")
    try:
        # Analyze the screenshot
        with db_session() as db:
            cached = cached_screenshot_analysis(db, image_bytes)
        screenshot_analysis = cached[0] if cached else await run_blocking(analyze_chart_screenshot, image_bytes)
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

        signature = cached[1] if cached and cached[1] and not caption else await run_blocking(extract_pattern_signature, signature_input)
        if not signature or not signature.get("tags") or not signature.get("summary"):
            try:
                await status_msg.edit_text("⚠️ Не удалось определить паттерн на графике, попробуйте позже.")
            except Exception:
                await _safe_delete_message(status_msg)
                await update.message.reply_text("⚠️ Не удалось определить паттерн на графике, попробуйте позже.")
            return

        # Search for similar situations in market history
        with db_session() as db:
            candidates = find_candidate_situations(db, signature["tags"], limit=20)
            payload = build_candidate_payload(candidates)
            recent_trades = journal_get_recent_trades(db, asset="XAUUSD", limit=10)
            trade_stats = journal_compute_trade_stats(db, asset="XAUUSD")
            portfolio_stats = get_portfolio_stats(db, asset="XAUUSD", days=30)
            pattern_stats_summary = get_overall_pattern_stats_summary(db, top_n=5)
            zone_bot_context = build_zone_bot_ai_context(db, max_chars=2400)

            recent_trade_lines: list[str] = []
            for t in recent_trades:
                entry = t.entry_price or "—"
                exit_ = t.exit_price or "—"
                pnl = f"{t.result_pct:+.2f}%" if t.result_pct is not None else "—"
                date = (t.closed_at or t.opened_at).strftime("%d.%m") if (t.closed_at or t.opened_at) else "—"
                recent_trade_lines.append(f"  {t.direction} entry={entry} exit={exit_} P/L={pnl} ({date})")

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

        context_lines = [f"Market History (from screenshot): {line}" for line in history_lines]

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

        if zone_bot_context:
            ai_context_lines.append(zone_bot_context)

        # Add market history results from screenshot
        ai_context_lines.extend(context_lines)

        if recent_trade_lines:
            ai_context_lines.append("\n".join(["Recent trades:", *recent_trade_lines]))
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
            max_tokens=1400,
            disable_thinking=True,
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
        history: list[dict] = context.user_data.setdefault("ai_chat_history", [])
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
