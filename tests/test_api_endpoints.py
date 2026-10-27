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
    with TestClient(app, headers={"X-API-Key": "test-local-key"}) as c:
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


def test_broker_status_reads_shared_heartbeat(client, db_session):
    from datetime import datetime, timezone
    from app.models import BrokerConnectionStatus
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    db_session.add(BrokerConnectionStatus(id=1, connected=True,
                   status_updated_at=now, last_sync_at=now))
    db_session.commit()
    response = client.get("/api/broker/status")
    assert response.status_code == 200
    assert response.json()["connected"] is True
    assert response.json()["stale"] is False
    assert response.json()["status_updated_at"] is not None


@pytest.mark.parametrize("origin,allowed", [
    ("http://127.0.0.1:8010", True),
    ("http://localhost:8010", True),
    ("http://localhost:8001", False),
])
def test_web_cors_matches_launch_port(origin, allowed):
    from app.web_server import app as web_app
    # No lifespan: preflight only, without touching the application's DB.
    c = TestClient(web_app)
    try:
        response = c.options("/api/portfolio", headers={
            "Origin": origin, "Access-Control-Request-Method": "GET",
        })
        assert response.status_code == (200 if allowed else 400)
        assert response.headers.get("access-control-allow-origin") == (origin if allowed else None)
    finally:
        c.close()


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


@pytest.mark.parametrize("ai_available", [True, False])
def test_news_period_data_quality(monkeypatch, client, ai_available):
    import json
    from app import ai_analyzer
    from app.api import service as api_service

    ai_report = {
        "main_reasons": ["Reason 1", "Reason 2", "Reason 3"],
        "positive_factors": [], "negative_factors": [],
        "general_analysis": "Analysis", "sentiment": "NEUTRAL",
    }
    monkeypatch.setattr(
        ai_analyzer, "_call_completion",
        lambda *args, **kwargs: json.dumps(ai_report) if ai_available else None,
    )
    report = ai_analyzer.synthesize_news_period_report([{"title": "Gold news"}])

    async def fake_news(db, asset, hours):
        return {"empty": False, "report": report, "selected_count": 1}

    monkeypatch.setattr(api_service, "get_news_period_service", fake_news)
    response = client.get("/api/news/period?hours=24")
    assert response.status_code == 200
    assert response.json()["report"]["data_quality"] == {
        "full_article": 0, "rss_summary": 0, "headline_only": 1,
    }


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


def test_news_period_endpoint_carries_measured_context_end_to_end(monkeypatch, client, db_session):
    """news.js reads report.cross_asset / report.technical_period / report.factors
    and selected_news[].market_reaction straight off this endpoint's JSON — if the
    real pipeline stopped populating any of them, the UI would silently go blank."""
    import json
    import numpy as np
    import pandas as pd
    from app import ai_analyzer, async_helpers
    from app import news_market_context as market
    from app.models import News, GoldNewsCache

    from app import report_cache
    report_cache.VALUES.clear()  # module-level cache keyed by id(engine) can collide across tests

    now = pd.Timestamp.now(tz="UTC").floor("h")
    idx = pd.date_range(end=now - pd.Timedelta(hours=1), periods=200, freq="h", tz="UTC")
    close = np.arange(200) + 2000.0
    bars = pd.DataFrame({"Open": close - 1, "High": close + 2, "Low": close - 2, "Close": close}, index=idx)
    monkeypatch.setattr(market.yf, "download", lambda *a, **k: bars)
    market._cache.clear()

    async def no_feeds(db):
        return []
    monkeypatch.setattr(async_helpers, "async_fetch_all_feeds", no_feeds)
    monkeypatch.setattr(async_helpers.settings, "NEWS_FULLTEXT_ENABLED", False)

    reply = {"main_reasons": ["a", "b", "c"], "positive_factors": [], "negative_factors": [],
             "general_analysis": "Нейтрально.", "sentiment": "NEUTRAL",
             "factors": [{"text": "Фактор риска", "news_ids": [], "polarity": "neutral"}]}
    monkeypatch.setattr(ai_analyzer, "_call_completion", lambda *a, **k: json.dumps(reply))

    n = News(title="Gold headline", link="https://reuters.com/a",
              published_at=bars.index[-2].tz_convert(None))
    db_session.add(n)
    db_session.flush()
    db_session.add(GoldNewsCache(news_id=n.id, relevant_to_gold=True, severity="HIGH",
                                   translated_title="Новость золота"))
    db_session.commit()

    r = client.get("/api/news/period?hours=24")
    assert r.status_code == 200
    report = r.json()["report"]
    assert report["cross_asset"]["DXY"]["status"] in {"ok", "unavailable"}
    assert report["technical_period"]["status"] == "ok"
    assert report["factors"] == []  # ungrounded (no news_ids) factor was dropped server-side
    selected = r.json()["selected_news"]
    assert selected[0]["market_reaction"]["status"] == "ok"
    market._cache.clear()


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


@pytest.mark.parametrize("field", ["entry_price", "exit_price", "stop_loss", "take_profit"])
@pytest.mark.parametrize("value", [0, -1])
def test_trade_create_rejects_nonpositive_prices(client, db_session, field, value):
    from app.models import Trade
    payload = {"asset": "XAUUSD", "direction": "BUY", "entry_price": 2000,
               "confirmed": True, field: value}
    response = client.post("/api/trades", json=payload)
    assert response.status_code == 422
    assert db_session.query(Trade).count() == 0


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


def test_trade_create_closed_buy_auto_pct(client, db_session):
    """Закрытая сделка через POST /api/trades: journal_engine сам считает result_pct."""
    payload = {
        "asset": "XAUUSD",
        "direction": "BUY",
        "entry_price": 2500.0,
        "exit_price": 2548.0,
        "status": "CLOSED",
        "confirmed": True,
    }
    r = client.post("/api/trades", json=payload)
    assert r.status_code == 200
    body = r.json()
    assert body["status"] == "created"
    t = body["trade"]
    assert t["status"] == "CLOSED"
    assert t["closed_at"] is not None
    # (2548 - 2500) / 2500 * 100 = 1.92
    assert abs(t["result_pct"] - 1.92) < 1e-4
    # result_amount не передавали — остаётся пустым, но % посчитан.
    assert t["result_amount"] is None


def test_trade_create_closed_sell_with_amount(client, db_session):
    """SELL-закрытие + явный result_amount/is_profit: всё попадает в запись."""
    payload = {
        "asset": "XAUUSD",
        "direction": "SELL",
        "entry_price": 2500.0,
        "exit_price": 2480.0,
        "status": "CLOSED",
        "result_amount": 96.0,
        "is_profit": True,
        "confirmed": True,
    }
    r = client.post("/api/trades", json=payload)
    assert r.status_code == 200
    body = r.json()
    t = body["trade"]
    assert t["status"] == "CLOSED"
    # (2500 - 2480) / 2500 * 100 = 0.80
    assert abs(t["result_pct"] - 0.80) < 1e-4
    assert t["result_amount"] == 96.0
    assert t["is_profit"] is True


def test_trade_create_closed_loss_negative_amount(client, db_session):
    """Убыточная закрытая сделка: отрицательный result_amount + is_profit=False."""
    payload = {
        "asset": "XAUUSD",
        "direction": "BUY",
        "entry_price": 2500.0,
        "exit_price": 2460.0,
        "status": "CLOSED",
        "result_amount": -120.0,
        "is_profit": False,
        "confirmed": True,
    }
    r = client.post("/api/trades", json=payload)
    assert r.status_code == 200
    t = r.json()["trade"]
    assert t["status"] == "CLOSED"
    # (2460 - 2500) / 2500 * 100 = -1.60
    assert abs(t["result_pct"] - (-1.60)) < 1e-4
    assert t["result_amount"] == -120.0
    assert t["is_profit"] is False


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

    now = [0.0]
    monkeypatch.setattr(svc.time, "monotonic", lambda: now[0])

    import asyncio
    loop = asyncio.new_event_loop()
    try:
        r1 = loop.run_until_complete(svc.get_asset_report_service(None, "XAUUSD"))
        now[0] = 400.0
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


# ---------------------------------------------------------------------------
# GET /api/calendar/today
# ---------------------------------------------------------------------------


def test_calendar_today_shape(monkeypatch, client):
    async def fake_calendar(db, min_importance):
        assert min_importance == "high"
        return {
            "tz_label": "GMT+5",
            "events": [
                {
                    "time": "15:30",
                    "currency": "USD",
                    "event": "Non-Farm Payrolls",
                    "importance": "High",
                    "impact": "Рост доллара давит на золото.",
                }
            ],
        }

    from app.api import service as api_service
    monkeypatch.setattr(api_service, "get_calendar_service", fake_calendar)

    r = client.get("/api/calendar/today?min_importance=high")
    assert r.status_code == 200
    body = r.json()
    assert body["tz_label"] == "GMT+5"
    assert body["events"][0]["currency"] == "USD"
    assert body["events"][0]["importance"] == "High"
    assert "золото" in body["events"][0]["impact"]


def test_calendar_today_importance_pattern(client):
    # Валидация query-параметра: только medium/high.
    r = client.get("/api/calendar/today?min_importance=low")
    assert r.status_code == 422


# ---------------------------------------------------------------------------
# GET /api/trades/open
# ---------------------------------------------------------------------------


def test_trades_open_shape(monkeypatch, client):
    def fake_open(db, asset):
        return {
            "count": 1,
            "trades": [
                {
                    "id": 7,
                    "asset": "XAUUSD",
                    "direction": "BUY",
                    "entry_price": 2500.0,
                    "exit_price": None,
                    "stop_loss": 2490.0,
                    "take_profit": 2520.0,
                    "opened_at": "2026-08-06T09:00:00",
                    "closed_at": None,
                    "result_pct": None,
                    "result_amount": None,
                    "is_profit": None,
                    "lot_size": 0.1,
                    "strategy_tag": "scalp",
                    "notes": None,
                    "reason": None,
                    "status": "OPEN",
                }
            ],
        }

    from app.api import service as api_service
    monkeypatch.setattr(api_service, "get_open_trades_service", fake_open)

    r = client.get("/api/trades/open?asset=XAUUSD")
    assert r.status_code == 200
    body = r.json()
    assert body["count"] == 1
    assert body["trades"][0]["status"] == "OPEN"
    assert body["trades"][0]["entry_price"] == 2500.0


# ---------------------------------------------------------------------------
# POST /api/trades/{trade_id}/close  (реальная БД, без AI)
# ---------------------------------------------------------------------------


def _open_trade(client, entry, direction="BUY"):
    r = client.post(
        "/api/trades",
        json={
            "asset": "XAUUSD",
            "direction": direction,
            "entry_price": entry,
            "stop_loss": 2490.0,
            "take_profit": 2520.0,
            "lot_size": 0.1,
            "strategy_tag": "scalp",
            "confirmed": True,
        },
    )
    assert r.status_code == 200
    return r.json()["trade"]["id"]


def test_trades_close_computes_result_pct(client, db_session):
    trade_id = _open_trade(client, 2500.0, direction="BUY")

    r = client.post(f"/api/trades/{trade_id}/close", json={"exit_price": 2550.0})
    assert r.status_code == 200
    body = r.json()
    assert body["status"] == "closed"
    assert body["trade"]["status"] == "CLOSED"
    # (2550 - 2500) / 2500 * 100
    assert body["trade"]["result_pct"] == 2.0

    # В БД сделка действительно закрыта.
    from app.journal_engine import get_recent_trades
    trade = get_recent_trades(db_session, limit=1)[0]
    assert trade.status == "CLOSED"
    assert trade.result_pct == 2.0


def test_trades_close_sell_direction_sign(client, db_session):
    trade_id = _open_trade(client, 2500.0, direction="SELL")

    r = client.post(f"/api/trades/{trade_id}/close", json={"exit_price": 2450.0})
    assert r.status_code == 200
    body = r.json()
    # SELL: (2500 - 2450) / 2500 * 100 = +2.0 — закрытие в прибыль.
    assert body["trade"]["result_pct"] == 2.0


def test_trades_close_not_found_404(client):
    r = client.post("/api/trades/9999/close", json={"exit_price": 2550.0})
    assert r.status_code == 404
    assert "не найдена" in r.json()["detail"].lower()


def test_trades_close_already_closed_404(client):
    trade_id = _open_trade(client, 2500.0)
    client.post(f"/api/trades/{trade_id}/close", json={"exit_price": 2550.0})

    # Повторное закрытие той же сделки — 404.
    r = client.post(f"/api/trades/{trade_id}/close", json={"exit_price": 2560.0})
    assert r.status_code == 404


def test_trades_close_notes_and_amount(client, db_session):
    trade_id = _open_trade(client, 2500.0)

    r = client.post(
        f"/api/trades/{trade_id}/close",
        json={"exit_price": 2550.0, "notes": "Пробой вверх", "result_amount": 50.0},
    )
    assert r.status_code == 200
    body = r.json()
    assert body["trade"]["notes"] == "Пробой вверх"
    assert body["trade"]["result_amount"] == 50.0


def test_trades_close_exit_price_zero_422(client):
    trade_id = _open_trade(client, 2500.0)
    r = client.post(f"/api/trades/{trade_id}/close", json={"exit_price": 0})
    assert r.status_code == 422


def test_trades_close_exit_price_negative_422(client):
    trade_id = _open_trade(client, 2500.0)
    r = client.post(f"/api/trades/{trade_id}/close", json={"exit_price": -100})
    assert r.status_code == 422


def test_trades_close_exit_price_non_numeric_422(client):
    trade_id = _open_trade(client, 2500.0)
    r = client.post(f"/api/trades/{trade_id}/close", json={"exit_price": "abc"})
    assert r.status_code == 422


def test_trades_close_exit_price_required_422(client):
    # Поле exit_price обязательное — без него 422.
    trade_id = _open_trade(client, 2500.0)
    r = client.post(f"/api/trades/{trade_id}/close", json={"notes": "без цены"})
    assert r.status_code == 422


# ---------------------------------------------------------------------------
# DELETE /api/trades/{trade_id}  (реальная БД, без AI)
# ---------------------------------------------------------------------------


def test_trades_delete_removes_row(client, db_session):
    """204 + сделка реально исчезает из журнала."""
    trade_id = _open_trade(client, 2500.0)
    from app.journal_engine import get_trades_count
    assert get_trades_count(db_session) == 1

    r = client.delete(f"/api/trades/{trade_id}")
    assert r.status_code == 204

    db_session.expire_all()
    assert get_trades_count(db_session) == 0


def test_trades_delete_not_found_404(client):
    r = client.delete("/api/trades/9999")
    assert r.status_code == 404
    assert "не найдена" in r.json()["detail"].lower()


def test_trades_delete_detaches_screenshot(client, db_session):
    """Удаление сделки отвязывает ScreenshotAnalysis (FK ondelete=SET NULL),
    но саму запись скриншота НЕ удаляет — мёртвых ссылок не остаётся."""
    from app.models import ScreenshotAnalysis

    trade_id = _open_trade(client, 2500.0)
    shot = ScreenshotAnalysis(
        asset="XAUUSD",
        image_path="/tmp/shot.png",
        raw_analysis_json="{}",
        source="trade_journal",
        trade_id=trade_id,
    )
    db_session.add(shot)
    db_session.commit()
    shot_id = shot.id

    r = client.delete(f"/api/trades/{trade_id}")
    assert r.status_code == 204

    db_session.expire_all()
    from app.models import Trade
    assert db_session.query(Trade).filter(Trade.id == trade_id).first() is None
    kept = db_session.query(ScreenshotAnalysis).filter(ScreenshotAnalysis.id == shot_id).first()
    assert kept is not None
    assert kept.trade_id is None


# ---------------------------------------------------------------------------
# GET /api/similar-situations
# ---------------------------------------------------------------------------


def test_similar_situations_shape(monkeypatch, client):
    async def fake_similar(db, asset, description):
        return {
            "status": "ok",
            "count": 1,
            "min_required": 5,
            "situations": [
                {
                    "date": "2026-07-01",
                    "direction": "BUY",
                    "outcome": "Прибыль",
                    "result_pct": 1.2,
                    "is_profit": True,
                    "was_correct": True,
                    "notes": "Пробой сопротивления",
                    "summary": "Импульс после консолидации",
                    "similarity_reason": "Похожая консолидация",
                    "has_screenshot": False,
                }
            ],
        }

    from app.api import service as api_service
    monkeypatch.setattr(api_service, "get_similar_situations_service", fake_similar)

    r = client.get("/api/similar-situations?asset=XAUUSD&description=пробой")
    assert r.status_code == 200
    body = r.json()
    assert body["status"] == "ok"
    assert body["count"] == 1
    assert body["situations"][0]["direction"] == "BUY"


def test_similar_situations_strips_screenshot_path(monkeypatch, client):
    """Серверный путь к скриншоту (приватный ключ _screenshot_path) не должен
    утекать в HTTP-ответ — роут вырезает его перед сериализацией."""
    async def fake_similar(db, asset, description):
        return {
            "status": "ok",
            "count": 1,
            "min_required": 5,
            "situations": [
                {
                    "date": "2026-07-01",
                    "direction": "BUY",
                    "outcome": "Прибыль",
                    "result_pct": 1.2,
                    "is_profit": True,
                    "was_correct": True,
                    "notes": "Пробой сопротивления",
                    "summary": "Импульс после консолидации",
                    "similarity_reason": "Похожая консолидация",
                    "has_screenshot": True,
                    "_screenshot_path": "C:\\data\\screenshots\\s_1.png",
                }
            ],
        }

    from app.api import service as api_service
    monkeypatch.setattr(api_service, "get_similar_situations_service", fake_similar)

    r = client.get("/api/similar-situations?asset=XAUUSD&description=пробой")
    assert r.status_code == 200
    body = r.json()
    situation = body["situations"][0]
    assert situation["has_screenshot"] is True
    assert "_screenshot_path" not in situation
    assert "screenshot_path" not in situation
    assert "C:\\data\\screenshots" not in r.text


def test_similar_situations_need_description(monkeypatch, client):
    async def fake_similar(db, asset, description):
        return {"status": "need_description", "message": "Опишите ситуацию словами."}

    from app.api import service as api_service
    monkeypatch.setattr(api_service, "get_similar_situations_service", fake_similar)

    r = client.get("/api/similar-situations")
    assert r.status_code == 200
    assert r.json()["status"] == "need_description"


def test_similar_situations_ai_error_when_ai_down(monkeypatch, db_session):
    """OpenRouter 402/429: описание дано, но AI вернул None (quota/сеть).

    Раньше это превращалось в need_description — «опишите ситуацию», хотя
    пользователь её уже описал. Теперь — честный ai_error.
    """
    import asyncio

    import app.api.service as svc

    monkeypatch.setattr(svc, "extract_pattern_signature", lambda payload: None)

    resp = asyncio.run(
        svc.get_similar_situations_service(
            db_session, asset="XAUUSD", description="золото пробило сопротивление 2450"
        )
    )
    assert resp["status"] == "ai_error"
    assert "OpenRouter" in resp["message"]

    # Без описания и без сохранённого анализа — по-прежнему need_description.
    resp2 = asyncio.run(
        svc.get_similar_situations_service(db_session, asset="XAUUSD", description="")
    )
    assert resp2["status"] == "need_description"


def test_similar_situations_ai_error_route(monkeypatch, client):
    """ai_error проходит через роут и схему без искажения."""

    async def fake_similar(db, asset, description):
        return {"status": "ai_error", "message": "AI-сервис сейчас недоступен."}

    from app.api import service as api_service
    monkeypatch.setattr(api_service, "get_similar_situations_service", fake_similar)

    r = client.get("/api/similar-situations?asset=XAUUSD&description=пробой")
    assert r.status_code == 200
    body = r.json()
    assert body["status"] == "ai_error"
    assert "AI-сервис" in body["message"]


def test_similar_situations_insufficient_history_route(monkeypatch, client):
    async def fake_similar(db, asset, description):
        return {
            "status": "insufficient_history",
            "count": 2,
            "min_required": 5,
            "message": "Пока недостаточно данных в истории.",
        }

    from app.api import service as api_service
    monkeypatch.setattr(api_service, "get_similar_situations_service", fake_similar)

    r = client.get("/api/similar-situations?asset=XAUUSD&description=пробой")
    assert r.status_code == 200
    assert r.json()["status"] == "insufficient_history"
    assert r.json()["count"] == 2


# ---------------------------------------------------------------------------
# Screenshots: POST /api/screenshots/analyze, gallery, trade attach
# ---------------------------------------------------------------------------


def _png_bytes() -> bytes:
    # Exercise actual decoding, not a forged magic header.
    from io import BytesIO
    from PIL import Image
    buffer = BytesIO()
    Image.new("RGB", (2, 2)).save(buffer, format="PNG")
    return buffer.getvalue()


def test_screenshots_analyze_ok(monkeypatch, client, db_session):
    """POST /api/screenshots/analyze: ok → analysis отдаётся, запись сохранена."""
    from app.api import service as api_service

    async def fake_analyze(db, image_bytes, mime_type="image/jpeg"):
        return {"status": "ok", "analysis": {"trend": "Up", "risk": "Low"}}

    monkeypatch.setattr(api_service, "analyze_screenshot_service", fake_analyze)

    r = client.post(
        "/api/screenshots/analyze",
        files={"image": ("chart.png", _png_bytes(), "image/png")},
    )
    assert r.status_code == 200
    body = r.json()
    assert body["status"] == "ok"
    assert body["analysis"]["trend"] == "Up"


def test_screenshots_analyze_rejects_non_image(client):
    """422 для файла, который не похож на изображение (content-type + magic)."""
    r = client.post(
        "/api/screenshots/analyze",
        files={"image": ("readme.txt", b"hello", "text/plain")},
    )
    assert r.status_code == 422
    assert "изображени" in r.json()["detail"]


def test_screenshots_analyze_rejects_too_large(client):
    """422 для файла больше 8 MB — до того, как он уйдёт в AI."""
    big = _png_bytes() + b"\x00" * (8 * 1024 * 1024 + 1)
    r = client.post(
        "/api/screenshots/analyze",
        files={"image": ("big.png", big, "image/png")},
    )
    assert r.status_code == 422
    assert "слишком большой" in r.json()["detail"]


def test_screenshots_list_no_path_leak(monkeypatch, client, db_session):
    """Галерея не отдаёт image_path наружу; raw_analysis парсится в dict."""
    from app.api import service as api_service

    def fake_list(db, limit=20):
        return {
            "count": 1,
            "items": [
                {
                    "id": 7,
                    "created_at": None,
                    "source": "analyze_screenshot",
                    "trade_id": None,
                    "raw_analysis": {"trend": "Up"},
                    "pattern_summary": "Импульс вверх",
                }
            ],
        }

    monkeypatch.setattr(api_service, "list_screenshots_service", fake_list)

    r = client.get("/api/screenshots?limit=20")
    assert r.status_code == 200
    body = r.json()
    assert body["count"] == 1
    item = body["items"][0]
    assert item["raw_analysis"]["trend"] == "Up"
    assert "image_path" not in item
    assert "screenshot" not in item


def test_screenshots_image_404_unknown(db_session, client):
    """GET /api/screenshots/{id}/image — 404 для несуществующей записи."""
    r = client.get("/api/screenshots/999999/image")
    assert r.status_code == 404


def test_screenshots_image_path_traversal_blocked(db_session, client):
    """Путь вне SCREENSHOTS_DIR не отдаётся — реальный сервис отклоняет его.

    Пишем в БД запись с абсолютным путём за пределами директории скриншотов
    (неподконтрольный путь из «внешнего» источника) и проверяем, что роут
    отвечает 404, а не отдаёт файл.
    """
    from pathlib import Path

    from app.models import ScreenshotAnalysis

    record = ScreenshotAnalysis(
        image_path=str(Path("C:/Windows/system32/notepad.exe")),
        raw_analysis_json='{"trend": "Up"}',
        source="analyze_screenshot",
    )
    db_session.add(record)
    db_session.commit()

    r = client.get(f"/api/screenshots/{record.id}/image")
    assert r.status_code == 404


def test_screenshots_image_roundtrip_serves_real_file(db_session, client, tmp_path, monkeypatch):
    """Реальный файл на диске отдаётся через GET /api/screenshots/{id}/image.

    Регрессионный тест на off-by-one в service.py: читатель (app/api/service.py)
    и писатель (app/file_storage.py) должны резолвить корень проекта одинаково.
    Раньше читатель искал файл в <root>/app/data/screenshots, писатель клал в
    <root>/data/screenshots → is_file() всегда False → 404 → сломанные превью.
    """
    from pathlib import Path

    from app.config import settings
    from app.file_storage import save_screenshot_file
    from app.models import ScreenshotAnalysis

    monkeypatch.setattr(settings, "SCREENSHOTS_DIR", str(tmp_path))

    png = _png_bytes()
    image_path = save_screenshot_file(png, "image/png")
    record = ScreenshotAnalysis(
        image_path=image_path,
        raw_analysis_json='{"trend": "Up"}',
        source="analyze_screenshot",
    )
    db_session.add(record)
    db_session.commit()

    r = client.get(f"/api/screenshots/{record.id}/image")
    assert r.status_code == 200
    assert r.headers["content-type"].startswith("image/png")
    assert r.content == png


def test_screenshots_delete_ok(db_session, client, tmp_path, monkeypatch):
    """DELETE /api/screenshots/{id}: 204, файл с диска удалён, запись из БД убрана."""
    from pathlib import Path

    from app.config import settings
    from app.file_storage import save_screenshot_file
    from app.models import ScreenshotAnalysis

    monkeypatch.setattr(settings, "SCREENSHOTS_DIR", str(tmp_path))

    image_path = save_screenshot_file(_png_bytes(), "image/png")
    file_on_disk = tmp_path / Path(image_path).name
    assert file_on_disk.exists()
    record = ScreenshotAnalysis(
        image_path=image_path,
        raw_analysis_json='{"trend": "Up"}',
        source="analyze_screenshot",
    )
    db_session.add(record)
    db_session.commit()
    shot_id = record.id

    r = client.delete(f"/api/screenshots/{shot_id}")
    assert r.status_code == 204
    assert not file_on_disk.exists()
    db_session.expire_all()
    assert (
        db_session.query(ScreenshotAnalysis)
        .filter(ScreenshotAnalysis.id == shot_id)
        .first()
        is None
    )


def test_screenshots_delete_404_unknown(client):
    """DELETE /api/screenshots/{id} — 404 для несуществующей записи."""
    r = client.delete("/api/screenshots/999999")
    assert r.status_code == 404


def test_screenshots_delete_does_not_touch_trade(db_session, client, tmp_path, monkeypatch):
    """Удаление скриншота не затрагивает связанную сделку (trade_id)."""
    from pathlib import Path

    from app.config import settings
    from app.file_storage import save_screenshot_file
    from app.models import ScreenshotAnalysis, Trade

    monkeypatch.setattr(settings, "SCREENSHOTS_DIR", str(tmp_path))

    trade_id = _open_trade(client, 2500.0)
    image_path = save_screenshot_file(_png_bytes(), "image/png")
    shot = ScreenshotAnalysis(
        asset="XAUUSD",
        image_path=image_path,
        raw_analysis_json="{}",
        source="trade_journal",
        trade_id=trade_id,
    )
    db_session.add(shot)
    db_session.commit()
    shot_id = shot.id

    r = client.delete(f"/api/screenshots/{shot_id}")
    assert r.status_code == 204

    db_session.expire_all()
    assert (
        db_session.query(ScreenshotAnalysis)
        .filter(ScreenshotAnalysis.id == shot_id)
        .first()
        is None
    )
    assert db_session.query(Trade).filter(Trade.id == trade_id).first() is not None


def test_similar_situations_post_with_image(monkeypatch, client):
    """POST /api/similar-situations: multipart image → ok, путь вырезан."""
    from app.api import service as api_service

    async def fake_similar(db, asset, description, image_bytes=None):
        assert image_bytes is not None
        return {
            "status": "ok",
            "count": 1,
            "min_required": 5,
            "situations": [
                {
                    "date": "2026-07-01",
                    "direction": "BUY",
                    "outcome": "Прибыль",
                    "result_pct": 1.2,
                    "is_profit": True,
                    "was_correct": True,
                    "notes": "Пробой",
                    "summary": "Импульс",
                    "similarity_reason": "Похожа",
                    "has_screenshot": True,
                    "_screenshot_path": "C:\\data\\screenshots\\s.png",
                }
            ],
        }

    monkeypatch.setattr(api_service, "get_similar_situations_service", fake_similar)

    r = client.post(
        "/api/similar-situations",
        data={"description": "пробой"},
        files={"image": ("chart.png", _png_bytes(), "image/png")},
    )
    assert r.status_code == 200
    body = r.json()
    assert body["status"] == "ok"
    assert "_screenshot_path" not in body["situations"][0]


def test_trade_screenshot_attach_ok(monkeypatch, client):
    """POST /api/trades/{id}/screenshot: ok → screenshot_id, path не уходит."""
    from app.api import service as api_service

    async def fake_attach(db, trade_id, image_bytes, mime_type="image/jpeg"):
        return {"status": "ok", "trade_id": 5, "screenshot_id": 12}

    monkeypatch.setattr(api_service, "attach_trade_screenshot_service", fake_attach)

    r = client.post(
        "/api/trades/5/screenshot",
        files={"image": ("chart.png", _png_bytes(), "image/png")},
    )
    assert r.status_code == 200
    body = r.json()
    assert body["status"] == "ok"
    assert body["trade_id"] == 5
    assert body["screenshot_id"] == 12
    assert "image_path" not in body


# ---------------------------------------------------------------------------
# GET /api/trades/pnl-calendar  (дневной P&L — календарь на дашборде)
# ---------------------------------------------------------------------------


def _close_trade_with_date(client, db_session, entry, exit_price, amount, closed_date, direction="BUY"):
    """Открыть и закрыть сделку, затем зафиксировать closed_at в нужную дату."""
    from datetime import datetime
    from app.models import Trade

    trade_id = _open_trade(client, entry, direction=direction)
    r = client.post(
        f"/api/trades/{trade_id}/close",
        json={"exit_price": exit_price, "result_amount": amount, "is_profit": amount > 0},
    )
    assert r.status_code == 200

    # Закрытие ставит closed_at=now(); перебиваем дату для детерминированного теста.
    trade = db_session.query(Trade).filter(Trade.id == trade_id).first()
    trade.closed_at = datetime.strptime(closed_date, "%Y-%m-%d")
    db_session.commit()
    return trade_id


def test_pnl_calendar_groups_by_day(client, db_session):
    """Закрытые сделки группируются по дате closed_at внутри месяца."""
    _close_trade_with_date(client, db_session, 2500.0, 2550.0, 50.0, "2026-08-03")
    _close_trade_with_date(client, db_session, 2500.0, 2400.0, -30.0, "2026-08-03")
    _close_trade_with_date(client, db_session, 2600.0, 2650.0, 25.0, "2026-08-07")

    r = client.get("/api/trades/pnl-calendar?asset=XAUUSD&month=2026-08")
    assert r.status_code == 200
    body = r.json()
    assert body["asset"] == "XAUUSD"
    assert body["month"] == "2026-08"
    assert [d["date"] for d in body["days"]] == ["2026-08-03", "2026-08-07"]

    d3 = body["days"][0]
    assert d3["trades_count"] == 2
    assert d3["pnl_amount"] == 20.0          # 50 + (-30)
    assert d3["win_rate_pct"] == 50.0         # 1 из 2
    d7 = body["days"][1]
    assert d7["trades_count"] == 1
    assert d7["pnl_amount"] == 25.0
    assert d7["win_rate_pct"] == 100.0


def test_pnl_calendar_empty_month_and_other_asset(client, db_session):
    """Пустой месяц → пустой список дней; чужие активы не попадают."""
    _close_trade_with_date(client, db_session, 2500.0, 2550.0, 50.0, "2026-08-03")

    r = client.get("/api/trades/pnl-calendar?asset=XAUUSD&month=2026-09")
    assert r.status_code == 200
    assert r.json()["days"] == []

    # Чужая валюта/тикер — 404 (неизвестный актив).
    r = client.get("/api/trades/pnl-calendar?asset=ZZZTOP&month=2026-08")
    assert r.status_code == 404


def test_pnl_calendar_bad_month_422(client):
    r = client.get("/api/trades/pnl-calendar?asset=XAUUSD&month=2026-13")
    assert r.status_code == 422
    r = client.get("/api/trades/pnl-calendar?asset=XAUUSD&month=august")
    assert r.status_code == 422


def test_screenshot_rejects_forged_mime(client):
    response = client.post("/api/screenshots/analyze", files={"image": ("fake.png", b"not an image", "image/png")})
    assert response.status_code == 422


def test_period_news_rejects_non_gold(client):
    response = client.get("/api/news/period?asset=EURUSD")
    assert response.status_code == 422
    assert "XAUUSD" in response.json()["detail"]


def test_trade_creation_idempotency(client, db_session):
    from app.models import Trade
    payload = {"asset": "XAUUSD", "direction": "BUY", "entry_price": 2500, "confirmed": True}
    headers = {"Idempotency-Key": "trade-retry-1"}
    first = client.post("/api/trades", json=payload, headers=headers)
    second = client.post("/api/trades", json=payload, headers=headers)
    assert first.status_code == second.status_code == 200
    assert first.json() == second.json()
    assert db_session.query(Trade).count() == 1
    conflict = client.post("/api/trades", json={**payload, "entry_price": 2501}, headers=headers)
    assert conflict.status_code == 409


def test_balance_creation_idempotency(client, db_session):
    from app.models import BalanceTransaction
    payload = {"asset": "XAUUSD", "tx_type": "DEPOSIT", "amount": 100}
    headers = {"Idempotency-Key": "balance-retry-1"}
    first = client.post("/api/portfolio/balance", json=payload, headers=headers)
    second = client.post("/api/portfolio/balance", json=payload, headers=headers)
    assert first.status_code == second.status_code == 200
    assert first.json() == second.json()
    assert db_session.query(BalanceTransaction).count() == 1
