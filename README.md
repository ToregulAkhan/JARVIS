# Trading AI Assistant — Multi-Asset

AI-powered trading assistant: collects financial news from RSS, filters by asset,
analyzes via OpenRouter, and delivers signals + technical analysis through Telegram.

## Architecture

```
app/assets.py              ← single source of truth (add new assets here only)
app/news_fetcher.py        ← RSS ingestion
app/signal_engine.py       ← keyword filter + signal pipeline (asset-aware)
app/ai_analyzer.py         ← OpenRouter analysis per asset
app/technical_analysis.py  ← RSI + TA (yfinance, per asset)
app/telegram_handlers.py   ← multi-level menu + dynamic dashboard
app/telegram_bot.py        ← push formatting & delivery
app/main.py                ← FastAPI + lifespan
```

## Supported markets

| Category | Assets |
|----------|--------|
| Gold | XAUUSD, XAGUSD |
| Forex | EURUSD, GBPUSD, USDJPY, USDCHF, AUDUSD, USDCAD, NZDUSD |
| Indices | SPX500, NASDAQ, DOW, DAX, NIKKEI |
| Crypto | BTCUSD, ETHUSD, SOLUSD, BNBUSD, XRPUSD |
| Oil | BRENT, WTI |

## Bot navigation

```
📊 Select Market
  → Category (Gold / Forex / …)
    → Asset (XAUUSD / EURUSD / …)
      → Dashboard (same for every asset)
          📊 Latest Signal | 📰 Latest News | 🤖 AI Analysis
          📈 RSI | 📉 Technical Analysis | 📜 Signal History
          🔄 Refresh | ⬅️ Back
```

Selected asset is stored in `context.user_data["asset"]`.

## Adding a new asset

Edit **only** `app/assets.py`:

```python
"TICKER": {
    "name": "Display Name",
    "category": "forex",       # existing category id
    "emoji": "💶",
    "yfinance": "TICKER=X",
    "aliases": ["ALT1", "ALT2"],
    "keywords": {
        "strong": ["keyword1", ...],
        "weak": ["keyword2", ...],
    },
},
```

No other code changes required.

## Setup

```bash
python -m venv venv
venv\Scripts\activate
pip install -r requirements.txt
copy .env.example .env
```

Required in `.env`:
- `OPENROUTER_API_KEY`
- `TELEGRAM_BOT_TOKEN`
- `TELEGRAM_CHAT_ID`

Recommended:
- `ADMIN_API_KEY` — protects `POST /run-now`

## Run

```bash
uvicorn app.main:app --host 0.0.0.0 --port 8000
```

API:
- `GET /signals?asset=XAUUSD` — filter signals by asset
- `POST /run-now` — full pipeline for all assets

## Database

Per-asset news processing tracked in `news_asset_processing` table
(replaces the old single `is_processed` flag on news).
