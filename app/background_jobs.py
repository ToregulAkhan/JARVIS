"""Background jobs shared by the worker and authenticated manual trigger."""
import logging
import time
from app.config import settings
from app.models import db_session
from app.morning_briefing import build_morning_briefing, format_briefing_for_telegram
from app.news_fetcher import fetch_all_feeds
from app.outcomes import update_outcome_prices
from app.signal_engine import process_unprocessed_news
from app.telegram_bot import send_signals_to_telegram, send_news_digest, send_telegram_message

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


def _fetch_rss_and_fill_actuals_job() -> None:
    """Periodic RSS collection (no paid AI news processing) + filling this
    week's released calendar actuals while headlines are still in the feed."""
    from app import calendar_actuals

    try:
        with db_session() as db:
            try:
                added = fetch_all_feeds(db)
                logger.info("RSS background fetch: %s new items", len(added or []))
            except Exception:
                logger.exception("RSS background fetch failed")
            if not settings.CALENDAR_ACTUALS_ENABLED:
                return  # preview-only calendar: RSS is collected, facts are not searched
            try:
                filled = calendar_actuals.fill_pending_week_actuals(db)
                if filled:
                    logger.info("Calendar actuals filled from RSS: %s", filled)
            except Exception:
                logger.exception("Calendar actuals fill failed")
    except Exception:
        logger.exception("RSS background job failed")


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


