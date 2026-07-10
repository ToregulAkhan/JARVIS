"""
Обработка новостей → создание сигналов → расчёт итоговой "силы сигнала".

Сила сигнала (signal_strength, 0-100) учитывает:
- confidence от AI по конкретной новости
- сколько ещё сигналов по этому же активу и направлению было за последний час
  (чем больше согласованных новостей — тем выше итоговый балл)
"""
from datetime import datetime, timedelta
from sqlalchemy.orm import Session
from sqlalchemy import and_

from app.models import News, Signal
from app.ai_analyzer import analyze_news


def process_unprocessed_news(db: Session) -> list[Signal]:
    """
    Берёт все ещё не обработанные новости, прогоняет через AI,
    создаёт записи Signal и считает итоговую силу сигнала.
    Возвращает список сигналов, которые стоит отправить в Telegram.
    """
    unprocessed = db.query(News).filter(News.is_processed == False).all()  # noqa: E712
    fresh_signals: list[Signal] = []

    for news_item in unprocessed:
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
            db.flush()  # чтобы получить signal.id до commit

            signal.signal_strength = _calculate_signal_strength(db, signal)
            fresh_signals.append(signal)

        news_item.is_processed = True

    db.commit()
    for s in fresh_signals:
        db.refresh(s)

    return fresh_signals


def _calculate_signal_strength(db: Session, signal: Signal) -> float:
    """
    Считает итоговый балл: базовая уверенность AI + бонус за количество
    согласованных сигналов по тому же активу/направлению за последний час.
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

    # Базовый балл — это confidence AI. Каждый дополнительный согласованный
    # сигнал добавляет бонус, но с насыщением (не более +25 суммарно).
    bonus = min(similar_count * 5, 25)
    strength = min(signal.confidence + bonus, 100)

    return round(strength, 1)
