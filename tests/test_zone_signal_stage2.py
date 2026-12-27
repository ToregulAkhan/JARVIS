"""
Unit tests for Stage 2: XAUUSD Zone-to-Zone Signal Scanner, News Guard,
Matplotlib Chart Renderer, Alembic migration 0007, and Telegram Inline Button
(«Вошёл в сделку»).

Strictly offline, deterministic, and isolated from trading_ai.db and .env.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pandas as pd
import pytest
from sqlalchemy import create_engine, inspect
from sqlalchemy.orm import sessionmaker

import app.zone_signal_engine as zse
from app.backtest.config import ExecutionConfig, StrategyConfig
from app.backtest.strategy import SignalCandidate, Zone
from app.bot.bot import handle_zone_signal_callback
from app.config import settings
from app.migrate import check_database, upgrade_database
from app.models import Base, News, Trade, ZoneSignal
from app.zone_chart import render_zone_signal_chart
from app.zone_news_guard import (
    ALMATY_TZ,
    check_news_blackout,
    check_sudden_rss_risk,
    compute_pre_ny_almaty_time,
    format_news_guard_briefing,
    is_high_impact_usd_blackout_event,
)


# ---------------------------------------------------------------------------
# Fixtures: isolated in-memory SQLite DB upgraded via Alembic migrations
# ---------------------------------------------------------------------------


@pytest.fixture
def temp_db():
    engine = create_engine("sqlite:///:memory:")
    upgrade_database(engine)
    check_database(engine)
    SessionLocal = sessionmaker(bind=engine)
    session = SessionLocal()
    try:
        yield session
    finally:
        session.close()
        engine.dispose()


def _make_work_df(n: int = 60, start: str = "2025-02-04 08:00:00") -> pd.DataFrame:
    idx = pd.date_range(start=start, periods=n, freq="15min", tz="UTC")
    rows = []
    price = 2610.0
    for i in range(n - 1):
        o = price
        c = price + (0.6 if i % 2 == 0 else -0.4)
        rows.append((o, max(o, c) + 1.2, min(o, c) - 1.2, c))
        price = c
    # Final candle: clean bullish pin-bar at 2600-2606 zone
    rows.append((2608.0, 2610.0, 2600.5, 2609.0))
    return pd.DataFrame(
        {
            "Open": [r[0] for r in rows],
            "High": [r[1] for r in rows],
            "Low": [r[2] for r in rows],
            "Close": [r[3] for r in rows],
            "Volume": [100.0] * n,
        },
        index=idx,
    )


def _sample_candidate(ts: pd.Timestamp | None = None) -> SignalCandidate:
    ez = Zone(2600.0, 2606.0, 2603.0, "4H", ("4H", "1H"), "support", "сильная", 1, True, ("Bullish OB", "EMA50"))
    tz = Zone(2640.0, 2646.0, 2643.0, "Daily", ("Daily",), "resistance", "сильная", 2, True, ())
    return SignalCandidate(
        timestamp=ts or pd.Timestamp("2025-02-04 22:45:00", tz="UTC"),
        direction="BUY",
        entry_price=2609.0,
        stop_loss=2598.5,
        take_profit=2639.4,
        rr=2.895,
        atr=3.5,
        lot_size=0.09,
        risk_usd=94.5,
        htf_bias="bullish",
        htf_structures={"4H": "Bullish Trend", "1H": "Bullish Trend"},
        premium_discount_pct=0.28,
        entry_zone=ez,
        target_zone=tz,
        trigger_type="pinbar",
        zone_touch_number=1,
        mode="intraday",
        reason_summary="intraday/pinbar: HTF=bullish, P/D=28.0%, RR=1:2.90",
    )


# ---------------------------------------------------------------------------
# 1. Migration 0007 creates zone_signals with unique dedup constraint
# ---------------------------------------------------------------------------


def test_migration_0007_creates_zone_signals_table():
    engine = create_engine("sqlite:///:memory:")
    upgrade_database(engine)
    check_database(engine)
    inspector = inspect(engine)
    assert "zone_signals" in inspector.get_table_names()
    cols = {c["name"] for c in inspector.get_columns("zone_signals")}
    for expected in ("bar_timestamp", "entry_price", "stop_loss", "take_profit", "rr", "lot_size", "trade_id"):
        assert expected in cols
    engine.dispose()


# ---------------------------------------------------------------------------
# 2. News Guard (Blackout ±30m, Auto-DST NY->Almaty, Briefings, RSS Shock)
# ---------------------------------------------------------------------------


def test_news_guard_auto_dst_pre_ny_almaty_conversion():
    # Winter (EST, UTC-5): 07:30 NY == 12:30 UTC == 17:30 Asia/Almaty (UTC+5)
    winter_utc = datetime(2026, 1, 15, 10, 0, tzinfo=timezone.utc)
    pre_ny_winter = compute_pre_ny_almaty_time(winter_utc)
    assert pre_ny_winter.tzinfo == ALMATY_TZ
    assert (pre_ny_winter.hour, pre_ny_winter.minute) == (17, 30)

    # Summer (EDT, UTC-4): 07:30 NY == 11:30 UTC == 16:30 Asia/Almaty (UTC+5)
    summer_utc = datetime(2026, 7, 15, 10, 0, tzinfo=timezone.utc)
    pre_ny_summer = compute_pre_ny_almaty_time(summer_utc)
    assert (pre_ny_summer.hour, pre_ny_summer.minute) == (16, 30)


def test_news_guard_blackout_blocks_within_30_minutes_of_high_impact_usd():
    cpi_time = datetime(2026, 3, 12, 12, 30, tzinfo=timezone.utc)
    events = [
        {"currency": "USD", "importance": "High", "event": "CPI m/m", "time_utc": cpi_time, "forecast": "0.3%", "previous": "0.2%"},
        {"currency": "EUR", "importance": "High", "event": "CPI m/m", "time_utc": datetime(2026, 3, 12, 10, 0, tzinfo=timezone.utc)},
    ]

    assert is_high_impact_usd_blackout_event(events[0]) is True
    assert is_high_impact_usd_blackout_event(events[1]) is False

    # 25 minutes BEFORE CPI -> BLOCKED
    st_before = check_news_blackout(now_utc=cpi_time - timedelta(minutes=25), events=events, blackout_minutes=30)
    assert st_before.blocked is True
    assert "CPI" in st_before.reason

    # 20 minutes AFTER CPI -> BLOCKED
    st_after = check_news_blackout(now_utc=cpi_time + timedelta(minutes=20), events=events, blackout_minutes=30)
    assert st_after.blocked is True

    # 45 minutes BEFORE CPI -> CLEAR (and lists upcoming CPI)
    st_clear = check_news_blackout(now_utc=cpi_time - timedelta(minutes=45), events=events, blackout_minutes=30)
    assert st_clear.blocked is False
    assert len(st_clear.upcoming_events) == 1
    assert "CPI" in st_clear.status_label


def test_news_guard_briefing_formatting_includes_almaty_ny_and_blackout_windows():
    cpi_time = datetime(2026, 3, 12, 12, 30, tzinfo=timezone.utc)  # 17:30 Almaty
    events = [
        {"currency": "USD", "importance": "High", "event": "Non-Farm Employment Change", "time_utc": cpi_time, "forecast": "180K", "previous": "170K"},
    ]
    text = format_news_guard_briefing(
        slot="morning",
        now_utc=datetime(2026, 3, 12, 3, 15, tzinfo=timezone.utc),  # 08:15 Almaty
        events=events,
        blackout_minutes=30,
    )
    assert "08:00–09:00 Almaty" in text
    assert "Non-Farm Employment Change" in text
    assert "17:00–18:00 Almaty" in text


def test_news_guard_sudden_rss_risk_detects_breaking_shock(temp_db):
    now = datetime(2026, 3, 12, 10, 0, tzinfo=timezone.utc)
    temp_db.add(
        News(
            source="FXStreet",
            title="BREAKING: Emergency rate cut announced by Fed Chair Powell",
            link="https://example.com/shock-1",
            published_at=now.replace(tzinfo=None) - timedelta(minutes=10),
            fetched_at=now.replace(tzinfo=None) - timedelta(minutes=5),
        )
    )
    temp_db.commit()

    alert = check_sudden_rss_risk(temp_db, now_utc=now, use_llm=False)
    assert alert is not None
    assert "Emergency rate" in alert

    status = check_news_blackout(now_utc=now, db=temp_db, events=[], check_rss=True, use_llm_for_rss=False)
    assert status.blocked is True
    assert status.rss_alert is not None


# ---------------------------------------------------------------------------
# 3. Matplotlib Candlestick Chart Renderer
# ---------------------------------------------------------------------------


def test_render_zone_signal_chart_produces_valid_png():
    df = _make_work_df(60)
    cand = _sample_candidate(ts=df.index[-1])
    png = render_zone_signal_chart(df, cand, asset="XAUUSD")
    assert isinstance(png, bytes)
    assert png[:8] == b"\x89PNG\r\n\x1a\n"
    assert len(png) > 5_000


# ---------------------------------------------------------------------------
# 4. Signal Scanner: News Block, Quota Guard, Dedup, Telegram Dispatch
# ---------------------------------------------------------------------------


def test_scanner_blocks_during_news_blackout_without_calling_twelvedata(temp_db, monkeypatch):
    cpi_time = datetime(2026, 3, 12, 12, 30, tzinfo=timezone.utc)
    td_called = []

    monkeypatch.setattr(
        zse,
        "check_news_blackout",
        lambda **kw: zse.NewsGuardStatus(blocked=True, reason="News Blackout ±30м: CPI", status_label="⛔ CPI"),
    )
    monkeypatch.setattr(zse, "get_twelvedata_ohlc", lambda *a, **k: td_called.append(1))

    outcome = zse.scan_and_dispatch_zone_signal(
        temp_db,
        now_utc=cpi_time - timedelta(minutes=10),
        send_telegram=True,
    )
    assert outcome.status == "blocked_by_news"
    assert td_called == []


def test_scanner_respects_twelvedata_quota_reserve(temp_db, monkeypatch):
    monkeypatch.setattr(zse, "check_news_blackout", lambda **kw: zse.NewsGuardStatus(False, "clear", "🟢 Окно чистое"))
    monkeypatch.setattr(zse, "get_daily_usage_snapshot", lambda: {"total": 720, "by_caller": {}})
    monkeypatch.setattr(settings, "ZONE_SIGNAL_DAILY_QUOTA_RESERVE", 120)

    # Tuesday 10:00 UTC (market open)
    outcome = zse.scan_and_dispatch_zone_signal(
        temp_db,
        now_utc=datetime(2026, 3, 10, 10, 0, tzinfo=timezone.utc),
    )
    assert outcome.status == "quota_reserved"


def test_scanner_emits_signal_once_and_deduplicates_repeat_bar(temp_db, monkeypatch):
    work_df = _make_work_df(60)
    cand = _sample_candidate(ts=work_df.index[-1])
    frames = {"15M": work_df, "1H": work_df, "4H": work_df, "Daily": work_df}

    monkeypatch.setattr(zse, "check_news_blackout", lambda **kw: zse.NewsGuardStatus(False, "clear", "🟢 Окно чистое"))
    monkeypatch.setattr(zse.ZoneToZoneTrendStrategy, "evaluate_bar", lambda self, *a, **k: cand)

    sent_photos: list[dict] = []

    def _fake_send_photo(image_bytes: bytes, caption: str = "", reply_markup: dict | None = None) -> bool:
        sent_photos.append({"bytes": image_bytes, "caption": caption, "markup": reply_markup})
        return True

    monkeypatch.setattr(zse, "send_telegram_photo", _fake_send_photo)

    # First scan -> sends chart + clean caption (no lot/balance/risk, no inline button) and stores ZoneSignal
    out1 = zse.scan_and_dispatch_zone_signal(
        temp_db,
        frames=frames,
        now_utc=datetime(2025, 2, 4, 23, 0, tzinfo=timezone.utc),
        send_telegram=True,
    )
    assert out1.status == "sent"
    assert out1.signal_id is not None
    assert len(sent_photos) == 1
    assert sent_photos[0]["bytes"][:8] == b"\x89PNG\r\n\x1a\n"
    caption = sent_photos[0]["caption"]
    assert "XAUUSD" in caption
    assert "BUY" in caption
    assert "2609.00" in caption
    assert "2598.50" in caption
    assert "2639.40" in caption
    assert "RR:" in caption
    assert "Зона входа:" in caption
    assert "Целевая зона:" in caption
    assert "Причина:" in caption
    # Lot sizing, balance, and risk % must NOT appear in the Telegram signal
    assert "Лот" not in caption
    assert "риск" not in caption.lower()
    assert "10,000" not in caption
    assert "% от" not in caption
    # No «Вошёл в сделку» (zone_enter:) inline button on the dispatched signal
    assert sent_photos[0]["markup"] is None

    # Second scan on the exact same closed bar -> deduplicated, no second push
    out2 = zse.scan_and_dispatch_zone_signal(
        temp_db,
        frames=frames,
        now_utc=datetime(2025, 2, 4, 23, 1, tzinfo=timezone.utc),
        send_telegram=True,
    )
    assert out2.status == "duplicate"
    assert out2.signal_id == out1.signal_id
    assert len(sent_photos) == 1


# ---------------------------------------------------------------------------
# 5. Inline Button Callback «Вошёл в сделку» -> Logs Trade in JARVIS Journal
# ---------------------------------------------------------------------------


def test_record_zone_signal_trade_is_idempotent(temp_db):
    sig = ZoneSignal(
        asset="XAUUSD",
        mode="intraday",
        trigger_mode="candlestick",
        trigger_type="pinbar",
        bar_timestamp=datetime(2025, 2, 4, 22, 45),
        direction="BUY",
        entry_price=2609.0,
        stop_loss=2598.5,
        take_profit=2639.4,
        rr=2.90,
        lot_size=0.09,
        reason="HTF bullish + Discount + Pin-bar",
        news_status="🟢 Окно чистое",
        status="OPEN",
        sent_to_telegram=True,
    )
    temp_db.add(sig)
    temp_db.commit()
    temp_db.refresh(sig)

    trade1, created1, msg1 = zse.record_zone_signal_trade(temp_db, sig.id)
    assert created1 is True
    assert trade1 is not None
    assert trade1.asset == "XAUUSD"
    assert trade1.direction == "BUY"
    assert trade1.entry_price == 2609.0
    assert trade1.stop_loss == 2598.5
    assert trade1.take_profit == 2639.4
    assert trade1.lot_size == 0.09
    assert trade1.status == "OPEN"
    assert "записана в журнал" in msg1

    # Second click must NOT create a duplicate trade
    trade2, created2, msg2 = zse.record_zone_signal_trade(temp_db, sig.id)
    assert created2 is False
    assert trade2.id == trade1.id
    assert temp_db.query(Trade).count() == 1
    assert "уже записана" in msg2


@pytest.mark.asyncio
async def test_telegram_callback_handler_logs_trade_for_authorized_user(temp_db, monkeypatch):
    from contextlib import contextmanager

    sig = ZoneSignal(
        asset="XAUUSD",
        mode="intraday",
        trigger_mode="candlestick",
        trigger_type="engulfing",
        bar_timestamp=datetime(2025, 2, 5, 10, 0),
        direction="SELL",
        entry_price=2640.0,
        stop_loss=2650.0,
        take_profit=2615.0,
        rr=2.50,
        lot_size=0.10,
        reason="HTF bearish + Premium + Engulfing",
        news_status="🟢 Окно чистое",
        status="OPEN",
        sent_to_telegram=True,
    )
    temp_db.add(sig)
    temp_db.commit()
    temp_db.refresh(sig)

    @contextmanager
    def _fake_db_session():
        yield temp_db

    monkeypatch.setattr("app.bot.bot.db_session", _fake_db_session)
    monkeypatch.setattr(settings, "TELEGRAM_CHAT_ID", "123456")

    fake_msg = SimpleNamespace(reply_text=AsyncMock())
    fake_query = SimpleNamespace(
        data=f"zone_enter:{sig.id}",
        answer=AsyncMock(),
        edit_message_reply_markup=AsyncMock(),
        message=fake_msg,
    )
    fake_update = SimpleNamespace(
        callback_query=fake_query,
        effective_chat=SimpleNamespace(id=123456),
        message=None,
    )
    await handle_zone_signal_callback(fake_update, SimpleNamespace())

    assert temp_db.query(Trade).count() == 1
    trade = temp_db.query(Trade).first()
    assert trade.direction == "SELL"
    assert trade.entry_price == 2640.0
    fake_query.answer.assert_awaited()
    fake_query.edit_message_reply_markup.assert_awaited()
    fake_msg.reply_text.assert_awaited()
