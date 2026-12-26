"""Singleton background jobs, standalone or embedded by the Windows launcher."""
import asyncio
import logging
import threading
from datetime import datetime, timezone
from zoneinfo import ZoneInfo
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
    zone_signal_scheduler = news_guard_scheduler = zone_outcome_scheduler = zone_evolution_scheduler = None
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
        # ZONE-TO-ZONE XAUUSD SIGNAL SCANNER (Stage 2)
        # ========================================================

        if settings.ZONE_SIGNAL_ENABLED:

            def _zone_signal_scan_job():
                try:
                    from app.zone_signal_engine import scan_and_dispatch_zone_signal

                    with db_session() as db:
                        outcome = scan_and_dispatch_zone_signal(db)
                        logger.info(
                            "Zone signal scan completed: status=%s detail=%s",
                            outcome.status,
                            outcome.detail,
                        )
                except Exception:
                    logger.exception("Zone signal scan job failed")

            zone_signal_scheduler = BackgroundScheduler(timezone=timezone.utc)
            if settings.ZONE_SIGNAL_MODE == "swing":
                # Closed 1H candle (+20s grace for Twelve Data candle finalization)
                zone_signal_scheduler.add_job(
                    _zone_signal_scan_job,
                    "cron",
                    day_of_week="mon-fri",
                    minute=0,
                    second=20,
                    id="zone-signal-scanner",
                    replace_existing=True,
                    max_instances=1,
                    coalesce=True,
                )
            else:
                # Closed 15M candle (+20s grace for Twelve Data candle finalization)
                zone_signal_scheduler.add_job(
                    _zone_signal_scan_job,
                    "cron",
                    day_of_week="mon-fri",
                    minute="0,15,30,45",
                    second=20,
                    id="zone-signal-scanner",
                    replace_existing=True,
                    max_instances=1,
                    coalesce=True,
                )
            zone_signal_scheduler.start()
            logger.info(
                "Zone-to-Zone XAUUSD scanner включён (mode=%s, trigger=%s)",
                settings.ZONE_SIGNAL_MODE,
                settings.ZONE_SIGNAL_TRIGGER,
            )

        # ========================================================
        # NEWS GUARD SCHEDULED BRIEFINGS (Almaty UTC+5 + auto-DST NY)
        # ========================================================

        if (
            settings.NEWS_GUARD_BRIEFING_ENABLED
            and settings.TELEGRAM_BOT_TOKEN
            and settings.TELEGRAM_CHAT_ID
        ):

            def _news_guard_briefing_job(slot: str):
                try:
                    from app.zone_signal_engine import send_scheduled_news_guard_briefing

                    with db_session() as db:
                        send_scheduled_news_guard_briefing(slot=slot, db=db)
                except Exception:
                    logger.exception("News Guard briefing job (%s) failed", slot)

            almaty_tz = ZoneInfo(settings.NEWS_GUARD_TIMEZONE)
            ny_tz = ZoneInfo("America/New_York")
            news_guard_scheduler = BackgroundScheduler()
            # 08:00-09:00 Asia/Almaty
            news_guard_scheduler.add_job(
                _news_guard_briefing_job,
                "cron",
                args=["morning"],
                day_of_week="mon-fri",
                hour=8,
                minute=15,
                timezone=almaty_tz,
                id="news-guard-morning",
                replace_existing=True,
                max_instances=1,
                coalesce=True,
            )
            # 13:00-14:00 Asia/Almaty
            news_guard_scheduler.add_job(
                _news_guard_briefing_job,
                "cron",
                args=["midday"],
                day_of_week="mon-fri",
                hour=13,
                minute=15,
                timezone=almaty_tz,
                id="news-guard-midday",
                replace_existing=True,
                max_instances=1,
                coalesce=True,
            )
            # 30 min before NY Gold/FX open (08:00 America/New_York -> auto-DST)
            news_guard_scheduler.add_job(
                _news_guard_briefing_job,
                "cron",
                args=["pre_ny"],
                day_of_week="mon-fri",
                hour=7,
                minute=30,
                timezone=ny_tz,
                id="news-guard-pre-ny",
                replace_existing=True,
                max_instances=1,
                coalesce=True,
            )
            news_guard_scheduler.start()
            logger.info(
                "News Guard сводки включены: 08:15 и 13:15 (%s) + 07:30 America/New_York (auto-DST)",
                settings.NEWS_GUARD_TIMEZONE,
            )

        # ========================================================
        # ZONE-TO-ZONE SHADOW OUTCOME TRACKER (Stage 3)
        # ========================================================

        if settings.ZONE_OUTCOME_TRACKING_ENABLED:

            def _zone_outcome_track_job():
                try:
                    from app.zone_outcome_tracker import track_open_zone_signals

                    with db_session() as db:
                        res = track_open_zone_signals(db)
                        if res.get("checked", 0) > 0:
                            logger.info("Zone outcome tracker: %s", res)
                except Exception:
                    logger.exception("Zone outcome tracking job failed")

            zone_outcome_scheduler = BackgroundScheduler(timezone=timezone.utc)
            zone_outcome_scheduler.add_job(
                _zone_outcome_track_job,
                "cron",
                day_of_week="mon-fri",
                minute="1,16,31,46",
                second=15,
                id="zone-outcome-tracker",
                replace_existing=True,
                max_instances=1,
                coalesce=True,
            )
            zone_outcome_scheduler.start()
            logger.info("Zone-to-Zone shadow outcome tracker включён (каждые 15м, пн-пт)")

        # ========================================================
        # WEEKLY CHAMPION vs CHALLENGER EVOLUTION (Stage 3, weekends)
        # ========================================================

        if settings.ZONE_EVOLUTION_ENABLED:

            def _zone_evolution_weekend_job():
                try:
                    from app.backtest.data_loader import load_multi_timeframe_dataset
                    from app.zone_evolution import run_evolution_cycle

                    frames = load_multi_timeframe_dataset(data_dir=settings.ZONE_BACKTEST_CACHE_DIR)
                    with db_session() as db:
                        res = run_evolution_cycle(db, frames, force=False, send_telegram=True)
                        logger.info("Weekly zone evolution: status=%s detail=%s", res.status, res.detail)
                except FileNotFoundError:
                    logger.info(
                        "Weekly zone evolution skipped: no cached history in %s",
                        settings.ZONE_BACKTEST_CACHE_DIR,
                    )
                except Exception:
                    logger.exception("Weekly zone evolution job failed")

            zone_evolution_scheduler = BackgroundScheduler()
            zone_evolution_scheduler.add_job(
                _zone_evolution_weekend_job,
                "cron",
                day_of_week="sat",
                hour=10,
                minute=0,
                timezone=ZoneInfo(settings.NEWS_GUARD_TIMEZONE),
                id="zone-weekly-evolution",
                replace_existing=True,
                max_instances=1,
                coalesce=True,
            )
            zone_evolution_scheduler.start()
            logger.info("Еженедельная эволюция Champion vs Challenger включена (сб 10:00 %s)", settings.NEWS_GUARD_TIMEZONE)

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
        if zone_signal_scheduler is not None:
            zone_signal_scheduler.shutdown(wait=True)
        if news_guard_scheduler is not None:
            news_guard_scheduler.shutdown(wait=True)
        if zone_outcome_scheduler is not None:
            zone_outcome_scheduler.shutdown(wait=True)
        if zone_evolution_scheduler is not None:
            zone_evolution_scheduler.shutdown(wait=True)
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
