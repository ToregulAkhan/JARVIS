"""
Smoke test for build_morning_briefing() — the scheduled background-job
path (app/background_jobs.py -> app.morning_briefing) that reaches
get_technical_summary() -> _download_close() -> _download_ohlc(). Every
sub-step is already wrapped in its own try/except inside
build_morning_briefing, so a crash deep in the technical-analysis chain
degrades to technical=None rather than propagating — this test proves
that degradation path actually works end-to-end, network-free.
"""
from __future__ import annotations

from unittest.mock import MagicMock

import app.morning_briefing as mb


def test_build_morning_briefing_runs_without_crashing_when_technical_summary_fails(monkeypatch):
    monkeypatch.setattr(mb, "get_technical_summary", lambda asset: (_ for _ in ()).throw(RuntimeError("boom")))
    monkeypatch.setattr(mb, "get_today_events", lambda: [])
    monkeypatch.setattr(mb, "get_session_summary", lambda ticker, session: {"error": True})
    monkeypatch.setattr(mb, "get_sentiment_summary", lambda db, ticker: None)
    monkeypatch.setattr(mb, "filter_news_for_asset", lambda db, ticker, limit=8: [])
    monkeypatch.setattr(mb, "synthesize_asset_report", lambda ticker, news, technical: None)

    briefing = mb.build_morning_briefing(db=MagicMock(), asset="XAUUSD")

    assert briefing["asset"] == "XAUUSD"
    assert briefing["technical"] is None
    text = mb.format_briefing_for_telegram(briefing)
    assert "JARVIS" in text


def test_build_morning_briefing_runs_with_a_working_technical_summary(monkeypatch):
    monkeypatch.setattr(mb, "get_technical_summary", lambda asset: {
        "last_price": 2410.5, "change_pct": 0.3, "rsi_daily": 55.0,
        "rsi_status": "Neutral", "sma20": 2400.0, "sma50": 2390.0, "trend": "Up",
    })
    monkeypatch.setattr(mb, "get_today_events", lambda: [])
    monkeypatch.setattr(mb, "get_session_summary", lambda ticker, session: {"error": True})
    monkeypatch.setattr(mb, "get_sentiment_summary", lambda db, ticker: None)
    monkeypatch.setattr(mb, "filter_news_for_asset", lambda db, ticker, limit=8: [])
    monkeypatch.setattr(mb, "synthesize_asset_report", lambda ticker, news, technical: None)

    briefing = mb.build_morning_briefing(db=MagicMock(), asset="XAUUSD")

    assert briefing["technical"]["last_price"] == 2410.5
    text = mb.format_briefing_for_telegram(briefing)
    assert "Price:" in text
