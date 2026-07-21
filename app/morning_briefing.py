"""Aggregate a morning briefing payload from existing market helpers."""

from __future__ import annotations

import html
import logging
from datetime import datetime, timezone

from app.ai_analyzer import synthesize_asset_report
from app.assets import normalize_ticker
from app.calendar_engine import get_today_events
from app.sentiment_engine import get_sentiment_summary
from app.session_engine import get_session_summary
from app.signal_engine import _is_processed_for, filter_news_for_asset
from app.models import Signal
from app.technical_analysis import get_technical_summary

logger = logging.getLogger(__name__)


def build_morning_briefing(db, asset: str = "XAUUSD") -> dict:
    """Assemble a morning briefing payload without formatting it for Telegram."""
    ticker = normalize_ticker(asset)
    today = datetime.now(timezone.utc).date().isoformat()

    # 1. Technical summary
    try:
        technical = get_technical_summary(asset)
    except Exception:
        logger.warning("Technical summary failed for %s", ticker, exc_info=True)
        technical = None

    # 2. Calendar events
    try:
        calendar_events = get_today_events()
    except Exception:
        logger.warning("Calendar events failed", exc_info=True)
        calendar_events = None

    # 3. Session — try Asian; if not yet completed, use yesterday's New York
    session = None
    try:
        session = get_session_summary(ticker, "asian")
        if isinstance(session, dict) and session.get("error"):
            # Asian session not yet completed → fall back to New York
            session = get_session_summary(ticker, "newyork")
            if isinstance(session, dict) and session.get("error"):
                session = None
    except Exception:
        logger.warning("Session summary failed for %s", ticker, exc_info=True)
        session = None

    # 4. Sentiment
    try:
        sentiment = get_sentiment_summary(db, ticker)
    except Exception:
        logger.warning("Sentiment summary failed for %s", ticker, exc_info=True)
        sentiment = None

    # 5. News — same approach as async_generate_asset_report in
    #    telegram_handlers: reuse existing signals for already-processed
    #    items; skip unprocessed items (no AI call here).
    transformed_news = []
    try:
        news_items = filter_news_for_asset(db, ticker, limit=8)
        for news_item in news_items:
            if not _is_processed_for(db, news_item.id, ticker):
                continue
            signal = (
                db.query(Signal)
                .filter(Signal.news_id == news_item.id, Signal.asset == ticker)
                .order_by(Signal.created_at.desc())
                .first()
            )
            if signal:
                transformed_news.append(
                    {
                        "title": news_item.title or "",
                        "direction": signal.direction,
                        "confidence": signal.confidence,
                        "reasoning": signal.reasoning,
                    }
                )
    except Exception:
        logger.warning("News transformation failed for %s", ticker, exc_info=True)
        transformed_news = []

    # 6. AI report — one synthesis call over the collected news + technicals
    try:
        ai_report = synthesize_asset_report(ticker, transformed_news, technical)
        # If it returns None, keep None (already the value)
    except Exception:
        logger.warning("AI report synthesis failed for %s", ticker, exc_info=True)
        ai_report = None

    return {
        "asset": ticker,
        "date": today,
        "technical": technical,
        "calendar_events": calendar_events,
        "session": session,
        "sentiment": sentiment,
        "transformed_news": transformed_news,
        "ai_report": ai_report,
    }


def _format_technical_lines(technical: dict | None) -> str:
    """Format technical summary lines for HTML display."""
    if not technical:
        return "Technical data unavailable."
    price = technical.get("last_price")
    change = technical.get("change_pct")
    rsi = technical.get("rsi_daily")
    rsi_status = technical.get("rsi_status", "")
    sma20 = technical.get("sma20")
    sma50 = technical.get("sma50")
    trend = technical.get("trend", "")
    lines = []
    if price is not None:
        if change is not None:
            sign = "+" if change >= 0 else ""
            lines.append(
                f"Price: <b>{price:.4f}</b> ({sign}{change:.2f}%)"
            )
        else:
            lines.append(f"Price: <b>{price}</b>")
    if rsi is not None:
        lines.append(f"RSI (daily): <b>{rsi}</b> — {html.escape(str(rsi_status))}")
    if sma20 is not None:
        lines.append(f"SMA20: {sma20}")
    if sma50 is not None:
        lines.append(f"SMA50: {sma50}")
    if trend:
        lines.append(f"Trend: {html.escape(str(trend))}")
    if not lines:
        return "Technical data unavailable."
    return "\n".join(lines)


def _format_sentiment_lines(sentiment: dict | None) -> str:
    """Format sentiment summary lines for HTML display."""
    if not sentiment:
        return "Sentiment data unavailable."
    if isinstance(sentiment, dict) and sentiment.get("error"):
        return "Sentiment data unavailable."
    try:
        sentiment_label = sentiment.get("sentiment")
        bullish_pct = sentiment.get("bullish_pct")
        bearish_pct = sentiment.get("bearish_pct")
        neutral_pct = sentiment.get("neutral_pct")
        based_on_signals = sentiment.get("based_on_signals")
        if sentiment_label in {"Bullish", "Bearish", "Neutral"}:
            emoji = {"Bullish": "📈", "Bearish": "📉", "Neutral": "⚪️"}.get(sentiment_label, "⚪️")
            return (
                f"{emoji} {sentiment_label} "
                f"(bullish {bullish_pct:.0f}% / bearish {bearish_pct:.0f}% / neutral {neutral_pct:.0f}%, "
                f"based on {based_on_signals} signals)"
            )
    except Exception:
        pass
    return html.escape(str(sentiment))


def _format_calendar_lines(calendar_events: list | None) -> str:
    """Format calendar events lines for HTML display."""
    if not calendar_events:
        return "No significant economic events today."
    lines_out = []
    for event in calendar_events:
        if isinstance(event, dict):
            time_str = event.get("time", "") or ""
            country = event.get("country", "") or ""
            evt = event.get("event", "") or ""
            importance = event.get("importance", "") or ""
            lines_out.append(f"🕐 {time_str} {html.escape(country)} — {html.escape(evt)} ({html.escape(importance)})")
        else:
            lines_out.append(f"• {html.escape(str(event))}")
    return "\n".join(lines_out[:6]) if lines_out else "No significant economic events today."


def _format_session_lines(session: dict | None) -> str:
    """Format session summary lines for HTML display."""
    if not session:
        return "Session data unavailable."
    if isinstance(session, dict) and session.get("error"):
        return "Session data unavailable."
    try:
        session_type = session.get("session", "Session")
        session_date = session.get("session_date", "")
        range_high = session.get("range_high")
        range_low = session.get("range_low")
        direction = session.get("direction", "flat")
        volatility_level = session.get("volatility_level", "")
        dir_emoji = {"up": "🟢", "down": "🔴", "flat": "⚪️"}.get(direction, "⚪️")
        lines = [f"<b>{html.escape(str(session_type))}</b> ({session_date})"]
        if range_low is not None and range_high is not None:
            lines.append(f"Range: {range_low:.4f} – {range_high:.4f}")
        lines.append(f"Direction: {dir_emoji} {direction}")
        if volatility_level:
            lines.append(f"Volatility: {volatility_level}")
        return "\n".join(lines)
    except Exception:
        return "Session data unavailable."


def _format_news_lines(transformed_news: list[dict]) -> str:
    """Format news items for HTML display."""
    if not transformed_news:
        return "No overnight news with analysis."
    lines_out = []
    for item in transformed_news[:5]:
        title = html.escape(item.get("title", ""))
        direction = item.get("direction", "")
        confidence = item.get("confidence", "")
        dir_emoji = {"UP": "🟢", "DOWN": "🔴", "NEUTRAL": "⚪️"}.get(direction, "⚪️")
        lines_out.append(f"{dir_emoji} {title} ({confidence}/100)")
    return "\n".join(lines_out) if lines_out else "No overnight news with analysis."


def format_briefing_for_telegram(briefing: dict) -> str:
    """Render the morning briefing dict as Telegram HTML text.

    Structure:
      🤖 JARVIS — Good morning
      📅 Date
      🟡 Asset
      📰 News
      📅 Calendar
      🌏 Session
      📊 Sentiment
      🎯 AI Plan
    """
    asset = html.escape(str(briefing.get("asset", "XAUUSD")))
    date_str = html.escape(str(briefing.get("date", "")))

    lines = [
        "🤖 <b>JARVIS — Good morning</b>",
        "━━━━━━━━━━━━━━",
        "",
        f"📅 <b>Date</b>\n  {date_str}",
        "",
        f"🟡 <b>Asset</b>\n  {asset}",
        "",
        "📰 <b>News</b>",
        _format_news_lines(briefing.get("transformed_news", [])),
        "",
        "📅 <b>Calendar</b>",
        _format_calendar_lines(briefing.get("calendar_events")),
        "",
        "🌏 <b>Session</b>",
        _format_session_lines(briefing.get("session")),
        "",
        "📊 <b>Sentiment</b>",
        _format_sentiment_lines(briefing.get("sentiment")),
        "",
    ]

    ai_report = briefing.get("ai_report")
    if ai_report and isinstance(ai_report, dict):
        direction = ai_report.get("direction", "NEUTRAL")
        confidence = ai_report.get("confidence", 0)
        recommendation = ai_report.get("recommendation", "HOLD")
        risk_level = ai_report.get("risk_level", "MEDIUM")
        reasoning = ai_report.get("reasoning", "")

        dir_emoji = {"UP": "🟢", "DOWN": "🔴", "NEUTRAL": "⚪️"}.get(direction, "⚪️")
        rec_emoji = {"BUY": "🟢", "SELL": "🔴", "HOLD": "🟡"}.get(recommendation, "🟡")
        risk_emoji = {"LOW": "🟢", "MEDIUM": "🟡", "HIGH": "🔴"}.get(risk_level, "🟡")

        lines += [
            "🎯 <b>AI Plan</b>",
            f"{dir_emoji} <b>Direction:</b> {direction}",
            f"🎯 <b>Confidence:</b> {confidence}/100",
            f"{rec_emoji} <b>Recommendation:</b> {recommendation}",
            f"{risk_emoji} <b>Risk Level:</b> {risk_level}",
        ]
        if reasoning:
            lines += ["", f"💡 {html.escape(reasoning)}"]
    else:
        # Technical details + AI-unavailable message
        technical = briefing.get("technical")
        lines += [
            "🎯 <b>AI Plan</b>",
            _format_technical_lines(technical),
            "",
        ]
        from app.ai_analyzer import ai_unavailable_message
        ai_msg = ai_unavailable_message()
        if ai_msg:
            lines.append(ai_msg)
        else:
            lines.append(
                "⚠️ <i>AI analysis is temporarily unavailable. "
                "Displaying technical information instead.</i>"
            )

    lines += ["", "━━━━━━━━━━━━━━"]

    return "\n".join(lines)
