"""
Telegram message formatting and push delivery.
Asset-agnostic — all display data resolved via app/assets.py.
"""

from __future__ import annotations

import html
import logging

import requests

from app.assets import get_asset, get_news_emoji_for_title, normalize_ticker
from app.config import settings
from app.models import Signal
from app.technical_analysis import generate_rsi_chart

logger = logging.getLogger(__name__)

TELEGRAM_MESSAGE_LIMIT = 4000

DIRECTION_EMOJI = {"UP": "🟢", "DOWN": "🔴", "NEUTRAL": "⚪️"}
DIRECTION_TEXT = {
    "UP": "Up",
    "DOWN": "Down",
    "NEUTRAL": "Neutral",
}


def _truncate(text: str, limit: int = TELEGRAM_MESSAGE_LIMIT) -> str:
    if len(text) <= limit:
        return text
    return text[: limit - 1].rstrip() + "…"


def format_signal_message(signal: Signal) -> str:
    emoji = DIRECTION_EMOJI.get(signal.direction, "⚪️")
    direction_text = DIRECTION_TEXT.get(signal.direction, signal.direction)

    cfg = get_asset(signal.asset or "")
    asset_label = (
        f"{cfg['emoji']} {cfg['name']} ({signal.asset})"
        if cfg
        else html.escape(signal.asset or "")
    )

    source = html.escape(signal.news.source if signal.news else "Unknown")
    title = html.escape(signal.news.title if signal.news else "")
    link = html.escape(signal.news.link if signal.news else "", quote=True)
    reasoning = html.escape(signal.reasoning or "")

    message = f"""
🚨 <b>NEW TRADING SIGNAL</b>

━━━━━━━━━━━━━━

{emoji} <b>Asset:</b> {asset_label}

📈 <b>Direction:</b> {direction_text}

🔥 <b>Signal strength:</b> {signal.signal_strength}/100

🎯 <b>AI confidence:</b> {signal.confidence}/100

💡 <b>Reasoning:</b>

{reasoning}

📰 <b>Source:</b>
{source}

📝 <b>News:</b>

{title}

🔗 <a href="{link}">Read more</a>

━━━━━━━━━━━━━━
""".strip()

    return _truncate(message)


def send_telegram_message(text: str, reply_markup: dict | None = None) -> bool:
    if not settings.TELEGRAM_BOT_TOKEN:
        logger.error("TELEGRAM_BOT_TOKEN is missing")
        return False

    chat_ids = settings.telegram_allowed_chat_ids
    if not chat_ids:
        logger.error("TELEGRAM_CHAT_ID is missing")
        return False

    url = f"https://api.telegram.org/bot{settings.TELEGRAM_BOT_TOKEN}/sendMessage"
    body = _truncate(text)

    ok = False
    for chat_id in chat_ids:
        payload = {
            "chat_id": chat_id,
            "text": body,
            "parse_mode": "HTML",
            "disable_web_page_preview": False,
        }
        if reply_markup is not None:
            payload["reply_markup"] = reply_markup
        try:
            response = requests.post(url, json=payload, timeout=10)
            response.raise_for_status()
            ok = True
        except Exception as e:
            logger.error(f"Failed to send message to chat_id={chat_id}: {e}")

    return ok


def send_telegram_photo(
    image_bytes: bytes,
    caption: str = "",
    reply_markup: dict | None = None,
) -> bool:
    if not settings.TELEGRAM_BOT_TOKEN:
        logger.error("Telegram credentials missing")
        return False

    chat_ids = settings.telegram_allowed_chat_ids
    if not chat_ids:
        logger.error("Telegram credentials missing")
        return False

    import json as _json

    url = f"https://api.telegram.org/bot{settings.TELEGRAM_BOT_TOKEN}/sendPhoto"
    body_caption = _truncate(caption, 1000)

    ok = False
    for chat_id in chat_ids:
        files = {"photo": ("chart.png", image_bytes, "image/png")}
        data = {
            "chat_id": chat_id,
            "caption": body_caption,
            "parse_mode": "HTML",
        }
        if reply_markup is not None:
            data["reply_markup"] = _json.dumps(reply_markup, ensure_ascii=False)
        try:
            response = requests.post(url, files=files, data=data, timeout=20)
            response.raise_for_status()
            ok = True
        except Exception as e:
            logger.error(f"Failed to send photo to chat_id={chat_id}: {e}")

    return ok


def send_rsi_chart_for_asset(asset: str) -> bool:
    ticker = normalize_ticker(asset)
    cfg = get_asset(ticker)
    try:
        image_bytes, rsi_value, status = generate_rsi_chart(ticker)
    except Exception as e:
        logger.error(f"RSI chart failed for {ticker}: {e}")
        return False

    label = f"{cfg['emoji']} {cfg['name']} ({ticker})" if cfg else ticker
    caption = (
        f"📊 <b>RSI (4H) — {html.escape(label)}</b>\n\n"
        f"Value: <b>{rsi_value:.1f}</b>\n"
        f"Status: {status}"
    )
    return send_telegram_photo(image_bytes, caption)


def send_news_digest(news_items: list, db) -> None:
    if not news_items:
        return

    lines = ["📰 <b>Trading AI News</b>", "━━━━━━━━━━━━━━"]

    for item in news_items[:10]:
        emoji = get_news_emoji_for_title(item.title or "")
        title = html.escape(item.title or "")
        link = html.escape(item.link or "", quote=True)
        source = html.escape(item.source or "")
        lines.append(f'{emoji} <a href="{link}">{title}</a>\n📌 <i>{source}</i>')

    lines.append("━━━━━━━━━━━━━━")
    lines.append(f"📊 New articles: <b>{len(news_items)}</b>")
    send_telegram_message("\n\n".join(lines))


def send_signals_to_telegram(signals: list, db, asset: str | None = None) -> None:
    """Push strong signals to Telegram. Optionally filter by asset."""
    filter_ticker = normalize_ticker(asset) if asset else None

    for signal in signals:
        if filter_ticker and signal.asset != filter_ticker:
            continue
        if (signal.signal_strength or 0) < settings.SIGNAL_THRESHOLD:
            continue
        if signal.sent_to_telegram:
            continue

        if send_telegram_message(format_signal_message(signal)):
            signal.sent_to_telegram = True
            db.add(signal)
            if signal.asset and get_asset(signal.asset):
                send_rsi_chart_for_asset(signal.asset)

    db.commit()