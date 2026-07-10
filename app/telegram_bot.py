"""
Отправка сигналов в Telegram.

Формат сообщения — по мотивам того, что обсуждалось в ТЗ:
эмодзи-индикатор направления, тикер, причина, оценка силы сигнала.
"""
import requests
from app.config import settings
from app.models import Signal

DIRECTION_EMOJI = {
    "UP": "🟢",
    "DOWN": "🔴",
    "NEUTRAL": "⚪️",
}


def format_signal_message(signal: Signal) -> str:
    emoji = DIRECTION_EMOJI.get(signal.direction, "⚪️")
    direction_text = {"UP": "Вероятен РОСТ", "DOWN": "Вероятно ПАДЕНИЕ", "NEUTRAL": "Неопределённо"}.get(
        signal.direction, signal.direction
    )

    return (
        f"{emoji} <b>{signal.asset}</b>\n\n"
        f"Направление: {direction_text}\n"
        f"Сила сигнала: <b>{signal.signal_strength}/100</b>\n\n"
        f"Причина:\n{signal.reasoning}\n\n"
        f"<i>Источник новости: #{signal.news_id}</i>"
    )


def send_telegram_message(text: str) -> bool:
    """Отправляет сообщение в заданный chat_id. Возвращает True при успехе."""
    if not settings.TELEGRAM_BOT_TOKEN or not settings.TELEGRAM_CHAT_ID:
        print("[telegram_bot] TELEGRAM_BOT_TOKEN или TELEGRAM_CHAT_ID не заданы")
        return False

    url = f"https://api.telegram.org/bot{settings.TELEGRAM_BOT_TOKEN}/sendMessage"
    payload = {
        "chat_id": settings.TELEGRAM_CHAT_ID,
        "text": text,
        "parse_mode": "HTML",
    }

    try:
        response = requests.post(url, json=payload, timeout=10)
        response.raise_for_status()
        return True
    except requests.RequestException as e:
        print(f"[telegram_bot] Ошибка отправки сообщения: {e}")
        return False


def send_news_digest(news_items: list, db) -> None:
    """
    Отправляет в Telegram список свежих новостей БЕЗ AI-анализа — просто заголовки.
    Полезно как fallback-режим, пока не подключён/не оплачен Claude API,
    или просто чтобы видеть ленту новостей в реальном времени.
    """
    if not news_items:
        return

    lines = ["📰 <b>Свежие новости</b>\n"]
    for item in news_items[:15]:  # ограничиваем, чтобы не спамить одним гигантским сообщением
        lines.append(f"• <a href=\"{item.link}\">{item.title}</a>\n  <i>{item.source}</i>")

    message = "\n\n".join(lines)
    send_telegram_message(message)


def send_signals_to_telegram(signals: list, db) -> None:
    """Отправляет только те сигналы, у которых сила >= порога из настроек."""
    for signal in signals:
        if signal.signal_strength < settings.SIGNAL_THRESHOLD:
            continue
        if signal.sent_to_telegram:
            continue

        message = format_signal_message(signal)
        success = send_telegram_message(message)

        if success:
            signal.sent_to_telegram = True
            db.add(signal)

    db.commit()
