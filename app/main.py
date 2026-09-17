"""
Точка входа в приложение.

РУЧНОЙ РЕЖИМ: автоматический планировщик отключён.
Всё происходит только по нажатию кнопок в Telegram-боте
(telegram_handlers.py) либо через ручной вызов /run-now.

Запускает:
1. FastAPI сервер с эндпоинтами для просмотра сигналов/новостей
2. Интерактивного Telegram-бота с кнопками (telegram_handlers.py)

Запуск:
uvicorn app.main:app --host 0.0.0.0 --port 8000
"""

import logging
import threading
import time
from datetime import datetime, timezone
from contextlib import asynccontextmanager

from apscheduler.schedulers.background import BackgroundScheduler
from fastapi import FastAPI, Depends, Header, HTTPException
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from sqlalchemy.orm import Session

from app.cleanup import run_cleanup_loop
from app.config import settings
from app.logging_utils import configure_logging
from app.models import init_db, get_db, db_session, Signal, News
from app.assets import normalize_ticker
from app.morning_briefing import (
    build_morning_briefing,
    format_briefing_for_telegram,
)
from app.news_fetcher import fetch_all_feeds
from app.outcomes import update_outcome_prices
from app.signal_engine import process_unprocessed_news
from app.telegram_bot import (
    send_signals_to_telegram,
    send_news_digest,
    send_telegram_message,
)
from app.bot.bot import start_bot_in_background, stop_bot
from app.broker_sync import disconnect_mt5, sync_trades_from_broker
from app.cot_service import sync_cot_job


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

    with db_session() as db:

        new_news = fetch_all_feeds(db)

        if settings.SEND_RAW_NEWS_DIGEST and new_news:
            send_news_digest(new_news, db)

        new_signals = process_unprocessed_news(db)

        send_signals_to_telegram(new_signals, db)

    logger.info(
        "Pipeline completed",
        extra={
            "execution_time": f"{time.time() - started:.2f}s"
        },
    )


def _require_admin_key(x_api_key: str | None) -> None:

    if not settings.ADMIN_API_KEY:
        return

    if x_api_key != settings.ADMIN_API_KEY:
        raise HTTPException(
            status_code=401,
            detail="Invalid or missing X-API-Key",
        )


def _send_scheduled_morning_briefing() -> None:

    logger.info(
        "Запуск автоматического morning briefing"
    )

    try:

        with db_session() as db:

            briefing = build_morning_briefing(
                db,
                "XAUUSD",
            )

            message = format_briefing_for_telegram(
                briefing
            )

            send_telegram_message(message)

    except Exception as exc:

        logger.exception(
            "Не удалось отправить автоматический morning briefing: %s",
            exc,
        )


def _update_outcome_prices_job() -> None:
    """Background job to update outcome prices."""

    logger.info(
        "Обновление цен для оценки сигналов"
    )

    try:

        with db_session() as db:

            updated = update_outcome_prices(db)

            logger.info(
                f"Обновлено {updated} outcome записей"
            )

    except Exception as exc:

        logger.exception(
            "Не удалось обновить цены для outcomes: %s",
            exc,
        )


@asynccontextmanager
async def lifespan(app: FastAPI):

    try:

        _validate_startup_config()

    except RuntimeError as exc:

        logger.critical(str(exc))

        raise

    init_db()

    # ========================================================
    # CALENDAR BACKFILL
    # ========================================================

    if settings.CALENDAR_ARCHIVE_ENABLED:

        try:

            with db_session() as db:

                from app.calendar_engine import (
                    backfill_last_week_events
                )

                backfilled = backfill_last_week_events(
                    db,
                    min_importance="high",
                )

                if backfilled > 0:

                    logger.info(
                        f"Initial calendar backfill completed: "
                        f"{backfilled} events from last week"
                    )

                else:

                    logger.info(
                        "Initial calendar backfill: "
                        "no new events to add "
                        "(already up to date)"
                    )

        except Exception as exc:

            logger.warning(
                f"Failed to initialize calendar backfill: {exc}"
            )

    # ========================================================
    # ADMIN API KEY
    # ========================================================

    if not settings.ADMIN_API_KEY:

        logger.warning(
            "ADMIN_API_KEY не задан — POST /run-now открыт "
            "без ключа (задайте ключ в .env для продакшена)"
        )

    # ========================================================
    # TELEGRAM BOT
    # ========================================================

    if settings.TELEGRAM_BOT_TOKEN:

        start_bot_in_background()

        logger.info(
            "Telegram-бот с кнопками запущен (ручной режим)"
        )

    else:

        logger.warning(
            "TELEGRAM_BOT_TOKEN не задан — "
            "бот с кнопками не запущен"
        )

    # ========================================================
    # CLEANUP
    # ========================================================

    if settings.CLEANUP_ENABLED:

        cleanup_stop_event = threading.Event()

        threading.Thread(
            target=run_cleanup_loop,
            args=(cleanup_stop_event,),
            daemon=True,
            name="cleanup-thread",
        ).start()

    # ========================================================
    # MORNING BRIEFING
    # ========================================================

    scheduler = None

    if settings.AUTO_MORNING_BRIEFING_ENABLED:

        if (
            settings.TELEGRAM_BOT_TOKEN
            and settings.TELEGRAM_CHAT_ID
        ):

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

            logger.info(
                "Автоматический morning briefing "
                "включён и запущен в 08:00"
            )

        else:

            logger.warning(
                "AUTO_MORNING_BRIEFING_ENABLED=True, "
                "но TELEGRAM_BOT_TOKEN/TELEGRAM_CHAT_ID "
                "не заданы"
            )

    # ========================================================
    # OUTCOME TRACKING
    # ========================================================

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

        logger.info(
            "Outcome tracking включён: "
            "обновление цен каждые 30 минут"
        )

    # ========================================================
    # CALENDAR ARCHIVE
    # ========================================================

    calendar_scheduler = None

    if settings.CALENDAR_ARCHIVE_ENABLED:

        def _archive_calendar_job():

            """Archive calendar events."""

            try:

                with db_session() as db:

                    from app.calendar_engine import (
                        archive_calendar_events
                    )

                    updated = archive_calendar_events(
                        db,
                        min_importance="medium",
                    )

                    logger.info(
                        f"Calendar archive job completed: "
                        f"{updated} events archived"
                    )

            except Exception as exc:

                logger.exception(
                    "Calendar archive job failed: %s",
                    exc,
                )

        # Run once at startup instead of waiting 20 minutes. Otherwise the
        # screen can serve an archive from an earlier day with empty Actuals.
        _archive_calendar_job()

        calendar_scheduler = BackgroundScheduler()

        calendar_scheduler.add_job(
            _archive_calendar_job,
            "interval",
            minutes=20,
            id="calendar-archive",
            replace_existing=True,
        )

        calendar_scheduler.start()

        logger.info(
            "Calendar archive включён: "
            "архивация событий каждые 20 минут"
        )

    # ========================================================
    # MT5 LIVE TRADE SYNC
    # ========================================================

    # COT bootstrap runs in the background; regular polling retries delayed
    # Friday releases after 15:30 ET without blocking application startup.
    cot_scheduler = BackgroundScheduler()
    cot_scheduler.add_job(
        sync_cot_job, "interval", minutes=15, id="cot-gold-sync",
        next_run_time=datetime.now(timezone.utc), replace_existing=True,
        max_instances=1, coalesce=True,
    )
    cot_scheduler.start()

    mt5_scheduler = None

    if settings.MT5_SYNC_ENABLED:

        def _sync_mt5_job():
            try:
                sync_trades_from_broker()
            except Exception:
                logger.exception("MT5 sync job failed")

        mt5_scheduler = BackgroundScheduler()
        mt5_scheduler.add_job(
            _sync_mt5_job,
            "interval",
            minutes=settings.MT5_SYNC_INTERVAL_MINUTES,
            id="mt5-broker-sync",
            replace_existing=True,
        )
        try:
            sync_trades_from_broker()
        except Exception:
            logger.exception("Initial MT5 sync failed")
        mt5_scheduler.start()
        logger.info(
            "MT5 broker sync включён: опрос каждые %s минут",
            settings.MT5_SYNC_INTERVAL_MINUTES,
        )

    # ========================================================
    # APPLICATION RUNNING
    # ========================================================

    yield

    # ========================================================
    # SHUTDOWN
    # ========================================================

    if outcome_scheduler is not None:

        outcome_scheduler.shutdown(
            wait=False
        )

    if scheduler is not None:

        scheduler.shutdown(
            wait=False
        )

    if calendar_scheduler is not None:

        calendar_scheduler.shutdown(
            wait=False
        )

    if mt5_scheduler is not None:
        mt5_scheduler.shutdown(wait=False)

    cot_scheduler.shutdown(wait=False)
    disconnect_mt5()
    stop_bot()


# ============================================================
# FASTAPI
# ============================================================

app = FastAPI(
    title="Trading AI Assistant",
    lifespan=lifespan,
)


# ============================================================
# STATIC FILES
# ============================================================

app.mount(
    "/static",
    StaticFiles(
        directory="app/static"
    ),
    name="static",
)


# ============================================================
# FRONTEND
# ============================================================

@app.get("/")
def root():

    return FileResponse(
        "app/static/jarvis.html"
    )


# ============================================================
# SIGNALS API
# ============================================================

@app.get("/signals")
def get_signals(
    limit: int = 20,
    asset: str | None = None,
    db: Session = Depends(get_db),
):
    """Latest signals, optionally filtered by asset ticker."""

    query = db.query(Signal)

    if asset:

        query = query.filter(
            Signal.asset == normalize_ticker(asset)
        )

    signals = (
        query
        .order_by(
            Signal.signal_strength.desc(),
            Signal.created_at.desc(),
        )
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


# ============================================================
# NEWS API
# ============================================================

@app.get("/news")
def get_news(
    limit: int = 20,
    db: Session = Depends(get_db),
):
    """Последние собранные новости."""

    news = (
        db.query(News)
        .order_by(
            News.fetched_at.desc()
        )
        .limit(limit)
        .all()
    )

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


# ============================================================
# MANUAL PIPELINE
# ============================================================

@app.post("/run-now")
def run_now(
    x_api_key: str | None = Header(
        default=None,
        alias="X-API-Key",
    ),
):
    """
    Запустить цикл вручную.
    При заданном ADMIN_API_KEY нужен X-API-Key.
    """

    _require_admin_key(
        x_api_key
    )

    run_pipeline()

    return {
        "status": "pipeline executed"
    }
