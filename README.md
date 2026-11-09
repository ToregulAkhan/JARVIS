# AI Trading Assistant

> **При компрометации `.env` — сменить все ключи вручную.** Отзовите и
> перевыпустите Telegram bot token, OpenRouter и TwelveData API keys, смените
> JWT secret и пароль MT5 у соответствующих провайдеров. Изменение файла или
> удаление его из Git не отзывает уже утёкшие секреты. Не включайте `.env`,
> базы данных и профили браузера в архивы или релизы; используйте `.env.example`.

[![Python](https://img.shields.io/badge/Python-3.11%2B-blue)](https://www.python.org/)
[![FastAPI](https://img.shields.io/badge/FastAPI-0.141%2B-009688)](https://fastapi.tiangolo.com/)
[![Telegram](https://img.shields.io/badge/Telegram-Bot-26A5E4)](https://core.telegram.org/bots)
[![OpenRouter](https://img.shields.io/badge/OpenRouter-AI-8A2BE2)](https://openrouter.ai/)
[![License: MIT](https://img.shields.io/badge/License-MIT-green.svg)](LICENSE)

AI Trading Assistant is a modern Telegram/web market intelligence assistant that collects financial news, analyzes it with AI, generates trading signals, and presents technical insights for multiple asset classes in a single dashboard.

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
- FastAPI backend with REST endpoints and an implemented web dashboard
- Trade journal, balance history, screenshots, voice assistant and live MT5 synchronization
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
python -m pip install --require-hashes -r requirements.lock
```

### 4. Configure environment variables

Create a `.env` file in the project root and fill in the required values.

### 5. Migrate and run

Use Python 3.11+ (the lock files and CI target 3.11). Before upgrading an existing
installation, stop its processes and back up the database. Then run migrations:

```bash
python -m app.migrate
```

Migrations have explicit Alembic revisions; HTTP startup only verifies the schema.
The initial revision adopts legacy tables. The next revision repairs missing
`closed_at` using `opened_at` because old records have no modification timestamp;
this is an approximation (migration time is used if opened_at is also absent). Outcomes without historical-price provenance are reset
for re-evaluation, so accuracy may change or become unavailable.

The two HTTP entry points can run in separate terminals:

```bash
uvicorn app.main:app --host 127.0.0.1 --port 8000
uvicorn app.web_server:app --host 127.0.0.1 --port 8010
```

Both serve the dashboard and the same `/api/...` router. Open
`http://127.0.0.1:8010/` (or port 8000). Running both HTTP servers is optional.
For Telegram, scheduled outcomes, cleanup, calendar/COT and MT5 synchronization,
start **one additional background process**:

```bash
python -m app.worker
```

The worker holds an OS file lock; a second worker on the same installation is
rejected. Ordinary HTTP workers do not start polling or schedulers. On shutdown the worker
stops cleanup and waits for running jobs. Multiple hosts require deployment-level
singleton coordination; the local file lock is not a distributed lease.

For the existing Windows Task Scheduler setup, use `run_hidden.vbs` in this
installation. It runs `start_bot.bat`: the local SQLite database is backed up to
`backups/` before any required migration, then both HTTP servers start. In this
launcher only, `JARVIS_EMBED_WORKER=1` restores Telegram and background jobs inside
the single `app.main` process; do not also start `app.worker` or use multiple
main workers in this mode. Startup errors are recorded in `logs/startup.log`,
`logs/main-startup.log`, and `logs/web-startup.log`.

## 🔐 Environment Variables

System environment variables take precedence over `.env` (`override=False`).
Set deployment overrides in the process environment; tests inject dummy values
and do not use local provider credentials.

| Variable | Required | Description |
|---|---:|---|
| `OPENROUTER_API_KEY` | Yes | API key for OpenRouter-based AI analysis. |
| `TELEGRAM_BOT_TOKEN` | Yes | Telegram bot token from BotFather. |
| `TELEGRAM_CHAT_ID` | Yes | Authorized Telegram chat ID that can access the bot. |
| `ADMIN_API_KEY` | Recommended | Always protects `POST /run-now`; generated locally when absent. |
| `JARVIS_API_KEY` | Production: yes | Required for API writes outside local mode. |
| `APP_ENV` | No | `local` by default; `production` fails closed without a write key. |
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
| `CALENDAR_ACTUALS_ENABLED` | `true` (default): facts from news, verdict by the fact, gold reaction, «Толпа ждёт», plus «🎯 Все ждут» and news previews under upcoming events. `false`: the calendar is a pre-release preview only — no fact extraction from news (regex/AI), no verdict by the fact, no gold reaction for released events, no AI spent on the calendar; released events link to ForexFactory. RSS collection and the calendar archive run either way. |
| `CALENDAR_SHOW_UNKNOWN_HIGH_IMPACT` | Only with `CALENDAR_ACTUALS_ENABLED=false`: show ForexFactory "High" USD events that have no gold-impact rule (e.g. elections) with "❔ влияние не определено" instead of hiding them (default: true). |
| `RSS_BACKGROUND_FETCH_ENABLED` | Worker collects RSS every `FETCH_INTERVAL_MINUTES` (no paid AI news processing) and fills this week's released calendar actuals from the headlines (default: true). |
| `FETCH_INTERVAL_MINUTES` | Interval of the background RSS fetch, minutes (default: 5). |
| `SIGNAL_THRESHOLD` | Minimum signal strength threshold. |
| `SEND_RAW_NEWS_DIGEST` | Enables or disables raw-news digest messages. |
| `RSI_CACHE_TTL_SECONDS` | Cache lifetime for generated RSI charts. |
| `LOG_LEVEL` | Logging verbosity. |
| `LOG_FILE_PATH` | Log file location. |
| `CLEANUP_ENABLED` | Enables automatic cleanup of old records. |
| `CLEANUP_INTERVAL_HOURS` | Cleanup interval in hours. |
| `NEWS_RETENTION_DAYS` | Retention period for news entries. |
| `OUTCOME_RETENTION_DAYS` | Legacy setting; outcomes are retained independently of raw-news cleanup. |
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

- Expand backtesting and historical performance analysis
- Support more asset classes and data providers
- Add scheduled execution and richer automation controls
- Improve model selection and prompt tuning for signal quality
- Introduce user profiles and customization options

## 📄 License

This project is licensed under the MIT License.

### Local API authentication

Public/network access requires a reverse proxy with authentication and TLS.
Run on `127.0.0.1` by default. In `APP_ENV=local`, API writes need no key
and the browser does not prompt for one. Outside local mode, writes require
`X-API-Key` from `JARVIS_API_KEY`.
In `APP_ENV=production`, an unset key disables writes. Read endpoints contain
private financial data: protect the entire application at the reverse proxy.
`POST /run-now` always requires `ADMIN_API_KEY` (or the generated
`data/admin-api-key`). Generated credentials are never printed in logs.


### Scope and financial semantics

- Period news analysis (`GET /api/news/period`) and deep Market Analysis are
  **gold-only (XAUUSD)**. Other recognized assets return a clear validation error.
  General asset reports, price charts and the journal retain their existing
  instrument support. Similar-history searches filter by instrument.
- MT5 synchronization is **live-only**: it records observed positions and follows
  their eventual closures. It persists the cursor and reconciles complete position
  history after downtime, including partial exits, commission, swap and fees.
  It does not import a complete pre-existing account history or positions opened
  and fully closed while Jarvis never observed them. MT5 requires Windows and a
  running configured terminal; synchronization does not submit broker orders.
- Trade outcome classification has one server-side rule: net cash result first,
  then price percentage, then the legacy manual flag. Zero is breakeven; missing
  results are unknown. Clients receive `result_kind`. Price return is not capital
  return. Historical Float columns remain compatible; equity arithmetic uses
  Decimal, without inventing monetary results for trades lacking cash P&L.
- Drawdown is based on chronological **realized** cash P&L and funding events,
  with the balance reconstructed at the beginning of the period. Percentage
  drawdown uses time-weighted returns so deposits/withdrawals are neutral. This
  is not mark-to-market equity: floating P&L of open positions is not included.
  Missing cash data makes percentage drawdown unavailable.
- Outcome prices use historical completed hourly bars at the signal time and
  +1/+4/+24 hours. The 24-hour horizon is preferred. Stale/missing quotations
  leave `checked_at` empty and `evaluation_status=insufficient_data`; there is no
  fabricated current-price fallback. These are hourly approximations, not ticks.
- Raw news text expires by retention policy; its minimal context and statistical
  signals/outcomes remain. Reports exclude archived news.

### Write retries, voice and uploads

Send `Idempotency-Key: <unique operation ID>` with trade creation and balance
POSTs. Reuse the same key and payload on retry; the response is replayed without
another record. A changed payload with the same key returns 409. Keys are scoped
to the authenticated credential and operation. Clients omitting the header do
not receive retry protection. The dashboard supplies keys for these operations.

The voice model can only draft a trade. A separate explicit confirmation button
requests a one-use token and submits it to the server, which revalidates the draft.
A `confirmed=true` model tool call cannot create a trade. Voice sessions are bound
to the API credential and expire after 30 minutes idle; the in-memory store is
bounded. This is a single-user local authentication model, not multi-user RBAC.

Request bodies are capped at 17 MiB before multipart parsing. Screenshots are
limited to 8 MiB and 20 million pixels with actual decoding; audio is limited to
16 MiB, voice text to 10,000 characters. The sanitizer is vendored DOMPurify;
article fetching rejects private/reserved IPs, validates each redirect, pins the
validated address for the connection, and streams within the size limit.

### Tests and reproducible dependencies

```bash
python -m pip install --require-hashes -r requirements-dev.lock
python -m pytest tests/ -v
npm ci --ignore-scripts
npm test
```

`requirements.txt` and `requirements-dev.txt` declare dependencies; corresponding
universal lock files pin versions and hashes (including platform conditions).
Regenerate using `uv pip compile --universal --python-version 3.11
--generate-hashes requirements.txt -o requirements.lock`, and similarly for dev.
MetaTrader5 is installed only on Windows. `pytest-asyncio` and its marker are
explicitly configured. GitHub Actions runs Python and JS tests on Windows/Linux
for pull requests and pushes to main/master. Real MT5/provider integrations still
need separate operator verification with non-production credentials.
