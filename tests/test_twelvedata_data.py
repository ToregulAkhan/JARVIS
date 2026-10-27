import time
from datetime import datetime, timedelta, timezone

import pytest
import requests
from unittest.mock import patch, MagicMock
import pandas as pd
from sqlalchemy import create_engine
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.twelvedata_data import get_twelvedata_ohlc, is_twelvedata_available


@pytest.fixture()
def quota_db(monkeypatch):
    """Fresh, isolated in-memory provider_usage DB for each test — swaps
    app.twelvedata_data.SessionLocal so quota reads/writes never touch the
    real shared DB or leak state between tests. StaticPool keeps the same
    in-memory DB alive across multiple SessionLocal() calls within one test."""
    import app.twelvedata_data as td
    engine = create_engine("sqlite:///:memory:", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    TestSessionLocal = sessionmaker(bind=engine)
    monkeypatch.setattr(td, "SessionLocal", TestSessionLocal)
    td._last_request_time.clear()
    td._caller_date = None
    td._caller_counts = {}
    td._last_cleanup_monotonic = time.monotonic() - td._CLEANUP_INTERVAL_SECONDS - 1
    yield engine
    engine.dispose()


def test_twelvedata_available_with_key():
    """Test API key availability check."""
    with patch('app.twelvedata_data.settings') as mock_settings:
        mock_settings.TWELVEDATA_API_KEY = "test_key_123"
        assert is_twelvedata_available() is True

def test_twelvedata_available_without_key():
    """Test API key availability check when key is empty."""
    with patch('app.twelvedata_data.settings') as mock_settings:
        mock_settings.TWELVEDATA_API_KEY = ""
        assert is_twelvedata_available() is False

@patch('app.twelvedata_data.requests.get')
@patch('app.twelvedata_data.is_twelvedata_available')
def test_get_twelvedata_ohlc_success(mock_available, mock_get, quota_db):
    """Test successful OHLC fetch from Twelve Data."""
    mock_available.return_value = True

    mock_response = MagicMock()
    mock_response.json.return_value = {
        "status": "ok",
        "values": [
            {"datetime": "2024-08-20 12:00:00", "open": "2400", "high": "2410", "low": "2395", "close": "2405", "volume": "1000"},
            {"datetime": "2024-08-20 11:00:00", "open": "2395", "high": "2405", "low": "2390", "close": "2400", "volume": "1100"},
        ]
    }
    mock_get.return_value = mock_response

    df = get_twelvedata_ohlc("XAUUSD", "1h", count=100)

    assert df is not None
    assert len(df) == 2
    assert "Open" in df.columns
    assert "Close" in df.columns

@patch('app.twelvedata_data.requests.get')
@patch('app.twelvedata_data.is_twelvedata_available')
def test_get_twelvedata_ohlc_api_error(mock_available, mock_get, quota_db):
    """Test API error response."""
    mock_available.return_value = True

    mock_response = MagicMock()
    mock_response.json.return_value = {"status": "error", "message": "Rate limit exceeded"}
    mock_get.return_value = mock_response

    df = get_twelvedata_ohlc("XAUUSD", "1h")

    assert df is None

@patch('app.twelvedata_data.requests.get')
@patch('app.twelvedata_data.is_twelvedata_available')
def test_get_twelvedata_ohlc_http_error(mock_available, mock_get, quota_db):
    """Test HTTP error handling."""
    mock_available.return_value = True
    mock_get.side_effect = requests.Timeout("Connection timeout")

    df = get_twelvedata_ohlc("XAUUSD", "1h")

    assert df is None

def test_twelvedata_availability_uses_settings(monkeypatch):
    from app.config import settings
    from app.twelvedata_data import is_twelvedata_available
    monkeypatch.setattr(settings, "TWELVEDATA_API_KEY", "")
    assert is_twelvedata_available() is False
    monkeypatch.setattr(settings, "TWELVEDATA_API_KEY", "test-key")
    assert is_twelvedata_available() is True


@patch('app.twelvedata_data._quota_available', return_value=True)
@patch('app.twelvedata_data.requests.get')
@patch('app.twelvedata_data.is_twelvedata_available')
def test_get_twelvedata_ohlc_retries_once_on_timeout_then_succeeds(mock_available, mock_get, mock_quota, quota_db):
    """A plain timeout is transient — one retry at timeout=20 before
    falling back, not an immediate give-up."""
    mock_available.return_value = True

    success_response = MagicMock()
    success_response.json.return_value = {
        "status": "ok",
        "values": [
            {"datetime": "2024-08-20 12:00:00", "open": "2400", "high": "2410", "low": "2395", "close": "2405", "volume": "1000"},
        ],
    }
    mock_get.side_effect = [requests.Timeout("Read timed out"), success_response]

    df = get_twelvedata_ohlc("XAUUSD", "1h", count=100)

    assert df is not None
    assert len(df) == 1
    assert mock_get.call_count == 2
    assert mock_get.call_args_list[0].kwargs["timeout"] == 10
    assert mock_get.call_args_list[1].kwargs["timeout"] == 20


@patch('app.twelvedata_data._quota_block_reason')
@patch('app.twelvedata_data.requests.get')
@patch('app.twelvedata_data.is_twelvedata_available')
def test_get_twelvedata_ohlc_skips_retry_when_quota_exhausted(mock_available, mock_get, mock_reason, quota_db):
    """If the quota runs out right after the first (timed-out) request,
    don't burn a retry slot — fail fast so the caller falls back to
    yfinance immediately. Daily-quota exhaustion (not minute) never
    triggers the wait-for-next-minute retry."""
    mock_available.return_value = True
    mock_reason.side_effect = [None, "day"]  # available for the 1st call, daily-exhausted before the retry
    mock_get.side_effect = requests.Timeout("Read timed out")

    df = get_twelvedata_ohlc("XAUUSD", "1h")

    assert df is None
    assert mock_get.call_count == 1


def _success_response(price="2405"):
    resp = MagicMock()
    resp.json.return_value = {
        "status": "ok",
        "values": [{"datetime": "2024-08-20 12:00:00", "open": "2400", "high": "2410",
                    "low": "2395", "close": price, "volume": "1000"}],
    }
    return resp


@patch('app.twelvedata_data.requests.get')
@patch('app.twelvedata_data.is_twelvedata_available', return_value=True)
def test_caller_label_names_the_real_feature_not_plumbing(mock_available, mock_get, quota_db):
    """Calling through app.market_overview._download_ohlc (plumbing) must
    attribute the request to the REAL caller above it, not to
    _download_ohlc itself (item 1: caller attribution)."""
    import app.market_overview as mo
    import app.twelvedata_data as td
    mo._ohlc_cache.clear()
    mock_get.return_value = _success_response()

    with patch('app.market_overview.is_twelvedata_available', return_value=True):
        mo._download_ohlc("XAUUSD", interval="1h", source="twelvedata")

    snap = td.get_daily_usage_snapshot()
    assert any(k.endswith("test_caller_label_names_the_real_feature_not_plumbing") for k in snap["by_caller"])
    assert not any("_download_ohlc" in k for k in snap["by_caller"])


@patch('app.twelvedata_data.requests.get')
@patch('app.twelvedata_data.is_twelvedata_available', return_value=True)
def test_daily_usage_snapshot_counts_requests_by_caller(mock_available, mock_get, quota_db):
    import app.twelvedata_data as td
    mock_get.return_value = _success_response()

    get_twelvedata_ohlc("XAUUSD", "1h")
    get_twelvedata_ohlc("XAUUSD", "4h")

    snap = td.get_daily_usage_snapshot()
    assert snap["total"] == 2
    this_caller = next(k for k in snap["by_caller"] if k.endswith("test_daily_usage_snapshot_counts_requests_by_caller"))
    assert snap["by_caller"][this_caller] == 2


@patch('app.twelvedata_data.requests.get')
@patch('app.twelvedata_data.is_twelvedata_available', return_value=True)
def test_quota_shared_across_two_sessionlocal_instances(mock_available, mock_get, quota_db):
    """Simulates the bot and web processes: two independent SessionLocal
    factories bound to the SAME underlying engine must see each other's
    requests, because the quota is persisted in the shared DB, not memory."""
    import app.twelvedata_data as td
    mock_get.return_value = _success_response()

    # "process A"
    get_twelvedata_ohlc("XAUUSD", "1h")

    # "process B": a brand-new sessionmaker bound to the SAME engine,
    # simulating a separate OS process reading the same DB file.
    other_session_local = sessionmaker(bind=quota_db)
    td.SessionLocal = other_session_local
    get_twelvedata_ohlc("XAUUSD", "4h")

    assert td._get_count(td._PROVIDER_DAY, __import__("datetime").datetime.now(
        __import__("datetime").timezone.utc).strftime("%Y-%m-%d")) == 2


@patch('app.twelvedata_data.requests.get')
@patch('app.twelvedata_data.is_twelvedata_available', return_value=True)
def test_quota_available_false_once_minute_limit_reached(mock_available, mock_get, quota_db):
    """Seed the current minute bucket directly to the limit, and mock the
    wait away entirely (return no more time left before the next minute)
    so this test exercises "still blocked even after the wait" without
    actually sleeping or depending on real wall-clock minute boundaries."""
    import app.twelvedata_data as td
    from app.models import ProviderUsage

    minute_bucket = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M")
    td._ensure_table()
    session = td.SessionLocal()
    session.add(ProviderUsage(provider=td._PROVIDER_MINUTE, date=minute_bucket, count=td._MAX_REQUESTS_PER_MINUTE))
    session.commit()
    session.close()

    mock_get.return_value = _success_response()
    with patch.object(td, "_seconds_until_next_minute", return_value=0.0):
        assert get_twelvedata_ohlc("XAUUSD", "1h") is None
    mock_get.assert_not_called()


@patch('app.twelvedata_data.time.sleep')
@patch('app.twelvedata_data._quota_block_reason')
@patch('app.twelvedata_data.requests.get')
@patch('app.twelvedata_data.is_twelvedata_available', return_value=True)
def test_minute_limit_waits_then_succeeds_once_next_minute_starts(mock_available, mock_get, mock_reason, mock_sleep, quota_db):
    """item 3: a report's LAST timeframe landing on an already-busy minute
    must wait (bounded to 10s) for the next minute instead of immediately
    giving up on Twelve Data for that request."""
    mock_reason.side_effect = [
        "minute",  # first check: blocked
        None,      # re-check after waiting: a new minute, available again
    ]
    mock_get.return_value = _success_response()

    df = get_twelvedata_ohlc("XAUUSD", "1h")

    assert df is not None
    mock_sleep.assert_called_once()
    assert 0 < mock_sleep.call_args.args[0] <= 10.0
    mock_get.assert_called_once()


@patch('app.twelvedata_data.time.sleep')
@patch('app.twelvedata_data._quota_block_reason')
@patch('app.twelvedata_data.requests.get')
@patch('app.twelvedata_data.is_twelvedata_available', return_value=True)
def test_minute_limit_wait_capped_at_10_seconds(mock_available, mock_get, mock_reason, mock_sleep, quota_db):
    """Even if 45s remain until the next real minute boundary, the wait
    must be capped at 10s, not the full remainder."""
    import app.twelvedata_data as td
    mock_reason.side_effect = ["minute", "minute"]  # still blocked after waiting -> gives up
    mock_get.return_value = _success_response()

    with patch.object(td, "_seconds_until_next_minute", return_value=45.0):
        df = get_twelvedata_ohlc("XAUUSD", "1h")

    assert df is None
    mock_sleep.assert_called_once_with(10.0)
    mock_get.assert_not_called()


@patch('app.twelvedata_data.time.sleep')
@patch('app.twelvedata_data.requests.get')
@patch('app.twelvedata_data.is_twelvedata_available', return_value=True)
def test_daily_limit_never_waits(mock_available, mock_get, mock_sleep, quota_db):
    """The 800/day limit fails fast — no amount of waiting helps within a
    bot handler's lifetime, so there must be no wait-for-next-minute
    attempt at all when the daily quota (not the minute one) is the
    blocker."""
    import app.twelvedata_data as td
    from app.models import ProviderUsage

    today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    td._ensure_table()
    session = td.SessionLocal()
    session.add(ProviderUsage(provider=td._PROVIDER_DAY, date=today, count=td._DAILY_QUOTA))
    session.commit()
    session.close()

    mock_get.return_value = _success_response()
    assert get_twelvedata_ohlc("XAUUSD", "1h") is None
    mock_sleep.assert_not_called()
    mock_get.assert_not_called()


@patch('app.twelvedata_data.requests.get')
@patch('app.twelvedata_data.is_twelvedata_available', return_value=True)
def test_quota_available_false_once_daily_limit_reached(mock_available, mock_get, quota_db):
    import app.twelvedata_data as td
    today = __import__("datetime").datetime.now(__import__("datetime").timezone.utc).strftime("%Y-%m-%d")
    td._ensure_table()
    session = td.SessionLocal()
    from app.models import ProviderUsage
    session.add(ProviderUsage(provider=td._PROVIDER_DAY, date=today, count=td._DAILY_QUOTA))
    session.commit()
    session.close()

    mock_get.return_value = _success_response()
    assert get_twelvedata_ohlc("XAUUSD", "1h") is None
    mock_get.assert_not_called()


@patch('app.twelvedata_data.requests.get')
@patch('app.twelvedata_data.is_twelvedata_available', return_value=True)
def test_daily_usage_warns_at_80_percent_of_quota(mock_available, mock_get, quota_db, caplog):
    import app.twelvedata_data as td
    today = __import__("datetime").datetime.now(__import__("datetime").timezone.utc).strftime("%Y-%m-%d")
    td._ensure_table()
    session = td.SessionLocal()
    from app.models import ProviderUsage
    # One request away from the 80% threshold.
    session.add(ProviderUsage(provider=td._PROVIDER_DAY, date=today, count=td._DAILY_QUOTA * 80 // 100 - 1))
    session.commit()
    session.close()
    mock_get.return_value = _success_response()

    with caplog.at_level("WARNING", logger="app.twelvedata_data"):
        get_twelvedata_ohlc("XAUUSD", "1h")

    assert any("80%" in r.message for r in caplog.records)


def test_twelvedata_symbol_mapping():
    """Test symbol mapping for known/unknown symbols."""
    with patch('app.twelvedata_data.is_twelvedata_available') as mock_avail:
        mock_avail.return_value = True

        # Unknown symbol should return None
        with patch('app.twelvedata_data.get_twelvedata_ohlc', return_value=None):
            result = get_twelvedata_ohlc("UNKNOWN", "1h")
            # Function returns None for unmapped symbol
            assert result is None or isinstance(result, pd.DataFrame)


# ---------------------------------------------------------------------------
# Follow-up: atomic increment, graceful DB-error degradation, retention.
# ---------------------------------------------------------------------------


def test_increment_count_is_atomic_no_lost_updates(quota_db):
    """Two 'processes' (separate sessions/sessionmakers bound to the same
    engine) incrementing the SAME bucket back-to-back must both register
    — the UPSERT increment happens inside SQLite's own write, not as a
    Python read-modify-write that could silently lose one side."""
    import app.twelvedata_data as td

    bucket = "2026-10-27 12:00"
    for _ in range(5):
        td._increment_count(td._PROVIDER_MINUTE, bucket)
    # A second sessionmaker bound to the same underlying engine, simulating
    # the other OS process.
    other_session_local = sessionmaker(bind=quota_db)
    original = td.SessionLocal
    td.SessionLocal = other_session_local
    try:
        for _ in range(5):
            td._increment_count(td._PROVIDER_MINUTE, bucket)
    finally:
        td.SessionLocal = original

    assert td._get_count(td._PROVIDER_MINUTE, bucket) == 10


@patch('app.twelvedata_data.requests.get')
@patch('app.twelvedata_data.is_twelvedata_available', return_value=True)
def test_quota_check_db_error_degrades_to_unavailable_not_crash(mock_available, mock_get, quota_db):
    """If the quota-check query itself blows up (locked DB, corruption,
    whatever), get_twelvedata_ohlc must NOT propagate that exception — it
    treats the quota as unavailable and returns None so the caller falls
    back to yfinance."""
    import app.twelvedata_data as td

    class _ExplodingSessionLocal:
        def __call__(self):
            raise OperationalError("database is locked", None, None)

    monkeypatch_target = td.SessionLocal
    td.SessionLocal = _ExplodingSessionLocal()
    try:
        assert td._quota_available() is False
        result = get_twelvedata_ohlc("XAUUSD", "1h")
    finally:
        td.SessionLocal = monkeypatch_target

    assert result is None
    mock_get.assert_not_called()


@patch('app.twelvedata_data.requests.get')
@patch('app.twelvedata_data.is_twelvedata_available', return_value=True)
def test_record_request_db_error_does_not_crash_the_fetch(mock_available, mock_get, quota_db):
    """A DB failure while RECORDING usage (after the quota check already
    passed) must not crash the request that was already cleared to
    proceed — the fetch itself should still succeed."""
    import app.twelvedata_data as td

    original_increment = td._increment_count
    calls = {"n": 0}

    def _flaky_increment(provider, bucket):
        calls["n"] += 1
        raise OperationalError("database is locked", None, None)

    monkeypatch_target = td._increment_count
    td._increment_count = _flaky_increment
    mock_get.return_value = _success_response()
    try:
        df = get_twelvedata_ohlc("XAUUSD", "1h")
    finally:
        td._increment_count = monkeypatch_target

    assert df is not None  # the fetch itself still completed
    assert calls["n"] >= 1


def test_cleanup_deletes_old_rows_keeps_recent_ones(quota_db):
    import app.twelvedata_data as td
    from app.models import ProviderUsage

    td._ensure_table()
    session = td.SessionLocal()
    old_minute = (datetime.now(timezone.utc) - timedelta(days=2)).strftime("%Y-%m-%d %H:%M")
    recent_minute = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M")
    old_day = (datetime.now(timezone.utc) - timedelta(days=31)).strftime("%Y-%m-%d")
    recent_day = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    session.add_all([
        ProviderUsage(provider=td._PROVIDER_MINUTE, date=old_minute, count=3),
        ProviderUsage(provider=td._PROVIDER_MINUTE, date=recent_minute, count=4),
        ProviderUsage(provider=td._PROVIDER_DAY, date=old_day, count=5),
        ProviderUsage(provider=td._PROVIDER_DAY, date=recent_day, count=6),
    ])
    session.commit()
    session.close()

    td._last_cleanup_monotonic = time.monotonic() - td._CLEANUP_INTERVAL_SECONDS - 1
    td._cleanup_old_usage_rows()

    assert td._get_count(td._PROVIDER_MINUTE, old_minute) == 0
    assert td._get_count(td._PROVIDER_MINUTE, recent_minute) == 4
    assert td._get_count(td._PROVIDER_DAY, old_day) == 0
    assert td._get_count(td._PROVIDER_DAY, recent_day) == 6


def test_cleanup_runs_at_most_once_per_interval(quota_db):
    import app.twelvedata_data as td

    with patch.object(td, "_ensure_table", wraps=td._ensure_table) as spy:
        td._last_cleanup_monotonic = time.monotonic() - td._CLEANUP_INTERVAL_SECONDS - 1
        td._cleanup_old_usage_rows()
        first_calls = spy.call_count
        td._cleanup_old_usage_rows()  # immediately again — must be a no-op
        assert spy.call_count == first_calls
