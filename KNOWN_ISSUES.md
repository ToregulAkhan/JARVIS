# KNOWN ISSUES — pre-existing test failures

These 6 tests were already failing before the `app/bot/` refactor and
remain unchanged by it. Tracked here so they are not forgotten.

---

## 1. Calendar engine — 2 timezone tests
**File:** `tests/test_calendar_engine.py`
**Tests:**
- `TestTimezoneConversion.test_midnight_crossing_included_in_today`
- `TestTimezoneFiltering.test_event_crossing_midnight_included`

Mock of `app.calendar_engine.datetime` with fixed local time (GMT+5)
and feed event at `2026-07-22T15:00:00-04:00` (should become local
`2026-07-23`). After refactor the mock no longer controls the UTC-today
cache-key consistently, so the date filter excludes the event and
returns 0 results instead of 1.

---

## 2. Market handler — 3 run_blocking mock tests
**File:** `tests/test_market_analysis_handler.py`
**Tests:**
- `test_show_market_analysis_handler_sends_photo`
- `test_show_market_analysis_handler_uses_asset_parameter`
- `test_show_market_analysis_handler_handles_chart_error_gracefully`

The `run_blocking` mock (`lambda f, *args: f(*args) if not args else f()`)
discards the `asset` positional argument, so `generate_overview_chart`
is called without it and always returns the default XAUUSD chart.
The first assertion (emoji check) fails regardless of the mock issue
because the chart price is always 4168.50 (XAUUSD default) rather than
the per-test asset value.

---

## 3. News period analysis — `classify_gold_news_item` undefined
**File:** `tests/test_news_period_analysis.py`
**Test:** `test_classify_gold_news_item_supports_medium`

Calls `ai_analyzer.classify_gold_news_item`, but this function does
not exist anywhere in the codebase. It IS referenced from
`async_helpers.py` (line 458, called inside
`async_generate_news_period_report`) with a comment saying it is
"imported locally" — suggesting a missing import or a function that
was supposed to live in `ai_analyzer.py` or `news_utils.py` but was
dropped during a prior refactor.

---

## How to reproduce
```bash
python -m pytest tests/test_calendar_engine.py::TestTimezoneConversion::test_midnight_crossing_included_in_today \
                 tests/test_calendar_engine.py::TestTimezoneFiltering::test_event_crossing_midnight_included \
                 tests/test_market_analysis_handler.py \
                 tests/test_news_period_analysis.py::test_classify_gold_news_item_supports_medium \
                 -v
```
