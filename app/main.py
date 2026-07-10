"""
Точка входа в приложение.

Запускает:
1. FastAPI сервер с эндпоинтами для просмотра сигналов/новостей
2. Фоновый планировщик, который каждые N минут:
   - собирает новости
   - анализирует их через AI
   - рассылает сильные сигналы в Telegram

Запуск: uvicorn app.main:app --reload
"""
from contextlib import asynccontextmanager
from fastapi import FastAPI, Depends
from sqlalchemy.orm import Session
from apscheduler.schedulers.background import BackgroundScheduler

from app.config import settings
from app.models import init_db, get_db, Signal, News
from app.news_fetcher import fetch_all_feeds
from app.signal_engine import process_unprocessed_news
from app.telegram_bot import send_signals_to_telegram, send_news_digest


def run_pipeline():
    """Один полный цикл: сбор → анализ → рассылка."""
    print(f"[pipeline] Запуск цикла в {settings.FETCH_INTERVAL_MINUTES} мин интервале")
    db_gen = get_db()
    db: Session = next(db_gen)

    try:
        new_news = fetch_all_feeds(db)

        if settings.SEND_RAW_NEWS_DIGEST and new_news:
            send_news_digest(new_news, db)

        new_signals = process_unprocessed_news(db)
        send_signals_to_telegram(new_signals, db)
    finally:
        db.close()


scheduler = BackgroundScheduler()


@asynccontextmanager
async def lifespan(app: FastAPI):
    init_db()
    scheduler.add_job(run_pipeline, "interval", minutes=settings.FETCH_INTERVAL_MINUTES, id="main_pipeline")
    scheduler.start()
    print("[main] Планировщик запущен")
    yield
    scheduler.shutdown()


app = FastAPI(title="Trading AI Assistant", lifespan=lifespan)


@app.get("/")
def root():
    return {"status": "ok", "message": "Trading AI Assistant работает"}


@app.get("/signals")
def get_signals(limit: int = 20, db: Session = Depends(get_db)):
    """Последние сигналы, отсортированные по силе сигнала."""
    signals = (
        db.query(Signal)
        .order_by(Signal.signal_strength.desc(), Signal.created_at.desc())
        .limit(limit)
        .all()
    )
    return [
        {
            "id": s.id,
            "asset": s.asset,
            "direction": s.direction,
            "confidence": s.confidence,
            "signal_strength": s.signal_strength,
            "reasoning": s.reasoning,
            "created_at": s.created_at,
        }
        for s in signals
    ]


@app.get("/news")
def get_news(limit: int = 20, db: Session = Depends(get_db)):
    """Последние собранные новости."""
    news = db.query(News).order_by(News.fetched_at.desc()).limit(limit).all()
    return [
        {"id": n.id, "source": n.source, "title": n.title, "link": n.link, "published_at": n.published_at}
        for n in news
    ]


@app.post("/run-now")
def run_now():
    """Запустить цикл вручную (не дожидаясь таймера) — удобно для теста."""
    run_pipeline()
    return {"status": "pipeline executed"}
