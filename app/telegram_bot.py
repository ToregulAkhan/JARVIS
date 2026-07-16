"""
Отправка сигналов и новостей в Telegram.
"""

import html
import logging

import requests

from app.config import settings
from app.models import Signal
from app.price_data import generate_rsi_chart

logger = logging.getLogger(__name__)

# Telegram режет сообщения на 4096 символов; берём запас под HTML-теги
TELEGRAM_MESSAGE_LIMIT = 4000

DIRECTION_EMOJI = {
    "UP": "🟢",
    "DOWN": "🔴",
    "NEUTRAL": "⚪️",
}


def _truncate(text: str, limit: int = TELEGRAM_MESSAGE_LIMIT) -> str:
    if len(text) <= limit:
        return text
    return text[: limit - 1].rstrip() + "…"


def get_news_emoji(title: str) -> str:
    title = title.lower()

    if any(word in title for word in ["gold", "xau"]):
        return "🥇"

    if any(word in title for word in ["oil", "crude", "brent", "wti"]):
        return "🛢"

    if any(word in title for word in ["bitcoin", "btc", "crypto", "ethereum", "eth"]):
        return "₿"

    if any(word in title for word in ["fed", "powell", "rate", "interest", "inflation", "cpi", "ppi"]):
        return "🏦"

    if any(word in title for word in ["iran", "israel", "ukraine", "russia", "war", "attack", "missile", "hormuz"]):
        return "🌍"

    if any(word in title for word in ["stock", "nasdaq", "sp500", "dow", "shares"]):
        return "📈"

    return "📰"


def format_signal_message(signal: Signal) -> str:
    emoji = DIRECTION_EMOJI.get(signal.direction, "⚪️")

    direction_text = {
        "UP": "Рост",
        "DOWN": "Падение",
        "NEUTRAL": "Неопределённо",
    }.get(signal.direction, signal.direction)

    source = html.escape(signal.news.source if signal.news else "Неизвестно")
    title = html.escape(signal.news.title if signal.news else "")
    link = html.escape(signal.news.link if signal.news else "", quote=True)
    reasoning = html.escape(signal.reasoning or "")

    message = f"""
🚨 <b>НОВЫЙ ТОРГОВЫЙ СИГНАЛ</b>

━━━━━━━━━━━━━━

{emoji} <b>Актив:</b> {html.escape(signal.asset or "")}

📈 <b>Направление:</b> {direction_text}

🔥 <b>Сила сигнала:</b> {signal.signal_strength}/100

🎯 <b>Уверенность AI:</b> {signal.confidence}/100

💡 <b>Причина:</b>

{reasoning}

📰 <b>Источник:</b>
{source}

📝 <b>Новость:</b>

{title}

🔗 <a href="{link}">Читать полностью</a>

━━━━━━━━━━━━━━
""".strip()

    return _truncate(message)


def send_telegram_message(text: str) -> bool:
    if not settings.TELEGRAM_BOT_TOKEN:
        logger.error("TELEGRAM_BOT_TOKEN отсутствует")
        return False

    if not settings.TELEGRAM_CHAT_ID:
        logger.error("TELEGRAM_CHAT_ID отсутствует")
        return False

    url = f"https://api.telegram.org/bot{settings.TELEGRAM_BOT_TOKEN}/sendMessage"

    payload = {
        "chat_id": settings.TELEGRAM_CHAT_ID,
        "text": _truncate(text),
        "parse_mode": "HTML",
        "disable_web_page_preview": False,
    }

    try:
        response = requests.post(url, json=payload, timeout=10)
        response.raise_for_status()
        return True

    except Exception as e:
        logger.error(f"Ошибка отправки сообщения: {e}")
        return False


def send_telegram_photo(image_bytes: bytes, caption: str = "") -> bool:
    """Отправляет изображение (например, график RSI) в Telegram-чат."""
    if not settings.TELEGRAM_BOT_TOKEN:
        logger.error("TELEGRAM_BOT_TOKEN отсутствует")
        return False

    if not settings.TELEGRAM_CHAT_ID:
        logger.error("TELEGRAM_CHAT_ID отсутствует")
        return False

    url = f"https://api.telegram.org/bot{settings.TELEGRAM_BOT_TOKEN}/sendPhoto"

    files = {"photo": ("rsi_chart.png", image_bytes, "image/png")}
    data = {
        "chat_id": settings.TELEGRAM_CHAT_ID,
        "caption": _truncate(caption, 1000),  # у caption отдельный, более короткий лимит Telegram
        "parse_mode": "HTML",
    }

    try:
        response = requests.post(url, files=files, data=data, timeout=20)
        response.raise_for_status()
        return True

    except Exception as e:
        logger.error(f"Ошибка отправки графика: {e}")
        return False


def send_rsi_chart_for_gold() -> bool:
    """
    Строит и отправляет в Telegram график цены+RSI(4H) по золоту.
    Используется отдельно и вызывается автоматически после сигнала по XAUUSD.
    """
    try:
        image_bytes, rsi_value, status = generate_rsi_chart()
    except Exception as e:
        logger.error(f"Не удалось построить RSI-график: {e}")
        return False

    caption = (
        f"📊 <b>RSI (4H) по золоту</b>\n\n"
        f"Значение: <b>{rsi_value:.1f}</b>\n"
        f"Статус: {status}"
    )
    return send_telegram_photo(image_bytes, caption)


def send_news_digest(news_items: list, db) -> None:
    if not news_items:
        return

    lines = [
        "📰 <b>Trading AI News</b>",
        "━━━━━━━━━━━━━━"
    ]

    for item in news_items[:10]:
        emoji = get_news_emoji(item.title or "")
        title = html.escape(item.title or "")
        link = html.escape(item.link or "", quote=True)
        source = html.escape(item.source or "")

        lines.append(
            f'{emoji} <a href="{link}">{title}</a>\n'
            f'📌 <i>{source}</i>'
        )

    lines.append("━━━━━━━━━━━━━━")
    lines.append(f"📊 Всего новых новостей: <b>{len(news_items)}</b>")

    send_telegram_message("\n\n".join(lines))


def send_signals_to_telegram(signals: list, db) -> None:
    for signal in signals:

        if signal.signal_strength < settings.SIGNAL_THRESHOLD:
            continue

        if signal.sent_to_telegram:
            continue

        message = format_signal_message(signal)

        if send_telegram_message(message):
            signal.sent_to_telegram = True
            db.add(signal)

            # Вместе с сигналом по золоту сразу шлём график RSI (4H)
            if (signal.asset or "").upper().replace("/", "") in {"XAUUSD", "XAU", "GOLD"}:
                send_rsi_chart_for_gold()

    db.commit()