# JARVIS — AI Trading Assistant

JARVIS is a self-hosted market research and trading journal application focused on **gold (XAUUSD)**. Its web dashboard and Telegram bot bring together macroeconomic news, technical analysis, the economic calendar, CFTC positioning data, and trade history.

## Features

| Feature | What you can do |
| --- | --- |
| **News analysis** | Review gold news over 24 hours or 5, 15, and 30 days. Generate summaries through OpenRouter using news collected from RSS feeds. |
| **Market analysis** | Explore XAUUSD market structure, chart levels, and similar historical setups. |
| **Economic calendar** | Follow Forex Factory events, forecasts, and previous readings. When enabled and data is available, see release actuals extracted from news and the price reaction. |
| **COT reports** | Track gold futures positioning with CFTC Commitments of Traders reports and explore positioning history and COT indices. |
| **Trade journal and portfolio** | Record and close trades, review realized P&L and drawdown, track deposits and withdrawals, and browse a P&L calendar. |
| **Screenshots and voice** | Analyze chart screenshots with a vision model and attach images to trades. Draft a journal entry by voice and confirm it in the dashboard. |
| **Telegram bot** | Access analysis from Telegram, use `/logtrade`, `/closetrade`, and `/trades`, and enable the scheduled gold briefing. |
| **MetaTrader 5 sync** | On Windows, optionally track observed MT5 positions and reconcile their closures in the journal. |

Period news reports and deep market analysis cover XAUUSD. General asset reports and the journal support other registered instruments, including silver, forex, crypto, indices, and oil. See the [asset registry](app/assets.py) for the full list.

## Quick start

Use **Python 3.11**, the version used to generate the dependency locks and run CI. Run the commands from the repository root.

### 1. Clone and install

**Windows PowerShell**

```powershell
git clone https://github.com/ToregulAkhan/JARVIS.git
cd JARVIS
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install --require-hashes -r requirements.lock
Copy-Item .env.example .env
```

**macOS or Linux**

```bash
git clone https://github.com/ToregulAkhan/JARVIS.git
cd JARVIS
python3 -m venv .venv
.venv/bin/python -m pip install --require-hashes -r requirements.lock
cp .env.example .env
```

If you already have JARVIS installed, keep your existing `.env` and update it as needed.

### 2. Configure integrations

Edit `.env` using [`.env.example`](.env.example) as a reference. Replace placeholder values for the integrations you use and clear placeholder keys and tokens for integrations you leave disabled. Process environment variables take precedence over `.env`.

| Setting | Purpose |
| --- | --- |
| `OPENROUTER_API_KEY` | Enables AI analysis. Use `OPENROUTER_TEXT_MODEL`, `OPENROUTER_VISION_MODEL`, and `OPENROUTER_CLASSIFY_MODEL` to configure models by task. |
| `TELEGRAM_BOT_TOKEN` | Telegram bot token from BotFather. |
| `TELEGRAM_CHAT_ID` | Primary authorized Telegram chat. `TELEGRAM_ALLOWED_CHAT_IDS` can authorize additional chats. |
| `TWELVEDATA_API_KEY` | Enables Twelve Data market quotes. |
| `DATABASE_URL` | Database connection string. Defaults to `sqlite:///./trading_ai.db`. |
| `CALENDAR_ACTUALS_ENABLED` | Defaults to `true`. Set it to `false` to use the calendar as a pre-release preview. |
| `CALENDAR_SHOW_UNKNOWN_HIGH_IMPACT` | Defaults to `true`. In preview-only mode (`CALENDAR_ACTUALS_ENABLED=false`), shows High-impact USD events without a gold-impact rule as uncertain instead of hiding them. |
| `MT5_SYNC_ENABLED` | Defaults to `false`. To sync positions, set it to `true` and configure `MT5_LOGIN`, `MT5_PASSWORD`, and `MT5_SERVER` for the running Windows terminal. |

### 3. Apply migrations and start the web dashboard

For an existing installation, stop the running JARVIS processes and back up the database before migrating. The web server checks the schema at startup.

**Windows PowerShell**

```powershell
.\.venv\Scripts\python.exe -m app.migrate
.\.venv\Scripts\python.exe -m uvicorn app.web_server:app --host 127.0.0.1 --port 8010
```

**macOS or Linux**

```bash
.venv/bin/python -m app.migrate
.venv/bin/python -m uvicorn app.web_server:app --host 127.0.0.1 --port 8010
```

Open the [local dashboard](http://127.0.0.1:8010/) or the [interactive API documentation](http://127.0.0.1:8010/docs).

### 4. Start Telegram and background jobs

Use a second terminal to start the worker for Telegram polling and scheduled tasks such as RSS collection, calendar updates, COT updates, signal outcome tracking, and optional MT5 sync.

**Windows PowerShell**

```powershell
.\.venv\Scripts\python.exe -m app.worker
```

**macOS or Linux**

```bash
.venv/bin/python -m app.worker
```

Run **one worker per installation**.

### Windows launcher

[`start_bot.bat`](start_bot.bat) starts the HTTP applications on ports `8000` and `8010` and runs the worker inside `app.main`. [`run_hidden.vbs`](run_hidden.vbs) provides a hidden launch option for Windows Task Scheduler. With either launcher, skip the separate `app.worker` command.

The launcher backs up an existing local SQLite database to `backups/` before a required migration. Startup logs are written to `logs/startup.log`, `logs/main-startup.log`, and `logs/web-startup.log`.

## Architecture

| Component | Responsibility |
| --- | --- |
| [`app/main.py`](app/main.py), [`app/web_server.py`](app/web_server.py) | FastAPI entry points. Both serve the dashboard and `/api` routes. |
| [`app/api/`](app/api/) | REST routes, request and response validation, and application services. |
| [`app/static/`](app/static/) | Web dashboard built with HTML, CSS, and JavaScript. |
| [`app/worker.py`](app/worker.py), [`app/bot/`](app/bot/) | APScheduler jobs, Telegram polling, and bot commands. |
| [`app/news_fetcher.py`](app/news_fetcher.py), [`app/ai_analyzer.py`](app/ai_analyzer.py), [`app/market_analysis.py`](app/market_analysis.py) | RSS ingestion and deduplication, OpenRouter analysis, and gold market reports. |
| [`app/models.py`](app/models.py), [`migrations/`](migrations/) | SQLAlchemy models and Alembic database migrations. |
| [`app/broker_sync.py`](app/broker_sync.py) | MT5 position tracking and reconciliation. |

## Selected API endpoints

| Method and path | Purpose |
| --- | --- |
| `GET /api/news/period?asset=XAUUSD&hours=24` | Generate a gold news report for the selected period. |
| `GET /api/market-analysis?asset=XAUUSD` | Run deep market analysis for gold. |
| `GET /api/calendar/today` | Read economic calendar events. |
| `GET /api/cot/latest?lookback=26` | Read the latest gold COT report and its positioning indices. |
| `GET /api/trades?asset=XAUUSD` | Read trade history for the selected instrument. |
| `POST /api/trades` | Create a journal entry. |
| `POST /run-now` | Trigger the news-to-signal pipeline on `app.main` using the admin key. |

## Local access and data handling

- Keep the servers bound to `127.0.0.1` for local use. For network access, protect all routes behind an authenticated reverse proxy with TLS. Read routes can contain private financial data.
- With `APP_ENV=local`, the dashboard API accepts local writes. Outside local mode, send `X-API-Key` with the configured `JARVIS_API_KEY` for writes.
- `POST /run-now` always requires the admin key. Set `ADMIN_API_KEY` or use the key generated locally in `data/admin-api-key`.
- Keep `.env`, generated keys, and database files out of commits and releases. Revoke and replace any exposed credentials at the provider.
- To retry a trade creation or balance update safely, reuse the same `Idempotency-Key` with the same request payload. See the [audit notes](AUDIT_FIXES.md) for implementation details.

## Data and trading scope

- JARVIS generates signals and trade ideas for research. The MT5 integration records observed positions and their closures. It has no broker order execution or full account-history import.
- Portfolio drawdown is calculated from realized cash P&L. Floating P&L from open positions is excluded.
- Signal outcomes use historical hourly bars. When the required price data is insufficient, the outcome remains unevaluated.
- The voice assistant drafts journal entries. Saving an entry requires explicit confirmation in the dashboard.

## Development

With the virtual environment active, run the Python and JavaScript test suites.

```bash
python -m pip install --require-hashes -r requirements-dev.lock
python -m pytest tests/ -v
npm ci --ignore-scripts
npm test
```

GitHub Actions runs the test suites on Windows and Linux with Python 3.11 and Node.js 22. See the [CI workflow](.github/workflows/tests.yml), [COT data and index documentation](docs/COT.md), and [known issues](KNOWN_ISSUES.md).

## License

JARVIS is released under the [MIT License](LICENSE).