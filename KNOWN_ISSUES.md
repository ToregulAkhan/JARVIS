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

## How to reproduce
```bash
python -m pytest tests/test_calendar_engine.py \
                 tests/test_market_analysis_handler.py \
                 -v
```
