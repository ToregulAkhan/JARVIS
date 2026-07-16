"""
Обработка новостей → создание сигналов → расчёт итоговой силы сигнала.
"""

import logging
from datetime import datetime, timedelta, timezone

from sqlalchemy import and_
from sqlalchemy.orm import Session

from app.ai_analyzer import analyze_news
from app.models import News, Signal

logger = logging.getLogger(__name__)

STRONG_GOLD_KEYWORDS = [
    "gold", "xau", "xauusd", "bullion", "precious metal", "gold futures", "spot gold",
    "fed", "fomc", "powell", "interest rate", "rate cut", "rate hike", "federal reserve",
    "inflation", "cpi", "ppi", "core cpi", "pce", "nfp", "nonfarm", "payroll",
    "unemployment", "jobless", "gdp", "retail sales",
    "dxy", "treasury yield", "10-year",
]

WEAK_GOLD_KEYWORDS = [
    "usd", "dollar", "bond", "yield",
    "iran", "israel", "russia", "ukraine", "china", "taiwan",
    "war", "missile", "attack", "military", "sanctions", "hormuz", "blockade",
    "oil", "crude", "brent", "wti", "opec",
    "ecb", "boj", "boe", "snb",
    "trump", "biden",
]

# Обратная совместимость (список всех ключей)
GOLD_KEYWORDS = STRONG_GOLD_KEYWORDS + WEAK_GOLD_KEYWORDS

# Варианты тикера золота, которые может вернуть модель
_GOLD_TICKER_ALIASES = {
    "XAUUSD", "XAU", "GOLD", "GC", "GC=F", "XAU/USD", "XAU-USD",
}


def _utc_now() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def is_relevant_to_gold(title: str) -> bool:
    """
    Одна и та же логика для AI-фильтра и кнопки «Новости по золоту».
    title уже в нижнем регистре (или будет приведён внутри).
    """
    text = (title or "").lower()
    if any(keyword in text for keyword in STRONG_GOLD_KEYWORDS):
        return True
    weak_hits = sum(1 for keyword in WEAK_GOLD_KEYWORDS if keyword in text)
    return weak_hits >= 2


def normalize_ticker(ticker: str) -> str:
    """Приводит тикер к каноническому виду (золото → XAUUSD)."""
    raw = (ticker or "").strip().upper()
    compact = raw.replace("/", "").replace("-", "").replace(" ", "")
    if raw in _GOLD_TICKER_ALIASES or compact in {"XAUUSD", "XAU", "GOLD", "GC", "GCF"}:
        return "XAUUSD"
    return compact or raw


def normalize_direction(direction: str) -> str:
    d = (direction or "").strip().upper()
    if d in {"UP", "LONG", "BUY", "BULLISH"}:
        return "UP"
    if d in {"DOWN", "SHORT", "SELL", "BEARISH"}:
        return "DOWN"
    if d in {"NEUTRAL", "FLAT", "HOLD"}:
        return "NEUTRAL"
    return d


def process_unprocessed_news(db: Session) -> list[Signal]:
    """Анализирует только новости, которые могут повлиять на золото."""
    unprocessed = (
        db.query(News)
        .filter(News.is_processed == False)  # noqa: E712
        .all()
    )

    fresh_signals: list[Signal] = []

    for news_item in unprocessed:
        title = (news_item.title or "").lower()

        if not is_relevant_to_gold(title):
            news_item.is_processed = True
            continue

        logger.info(f"Анализ: {news_item.title}")

        assets = analyze_news(news_item.title)

        # None = сбой API — оставляем новость необработанной для повтора
        if assets is None:
            logger.warning(
                f"AI недоступен для '{news_item.title}' — новость останется необработанной"
            )
            continue

        for asset_data in assets:
            ticker = normalize_ticker(asset_data.get("ticker") or "")
            direction = normalize_direction(asset_data.get("direction") or "")
            confidence = asset_data.get("confidence")
            reasoning = asset_data.get("reasoning", "")

            if not ticker or not direction or confidence is None:
                logger.warning(
                    f"Пропущен неполный ответ AI для новости '{news_item.title}': {asset_data!r}"
                )
                continue

            try:
                confidence = float(confidence)
            except (TypeError, ValueError):
                logger.warning(
                    f"Некорректный confidence от AI для '{news_item.title}': {confidence!r}"
                )
                continue

            confidence = max(0.0, min(100.0, confidence))

            signal = Signal(
                news_id=news_item.id,
                asset=ticker,
                direction=direction,
                confidence=confidence,
                reasoning=reasoning,
            )

            db.add(signal)
            db.flush()

            signal.signal_strength = _calculate_signal_strength(db, signal)
            fresh_signals.append(signal)

        news_item.is_processed = True

    db.commit()

    for signal in fresh_signals:
        db.refresh(signal)

    logger.info(f"Создано сигналов: {len(fresh_signals)}")
    return fresh_signals


def _calculate_signal_strength(db: Session, signal: Signal) -> float:
    one_hour_ago = _utc_now() - timedelta(hours=1)

    similar_count = (
        db.query(Signal)
        .filter(
            and_(
                Signal.asset == signal.asset,
                Signal.direction == signal.direction,
                Signal.created_at >= one_hour_ago,
            )
        )
        .count()
    )

    bonus = min((similar_count - 1) * 5, 25)
    bonus = max(bonus, 0)
    strength = min(signal.confidence + bonus, 100)
    return round(strength, 1)
