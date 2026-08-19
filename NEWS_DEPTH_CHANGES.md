# Глубина AI-анализа новостей (XAUUSD period report)

Что было не так: модель не сжимала богатый материал, а разворачивала пустоту.
В БД лежал только заголовок, а в промпте стояло жёсткое "2-5 sentence
синтез" плюс max_tokens=1500. Исправлены все три узких места.

## Что изменилось

1. **RSS-описание теперь сохраняется** (`app/news_fetcher.py`,
   `extract_entry_summary()`) в новую колонку `news.summary`.
2. **Новые колонки в `news`**: `summary`, `full_text`, `full_text_fetched_at`,
   `full_text_failed`. Все nullable. Миграция автоматическая: `init_db()` делает
   `ALTER TABLE ... ADD COLUMN` по тому же паттерну, что уже есть в проекте для
   `normalized_title_hash`. Ручной скрипт не нужен, старая `trading_ai.db` живая.
3. **Новый модуль `app/article_fetcher.py`** - тянет полный текст статьи по ссылке:
   trafilatura, если установлена, иначе встроенный HTML-стриппер. Любая ошибка = None.
4. **Дотягивание только для отобранных новостей** (`async_helpers.
   _enrich_selected_with_article_text`): после `select_news_for_period`, до 20 штук,
   6 параллельных запросов, результат в кэш БД. Не 100-900 кандидатов.
5. **Переписан промпт** `_build_period_report_prompt`: убран лимит "2-5 sentence",
   требуется 4-6 предложений на каждый фактор: цифры, механизм влияния
   (доллар / реальные доходности / risk-off), контекст и аналогии, горизонт,
   сценарии усиления/ослабления. Запрет выдумывать цифры там, где есть только
   заголовок (поле `content_level`: full_article / rss_summary / headline_only).
6. **max_tokens 1500 -> 6000** (`PERIOD_REPORT_MAX_TOKENS`) + `_salvage_truncated_json()`:
   если ответ всё равно обрезался, спасаем частичный JSON вместо падения в fallback.
7. **Telegram больше не режет отчёт**: было жёсткое обрезание на 3900 символах
   (развёрнутый разбор терял бы половину). Теперь
   `format_news_period_report_parts()` шлёт 1-3 сообщения с пометкой "Продолжение (2/3)".

## Почему сайт от этого не стал хуже

* Все изменения аддитивные, старое поведение осталось fallback’ом:
  полный текст -> RSS summary -> только заголовок.
* Сетевые ошибки/таймауты/403 логируются и не всплывают наружу.
* API-ответ не изменился: `SelectedNewsItem` имеет `extra="ignore"`, лишние поля
  не утекают на фронтенд.
* `format_news_period_report()` сохранён для совместимости.
* Откат без правки кода: `NEWS_FULLTEXT_ENABLED=false` и `PERIOD_REPORT_MAX_TOKENS=1500`.

## Установка

```bash
pip install -r requirements.txt        # подтянет trafilatura (опциональна)
python -m pytest tests/test_news_depth.py -q
```

Если trafilatura не ставится - удали её из requirements, код автоматически уйдёт на
встроенный стриппер (качество чуть ниже, но работает).

## Новые переменные .env (все с дефолтами, можно не трогать)

| Переменная | Дефолт | Зачем |
|---|---|---|
| NEWS_FULLTEXT_ENABLED | true | выключатель всего механизма |
| NEWS_FULLTEXT_TIMEOUT_SECONDS | 8 | таймаут на статью |
| NEWS_FULLTEXT_MAX_ITEMS | 20 | сколько статей тянуть за отчёт |
| NEWS_FULLTEXT_MAX_CHARS | 3000 | длина сохраняемого текста |
| NEWS_FULLTEXT_CONCURRENCY | 6 | параллельные загрузки |
| NEWS_SUMMARY_MAX_CHARS | 1500 | длина RSS-описания в БД |
| PERIOD_REPORT_ITEM_CONTEXT_CHARS | 2000 | контекст на одну новость |
| PERIOD_REPORT_CONTEXT_BUDGET_CHARS | 24000 | бюджет на весь промпт |
| PERIOD_REPORT_MAX_TOKENS | 6000 | потолок длины ответа |

Стало медленно: снизь NEWS_FULLTEXT_MAX_ITEMS до 10-12 или таймаут до 5 секунд.
Стало дорого по токенам: снизь PERIOD_REPORT_CONTEXT_BUDGET_CHARS до 12000.
