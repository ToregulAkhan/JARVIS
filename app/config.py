"""
Конфигурация проекта.
Все настройки берутся из .env
"""

import os
from dotenv import load_dotenv

load_dotenv()


class Settings:
    # ---------------- База данных ----------------

    DATABASE_URL: str = os.getenv(
        "DATABASE_URL",
        "sqlite:///./trading_ai.db"
    )

    # ---------------- Gemini ----------------

    GEMINI_API_KEY: str = os.getenv("GEMINI_API_KEY", "")
    GEMINI_MODEL: str = os.getenv(
        "GEMINI_MODEL",
        "gemini-2.0-flash"
    )

    # ---------------- OpenRouter ----------------

    OPENROUTER_API_KEY: str = os.getenv(
        "OPENROUTER_API_KEY",
        ""
    )

    OPENROUTER_MODEL: str = os.getenv(
        "OPENROUTER_MODEL",
        "deepseek/deepseek-r1-0528:free"
    )

    # ---------------- Telegram ----------------

    TELEGRAM_BOT_TOKEN: str = os.getenv(
        "TELEGRAM_BOT_TOKEN",
        ""
    )

    TELEGRAM_CHAT_ID: str = os.getenv(
        "TELEGRAM_CHAT_ID",
        ""
    )

    # ---------------- RSS ----------------

    RSS_FEEDS = [
        "https://www.investing.com/rss/news.rss",
        "https://cointelegraph.com/rss",
        "https://www.forexlive.com/feed/",
        "https://feeds.reuters.com/reuters/businessNews",
    ]

    # ---------------- Интервал проверки ----------------

    FETCH_INTERVAL_MINUTES: int = int(
        os.getenv("FETCH_INTERVAL_MINUTES", "5")
    )

    # ---------------- Минимальная сила сигнала ----------------

    SIGNAL_THRESHOLD: int = int(
        os.getenv("SIGNAL_THRESHOLD", "70")
    )

    # ---------------- Если AI недоступен ----------------

    SEND_RAW_NEWS_DIGEST: bool = (
        os.getenv("SEND_RAW_NEWS_DIGEST", "true").lower() == "true"
    )


settings = Settings()