# KNOWN ISSUES — pre-existing test failures

These 5 tests were already failing before the `app/bot/` refactor and
remain unchanged by it. Tracked here so they are not forgotten.

Verified 2026-07-31: `tests/test_calendar_engine.py` run 3× in a row
(2 failed / 32 passed each time). The two calendar failures are
**deterministic**, not flaky — see below.

---

## 1. Calendar engine — 2 deterministic tz-mock failures
**File:** `tests/test_calendar_engine.py`
**Tests:**
- `TestTimezoneConversion::test_midnight_crossing_included_in_today`
- `TestTimezoneFiltering::test_event_crossing_midnight_included`

Both tests mock `app.calendar_engine.datetime.now` with a helper that
fires only on identity (`if tz is target_tz`), but `get_today_events()`
builds its own `timezone(timedelta(hours=offset_hours))` instance each
call. Two `timezone(timedelta(hours=5))` objects compare equal (`==`) but
are **not identical** (`is`), so the mock never fires, `today_local`
falls back to the real current date (2026-07-31), and the hardcoded
2026-07-23 event is filtered out → empty list.

**Deterministic:** fails on every run until the real UTC+5 date happens
to be 2026-07-23 (the date the sample event was pinned to). Confirmed by
3 consecutive isolated runs, all failing identically.

### Flaky by time of day — NOT currently a failure, watch out
The other 6 cache/TTL/429/filtering tests
(`TestCacheHit`, `TestTTLExpiry`, `Test429Fallback`,
`TestFilteringPreserved`) pass and fail depending on the real clock:
their sample events use `_today_ny()` (real NY date) while the local-date
filter compares against the real current date in UTC+5. When NY and UTC+5
are on different calendar days (NY local time 15:00–24:00), the events
land on the "wrong" local date and get filtered → 0 results → failure.
When the dates align, they pass. This is why some earlier full-suite runs
showed 8 calendar failures and later ones only 2.

---

## 2. Market handler — 3 `run_blocking` mock tests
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

## 3. 30d news period — cold first run can be very slow, repeats are fast
**Observed 2026-07-31** while tuning `synthesize_news_period_report`
(thinking off, `max_tokens=1500`):

- Cold first run (7 hours after the previous fetch): **end-to-end 463.6s**,
  synthesis itself **214.8s**.
- Warm re-run minutes later: **end-to-end 51.7s**, synthesis **27.2s**.

The 214.8s synthesis is a provider-latency outlier, not a payload-size
problem: the warm run processed ~102 selected news items (roughly the same
volume) in 27.2s. The same pattern was seen on 24h earlier the same day
(166s cold vs 23s warm). Cause is OpenRouter/DeepSeek cold start or general
network variance — first request after an idle gap is disproportionately slow.

**Not a code bug, no fix applied.** A retry on slow (not empty) responses
was considered but rejected as over-engineering for a one-off outlier.

**Known limits:** classification (`classify_gold_news_item`) stays the
dominant cost on long periods because 5d/15d/30d select *all* critical items
(up to 900 for 30d) and each item is one flash-model call. 15d today: 178
classify calls ≈ 4.7s avg each — the sum of API time is ~14 min, but with the
10-way semaphore the wall-clock is ~85s of the ~207s end-to-end run (the
synthesis itself was only 17.5s). The periods run in the background via
`run_in_background`, so the bot doesn't block, but the user still waits.

---

## 4. Portfolio engine — `today_pnl` is `closed_at`-based, test expects 0.0
**File:** `tests/test_portfolio_engine.py`
**Test:** `TestGetBalanceStats::test_week_pnl_from_monday`

Ошибка: `assert stats["today_pnl"] == 0.0` → `assert 200.0 == 0.0`.

Тест создаёт две сделки: одна закрыта в этот вторник (result_amount=200.0),
другая — на прошлой неделе. `today_pnl` считается как сумма `result_amount`
всех сделок, закрытых сегодня (`closed_at == today`). Но `closed_at` у сделки
установлен на `week_start + timedelta(days=1)` (вторник), а `today` — это
реальный текущий день. В день, отличный от вторника, тест падает:
`today_pnl` то 0.0 (когда сегодня не вторник, а среда-понедельник),
то 200.0 (когда сегодня вторник).

**Не мой регресс:** подтверждено `git stash` + прогоном — тест падает
идентично на оригинальном коде без изменений в этой сессии.

**Детерминированность:** падает всегда, когда день недели ≠ вторник.
Понедельник, среда–воскресенье — `today_pnl` = 0.0, но тест ожидает 200.0.
Во вторник тест проходит, но по случайности, не по замыслу.

---

## 5. Voice assistant — final LLM round misses `response_format`
**File:** `tests/test_voice_assistant.py`
**Test:** `test_response_format_included_in_final_round`

Ошибка: `assert "response_format" in kwargs` → `'response_format' not in
{'model': 'deepseek/deepseek-v4-flash', 'messages': [...], 'tool_choice':
'auto', ...}`. Финальный вызов LLM (`app.voice_assistant.py`) не включает
`response_format`, а тест ожидает его наличие.

**Не регресс Фазы 1 (frontend):** введено бэкенд-коммитом `dbd3f9f`
«new menu in JARVIS» (2026-08-07) — уже после того, как этот документ был
проверен (2026-07-31). `app/voice_assistant.py` и `tests/test_voice_assistant.py`
в рабочем дереве не изменялись (git status чист по backend-файлам).

**Детерминированность:** падает стабильно.

---

## How to reproduce
```bash
python -m pytest tests/test_calendar_engine.py \
                 tests/test_market_analysis_handler.py \
                 tests/test_portfolio_engine.py::TestGetBalanceStats::test_week_pnl_from_monday \
                 tests/test_voice_assistant.py::test_response_format_included_in_final_round \
                 -v
```
