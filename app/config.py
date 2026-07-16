"""
Конфигурация проекта.
Все настройки берутся из .env
"""

import logging
import os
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

    # ---------------- OpenRouter ----------------

    OPENROUTER_API_KEY: str = os.getenv("OPENROUTER_API_KEY", "")
    OPENROUTER_MODEL: str = os.getenv(
        "OPENROUTER_MODEL",
        "deepseek/deepseek-r1-0528:free",
    )
    OPENROUTER_MAX_RETRIES: int = int(os.getenv("OPENROUTER_MAX_RETRIES", "3"))

    # ---------------- Telegram ----------------

    TELEGRAM_BOT_TOKEN: str = os.getenv("TELEGRAM_BOT_TOKEN", "")
    TELEGRAM_CHAT_ID: str = os.getenv("TELEGRAM_CHAT_ID", "")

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


settings = Settings()
