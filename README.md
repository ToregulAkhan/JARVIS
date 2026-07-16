# Trading AI Assistant

AI-помощник по золоту (XAUUSD): собирает финансовые новости из RSS,
фильтрует по релевантности, анализирует через OpenRouter и присылает
торговые сигналы в Telegram вместе с графиком RSI.

## Как это работает

```
RSS → news_fetcher → фильтр золота → OpenRouter (ai_analyzer)
    → сила сигнала (signal_engine) → Telegram + RSI (4H)
```

Режим **ручной**: пайплайн запускается кнопками бота или `POST /run-now`.
Автопланировщик отключён (можно вернуть в `main.py`).

## Установка

1. Зависимости:

```bash
python -m venv venv
venv\Scripts\activate
pip install -r requirements.txt
```

2. Скопируйте `.env.example` в `.env` и заполните:

```bash
copy .env.example .env
```

Обязательно:
- `OPENROUTER_API_KEY` — https://openrouter.ai/keys
- `TELEGRAM_BOT_TOKEN` — @BotFather
- `TELEGRAM_CHAT_ID` — ваш chat id

Рекомендуется в проде:
- `ADMIN_API_KEY` — защита `POST /run-now` (заголовок `X-API-Key`)

3. Запуск:

```bash
uvicorn app.main:app --host 0.0.0.0 --port 8000
```

Или `start_bot.bat` (Windows).

После запуска:
- `GET /` — healthcheck
- `GET /news` — новости
- `GET /signals` — сигналы
- `POST /run-now` — ручной цикл (с `X-API-Key`, если задан `ADMIN_API_KEY`)

## Структура

```
app/
  config.py            — настройки из .env
  models.py            — News, Signal, Outcome
  news_fetcher.py      — RSS
  ai_analyzer.py       — OpenRouter
  signal_engine.py     — фильтр + сила сигнала
  price_data.py        — цена золота + RSI (yfinance)
  telegram_bot.py      — push сообщений/графиков
  telegram_handlers.py — интерактивный бот с кнопками
  main.py              — FastAPI + lifespan
```

## Кнопки бота

| Кнопка | Действие |
|--------|----------|
| Новости по золоту | последние релевантные заголовки |
| Анализ золота | AI по необработанным + RSI |
| Последний сигнал | последний XAUUSD + RSI |
| История сигналов | последние 10 |
| Обновить данные | полный цикл: сбор → анализ → рассылка |

## Важные ограничения

1. **Outcome** (проверка точности по цене через 1h/4h/24h) пока не заполняется —
   следующий шаг развития.
2. Дедупликация новостей — только по URL; перепечатки с разных сайтов
   могут усиливать сигнал.
3. Без `TELEGRAM_CHAT_ID` бот отвечает всем (опасно).
4. Без `ADMIN_API_KEY` эндпоинт `/run-now` открыт.

## Следующие шаги

- [ ] Автозаполнение `Outcome` по цене после сигнала
- [ ] Семантическая дедупликация заголовков
- [ ] Веб-интерфейс поверх `/signals` и `/news`
