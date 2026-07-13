"""
Отправка сигналов и новостей в Telegram.
"""

import requests

from app.config import settings
from app.models import Signal


DIRECTION_EMOJI = {
    "UP": "🟢",
    "DOWN": "🔴",
    "NEUTRAL": "⚪️",
}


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

    source = signal.news.source if signal.news else "Неизвестно"
    title = signal.news.title if signal.news else ""
    link = signal.news.link if signal.news else ""

    return f"""
🚨 <b>НОВЫЙ ТОРГОВЫЙ СИГНАЛ</b>

━━━━━━━━━━━━━━

{emoji} <b>Актив:</b> {signal.asset}

📈 <b>Направление:</b> {direction_text}

🔥 <b>Сила сигнала:</b> {signal.signal_strength}/100

🎯 <b>Уверенность AI:</b> {signal.confidence}/100

💡 <b>Причина:</b>

{signal.reasoning}

📰 <b>Источник:</b>
{source}

📝 <b>Новость:</b>

{title}

🔗 <a href="{link}">Читать полностью</a>

━━━━━━━━━━━━━━
""".strip()


def send_telegram_message(text: str) -> bool:
    if not settings.TELEGRAM_BOT_TOKEN:
        print("[telegram] TELEGRAM_BOT_TOKEN отсутствует")
        return False

    if not settings.TELEGRAM_CHAT_ID:
        print("[telegram] TELEGRAM_CHAT_ID отсутствует")
        return False

    url = f"https://api.telegram.org/bot{settings.TELEGRAM_BOT_TOKEN}/sendMessage"

    payload = {
        "chat_id": settings.TELEGRAM_CHAT_ID,
        "text": text,
        "parse_mode": "HTML",
        "disable_web_page_preview": False,
    }

    try:
        response = requests.post(url, json=payload, timeout=10)
        response.raise_for_status()
        return True

    except Exception as e:
        print(f"[telegram] {e}")
        return False


def send_news_digest(news_items: list, db) -> None:
    if not news_items:
        return

    lines = [
        "📰 <b>Trading AI News</b>",
        "━━━━━━━━━━━━━━"
    ]

    for item in news_items[:10]:
        emoji = get_news_emoji(item.title)

        lines.append(
            f'{emoji} <a href="{item.link}">{item.title}</a>\n'
            f'📌 <i>{item.source}</i>'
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

    db.commit()