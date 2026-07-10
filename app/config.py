"""
Конфигурация проекта.
Все настройки берутся из переменных окружения (.env файл).
"""
import os
from dotenv import load_dotenv

load_dotenv()


class Settings:
    # --- База данных ---
    # Пример для Postgres: postgresql+psycopg2://user:password@localhost:5432/trading_ai
    # Для быстрого локального теста без установки Postgres — SQLite:
    DATABASE_URL: str = os.getenv("DATABASE_URL", "sqlite:///./trading_ai.db")

    # --- Anthropic (Claude) API для анализа новостей ---
    ANTHROPIC_API_KEY: str = os.getenv("ANTHROPIC_API_KEY", "")
    CLAUDE_MODEL: str = os.getenv("CLAUDE_MODEL", "claude-sonnet-5")

    # --- Telegram ---
    TELEGRAM_BOT_TOKEN: str = os.getenv("TELEGRAM_BOT_TOKEN", "")
    TELEGRAM_CHAT_ID: str = os.getenv("TELEGRAM_CHAT_ID", "")  # ваш chat_id для рассылки сигналов

    # --- RSS источники новостей (можно добавлять свои) ---
    RSS_FEEDS = [
        "https://www.investing.com/rss/news.rss",
        "https://cointelegraph.com/rss",
        "https://www.forexlive.com/feed/",
        "https://feeds.reuters.com/reuters/businessNews",
    ]

    # --- Как часто проверять новости (в минутах) ---
    FETCH_INTERVAL_MINUTES: int = int(os.getenv("FETCH_INTERVAL_MINUTES", "5"))

    # --- Минимальный порог "силы сигнала" (0-100) чтобы отправлять в Telegram ---
    SIGNAL_THRESHOLD: int = int(os.getenv("SIGNAL_THRESHOLD", "70"))

    # --- Режим без AI: слать сырые новости в Telegram, если Claude API недоступен
    # (нет баланса, нет ключа) или просто хотите видеть ленту без анализа ---
    SEND_RAW_NEWS_DIGEST: bool = os.getenv("SEND_RAW_NEWS_DIGEST", "true").lower() == "true"


settings = Settings()
