"""
Конфигурация проекта.
Все настройки берутся из .env
"""

import logging
import os
from pathlib import Path
from dotenv import load_dotenv

load_dotenv()


logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S",
)


class Settings:
    # ---------------- База данных ----------------

    DATABASE_URL: str = os.getenv(
        "DATABASE_URL",
        "sqlite:///./trading_ai.db",
    )
    SQLITE_PRAGMAS: list[str] = [
        "PRAGMA journal_mode=WAL",
        "PRAGMA synchronous=NORMAL",
        "PRAGMA temp_store=MEMORY",
        "PRAGMA foreign_keys=ON",
    ]

    # ---------------- OpenRouter ----------------

    OPENROUTER_API_KEY: str = os.getenv("OPENROUTER_API_KEY", "")
    OPENROUTER_MODEL: str = os.getenv("OPENROUTER_MODEL", "")
    OPENROUTER_MODELS: list[str] = []
    OPENROUTER_MAX_RETRIES: int = int(os.getenv("OPENROUTER_MAX_RETRIES", "3"))
    OPENROUTER_TIMEOUT_SECONDS: int = int(os.getenv("OPENROUTER_TIMEOUT_SECONDS", "30"))

    # ---------------- Telegram ----------------

    TELEGRAM_BOT_TOKEN: str = os.getenv("TELEGRAM_BOT_TOKEN", "")
    TELEGRAM_CHAT_ID: str = os.getenv("TELEGRAM_CHAT_ID", "")

    # Дополнительные Telegram ID, которым разрешён доступ к боту (общий аккаунт —
    # все видят одни и те же сделки/журнал/историю). Через запятую, например:
    # TELEGRAM_ALLOWED_CHAT_IDS=111111111,222222222
    TELEGRAM_ALLOWED_CHAT_IDS: str = os.getenv("TELEGRAM_ALLOWED_CHAT_IDS", "")

    # ---------------- RSS ----------------

    RSS_FEEDS = [
        "https://www.investing.com/rss/news.rss",
        "https://cointelegraph.com/rss",
        "https://www.forexlive.com/feed/",
        "https://feeds.reuters.com/reuters/businessNews",
    ]

    RSS_FETCH_TIMEOUT_SECONDS: int = int(os.getenv("RSS_FETCH_TIMEOUT_SECONDS", "10"))

    # ---------------- Интервал (для опционального планировщика) ----------------

    FETCH_INTERVAL_MINUTES: int = int(os.getenv("FETCH_INTERVAL_MINUTES", "5"))

    # ---------------- Минимальная сила сигнала ----------------

    SIGNAL_THRESHOLD: int = int(os.getenv("SIGNAL_THRESHOLD", "70"))

    # ---------------- Дайджест сырых новостей ----------------

    SEND_RAW_NEWS_DIGEST: bool = (
        os.getenv("SEND_RAW_NEWS_DIGEST", "true").lower() == "true"
    )

    # ---------------- Защита POST /run-now ----------------
    # Если задан — нужен заголовок X-API-Key.
    # Если пусто — эндпоинт открыт (только локальная разработка).
    ADMIN_API_KEY: str = os.getenv("ADMIN_API_KEY", "")

    # ---------------- Кэш RSI-графика ----------------

    RSI_CACHE_TTL_SECONDS: int = int(os.getenv("RSI_CACHE_TTL_SECONDS", "240"))

    # ---------------- Logging ----------------

    LOG_LEVEL: str = os.getenv("LOG_LEVEL", "INFO")
    LOG_FILE_PATH: str = os.getenv("LOG_FILE_PATH", "logs/trading_ai.log")

    # ---------------- Cleanup ----------------

    CLEANUP_ENABLED: bool = os.getenv("CLEANUP_ENABLED", "true").lower() == "true"
    CLEANUP_INTERVAL_HOURS: int = int(os.getenv("CLEANUP_INTERVAL_HOURS", "24"))
    NEWS_RETENTION_DAYS: int = int(os.getenv("NEWS_RETENTION_DAYS", "30"))
    NEWS_RETENTION_DAYS_CRITICAL: int = int(os.getenv("NEWS_RETENTION_DAYS_CRITICAL", "90"))
    NEWS_RETENTION_DAYS_NON_CRITICAL: int = int(os.getenv("NEWS_RETENTION_DAYS_NON_CRITICAL", "3"))
    OUTCOME_RETENTION_DAYS: int = int(os.getenv("OUTCOME_RETENTION_DAYS", "90"))
    ECONOMIC_EVENT_RETENTION_DAYS: int = int(os.getenv("ECONOMIC_EVENT_RETENTION_DAYS", "180"))

    # ---------------- File storage ----------------

    DATA_DIR: str = os.getenv("DATA_DIR", "data")
    SCREENSHOTS_DIR: str = os.getenv("SCREENSHOTS_DIR", "data/screenshots")

    # ---------------- Morning Briefing ----------------

    AUTO_MORNING_BRIEFING_ENABLED: bool = (
        os.getenv("AUTO_MORNING_BRIEFING_ENABLED", "false").lower() == "true"
    )

    # ---------------- Outcome Tracking ----------------

    OUTCOME_TRACKING_ENABLED: bool = (
        os.getenv("OUTCOME_TRACKING_ENABLED", "true").lower() == "true"
    )

    # ---------------- Calendar Archive ----------------

    CALENDAR_ARCHIVE_ENABLED: bool = (
        os.getenv("CALENDAR_ARCHIVE_ENABLED", "true").lower() == "true"
    )

    # ---------------- User timezone ----------------

    USER_TIMEZONE_OFFSET_HOURS: int = int(os.getenv("USER_TIMEZONE_OFFSET_HOURS", "5"))

    # ---------------- Доступ ----------------

    @property
    def telegram_allowed_chat_ids(self) -> list[str]:
        """Все Telegram chat_id, которым разрешён доступ к боту: основной
        TELEGRAM_CHAT_ID + все из TELEGRAM_ALLOWED_CHAT_IDS. Основной чат остаётся
        первым в списке — именно на него по умолчанию уходят проактивные рассылки
        (сигналы, дайджест новостей, утренний брифинг)."""
        ids: list[str] = []
        if self.TELEGRAM_CHAT_ID:
            ids.append(str(self.TELEGRAM_CHAT_ID).strip())
        for raw in self.TELEGRAM_ALLOWED_CHAT_IDS.split(","):
            cid = raw.strip()
            if cid and cid not in ids:
                ids.append(cid)
        return ids


settings = Settings()