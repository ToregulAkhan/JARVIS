"""
Точка входа в приложение.

РУЧНОЙ РЕЖИМ: автоматический планировщик отключён.
Всё происходит только по нажатию кнопок в Telegram-боте
(telegram_handlers.py) либо через ручной вызов /run-now.

Запускает:
1. FastAPI сервер с эндпоинтами для просмотра сигналов/новостей
2. Интерактивного Telegram-бота с кнопками (telegram_handlers.py)

Запуск: uvicorn app.main:app --host 0.0.0.0 --port 8000
"""
import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI, Depends, Header, HTTPException
from sqlalchemy.orm import Session

from app.config import settings
from app.models import init_db, get_db, Signal, News
from app.assets import normalize_ticker
from app.news_fetcher import fetch_all_feeds
from app.signal_engine import process_unprocessed_news
from app.telegram_bot import send_signals_to_telegram, send_news_digest
from app.telegram_handlers import start_bot_in_background, stop_bot

logger = logging.getLogger(__name__)


def run_pipeline():
    """Один полный цикл: сбор → анализ → рассылка."""
    logger.info("Ручной запуск пайплайна")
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
        db_gen.close()


def _require_admin_key(x_api_key: str | None) -> None:
    if not settings.ADMIN_API_KEY:
        return
    if x_api_key != settings.ADMIN_API_KEY:
        raise HTTPException(status_code=401, detail="Invalid or missing X-API-Key")


@asynccontextmanager
async def lifespan(app: FastAPI):
    init_db()

    if not settings.ADMIN_API_KEY:
        logger.warning(
            "ADMIN_API_KEY не задан — POST /run-now открыт без ключа "
            "(задайте ключ в .env для продакшена)"
        )

    if settings.TELEGRAM_BOT_TOKEN:
        start_bot_in_background()
        logger.info("Telegram-бот с кнопками запущен (ручной режим)")
    else:
        logger.warning("TELEGRAM_BOT_TOKEN не задан — бот с кнопками не запущен")

    yield

    stop_bot()


app = FastAPI(title="Trading AI Assistant", lifespan=lifespan)


@app.get("/")
def root():
    return {"status": "ok", "message": "Trading AI Assistant работает"}


@app.get("/signals")
def get_signals(
    limit: int = 20,
    asset: str | None = None,
    db: Session = Depends(get_db),
):
    """Latest signals, optionally filtered by asset ticker."""
    query = db.query(Signal)
    if asset:
        query = query.filter(Signal.asset == normalize_ticker(asset))
    signals = (
        query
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
        {
            "id": n.id,
            "source": n.source,
            "title": n.title,
            "link": n.link,
            "published_at": n.published_at,
        }
        for n in news
    ]


@app.post("/run-now")
def run_now(x_api_key: str | None = Header(default=None, alias="X-API-Key")):
    """Запустить цикл вручную. При заданном ADMIN_API_KEY нужен заголовок X-API-Key."""
    _require_admin_key(x_api_key)
    run_pipeline()
    return {"status": "pipeline executed"}
