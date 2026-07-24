"""Tests for the market history engine and screenshot analysis persistence."""

import json
from datetime import datetime, timedelta, timezone

from app.market_history_engine import (
    build_candidate_payload,
    find_candidate_situations,
    get_trading_pattern_stats,
    save_screenshot_analysis,
)
from app.models import ScreenshotAnalysis, Trade


def test_find_candidate_situations_sorts_by_intersection(db_session):
    recent = datetime.now(timezone.utc)
    older = recent - timedelta(days=1)

    candidate_one = ScreenshotAnalysis(
        asset="BTCUSD",
        image_path="data/screenshots/one.jpg",
        raw_analysis_json="{}",
        pattern_tags=json.dumps(["impulse_move", "bos"], ensure_ascii=False),
        pattern_summary="Первый candidate",
        source="analyze_screenshot",
        created_at=older,
    )
    candidate_two = ScreenshotAnalysis(
        asset="BTCUSD",
        image_path="data/screenshots/two.jpg",
        raw_analysis_json="{}",
        pattern_tags=json.dumps(["impulse_move"], ensure_ascii=False),
        pattern_summary="Второй candidate",
        source="analyze_screenshot",
        created_at=recent,
    )
    db_session.add_all([candidate_one, candidate_two])
    db_session.commit()

    results = find_candidate_situations(db_session, ["impulse_move"], limit=10)
    assert [r.id for r in results] == [candidate_two.id, candidate_one.id]


def test_find_candidate_situations_with_empty_query_tags_returns_recent(db_session):
    first = ScreenshotAnalysis(
        asset="BTCUSD",
        image_path="data/screenshots/first.jpg",
        raw_analysis_json="{}",
        pattern_tags=json.dumps(["range_bound"], ensure_ascii=False),
        pattern_summary="Первый",
        source="analyze_screenshot",
        created_at=datetime(2020, 1, 1, tzinfo=timezone.utc),
    )
    second = ScreenshotAnalysis(
        asset="BTCUSD",
        image_path="data/screenshots/second.jpg",
        raw_analysis_json="{}",
        pattern_tags=json.dumps(["trend_continuation"], ensure_ascii=False),
        pattern_summary="Второй",
        source="analyze_screenshot",
        created_at=datetime(2021, 1, 1, tzinfo=timezone.utc),
    )
    db_session.add_all([first, second])
    db_session.commit()

    results = find_candidate_situations(db_session, [], limit=1)
    assert len(results) == 1
    assert results[0].id == second.id


def test_save_screenshot_analysis_creates_record_and_links_trade(db_session):
    trade = Trade(
        asset="BTCUSD",
        direction="BUY",
        entry_price=100.0,
        status="OPEN",
    )
    db_session.add(trade)
    db_session.commit()

    screenshot = save_screenshot_analysis(
        db_session,
        image_path="data/screenshots/test.jpg",
        raw_analysis={"trend": "up"},
        asset="BTCUSD",
        source="trade_journal",
        trade_id=trade.id,
    )

    assert screenshot.id is not None
    assert screenshot.trade_id == trade.id
    assert screenshot.source == "trade_journal"
    assert screenshot.pattern_summary is None
    assert screenshot.raw_analysis_json == json.dumps({"trend": "up"}, ensure_ascii=False)


def test_build_candidate_payload_includes_trade_context(db_session):
    trade = Trade(
        asset="BTCUSD",
        direction="SELL",
        entry_price=200.0,
        status="CLOSED",
        result_pct=-1.5,
        is_profit=False,
        reason="Short setup",
        notes="Тестовая сделка",
    )
    db_session.add(trade)
    db_session.commit()

    screenshot = ScreenshotAnalysis(
        asset="BTCUSD",
        image_path="data/screenshots/test.jpg",
        raw_analysis_json="{}",
        pattern_tags=json.dumps(["impulse_move"], ensure_ascii=False),
        pattern_summary="Тест",
        source="trade_journal",
        trade_id=trade.id,
    )
    db_session.add(screenshot)
    db_session.commit()

    payload = build_candidate_payload([screenshot])
    assert len(payload) == 1
    assert payload[0]["trade_context"] == {
        "reason": trade.reason,
        "notes": trade.notes,
        "result_pct": trade.result_pct,
        "is_profit": trade.is_profit,
    }


def test_get_trading_pattern_stats_counts_wins_and_losses(db_session):
    trade_win = Trade(
        asset="BTCUSD",
        direction="BUY",
        entry_price=100.0,
        status="CLOSED",
        result_pct=2.0,
        is_profit=True,
    )
    trade_loss = Trade(
        asset="BTCUSD",
        direction="SELL",
        entry_price=200.0,
        status="CLOSED",
        result_pct=-1.0,
        is_profit=False,
    )
    db_session.add_all([trade_win, trade_loss])
    db_session.commit()

    screenshot_win = ScreenshotAnalysis(
        asset="BTCUSD",
        image_path="data/screenshots/win.jpg",
        raw_analysis_json="{}",
        pattern_tags=json.dumps(["impulse_move"], ensure_ascii=False),
        pattern_summary="Профит",
        source="trade_journal",
        trade_id=trade_win.id,
    )
    screenshot_loss = ScreenshotAnalysis(
        asset="BTCUSD",
        image_path="data/screenshots/loss.jpg",
        raw_analysis_json="{}",
        pattern_tags=json.dumps(["impulse_move"], ensure_ascii=False),
        pattern_summary="Убыток",
        source="trade_journal",
        trade_id=trade_loss.id,
    )
    db_session.add_all([screenshot_win, screenshot_loss])
    db_session.commit()

    stats = get_trading_pattern_stats(db_session, ["impulse_move"])
    assert stats["total"] == 2
    assert stats["wins"] == 1
    assert stats["losses"] == 1
    assert stats["win_rate_pct"] == 50.0
