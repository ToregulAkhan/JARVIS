"""Singleton background jobs, standalone or embedded by the Windows launcher."""
import asyncio
import logging
import threading
from datetime import datetime, timezone
from contextlib import asynccontextmanager
from apscheduler.schedulers.background import BackgroundScheduler
from app.config import settings
from app.models import init_db, db_session
from app.cleanup import run_cleanup_loop
from app.bot.bot import start_bot_in_background, stop_bot
from app.broker_sync import disconnect_mt5, sync_trades_from_broker
from app.cot_service import sync_cot_job
from app.background_jobs import (
    _fetch_rss_and_fill_actuals_job, _send_scheduled_morning_briefing, _update_outcome_prices_job,
    _validate_startup_config,
)
from app.worker_lock import single_worker

logger = logging.getLogger(__name__)


@asynccontextmanager
async def background_lifespan():
    scheduler = outcome_scheduler = calendar_scheduler = mt5_scheduler = cot_scheduler = rss_scheduler = None
    cleanup_stop_event = cleanup_thread = None
    try:
        try:

            _validate_startup_config()

        except RuntimeError as exc:

            logger.critical(str(exc))

            raise

        from app.api.auth import warn_auth_configuration
        warn_auth_configuration()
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

            cleanup_thread = threading.Thread(
                target=run_cleanup_loop,
                args=(cleanup_stop_event,),
                daemon=True,
                name="cleanup-thread",
            )
            cleanup_thread.start()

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
        # RSS BACKGROUND FETCH (+ calendar actuals, no AI news processing)
        # ========================================================

        if settings.RSS_BACKGROUND_FETCH_ENABLED:
            rss_scheduler = BackgroundScheduler()
            rss_scheduler.add_job(
                _fetch_rss_and_fill_actuals_job, "interval",
                minutes=settings.FETCH_INTERVAL_MINUTES, id="rss-fetch",
                next_run_time=datetime.now(timezone.utc), replace_existing=True,
                max_instances=1, coalesce=True,
            )
            rss_scheduler.start()
            logger.info("RSS background fetch: каждые %s минут", settings.FETCH_INTERVAL_MINUTES)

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
    finally:
        if cleanup_stop_event is not None:
            cleanup_stop_event.set()
        if cleanup_thread is not None:
            cleanup_thread.join()
        if outcome_scheduler is not None:

            outcome_scheduler.shutdown(
                wait=True
            )

        if scheduler is not None:

            scheduler.shutdown(
                wait=True
            )

        if calendar_scheduler is not None:

            calendar_scheduler.shutdown(
                wait=True
            )

        if mt5_scheduler is not None:
            mt5_scheduler.shutdown(wait=True)

        if cot_scheduler is not None:
            cot_scheduler.shutdown(wait=True)
        if rss_scheduler is not None:
            rss_scheduler.shutdown(wait=True)
        disconnect_mt5()
        stop_bot()




async def run():
    with single_worker():
        async with background_lifespan():
            await asyncio.Event().wait()


if __name__ == "__main__":
    try:
        asyncio.run(run())
    except KeyboardInterrupt:
        pass
