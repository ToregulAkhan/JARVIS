"""Market Analysis must not hang: one wall-clock limit for each AI step
(OpenRouter keep-alive bytes defeat httpx's per-chunk read timeout), the two
AI steps in parallel, cached candles, parallel Twelve Data fetches that never
exceed the shared 8/min quota, and per-step timings. Network is mocked only."""
from __future__ import annotations

import logging
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from unittest.mock import MagicMock

import httpx
import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

import app.ai_analyzer as ai
import app.market_analysis as ma
import app.market_overview as mo
import app.twelvedata_data as td
from app.config import settings
from tests.test_build_market_analysis_smoke import _FREQ_BY_INTERVAL, _zigzag_ohlc

DEADLINE = 1.5


def _fake_download(asset, period="60d", interval="1h", source="auto"):
    return _zigzag_ohlc(2400.0, 2.0, 220, _FREQ_BY_INTERVAL.get(interval, "1h")), "yfinance"


_ANSWER = (b'{"id": "x", "object": "chat.completion", "created": 0, "model": "m", "choices": '
           b'[{"index": 0, "message": {"role": "assistant", "content": "hello"}, "finish_reason": "stop"}]}')


class _KeepAliveStream(httpx.SyncByteStream):
    """"200 OK" already sent; now only keep-alive whitespace (each byte resets
    httpx's 30 s read timeout), never the JSON — until the connection closes."""
    def __init__(self, closed: threading.Event):
        self.closed = closed

    def __iter__(self):
        while not self.closed.wait(0.05):
            yield b" "
        raise httpx.ReadError("connection closed by client")

    def close(self):
        self.closed.set()


class HangingOpenRouter(httpx.BaseTransport):
    """One per httpx client: closing the client closes its connection."""
    instances: list["HangingOpenRouter"] = []

    def __init__(self):
        self.closed = threading.Event()
        HangingOpenRouter.instances.append(self)

    def handle_request(self, request):
        return httpx.Response(200, headers={"content-type": "application/json"}, stream=_KeepAliveStream(self.closed))

    def close(self):
        self.closed.set()


def _client_with(transport) -> httpx.Client:
    return httpx.Client(transport=transport, timeout=httpx.Timeout(30.0, connect=10.0))


@pytest.fixture
def slow_openrouter(monkeypatch):
    HangingOpenRouter.instances.clear()
    monkeypatch.setattr(ai, "_deadline_http_client", lambda: _client_with(HangingOpenRouter()))
    monkeypatch.setattr(settings, "MARKET_ANALYSIS_AI_DEADLINE_SECONDS", DEADLINE)
    monkeypatch.setattr(settings, "OPENROUTER_TEXT_MODEL", "model/a,model/b,model/c")


@pytest.fixture
def stubbed_market(monkeypatch):
    monkeypatch.setattr(ma, "_download_ohlc", _fake_download)
    monkeypatch.setattr(ma, "_news_risk_block", lambda: "No High Impact News")


# --- 1. one hard limit for AI ------------------------------------------------

def test_openai_client_has_no_builtin_retries_and_split_timeouts():
    assert ai.client.max_retries == 0
    assert (ai.client.timeout.connect, ai.client.timeout.read) == (10.0, float(settings.OPENROUTER_TIMEOUT_SECONDS))
    assert settings.MARKET_ANALYSIS_AI_DEADLINE_SECONDS == 40


def test_call_completion_gives_up_at_the_deadline_on_keepalive(slow_openrouter, caplog):
    outcome: dict = {}
    started = time.monotonic()
    with caplog.at_level(logging.WARNING, logger="app.ai_analyzer"):
        text = ai._call_completion("p", "p", label="market_analysis_ai", deadline_seconds=DEADLINE, outcome=outcome)
    elapsed = time.monotonic() - started
    assert text is None and outcome == {"timed_out": True}
    assert elapsed < DEADLINE + 0.5
    assert any("AI deadline" in r.message and "market_analysis_ai" in r.message for r in caplog.records)


def test_deadline_covers_retries_and_model_switches(monkeypatch):
    def flaky(request):
        time.sleep(0.3)
        return httpx.Response(503, json={"error": {"message": "upstream timeout"}})

    monkeypatch.setattr(ai, "_deadline_http_client", lambda: _client_with(httpx.MockTransport(flaky)))
    monkeypatch.setattr(settings, "OPENROUTER_TEXT_MODEL", "model/a,model/b,model/c")
    started = time.monotonic()
    outcome: dict = {}
    assert ai._call_completion("p", "p", label="x", deadline_seconds=1.0, outcome=outcome) is None
    assert time.monotonic() - started < 1.5
    assert outcome == {"timed_out": True}


def test_five_hung_calls_in_a_row_do_not_block_the_next_one(slow_openrouter, monkeypatch):
    from app import ai_limits

    for _ in range(5):  # more hung calls than there are AI slots (4)
        outcome: dict = {}
        started = time.monotonic()
        assert ai._call_completion("p", "p", label="x", deadline_seconds=0.3, outcome=outcome) is None
        assert outcome == {"timed_out": True} and time.monotonic() - started < 0.8
    # Every hung connection was really closed, and its worker thread ended.
    assert len(HangingOpenRouter.instances) == 5
    assert all(t.closed.is_set() for t in HangingOpenRouter.instances)
    deadline = time.monotonic() + 2
    while any(t.name == "ai-deadline-call" for t in threading.enumerate()) and time.monotonic() < deadline:
        time.sleep(0.02)
    assert not [t for t in threading.enumerate() if t.name == "ai-deadline-call"]
    assert ai_limits._slots._value == 4  # all slots free

    monkeypatch.setattr(ai, "_deadline_http_client",
                        lambda: _client_with(httpx.MockTransport(lambda r: httpx.Response(200, content=_ANSWER))))
    started = time.monotonic()
    assert ai._call_completion("p", "p", label="x", deadline_seconds=5) == "hello"
    assert time.monotonic() - started < 1.0


def test_full_analysis_returns_within_limit_with_fallback_text(slow_openrouter, stubbed_market):
    started = time.monotonic()
    result = ma.build_market_analysis()
    elapsed = time.monotonic() - started
    assert elapsed < DEADLINE + 3.0, elapsed
    assert result["ai_summary"].startswith("Недостаточно данных")  # the existing fallback text
    assert result["scenarios_ai_summary"] == ma._main_scenario_summary_ru(result["scenarios"])
    assert result["timings"]["ai_timed_out"] is True
    assert result["timings_text"].endswith(ma.AI_TIMED_OUT_NOTE)


# --- 2. the two AI steps run in parallel --------------------------------------

def test_summary_and_scenarios_ai_run_in_parallel(monkeypatch, stubbed_market):
    both_running = threading.Barrier(2, timeout=3)

    def summary(data, fallback):
        both_running.wait()  # breaks (-> fallback) if the other step isn't running at the same time
        return "AI summary"

    def scenarios(payload, price, fallback):
        both_running.wait()
        return "AI scenarios"

    monkeypatch.setattr(ma, "_ai_summarize", summary)
    monkeypatch.setattr(ma, "_ai_describe_scenarios", scenarios)
    result = ma.build_market_analysis()
    assert result["scenarios"], "the synthetic market must produce scenarios for this test"
    assert (result["ai_summary"], result["scenarios_ai_summary"]) == ("AI summary", "AI scenarios")


# --- 3a. candle cache: a repeat analysis doesn't refetch 1w/1d ------------------

def test_repeat_fetch_within_ttl_requests_no_weekly_or_daily(monkeypatch):
    monkeypatch.setattr(mo, "_ohlc_cache", {})
    monkeypatch.setattr(mo, "is_twelvedata_available", lambda: True)
    requested: list[str] = []

    def fake_td(symbol, timeframe, count=300):
        requested.append(timeframe)
        return _zigzag_ohlc(2400.0, 2.0, 220, _FREQ_BY_INTERVAL[timeframe])

    monkeypatch.setattr(mo, "get_twelvedata_ohlc", fake_td)
    ma._fetch_all_timeframes("XAUUSD")
    assert sorted(requested) == sorted(["1w", "1d", "4h", "1h", "15m"])
    requested.clear()
    ma._fetch_all_timeframes("XAUUSD")
    assert "1w" not in requested and "1d" not in requested


# --- 3b. parallel Twelve Data, never over the shared quota ----------------------

def test_timeframes_are_fetched_in_parallel(monkeypatch):
    running, peak, lock = [0], [0], threading.Lock()

    def slow_download(asset, period="60d", interval="1h", source="auto"):
        with lock:
            running[0] += 1
            peak[0] = max(peak[0], running[0])
        time.sleep(0.3)
        with lock:
            running[0] -= 1
        # "twelvedata": otherwise the (sequential) single-source yfinance redo runs too.
        return _fake_download(asset, period, interval, source)[0], "twelvedata"

    monkeypatch.setattr(ma, "_download_ohlc", slow_download)
    started = time.monotonic()
    ma._fetch_all_timeframes("XAUUSD")
    assert time.monotonic() - started < 1.0  # 5 x 0.3 s sequentially would be 1.5 s
    assert 2 <= peak[0] <= ma._TF_FETCH_WORKERS


@pytest.fixture
def quota_db(monkeypatch):
    engine = create_engine("sqlite:///:memory:", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    monkeypatch.setattr(td, "SessionLocal", sessionmaker(bind=engine))
    td._last_request_time.clear()
    yield engine
    engine.dispose()


def test_parallel_requests_never_exceed_the_minute_quota(monkeypatch, quota_db):
    fixed = datetime(2026, 11, 9, 16, 28, 30, tzinfo=timezone.utc)

    class FixedDatetime(datetime):
        @classmethod
        def now(cls, tz=None):
            return fixed if tz else fixed.replace(tzinfo=None)

    monkeypatch.setattr(td, "datetime", FixedDatetime)
    monkeypatch.setattr(td, "is_twelvedata_available", lambda: True)
    monkeypatch.setattr(td, "_seconds_until_next_minute", lambda: 0.0)  # no real waiting in the test
    minute = fixed.strftime("%Y-%m-%d %H:%M")
    for _ in range(5):  # another process already used 5 of the 8 requests this minute
        td._increment_count(td._PROVIDER_MINUTE, minute)

    response = MagicMock()
    response.json.return_value = {"status": "ok", "values": [
        {"datetime": "2026-11-09 16:00:00", "open": "1", "high": "2", "low": "0.5", "close": "1.5"}]}
    sent: list[str] = []

    def fake_get(url, params=None, timeout=None):
        sent.append(params["interval"])
        time.sleep(0.05)
        return response

    monkeypatch.setattr(td.requests, "get", fake_get)
    with ThreadPoolExecutor(max_workers=5) as pool:
        results = list(pool.map(lambda tf: td.get_twelvedata_ohlc("XAUUSD", tf), ["1w", "1d", "4h", "1h", "15m"]))

    assert len(sent) == 3  # only the 3 free slots
    assert sum(r is not None for r in results) == 3
    assert td._get_count(td._PROVIDER_MINUTE, minute) == td._MAX_REQUESTS_PER_MINUTE


# --- 4. timings -------------------------------------------------------------------

def test_timings_per_step_and_the_display_line(monkeypatch, stubbed_market, caplog):
    monkeypatch.setattr(ma, "_ai_summarize", lambda data, fallback: fallback)
    monkeypatch.setattr(ma, "_ai_describe_scenarios", lambda payload, price, fallback: fallback)
    result = ma.build_market_analysis()
    timings = result["timings"]
    assert list(timings["quotes"]) == ["1w", "1d", "4h", "1h", "15m"]
    for key in ("quota_wait", "ai_summary", "ai_scenarios", "total"):
        assert isinstance(timings[key], float), key
    assert timings["ai_timed_out"] is False

    result["timings"].update(calendar=0.4, cot=0.1)
    result["_started_monotonic"] = time.monotonic() - 5.0
    with caplog.at_level(logging.INFO, logger="app.market_analysis"):
        ma.finish_timings(result, charts=1.25)
    assert "_started_monotonic" not in result
    assert result["timings"]["charts"] == 1.25 and result["timings"]["total"] >= 5.0
    text = result["timings_text"]
    assert text.startswith("Анализ собран за 5.")
    for part in ("котировки", "1w ", "15m ", "ожидание квоты", "AI-резюме", "AI-сценарии",
                 "календарь 0.4 с", "COT 0.1 с", "графики 1.2 с"):
        assert part in text, part
    assert ma.AI_TIMED_OUT_NOTE not in text
    lines = [r.message for r in caplog.records if "market_analysis timings" in r.message]
    assert len(lines) == 1 and "\n" not in lines[0]
