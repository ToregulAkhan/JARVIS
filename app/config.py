"""
Конфигурация проекта.
Переменные окружения имеют приоритет над локальным .env
"""

import logging
import os
from dotenv import load_dotenv

# Deployment and test environment values take precedence over local defaults.
load_dotenv(override=False)

_td_key = os.getenv("TWELVEDATA_API_KEY", "")
if _td_key:
    _masked = _td_key[:4] + "..." + _td_key[-4:] if len(_td_key) > 8 else "***"
    logging.getLogger(__name__).info(f"TWELVEDATA_API_KEY loaded: {_masked}")
else:
    logging.getLogger(__name__).warning("TWELVEDATA_API_KEY is empty — Twelve Data will be skipped")



logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S",
)


class Settings:
    APP_ENV: str = os.getenv("APP_ENV", "local").strip().lower()
    JARVIS_API_KEY: str = os.getenv("JARVIS_API_KEY", "").strip()
    TWELVEDATA_API_KEY: str = os.getenv("TWELVEDATA_API_KEY", "").strip()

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
        # Wait up to 5s for a lock instead of raising "database is locked"
        # immediately — the bot and web processes both write the same
        # SQLite file (trades, provider_usage, ...).
        "PRAGMA busy_timeout=5000",
    ]

    # ---------------- OpenRouter ----------------

    OPENROUTER_API_KEY: str = os.getenv("OPENROUTER_API_KEY", "")

    # Legacy: один список моделей для ВСЕХ задач сразу. Устарел — используйте
    # OPENROUTER_TEXT_MODEL / OPENROUTER_VISION_MODEL / OPENROUTER_CLASSIFY_MODEL
    # ниже. Оставлен как fallback: если в .env задан только он, он
    # подставляется во все новые настройки (с warning в логах). Удалите его
    # после перехода.
    OPENROUTER_MODEL: str = os.getenv("OPENROUTER_MODEL", "")

    # Дефолтные списки моделей на случай, если не задана ни новая переменная,
    # ни legacy OPENROUTER_MODEL.
    DEFAULT_OPENROUTER_TEXT_MODEL: str = "deepseek/deepseek-v4-pro,openai/gpt-4o-mini"
    DEFAULT_OPENROUTER_VISION_MODEL: str = "google/gemini-3.1-flash-lite,openai/gpt-4o-mini"
    # CLASSIFY — быстрая лёгкая модель для разовых классификаций «важно/неважно»
    # по каждой новости. DeepSeek V4 Flash: та же семья, что и V4 Pro, но
    # дешевле/быстрее, а главное — у него штатно отключается thinking
    # (reasoning: {"effort": "none"}), которого у Gemini нет.
    DEFAULT_OPENROUTER_CLASSIFY_MODEL: str = "deepseek/deepseek-v4-flash,openai/gpt-4o-mini"

    # Comma-separated lists of OpenRouter models, one per task family:
    #  - TEXT      — новости, синтез отчётов, pattern/ranking. Модели НЕ
    #                получают изображения (DeepSeek V4 Pro первым).
    #  - VISION    — анализ скриншотов графиков; модели обязаны поддерживать
    #                картинки (Gemini 3.1 Flash Lite первым).
    #  - CLASSIFY  — быстрая классификация каждой отдельной новости
    #                (gold relevance / severity / перевод). DeepSeek V4 Flash
    #                первым; thinking отключается на уровне запроса.
    _openrouter_text_raw = os.getenv("OPENROUTER_TEXT_MODEL", "").strip()
    _openrouter_vision_raw = os.getenv("OPENROUTER_VISION_MODEL", "").strip()
    _openrouter_classify_raw = os.getenv("OPENROUTER_CLASSIFY_MODEL", "").strip()
    _openrouter_legacy_raw = os.getenv("OPENROUTER_MODEL", "").strip()

    if _openrouter_legacy_raw and (
        not _openrouter_text_raw or not _openrouter_vision_raw or not _openrouter_classify_raw
    ):
        logging.getLogger(__name__).warning(
            "OPENROUTER_MODEL (value: %r) is deprecated - it is used as a fallback for "
            "any of the three task lists that are not set in .env.\n"
            "To migrate, replace the OPENROUTER_MODEL line with:\n"
            "  OPENROUTER_TEXT_MODEL=%s\n"
            "  OPENROUTER_VISION_MODEL=%s\n"
            "  OPENROUTER_CLASSIFY_MODEL=%s",
            _openrouter_legacy_raw,
            DEFAULT_OPENROUTER_TEXT_MODEL,
            DEFAULT_OPENROUTER_VISION_MODEL,
            DEFAULT_OPENROUTER_CLASSIFY_MODEL,
        )

    OPENROUTER_TEXT_MODEL: str = (
        _openrouter_text_raw
        or _openrouter_legacy_raw
        or DEFAULT_OPENROUTER_TEXT_MODEL
    )
    OPENROUTER_VISION_MODEL: str = (
        _openrouter_vision_raw
        or _openrouter_legacy_raw
        or DEFAULT_OPENROUTER_VISION_MODEL
    )
    OPENROUTER_CLASSIFY_MODEL: str = (
        _openrouter_classify_raw
        or _openrouter_legacy_raw
        or DEFAULT_OPENROUTER_CLASSIFY_MODEL
    )
    OPENROUTER_MAX_RETRIES: int = int(os.getenv("OPENROUTER_MAX_RETRIES", "3"))
    OPENROUTER_TIMEOUT_SECONDS: int = int(os.getenv("OPENROUTER_TIMEOUT_SECONDS", "30"))
    # Market Analysis: one wall-clock budget for each AI step (summary,
    # scenarios), all attempts and models together; then the fallback text.
    MARKET_ANALYSIS_AI_DEADLINE_SECONDS: float = float(os.getenv("MARKET_ANALYSIS_AI_DEADLINE_SECONDS", "40"))

    # Модель для транскрипции голосовых сообщений (STT). Дефолт — Whisper
    # Large V3 (проверено: есть в /api/v1/models?output_modalities=transcription).
    # Запросы идут на https://openrouter.ai/api/v1/audio/transcriptions с телом
    # {model, input_audio: {data: base64, format: "ogg"}, language: "ru"}.
    OPENROUTER_TRANSCRIBE_MODEL: str = os.getenv(
        "OPENROUTER_TRANSCRIBE_MODEL", "openai/whisper-large-v3"
    )

    # ---------------- Voice JARVIS (локальный сайт) ----------------
    # STT переиспользует OPENROUTER_TRANSCRIBE_MODEL выше; TTS — edge-tts
    # (Microsoft neural voices, бесплатно, без API-ключа). Провайдер TTS
    # вынесен в настройку, чтобы позже добавить OpenRouter /audio/speech,
    # когда тот заведёт рабочие TTS-модели (сейчас их нет — все 400/404).
    VOICE_TTS_PROVIDER: str = os.getenv("VOICE_TTS_PROVIDER", "edge")
    VOICE_TTS_EDGE_VOICE: str = os.getenv("VOICE_TTS_EDGE_VOICE", "ru-RU-SvetlanaNeural")
    VOICE_MAX_TOOL_ROUNDS: int = int(os.getenv("VOICE_MAX_TOOL_ROUNDS", "6"))
    VOICE_SESSION_HISTORY_TURNS: int = int(os.getenv("VOICE_SESSION_HISTORY_TURNS", "8"))
    VOICE_PENDING_TRADE_TTL_SECONDS: int = int(
        os.getenv("VOICE_PENDING_TRADE_TTL_SECONDS", "600")
    )

    # ---------------- Asset-report cache (service layer) ----------------
    # get_asset_report_service кэширует результат на уровне service.py, чтобы
    # не перегонять get_asset_report дважды в одну минуту. Рынок не успеет
    # измениться за 5 минут.
    ASSET_REPORT_CACHE_TTL_SECONDS: int = int(
        os.getenv("ASSET_REPORT_CACHE_TTL_SECONDS", "300")
    )

    # ---------------- MetaTrader 5 broker sync ----------------

    MT5_SYNC_ENABLED: bool = os.getenv("MT5_SYNC_ENABLED", "false").lower() == "true"
    MT5_LOGIN: int = int(os.getenv("MT5_LOGIN", "0") or "0")
    MT5_PASSWORD: str = os.getenv("MT5_PASSWORD", "")
    MT5_SERVER: str = os.getenv("MT5_SERVER", "")
    MT5_SYNC_INTERVAL_MINUTES: int = int(os.getenv("MT5_SYNC_INTERVAL_MINUTES", "2"))
    MT5_SYMBOL_ALIASES: dict[str, str] = {}
    try:
        import json as _json
        MT5_SYMBOL_ALIASES = _json.loads(os.getenv("MT5_SYMBOL_ALIASES", "{}"))
    except (TypeError, ValueError):
        logging.getLogger(__name__).warning("Invalid MT5_SYMBOL_ALIASES, using empty mapping")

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
        "https://www.forexlive.com/feed/",
        "https://www.federalreserve.gov/feeds/press_monetary.xml",
        # FXStreet: реалтайм-новости по forex/commodities, включая XAU/USD напрямую.
        # cointelegraph убран - это крипта, не релевантна для золота, только шум.
        "https://www.fxstreet.com/rss",
    ]

    RSS_FETCH_TIMEOUT_SECONDS: int = int(os.getenv("RSS_FETCH_TIMEOUT_SECONDS", "10"))

    # Сколько символов RSS-описания (<description>/<summary>) сохраняем в БД.
    # Раньше описание выбрасывалось целиком, и у AI не было ничего кроме заголовка.
    NEWS_SUMMARY_MAX_CHARS: int = int(os.getenv("NEWS_SUMMARY_MAX_CHARS", "1500"))

    # ---------------- Полные тексты статей (глубина AI-анализа) ----------------
    # Перед синтезом period-отчёта мы дотягиваем тело статьи по ссылке
    # (app/article_fetcher.py). Делается ТОЛЬКО для итогового отобранного списка
    # (обычно 10-20 новостей), а не для всех 100-900 кандидатов - иначе отчёт
    # будет строиться вечность. Результат кэшируется в news.full_text.
    # NEWS_FULLTEXT_ENABLED=false полностью возвращает старое поведение.
    NEWS_FULLTEXT_ENABLED: bool = (
        os.getenv("NEWS_FULLTEXT_ENABLED", "true").lower() == "true"
    )
    NEWS_FULLTEXT_TIMEOUT_SECONDS: int = int(
        os.getenv("NEWS_FULLTEXT_TIMEOUT_SECONDS", "8")
    )
    NEWS_FULLTEXT_MAX_ITEMS: int = int(os.getenv("NEWS_FULLTEXT_MAX_ITEMS", "20"))
    NEWS_FULLTEXT_MAX_CHARS: int = int(os.getenv("NEWS_FULLTEXT_MAX_CHARS", "3000"))
    NEWS_FULLTEXT_CONCURRENCY: int = int(os.getenv("NEWS_FULLTEXT_CONCURRENCY", "6"))

    # ---------------- Period-отчёт (глубина ответа AI) ----------------
    # Сколько символов тела статьи отдаём модели на ОДНУ новость и сколько
    # всего на весь промпт (бюджет контекста, чтобы не раздуть цену/время).
    PERIOD_REPORT_ITEM_CONTEXT_CHARS: int = int(
        os.getenv("PERIOD_REPORT_ITEM_CONTEXT_CHARS", "2000")
    )
    PERIOD_REPORT_CONTEXT_BUDGET_CHARS: int = int(
        os.getenv("PERIOD_REPORT_CONTEXT_BUDGET_CHARS", "24000")
    )
    # Было 1500 — развёрнутый разбор физически не влезал и JSON обрезался.
    PERIOD_REPORT_MAX_TOKENS: int = int(os.getenv("PERIOD_REPORT_MAX_TOKENS", "8000"))

    # ---------------- Фоновый сбор RSS (без AI-обработки) ----------------
    # Каждые FETCH_INTERVAL_MINUTES worker собирает RSS и дозаполняет факты
    # календаря, пока нужные заголовки ещё в ленте.
    RSS_BACKGROUND_FETCH_ENABLED: bool = (
        os.getenv("RSS_BACKGROUND_FETCH_ENABLED", "true").lower() == "true"
    )
    FETCH_INTERVAL_MINUTES: int = int(os.getenv("FETCH_INTERVAL_MINUTES", "5"))
    # true (по умолчанию): факты календаря из новостей, вердикт по факту,
    # реакция золота, «Толпа ждёт»; «🎯 Все ждут» и превью из новостей — тоже.
    # false: календарь — только прогноз до выхода, без поиска фактов и без AI.
    CALENDAR_ACTUALS_ENABLED: bool = (
        os.getenv("CALENDAR_ACTUALS_ENABLED", "true").lower() == "true"
    )
    # Только при CALENDAR_ACTUALS_ENABLED=false: важные по ForexFactory (High)
    # события США без правила влияния на золото показывать как «❔ не знаем».
    CALENDAR_SHOW_UNKNOWN_HIGH_IMPACT: bool = (
        os.getenv("CALENDAR_SHOW_UNKNOWN_HIGH_IMPACT", "true").lower() == "true"
    )

    # ---------------- Минимальная сила сигнала ----------------

    SIGNAL_THRESHOLD: int = int(os.getenv("SIGNAL_THRESHOLD", "70"))

    # ---------------- Параметры расчёта лота (Zone-to-Zone XAUUSD) ----------------

    SIGNAL_ACCOUNT_BALANCE: float = float(os.getenv("SIGNAL_ACCOUNT_BALANCE", "10000"))
    SIGNAL_RISK_PCT: float = float(os.getenv("SIGNAL_RISK_PCT", "1.0"))

    # ---------------- Zone-to-Zone XAUUSD Signal Scanner & News Guard ----------------

    ZONE_SIGNAL_ENABLED: bool = os.getenv("ZONE_SIGNAL_ENABLED", "true").lower() == "true"
    ZONE_SIGNAL_MODE: str = os.getenv("ZONE_SIGNAL_MODE", "intraday").strip().lower()
    ZONE_SIGNAL_TRIGGER: str = os.getenv("ZONE_SIGNAL_TRIGGER", "candlestick").strip().lower()
    ZONE_SIGNAL_MIN_RR: float = float(os.getenv("ZONE_SIGNAL_MIN_RR", "2.0"))
    ZONE_SIGNAL_SPREAD: float = float(os.getenv("ZONE_SIGNAL_SPREAD", "0.30"))
    ZONE_SIGNAL_DAILY_QUOTA_RESERVE: int = int(os.getenv("ZONE_SIGNAL_DAILY_QUOTA_RESERVE", "120"))

    NEWS_GUARD_ENABLED: bool = os.getenv("NEWS_GUARD_ENABLED", "true").lower() == "true"
    NEWS_GUARD_BLACKOUT_MINUTES: int = int(os.getenv("NEWS_GUARD_BLACKOUT_MINUTES", "30"))
    NEWS_GUARD_BRIEFING_ENABLED: bool = os.getenv("NEWS_GUARD_BRIEFING_ENABLED", "true").lower() == "true"
    NEWS_GUARD_TIMEZONE: str = os.getenv("NEWS_GUARD_TIMEZONE", "Asia/Almaty")

    # ---------------- Zone-to-Zone Outcome Tracking & Evolution (Stage 3) ----------------

    ZONE_OUTCOME_TRACKING_ENABLED: bool = (
        os.getenv("ZONE_OUTCOME_TRACKING_ENABLED", "true").lower() == "true"
    )
    ZONE_EVOLUTION_ENABLED: bool = (
        os.getenv("ZONE_EVOLUTION_ENABLED", "true").lower() == "true"
    )
    ZONE_BACKTEST_CACHE_DIR: str = os.getenv("ZONE_BACKTEST_CACHE_DIR", "data/backtest_cache")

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
    # Last successfully fetched ForexFactory feed, used ONLY as a fallback
    # when a fresh fetch fails (429/network) and no in-memory cache is
    # available either — a separate file, never touches other data/ files.
    CALENDAR_FEED_SNAPSHOT_PATH: str = os.getenv("CALENDAR_FEED_SNAPSHOT_PATH", "data/calendar_feed_snapshot.json")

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

    # IANA timezone name used by portfolio_engine.get_balance_stats to
    # compute "today"/"this week" day/week boundaries (zoneinfo). Trade
    # timestamps are still stored in the DB as naive UTC — only the
    # boundary computation happens in this timezone.
    PORTFOLIO_TIMEZONE: str = os.getenv("PORTFOLIO_TIMEZONE", "Asia/Qyzylorda")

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
