"""
Tests for the local JARVIS REST API (app/api/routes.py).

Key idea: routes are thin wrappers over app.api.service, which is thin over the
engines. Here we mock at the service layer (for AI-backed endpoints) and use a
real in-memory DB for POST /api/trades (log_trade is pure SQLAlchemy, no AI).

No real AI calls / no network.
"""
from __future__ import annotations

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.api.routes import router as api_router
from app.models import Base, get_db

# Build a minimal FastAPI app just for these routes. The voice route imports
# app.voice_assistant at module import time — that's fine (no side effects).
app = FastAPI()
app.include_router(api_router, prefix="/api")


@pytest.fixture()
def db_engine():
    """In-memory SQLite with a single shared connection (StaticPool).

    Without StaticPool, sqlite:///:memory: opens a fresh empty DB per thread —
    TestClient runs the endpoint in a worker thread, so `log_trade` would
    complain "no such table: trades". StaticPool pins one connection for all
    threads, which is exactly what these endpoint tests need.
    """
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(bind=engine)
    yield engine
    engine.dispose()


@pytest.fixture()
def client(db_engine):
    """TestClient with the route's DB dependency swapped to the shared engine."""

    def _override():
        session = sessionmaker(bind=db_engine)()
        yield session
        session.close()

    app.dependency_overrides[get_db] = _override
    with TestClient(app) as c:
        yield c
    app.dependency_overrides.pop(get_db, None)


@pytest.fixture()
def db_session(db_engine):
    """A session over the SAME shared engine, so DB checks see request writes."""
    session = sessionmaker(bind=db_engine)()
    yield session
    session.close()


# ---------------------------------------------------------------------------
# GET /api/portfolio
# ---------------------------------------------------------------------------


def test_portfolio_shape(monkeypatch, client):
    async def fake_portfolio(db, asset, days):
        return {
            "portfolio": {
                "total_trades": 3, "win_count": 2, "loss_count": 1,
                "win_rate_pct": 66.67, "avg_result_pct": 1.2,
                "best_trade_pct": 3.0, "worst_trade_pct": -0.5,
                "max_drawdown_pct": -1.1, "best_strategy_tag": "t1",
                "best_hour_utc": 10, "note": None,
            },
            "balance": {"current_balance": 100.0, "today_pnl": 0.5, "week_pnl": 2.0},
            "mentor": {"flags": {"overtrading": True}, "trades_today": 5, "message": "Осторожно"},
        }

    from app.api import service as api_service
    monkeypatch.setattr(api_service, "get_portfolio_service", fake_portfolio)

    r = client.get("/api/portfolio")
    assert r.status_code == 200
    body = r.json()
    assert body["portfolio"]["total_trades"] == 3
    assert body["portfolio"]["win_rate_pct"] == 66.67
    assert body["balance"]["current_balance"] == 100.0
    assert body["mentor"]["trades_today"] == 5


def test_portfolio_unknown_asset_404(client):
    r = client.get("/api/portfolio?asset=ZZZTOP")
    assert r.status_code == 404
    assert "Неизвестный тикер" in r.json()["detail"]


# ---------------------------------------------------------------------------
# GET /api/trades/stats
# ---------------------------------------------------------------------------


def test_trade_stats_shape(monkeypatch, client):
    def fake_stats(db, asset):
        return {
            "overall": {
                "total_trades": 10, "wins": 6, "losses": 4,
                "win_rate_pct": 60.0, "total_profit_pct": 8.0,
                "total_loss_pct": -3.0, "net_profit_pct": 5.0,
                "avg_rr": 2.0, "avg_trade_pct": 0.5,
                "best_trade_pct": 4.0, "worst_trade_pct": -1.0,
                "current_streak": "3W",
            },
            "by_strategy": {
                "win_rate": [
                    {"strategy_tag": "s1", "trades": 6, "wins": 4, "losses": 2, "win_rate_pct": 66.67}
                ],
                "avg_rr": [
                    {"strategy_tag": "s1", "trades": 6, "avg_profit": 2.0, "avg_loss": -1.0, "avg_rr": 2.0}
                ],
            },
            "drawdown": {
                "start_balance": 100.0, "end_balance": 105.0,
                "peak_balance": 106.0, "max_drawdown_amount": -2.0,
                "max_drawdown_pct": -1.9, "trades": 10,
            },
        }

    from app.api import service as api_service
    monkeypatch.setattr(api_service, "get_trade_stats_service", fake_stats)

    r = client.get("/api/trades/stats?asset=XAUUSD")
    assert r.status_code == 200
    body = r.json()
    assert body["overall"]["total_trades"] == 10
    assert body["by_strategy"]["win_rate"][0]["strategy_tag"] == "s1"
    assert body["drawdown"]["max_drawdown_pct"] == -1.9


# ---------------------------------------------------------------------------
# GET /api/news/period
# ---------------------------------------------------------------------------


def test_news_period_shape(monkeypatch, client):
    async def fake_news(db, asset, hours):
        # `report` must match ai_schemas.PeriodReport (extra="forbid").
        return {
            "empty": False,
            "report": {
                "main_reasons": [
                    "ФРС смягчила риторику",
                    "Слабеющий доллар",
                    "Спрос на защитные активы",
                ],
                "positive_factors": ["Смягчение ФРС", "Рост спроса"],
                "negative_factors": ["Крепкий доллар"],
                "general_analysis": "Золото укрепилось на фоне мягкой риторики ФРС.",
                "sentiment": "BULLISH",
            },
            "selected_count": 1,
            "selected_news": [
                {"title": "Gold rises", "source": "reuters", "severity": "high"}
            ],
            "message": None,
        }

    from app.api import service as api_service
    monkeypatch.setattr(api_service, "get_news_period_service", fake_news)

    r = client.get("/api/news/period?hours=24")
    assert r.status_code == 200
    body = r.json()
    assert body["empty"] is False
    assert body["report"]["sentiment"] == "BULLISH"
    assert body["report"]["main_reasons"][0] == "ФРС смягчила риторику"
    assert body["selected_news"][0]["severity"] == "high"


# ---------------------------------------------------------------------------
# GET /api/asset/{ticker}/report
# ---------------------------------------------------------------------------


def test_asset_report_shape(monkeypatch, client):
    async def fake_report(db, asset, news_window):
        return {
            "ticker": "XAUUSD",
            "direction": "UP",
            "confidence": 80.0,
            "news_summary": ["Пробой сопротивления"],
            "reasoning": "Уверенный импульс.",
            "recommendation": "BUY",
            "risk_level": "MEDIUM",
            "technical": {"price": 2500.0},
            "news_count": 3,
            "generated_at": "2026-08-02T10:00:00",
            "ai_synthesized": True,
            "report": None,
        }

    from app.api import service as api_service
    monkeypatch.setattr(api_service, "get_asset_report_service", fake_report)

    r = client.get("/api/asset/XAUUSD/report")
    assert r.status_code == 200
    body = r.json()
    assert body["ticker"] == "XAUUSD"
    assert body["recommendation"] == "BUY"
    assert body["technical"]["price"] == 2500.0


# ---------------------------------------------------------------------------
# GET /api/sentiment/{ticker}
# ---------------------------------------------------------------------------


def test_sentiment_shape(monkeypatch, client):
    def fake_sentiment(db, asset, hours):
        return {
            "sentiment": "Bullish",
            "bullish_pct": 62.5,
            "bearish_pct": 25.0,
            "neutral_pct": 12.5,
            "based_on_signals": 8,
        }

    from app.api import service as api_service
    monkeypatch.setattr(api_service, "get_sentiment_service", fake_sentiment)

    r = client.get("/api/sentiment/XAUUSD")
    assert r.status_code == 200
    body = r.json()
    assert body["sentiment"] == "Bullish"
    assert body["based_on_signals"] == 8


def test_sentiment_unknown_asset_404(client):
    r = client.get("/api/sentiment/ZZZTOP")
    assert r.status_code == 404


# ---------------------------------------------------------------------------
# POST /api/trades — preview vs. create (real in-memory DB, no AI)
# ---------------------------------------------------------------------------


def test_trade_preview_does_not_write(client, db_session):
    payload = {
        "asset": "XAUUSD",
        "direction": "BUY",
        "entry_price": 2500.0,
        "stop_loss": 2490.0,
        "take_profit": 2520.0,
        "lot_size": 0.1,
        "strategy_tag": "scalp",
        "confirmed": False,
    }
    r = client.post("/api/trades", json=payload)
    assert r.status_code == 200
    body = r.json()
    assert body["status"] == "preview"
    assert body["preview"]["asset"] == "XAUUSD"
    assert body["preview"]["direction"] == "BUY"
    assert body["preview"]["entry_price"] == 2500.0
    assert body["trade"] is None

    # No trade row created in the DB.
    from app.journal_engine import get_trades_count
    assert get_trades_count(db_session) == 0


def test_trade_create_writes_row(client, db_session):
    payload = {
        "asset": "XAUUSD",
        "direction": "BUY",
        "entry_price": 2500.0,
        "stop_loss": 2490.0,
        "take_profit": 2520.0,
        "lot_size": 0.1,
        "strategy_tag": "scalp",
        "confirmed": True,
    }
    r = client.post("/api/trades", json=payload)
    assert r.status_code == 200
    body = r.json()
    assert body["status"] == "created"
    assert body["trade"]["id"] == 1
    assert body["trade"]["asset"] == "XAUUSD"

    from app.journal_engine import get_trades_count
    assert get_trades_count(db_session) == 1


def test_trade_unknown_asset_422(client):
    payload = {
        "asset": "ZZZTOP",
        "direction": "BUY",
        "entry_price": 1.0,
        "confirmed": True,
    }
    r = client.post("/api/trades", json=payload)
    assert r.status_code == 404


# ---------------------------------------------------------------------------
# get_asset_report_service cache (in-memory TTL)
# ---------------------------------------------------------------------------

_REPORT_SAMPLE = {
    "ticker": "XAUUSD",
    "direction": "UP",
    "confidence": 80.0,
    "news_summary": ["Пробой сопротивления"],
    "reasoning": "Уверенный импульс.",
    "recommendation": "BUY",
    "risk_level": "MEDIUM",
    "technical": {"price": 2500.0},
    "news_count": 3,
    "generated_at": "2026-08-02T10:00:00",
    "ai_synthesized": True,
    "report": None,
}


@pytest.fixture(autouse=True)
def _clear_asset_report_cache():
    """Гарантированно чистим кэш между тестами."""
    from app.api.service import _ASSET_REPORT_CACHE

    _ASSET_REPORT_CACHE.clear()
    yield
    _ASSET_REPORT_CACHE.clear()


def test_asset_report_cache_hit(monkeypatch):
    """Два вызова подряд в пределах TTL — второй НЕ вызывает движок."""
    call_count = 0

    async def fake_generate(db, ticker, news_window):
        nonlocal call_count
        call_count += 1
        return dict(_REPORT_SAMPLE)

    import app.api.service as svc
    monkeypatch.setattr(svc, "async_generate_asset_report", fake_generate)
    # Фиксируем monotonic: оба вызова в пределах TTL.
    monkeypatch.setattr(svc.time, "monotonic", lambda: 1000.0)

    import asyncio
    loop = asyncio.new_event_loop()
    try:
        r1 = loop.run_until_complete(svc.get_asset_report_service(None, "XAUUSD"))
        r2 = loop.run_until_complete(svc.get_asset_report_service(None, "XAUUSD"))
    finally:
        loop.close()

    assert call_count == 1, "async_generate_asset_report should be called only once"
    assert r1["cached"] is False
    assert r2["cached"] is True
    assert r2["cache_age_seconds"] == 0


def test_asset_report_cache_expires(monkeypatch):
    """Между вызовами прошло больше TTL — движок дёргается заново."""
    call_count = 0

    async def fake_generate(db, ticker, news_window):
        nonlocal call_count
        call_count += 1
        return dict(_REPORT_SAMPLE)

    import app.api.service as svc
    monkeypatch.setattr(svc, "async_generate_asset_report", fake_generate)

    # Счётчик вызовов: первые 2 (от первого get_asset_report_service) → 0.0,
    # все последующие (включая asyncio internals) → 400.0 (> TTL 300).
    call_n = [0]

    def mock_monotonic():
        call_n[0] += 1
        return 0.0 if call_n[0] <= 2 else 400.0

    monkeypatch.setattr(svc.time, "monotonic", mock_monotonic)

    import asyncio
    loop = asyncio.new_event_loop()
    try:
        r1 = loop.run_until_complete(svc.get_asset_report_service(None, "XAUUSD"))
        r2 = loop.run_until_complete(svc.get_asset_report_service(None, "XAUUSD"))
    finally:
        loop.close()

    assert call_count == 2, "Cache expired — engine must be called twice"
    assert r1["cached"] is False
    assert r2["cached"] is False


def test_asset_report_cache_not_poisoned_by_error(monkeypatch):
    """Ошибка движка НЕ кэшируется — следующий запрос пробует заново."""
    call_count = 0

    async def fake_generate_that_fails(db, ticker, news_window):
        nonlocal call_count
        call_count += 1
        if call_count == 1:
            raise RuntimeError("LLM connection error")
        return dict(_REPORT_SAMPLE)

    import app.api.service as svc
    monkeypatch.setattr(svc, "async_generate_asset_report", fake_generate_that_fails)
    monkeypatch.setattr(svc.time, "monotonic", lambda: 5000.0)

    import asyncio
    loop = asyncio.new_event_loop()
    try:
        # Первый вызов — исключение, кэш остаётся пустым.
        with pytest.raises(RuntimeError, match="LLM connection error"):
            loop.run_until_complete(svc.get_asset_report_service(None, "XAUUSD"))

        # Второй вызов — не отдаёт «кэшированную ошибку», а пробует заново.
        r2 = loop.run_until_complete(svc.get_asset_report_service(None, "XAUUSD"))
    finally:
        loop.close()

    assert call_count == 2
    assert r2["cached"] is False
    assert r2["ticker"] == "XAUUSD"
