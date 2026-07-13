"""
Обработка новостей → создание сигналов → расчёт итоговой силы сигнала.
"""

from datetime import datetime, timedelta
from sqlalchemy import and_
from sqlalchemy.orm import Session

from app.ai_analyzer import analyze_news
from app.models import News, Signal

# Новости, которые потенциально влияют на золото (XAUUSD)
GOLD_KEYWORDS = [
    # Золото
    "gold",
    "xau",
    "xauusd",
    "bullion",
    "precious metal",
    "gold futures",
    "spot gold",

    # ФРС и ставки
    "fed",
    "fomc",
    "powell",
    "interest rate",
    "rate cut",
    "rate hike",
    "federal reserve",

    # Макроэкономика США
    "inflation",
    "cpi",
    "ppi",
    "core cpi",
    "pce",
    "nfp",
    "nonfarm",
    "payroll",
    "unemployment",
    "jobless",
    "gdp",
    "retail sales",

    # Доллар и доходности
    "usd",
    "dollar",
    "dxy",
    "treasury",
    "bond",
    "yield",
    "10-year",

    # Геополитика
    "iran",
    "israel",
    "russia",
    "ukraine",
    "china",
    "taiwan",
    "war",
    "missile",
    "attack",
    "military",
    "sanctions",
    "hormuz",
    "blockade",

    # Нефть
    "oil",
    "crude",
    "brent",
    "wti",
    "opec",

    # Центральные банки
    "ecb",
    "boj",
    "boe",
    "snb",

    # Политика
    "trump",
    "biden",
]


def process_unprocessed_news(db: Session) -> list[Signal]:
    """
    Анализирует только новости, которые могут повлиять на золото.
    """

    unprocessed = (
        db.query(News)
        .filter(News.is_processed == False)  # noqa: E712
        .all()
    )

    fresh_signals: list[Signal] = []

    for news_item in unprocessed:

        title = (news_item.title or "").lower()

        # Если новость не относится к золоту — пропускаем
        if not any(keyword in title for keyword in GOLD_KEYWORDS):
            news_item.is_processed = True
            continue

        print(f"[signal_engine] Анализ: {news_item.title}")

        assets = analyze_news(news_item.title)

        for asset_data in assets:
            signal = Signal(
                news_id=news_item.id,
                asset=asset_data["ticker"],
                direction=asset_data["direction"],
                confidence=asset_data["confidence"],
                reasoning=asset_data["reasoning"],
            )

            db.add(signal)
            db.flush()

            signal.signal_strength = _calculate_signal_strength(db, signal)

            fresh_signals.append(signal)

        news_item.is_processed = True

    db.commit()

    for signal in fresh_signals:
        db.refresh(signal)

    print(f"[signal_engine] Создано сигналов: {len(fresh_signals)}")

    return fresh_signals


def _calculate_signal_strength(db: Session, signal: Signal) -> float:
    """
    Рассчитывает итоговую силу сигнала.
    """

    one_hour_ago = datetime.utcnow() - timedelta(hours=1)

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

    # Бонус за совпадающие сигналы
    bonus = min((similar_count - 1) * 5, 25)
    bonus = max(bonus, 0)

    strength = min(signal.confidence + bonus, 100)

    return round(strength, 1)