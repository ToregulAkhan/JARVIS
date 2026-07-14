"""
Интерактивный Telegram-бот с кнопками.

В отличие от telegram_bot.py (который только ПУШИТ сигналы в чат),
этот модуль поднимает полноценного бота, который слушает сообщения
пользователя и отвечает на нажатия кнопок.

Кнопки:
- 📰 Новости по золоту   -> последние новости, которые касаются XAUUSD
- 📈 Анализ золота       -> запускает AI-анализ необработанных новостей
- 📊 Последний сигнал    -> последний сигнал по XAUUSD из базы
- 📜 История сигналов    -> последние 10 сигналов по XAUUSD
- 🔄 Обновить данные     -> собрать свежие новости + прогнать анализ

Запуск бота происходит в отдельном потоке со своим event loop,
чтобы не конфликтовать с основным FastAPI-приложением (main.py).
"""

import asyncio
import logging
import threading

from telegram import Update, ReplyKeyboardMarkup
from telegram.ext import (
    Application,
    CommandHandler,
    MessageHandler,
    ContextTypes,
    filters,
)

from app.config import settings
from app.models import get_db, Signal, News
from app.news_fetcher import fetch_all_feeds
from app.signal_engine import process_unprocessed_news, GOLD_KEYWORDS

logger = logging.getLogger(__name__)

# ---------------- Тексты кнопок ----------------

BTN_NEWS = "📰 Новости по золоту"
BTN_ANALYZE = "📈 Анализ золота"
BTN_LAST_SIGNAL = "📊 Последний сигнал"
BTN_HISTORY = "📜 История сигналов"
BTN_REFRESH = "🔄 Обновить данные"

MAIN_KEYBOARD = ReplyKeyboardMarkup(
    [
        [BTN_NEWS, BTN_ANALYZE],
        [BTN_LAST_SIGNAL, BTN_HISTORY],
        [BTN_REFRESH],
    ],
    resize_keyboard=True,
)

DIRECTION_TEXT = {
    "UP": "🟢 Рост",
    "DOWN": "🔴 Падение",
    "NEUTRAL": "⚪️ Неопределённо",
}

DIRECTION_EMOJI = {
    "UP": "🟢",
    "DOWN": "🔴",
    "NEUTRAL": "⚪️",
}


def _open_db():
    """Достаём сессию БД из генератора get_db()."""
    gen = get_db()
    db = next(gen)
    return db


# ---------------- Хендлеры ----------------

async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text(
        "👋 Привет! Я торговый AI-ассистент по золоту (XAUUSD).\n\n"
        "Выбери, что показать, с помощью кнопок ниже:",
        reply_markup=MAIN_KEYBOARD,
    )


async def show_gold_news(update: Update, context: ContextTypes.DEFAULT_TYPE):
    db = _open_db()
    try:
        recent_news = (
            db.query(News)
            .order_by(News.fetched_at.desc())
            .limit(50)
            .all()
        )

        gold_news = [
            n for n in recent_news
            if any(keyword in (n.title or "").lower() for keyword in GOLD_KEYWORDS)
        ][:10]

        if not gold_news:
            await update.message.reply_text("Пока нет свежих новостей по золоту.")
            return

        lines = ["📰 <b>Последние новости по золоту:</b>\n"]
        for n in gold_news:
            lines.append(f'• <a href="{n.link}">{n.title}</a>\n  <i>{n.source}</i>')

        await update.message.reply_text(
            "\n\n".join(lines),
            parse_mode="HTML",
            disable_web_page_preview=True,
        )
    finally:
        db.close()


async def analyze_gold(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text("⏳ Анализирую новости по золоту, подожди немного...")

    db = _open_db()
    try:
        new_signals = process_unprocessed_news(db)
        gold_signals = [s for s in new_signals if s.asset == "XAUUSD"]

        if not gold_signals:
            await update.message.reply_text(
                "Новых сигналов по золоту нет.\n"
                "Либо все новости уже обработаны, либо AI не нашёл влияния на XAUUSD."
            )
            return

        for s in gold_signals:
            text = (
                f"📈 <b>Анализ золота (XAUUSD)</b>\n\n"
                f"Направление: {DIRECTION_TEXT.get(s.direction, s.direction)}\n"
                f"Уверенность AI: {s.confidence}/100\n"
                f"Сила сигнала: {s.signal_strength}/100\n\n"
                f"💡 {s.reasoning}"
            )
            await update.message.reply_text(text, parse_mode="HTML")
    finally:
        db.close()


async def last_signal(update: Update, context: ContextTypes.DEFAULT_TYPE):
    db = _open_db()
    try:
        signal = (
            db.query(Signal)
            .filter(Signal.asset == "XAUUSD")
            .order_by(Signal.created_at.desc())
            .first()
        )

        if not signal:
            await update.message.reply_text("Сигналов по золоту пока нет.")
            return

        text = (
            f"📊 <b>Последний сигнал по золоту</b>\n\n"
            f"Направление: {DIRECTION_TEXT.get(signal.direction, signal.direction)}\n"
            f"Уверенность AI: {signal.confidence}/100\n"
            f"Сила сигнала: {signal.signal_strength}/100\n"
            f"Время: {signal.created_at.strftime('%d.%m.%Y %H:%M')}\n\n"
            f"💡 {signal.reasoning}"
        )
        await update.message.reply_text(text, parse_mode="HTML")
    finally:
        db.close()


async def signal_history(update: Update, context: ContextTypes.DEFAULT_TYPE):
    db = _open_db()
    try:
        signals = (
            db.query(Signal)
            .filter(Signal.asset == "XAUUSD")
            .order_by(Signal.created_at.desc())
            .limit(10)
            .all()
        )

        if not signals:
            await update.message.reply_text("История сигналов пока пуста.")
            return

        lines = ["📜 <b>История сигналов по золоту (последние 10):</b>\n"]
        for s in signals:
            emoji = DIRECTION_EMOJI.get(s.direction, "⚪️")
            lines.append(
                f"{emoji} {s.created_at.strftime('%d.%m %H:%M')} — "
                f"{s.direction}, сила {s.signal_strength}/100"
            )

        await update.message.reply_text("\n".join(lines), parse_mode="HTML")
    finally:
        db.close()


async def refresh_data(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text("🔄 Собираю свежие новости и прогоняю анализ...")

    db = _open_db()
    try:
        new_news = fetch_all_feeds(db)
        new_signals = process_unprocessed_news(db)
        gold_count = len([s for s in new_signals if s.asset == "XAUUSD"])

        await update.message.reply_text(
            f"✅ Готово!\n\n"
            f"Новых новостей: {len(new_news)}\n"
            f"Новых сигналов по золоту: {gold_count}\n\n"
            f"Загляни в «📊 Последний сигнал» или «📜 История сигналов»."
        )
    finally:
        db.close()


async def unknown_text(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text(
        "Не понял команду 🤔 Используй кнопки ниже:",
        reply_markup=MAIN_KEYBOARD,
    )


# ---------------- Сборка приложения бота ----------------

def build_bot_app() -> Application:
    if not settings.TELEGRAM_BOT_TOKEN:
        raise RuntimeError("TELEGRAM_BOT_TOKEN не задан в .env")

    application = Application.builder().token(settings.TELEGRAM_BOT_TOKEN).build()

    application.add_handler(CommandHandler("start", start))
    application.add_handler(MessageHandler(filters.Regex(f"^{BTN_NEWS}$"), show_gold_news))
    application.add_handler(MessageHandler(filters.Regex(f"^{BTN_ANALYZE}$"), analyze_gold))
    application.add_handler(MessageHandler(filters.Regex(f"^{BTN_LAST_SIGNAL}$"), last_signal))
    application.add_handler(MessageHandler(filters.Regex(f"^{BTN_HISTORY}$"), signal_history))
    application.add_handler(MessageHandler(filters.Regex(f"^{BTN_REFRESH}$"), refresh_data))
    application.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, unknown_text))

    return application


# ---------------- Запуск бота в фоновом потоке ----------------
# python-telegram-bot требует свой asyncio event loop.
# FastAPI/uvicorn уже занимает основной loop, поэтому бот
# поднимается в отдельном потоке со своим собственным loop.

_bot_thread: threading.Thread | None = None
_bot_loop: asyncio.AbstractEventLoop | None = None
_bot_app: Application | None = None


def start_bot_in_background():
    """Вызывать один раз при старте FastAPI (в lifespan)."""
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

        logger.info("[telegram_handlers] Бот с кнопками запущен и слушает сообщения")
        loop.run_forever()

    _bot_thread = threading.Thread(target=_run, daemon=True, name="telegram-bot")
    _bot_thread.start()


def stop_bot():
    """Вызывать при остановке FastAPI (в lifespan)."""
    global _bot_loop, _bot_app

    if _bot_loop is None or _bot_app is None:
        return

    async def _shutdown():
        await _bot_app.updater.stop()
        await _bot_app.stop()
        await _bot_app.shutdown()

    future = asyncio.run_coroutine_threadsafe(_shutdown(), _bot_loop)
    try:
        future.result(timeout=10)
    except Exception as e:
        logger.warning(f"[telegram_handlers] Ошибка при остановке бота: {e}")