"""
Интерактивный Telegram-бот с кнопками.

В отличие от telegram_bot.py (который только ПУШИТ сигналы в чат),
этот модуль поднимает полноценного бота, который слушает сообщения
пользователя и отвечает на нажатия кнопок.

Кнопки:
- 📰 Новости по золоту   -> последние новости, релевантные XAUUSD
- 📈 Анализ золота       -> AI-анализ необработанных новостей (+ RSI)
- 📊 Последний сигнал    -> последний сигнал по XAUUSD
- 📜 История сигналов    -> последние 10 сигналов по XAUUSD
- 🔄 Обновить данные     -> сбор новостей + анализ + рассылка сильных сигналов

Доступ ограничен TELEGRAM_CHAT_ID из .env.
"""

import asyncio
import html
import logging
import threading
from io import BytesIO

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
from app.signal_engine import process_unprocessed_news, is_relevant_to_gold
from app.price_data import generate_rsi_chart
from app.telegram_bot import send_signals_to_telegram, send_news_digest

logger = logging.getLogger(__name__)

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

TELEGRAM_MESSAGE_LIMIT = 4000


def _truncate(text: str, limit: int = TELEGRAM_MESSAGE_LIMIT) -> str:
    if len(text) <= limit:
        return text
    return text[: limit - 1].rstrip() + "…"


def _open_db():
    """Достаём сессию БД из генератора get_db()."""
    gen = get_db()
    db = next(gen)
    return db, gen


async def _is_authorized(update: Update) -> bool:
    if not settings.TELEGRAM_CHAT_ID:
        logger.warning(
            "TELEGRAM_CHAT_ID не задан — контроль доступа отключён, "
            "бот отвечает ЛЮБОМУ пользователю Telegram!"
        )
        return True

    chat_id = str(update.effective_chat.id) if update.effective_chat else None
    if chat_id != str(settings.TELEGRAM_CHAT_ID):
        logger.warning(f"Отклонён доступ для chat_id={chat_id}")
        if update.message:
            await update.message.reply_text("⛔ Доступ запрещён.")
        return False

    return True


async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not await _is_authorized(update):
        return
    await update.message.reply_text(
        "👋 Привет! Я торговый AI-ассистент по золоту (XAUUSD).\n\n"
        "Выбери, что показать, с помощью кнопок ниже:",
        reply_markup=MAIN_KEYBOARD,
    )


async def show_gold_news(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not await _is_authorized(update):
        return

    db, gen = _open_db()
    try:
        recent_news = (
            db.query(News)
            .order_by(News.fetched_at.desc())
            .limit(80)
            .all()
        )

        gold_news = [
            n for n in recent_news
            if is_relevant_to_gold(n.title or "")
        ][:10]

        if not gold_news:
            await update.message.reply_text("Пока нет свежих новостей по золоту.")
            return

        lines = ["📰 <b>Последние новости по золоту:</b>\n"]
        for n in gold_news:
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
        logger.exception("Ошибка в show_gold_news")
        await update.message.reply_text(f"⚠️ Ошибка при получении новостей: {e}")
    finally:
        db.close()
        gen.close()


async def analyze_gold(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not await _is_authorized(update):
        return

    await update.message.reply_text("⏳ Анализирую новости по золоту, подожди немного...")

    db, gen = _open_db()
    try:
        new_signals = process_unprocessed_news(db)
        gold_signals = [
            s for s in new_signals
            if s.asset == "XAUUSD"
            and (s.signal_strength or 0) >= settings.SIGNAL_THRESHOLD
        ]

        if not gold_signals:
            await update.message.reply_text(
                "Новых сильных сигналов по золоту нет.\n"
                f"(порог силы ≥ {settings.SIGNAL_THRESHOLD}, "
                "либо все новости уже обработаны / AI не нашёл влияния)."
            )
            await _send_rsi_chart(update)
            return

        for s in gold_signals:
            reasoning = html.escape(s.reasoning or "")
            text = (
                f"📈 <b>Анализ золота (XAUUSD)</b>\n\n"
                f"Направление: {DIRECTION_TEXT.get(s.direction, s.direction)}\n"
                f"Уверенность AI: {s.confidence}/100\n"
                f"Сила сигнала: {s.signal_strength}/100\n\n"
                f"💡 {reasoning}"
            )
            await update.message.reply_text(_truncate(text), parse_mode="HTML")
            # Помечаем отправленными здесь, чтобы /run-now не продублировал push
            s.sent_to_telegram = True
            db.add(s)

        db.commit()
        await _send_rsi_chart(update)
    except Exception as e:
        logger.exception("Ошибка в analyze_gold")
        await update.message.reply_text(f"⚠️ Ошибка при анализе: {e}")
    finally:
        db.close()
        gen.close()


async def _send_rsi_chart(update: Update):
    try:
        image_bytes, rsi_value, status = generate_rsi_chart()
    except Exception as e:
        logger.warning(f"Не удалось построить RSI-график: {e}")
        await update.message.reply_text(f"⚠️ Не удалось построить график RSI: {e}")
        return

    caption = (
        f"📊 <b>RSI (4H) по золоту</b>\n\n"
        f"Значение: <b>{rsi_value:.1f}</b>\n"
        f"Статус: {status}"
    )
    await update.message.reply_photo(
        photo=BytesIO(image_bytes),
        caption=caption,
        parse_mode="HTML",
    )


async def last_signal(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not await _is_authorized(update):
        return

    db, gen = _open_db()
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

        reasoning = html.escape(signal.reasoning or "")
        text = (
            f"📊 <b>Последний сигнал по золоту</b>\n\n"
            f"Направление: {DIRECTION_TEXT.get(signal.direction, signal.direction)}\n"
            f"Уверенность AI: {signal.confidence}/100\n"
            f"Сила сигнала: {signal.signal_strength}/100\n"
            f"Время: {signal.created_at.strftime('%d.%m.%Y %H:%M')}\n\n"
            f"💡 {reasoning}"
        )
        await update.message.reply_text(_truncate(text), parse_mode="HTML")
        await _send_rsi_chart(update)
    except Exception as e:
        logger.exception("Ошибка в last_signal")
        await update.message.reply_text(f"⚠️ Ошибка: {e}")
    finally:
        db.close()
        gen.close()


async def signal_history(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not await _is_authorized(update):
        return

    db, gen = _open_db()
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

        await update.message.reply_text(_truncate("\n".join(lines)), parse_mode="HTML")
    except Exception as e:
        logger.exception("Ошибка в signal_history")
        await update.message.reply_text(f"⚠️ Ошибка: {e}")
    finally:
        db.close()
        gen.close()


async def refresh_data(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not await _is_authorized(update):
        return

    await update.message.reply_text("🔄 Собираю свежие новости и прогоняю анализ...")

    db, gen = _open_db()
    try:
        new_news = fetch_all_feeds(db)

        if settings.SEND_RAW_NEWS_DIGEST and new_news:
            send_news_digest(new_news, db)

        new_signals = process_unprocessed_news(db)
        send_signals_to_telegram(new_signals, db)

        gold_count = len([s for s in new_signals if s.asset == "XAUUSD"])
        strong_count = len(
            [
                s for s in new_signals
                if s.asset == "XAUUSD"
                and (s.signal_strength or 0) >= settings.SIGNAL_THRESHOLD
            ]
        )

        await update.message.reply_text(
            f"✅ Готово!\n\n"
            f"Новых новостей: {len(new_news)}\n"
            f"Новых сигналов по золоту: {gold_count}\n"
            f"Отправлено сильных (≥{settings.SIGNAL_THRESHOLD}): {strong_count}\n\n"
            f"Загляни в «📊 Последний сигнал» или «📜 История сигналов»."
        )
        await _send_rsi_chart(update)
    except Exception as e:
        logger.exception("Ошибка в refresh_data")
        await update.message.reply_text(f"⚠️ Ошибка при обновлении: {e}")
    finally:
        db.close()
        gen.close()


async def unknown_text(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not await _is_authorized(update):
        return
    await update.message.reply_text(
        "Не понял команду 🤔 Используй кнопки ниже:",
        reply_markup=MAIN_KEYBOARD,
    )


async def on_error(update: object, context: ContextTypes.DEFAULT_TYPE):
    logger.error(f"Необработанная ошибка в боте: {context.error}", exc_info=context.error)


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
    application.add_error_handler(on_error)

    return application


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

        logger.info("Бот с кнопками запущен и слушает сообщения")
        loop.run_forever()

    _bot_thread = threading.Thread(target=_run, daemon=True, name="telegram-bot")
    _bot_thread.start()


def stop_bot():
    """Вызывать при остановке FastAPI (в lifespan)."""
    global _bot_loop, _bot_app

    if _bot_loop is None or _bot_app is None:
        return

    async def _shutdown():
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
        logger.warning(f"Ошибка при остановке бота: {e}")
        try:
            _bot_loop.call_soon_threadsafe(_bot_loop.stop)
        except Exception:
            pass
