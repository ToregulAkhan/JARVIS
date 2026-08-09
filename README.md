# AI Trading Assistant

[![Python](https://img.shields.io/badge/Python-3.10%2B-blue)](https://www.python.org/)
[![FastAPI](https://img.shields.io/badge/FastAPI-0.115%2B-009688)](https://fastapi.tiangolo.com/)
[![Telegram](https://img.shields.io/badge/Telegram-Bot-26A5E4)](https://core.telegram.org/bots)
[![OpenRouter](https://img.shields.io/badge/OpenRouter-AI-8A2BE2)](https://openrouter.ai/)
[![License: MIT](https://img.shields.io/badge/License-MIT-green.svg)](LICENSE)

AI Trading Assistant is a modern Telegram-based market intelligence bot that collects financial news, analyzes it with AI, generates trading signals, and presents technical insights for multiple asset classes in a single dashboard.

It is designed as a lightweight open-source project for monitoring markets, reviewing AI-generated signals, and exploring news-driven opportunities across gold, forex, crypto, indices, and oil.

## ✨ Features

- Multi-asset support across Gold, Silver, Forex, Crypto, Indices, and Oil
- AI news analysis through OpenRouter
- Technical analysis with market snapshots and trend context
- RSI(14) chart generation for supported assets
- Automatic signal generation from relevant headlines
- Telegram dashboard with a multi-level menu
- Market categories and asset selection flow
- Latest news view for each asset
- Signal history tracking
- Confidence score for each generated signal
- Risk assessment in AI reports
- Background scheduler and cleanup tasks
- SQLite database persistence with SQLAlchemy
- FastAPI backend with REST endpoints
- RSS news aggregation and deduplication
- Logging for monitoring and debugging
- Security via Telegram user authorization
- Admin API key protection for manual pipeline runs
- Task cancellation for long-running Telegram actions
- Thread-safe chart generation
- Accuracy tracking for evaluated outcomes

## 🏗️ Architecture

The project is organized around a small set of focused modules:

```text
app/
├── main.py                # FastAPI app entrypoint + REST endpoints
├── web_server.py          # standalone web UI server (serves app/static/)
├── telegram_bot.py        # Telegram bot bootstrap
├── bot/
│   ├── bot.py             # bot core: client, dispatcher, filters
│   ├── auth.py            # user authorization
│   ├── keyboards.py       # inline keyboard builders
│   ├── formatters.py      # message formatting helpers
│   ├── utils.py
│   └── handlers/          # one module per Telegram feature area
│       ├── ai_chat.py
│       ├── market.py
│       ├── menu.py
│       ├── news.py
│       ├── portfolio.py
│       ├── screenshots.py
│       ├── signals.py
│       ├── similar_situations.py
│       └── trades.py
├── api/
│   ├── routes.py          # /api/* REST routes
│   ├── schemas.py         # request/response models
│   └── service.py         # service layer
├── ai_analyzer.py         # AI-based analysis and report synthesis
├── ai_schemas.py          # AI output schemas
├── assets.py              # central asset registry and market metadata
├── signal_engine.py       # news-to-signal pipeline and signal strength logic
├── technical_analysis.py  # RSI and technical snapshots using market data
├── news_fetcher.py        # RSS ingestion and deduplication
├── news_utils.py
├── models.py              # SQLite/SQLAlchemy persistence layer
├── config.py              # env-based configuration
├── task_manager.py        # background scheduler
├── cleanup.py             # retention/cleanup jobs
├── outcomes.py            # outcome tracking
├── calendar_engine.py
├── journal_engine.py
├── market_analysis.py
├── market_history_engine.py
├── market_overview.py
├── mentor_engine.py
├── morning_briefing.py
├── portfolio_engine.py
├── sentiment_engine.py
├── session_engine.py
├── voice_assistant.py
├── voice_helpers.py
├── async_helpers.py
├── logging_utils.py
├── file_storage.py
└── static/                # web UI (served by web_server.py)
    ├── jarvis.html        # markup + stylesheet/script includes
    ├── css/               # tokens, base, layout, components/, responsive
    ├── js/                # core/, screens/, voice.js, main.js
    └── marked.min.js
```

### What each part does

- `main.py`: FastAPI app startup and API endpoints
- `web_server.py`: serves the web dashboard UI at `/` and static assets via `/static/`
- `bot/`: Telegram bot — `bot.py` wires the client, `handlers/` hold one module per feature area
- `api/`: REST layer for the web dashboard — routes, schemas, and service logic
- `ai_analyzer.py`: AI-based analysis and report synthesis
- `assets.py`: central asset registry and market metadata
- `signal_engine.py`: news-to-signal pipeline and signal strength logic
- `technical_analysis.py`: RSI and technical snapshots using market data
- `news_fetcher.py`: RSS ingestion and deduplication
- `models.py`: SQLite/SQLAlchemy persistence layer

## 🛠️ Tech Stack

- Python
- FastAPI
- SQLite
- SQLAlchemy
- OpenRouter / OpenAI SDK
- Telegram Bot API
- APScheduler
- Matplotlib
- Pandas
- NumPy
- yfinance
- httpx

## 🚀 Installation

### 1. Clone the repository

```bash
git clone <your-repo-url>
cd trading_ai_assistant_3
```

### 2. Create a virtual environment

On Windows:

```bash
python -m venv .venv
.venv\Scripts\activate
```

On macOS/Linux:

```bash
python3 -m venv .venv
source .venv/bin/activate
```

### 3. Install dependencies

```bash
pip install -r requirements.txt
```

### 4. Configure environment variables

Create a `.env` file in the project root and fill in the required values.

### 5. Run the application

```bash
uvicorn app.main:app --host 0.0.0.0 --port 8000
```

The bot will start with the FastAPI backend and the Telegram interface enabled when the required credentials are configured.

## 🔐 Environment Variables

The application reads its configuration from a `.env` file.

| Variable | Required | Description |
|---|---:|---|
| `OPENROUTER_API_KEY` | Yes | API key for OpenRouter-based AI analysis. |
| `TELEGRAM_BOT_TOKEN` | Yes | Telegram bot token from BotFather. |
| `TELEGRAM_CHAT_ID` | Yes | Authorized Telegram chat ID that can access the bot. |
| `ADMIN_API_KEY` | No | Protects the `POST /run-now` endpoint. |
| `DATABASE_URL` | No | Database connection string. Defaults to a local SQLite database. |

### Optional settings

| Variable | Description |
|---|---|
| `OPENROUTER_TEXT_MODEL` | Comma-separated models for TEXT tasks (news analysis, report synthesis, pattern/ranking). Default: `deepseek/deepseek-v4-pro,openai/gpt-4o-mini`. |
| `OPENROUTER_VISION_MODEL` | Comma-separated models for VISION tasks (chart-screenshot analysis); models must support images. Default: `google/gemini-3.1-flash-lite,openai/gpt-4o-mini`. |
| `OPENROUTER_CLASSIFY_MODEL` | Comma-separated models for the cheap per-news classification (gold relevance / severity / headline translation). Fast light model, thinking disabled. Default: `deepseek/deepseek-v4-flash,openai/gpt-4o-mini`. |
| `OPENROUTER_MODEL` | Deprecated. Single model list used for all tasks; kept as a fallback when the variables above are not set (with a warning in logs). |
| `OPENROUTER_MAX_RETRIES` | Number of retries for AI requests. |
| `OPENROUTER_TIMEOUT_SECONDS` | Timeout for OpenRouter API calls. |
| `RSS_FETCH_TIMEOUT_SECONDS` | Timeout used for RSS feed downloads. |
| `FETCH_INTERVAL_MINUTES` | Interval for scheduled fetching tasks. |
| `SIGNAL_THRESHOLD` | Minimum signal strength threshold. |
| `SEND_RAW_NEWS_DIGEST` | Enables or disables raw-news digest messages. |
| `RSI_CACHE_TTL_SECONDS` | Cache lifetime for generated RSI charts. |
| `LOG_LEVEL` | Logging verbosity. |
| `LOG_FILE_PATH` | Log file location. |
| `CLEANUP_ENABLED` | Enables automatic cleanup of old records. |
| `CLEANUP_INTERVAL_HOURS` | Cleanup interval in hours. |
| `NEWS_RETENTION_DAYS` | Retention period for news entries. |
| `OUTCOME_RETENTION_DAYS` | Retention period for outcome records. |
| `OUTCOME_TRACKING_ENABLED` | Enables automatic outcome price tracking (default: true). |

Example:

```env
OPENROUTER_API_KEY=your_key_here
TELEGRAM_BOT_TOKEN=your_bot_token_here
TELEGRAM_CHAT_ID=your_chat_id_here
ADMIN_API_KEY=your_admin_key_here
DATABASE_URL=sqlite:///./trading_ai.db
```

## 📸 Screenshots

Placeholder areas for future screenshots:

- Telegram dashboard screenshot
- AI market report screenshot
- RSI chart screenshot

## 🔮 Future Improvements

- Add a web-based dashboard for signal monitoring
- Expand backtesting and historical performance analysis
- Support more asset classes and data providers
- Add scheduled execution and richer automation controls
- Improve model selection and prompt tuning for signal quality
- Introduce user profiles and customization options

## 📄 License

This project is licensed under the MIT License.
