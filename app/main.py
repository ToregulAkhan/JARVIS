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
import threading
import time
from contextlib import asynccontextmanager

from apscheduler.schedulers.background import BackgroundScheduler
from fastapi import FastAPI, Depends, Header, HTTPException
from sqlalchemy.orm import Session

from app.cleanup import run_cleanup_loop
from app.config import settings
from app.logging_utils import configure_logging
from app.models import init_db, get_db, Signal, News
from app.assets import normalize_ticker
from app.morning_briefing import build_morning_briefing, format_briefing_for_telegram
from app.news_fetcher import fetch_all_feeds
from app.outcomes import update_outcome_prices
from app.signal_engine import process_unprocessed_news
from app.telegram_bot import send_signals_to_telegram, send_news_digest, send_telegram_message
from app.telegram_handlers import start_bot_in_background, stop_bot
from app.calendar_engine import archive_calendar_events, backfill_last_week_events

configure_logging(settings)

logger = logging.getLogger(__name__)


def _validate_startup_config() -> None:
    missing: list[str] = []
    if not settings.OPENROUTER_API_KEY:
        missing.append("OPENROUTER_API_KEY")
    if not settings.TELEGRAM_BOT_TOKEN:
        missing.append("TELEGRAM_BOT_TOKEN")
    if not settings.TELEGRAM_CHAT_ID:
        missing.append("TELEGRAM_CHAT_ID")

    if missing:
        raise RuntimeError(
            "Missing required configuration: " + ", ".join(missing)
        )


def run_pipeline():
    """Один полный цикл: сбор → анализ → рассылка."""
    started = time.time()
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

    logger.info("Pipeline completed", extra={"execution_time": f"{time.time() - started:.2f}s"})


def _require_admin_key(x_api_key: str | None) -> None:
    if not settings.ADMIN_API_KEY:
        return
    if x_api_key != settings.ADMIN_API_KEY:
        raise HTTPException(status_code=401, detail="Invalid or missing X-API-Key")


def _send_scheduled_morning_briefing() -> None:
    logger.info("Запуск автоматического morning briefing")
    db_gen = get_db()
    db: Session = next(db_gen)

    try:
        briefing = build_morning_briefing(db, "XAUUSD")
        message = format_briefing_for_telegram(briefing)
        send_telegram_message(message)
    except Exception as exc:
        logger.exception("Не удалось отправить автоматический morning briefing: %s", exc)
    finally:
        db.close()
        db_gen.close()


def _update_outcome_prices_job() -> None:
    """Background job to update outcome prices with current market data."""
    logger.info("Обновление цен для оценки сигналов")
    db_gen = get_db()
    db: Session = next(db_gen)

    try:
        updated = update_outcome_prices(db)
        logger.info(f"Обновлено {updated} outcome записей")
    except Exception as exc:
        logger.exception("Не удалось обновить цены для outcomes: %s", exc)
    finally:
        db.close()
        db_gen.close()


@asynccontextmanager
async def lifespan(app: FastAPI):
    try:
        _validate_startup_config()
    except RuntimeError as exc:
        logger.critical(str(exc))
        raise

    init_db()

    # One-time backfill of last week's calendar events to populate ~2 weeks of history
    if settings.CALENDAR_ARCHIVE_ENABLED:
        try:
            db_gen = get_db()
            db: Session = next(db_gen)
            try:
                from app.calendar_engine import backfill_last_week_events
                backfilled = backfill_last_week_events(db, min_importance="high")
                if backfilled > 0:
                    logger.info(f"Initial calendar backfill completed: {backfilled} events from last week")
                else:
                    logger.info("Initial calendar backfill: no new events to add (already up to date)")
            except Exception as exc:
                logger.warning(f"Initial calendar backfill failed: {exc}")
            finally:
                db.close()
                db_gen.close()
        except Exception as exc:
            logger.warning(f"Failed to initialize calendar backfill: {exc}")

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

    if settings.CLEANUP_ENABLED:
        cleanup_stop_event = threading.Event()
        threading.Thread(
            target=run_cleanup_loop,
            args=(cleanup_stop_event,),
            daemon=True,
            name="cleanup-thread",
        ).start()

    scheduler = None
    if settings.AUTO_MORNING_BRIEFING_ENABLED:
        if settings.TELEGRAM_BOT_TOKEN and settings.TELEGRAM_CHAT_ID:
            scheduler = BackgroundScheduler()
            scheduler.add_job(
                _send_scheduled_morning_briefing,
                "cron",
                hour=8,
                minute=0,
                id="auto-morning-briefing",
                replace_existing=True,
            )
            scheduler.start()
            logger.info("Автоматический morning briefing включён и запущен в 08:00")
        else:
            logger.warning(
                "AUTO_MORNING_BRIEFING_ENABLED=True, но TELEGRAM_BOT_TOKEN/TELEGRAM_CHAT_ID не заданы"
            )

    # Outcome tracking scheduler (independent of AUTO_MORNING_BRIEFING_ENABLED)
    outcome_scheduler = None
    if settings.OUTCOME_TRACKING_ENABLED:
        outcome_scheduler = BackgroundScheduler()
        outcome_scheduler.add_job(
            _update_outcome_prices_job,
            "interval",
            minutes=30,
            id="outcome-tracking",
            replace_existing=True,
        )
        outcome_scheduler.start()
        logger.info("Outcome tracking включён: обновление цен каждые 30 минут")

    # Calendar archive scheduler - accumulates economic events for long-lookback analysis
    calendar_scheduler = None
    if settings.CALENDAR_ARCHIVE_ENABLED:
        def _archive_calendar_job():
            """Archive calendar events to EconomicEvent table."""
            db_gen = get_db()
            db: Session = next(db_gen)
            try:
                from app.calendar_engine import archive_calendar_events
                updated = archive_calendar_events(db, min_importance="high")
                logger.info(f"Calendar archive job completed: {updated} events archived")
            except Exception as exc:
                logger.exception("Calendar archive job failed: %s", exc)
            finally:
                db.close()
                db_gen.close()

        calendar_scheduler = BackgroundScheduler()
        calendar_scheduler.add_job(
            _archive_calendar_job,
            "interval",
            minutes=20,  # Match the calendar cache TTL
            id="calendar-archive",
            replace_existing=True,
        )
        calendar_scheduler.start()
        logger.info("Calendar archive включён: архивация событий каждые 20 минут")

    yield

    if outcome_scheduler is not None:
        outcome_scheduler.shutdown(wait=False)

    if scheduler is not None:
        scheduler.shutdown(wait=False)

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
