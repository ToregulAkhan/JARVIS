"""Tests for the market history engine and screenshot analysis persistence."""

import json
import pytest
from datetime import datetime, timedelta, timezone

from app.market_history_engine import (
    build_candidate_payload,
    find_candidate_situations,
    get_trading_pattern_stats,
    save_screenshot_analysis,
    score_tag_overlap,
    similarity_percent,
)
from app.models import ScreenshotAnalysis, Trade


@pytest.mark.parametrize("query,candidate,expected", [
    (["trend:bullish", "structure:bos_up", "setup:breakout_retest"],
     ["trend:bullish", "structure:bos_up", "setup:breakout_retest", "risk:high"], 83),
    (["trend:bullish", "structure:bos_up", "setup:breakout_retest"],
     ["trend:bullish", "setup:breakout_retest"], 60),
    (["trend:bullish", "setup:breakout_retest", "risk:high"],
     ["trend:bearish", "setup:breakout_retest", "risk:high"], 0),
    ([], ["trend:bullish"], 0),
    (["other"], ["other"], 0),
    (["bos", "retest", "retest"], ["structure:bos_up"], 50),
])
def test_similarity_percent(query, candidate, expected):
    assert similarity_percent(query, candidate) == expected


@pytest.mark.parametrize("query_direction,candidate_direction,expected", [
    ("BUY", "BUY", 100), ("BUY", "SELL", 40), ("SELL", "BUY", 40),
    ("BUY", "UP", 100), ("BUY", "DOWN", 40), ("SELL", "DOWN", 100),
    (None, "SELL", 100), ("BUY", None, 100),
])
def test_similarity_direction_penalty(query_direction, candidate_direction, expected):
    tags = ["trend:bullish", "setup:breakout_retest"]
    assert similarity_percent(tags, tags, query_direction, candidate_direction) == expected


def test_weighted_prefilter_reads_legacy_tags(db_session):
    recent = datetime.now(timezone.utc)
    setup = ScreenshotAnalysis(
        asset="XAUUSD", image_path="setup.jpg", raw_analysis_json="{}",
        pattern_tags=json.dumps(["retest"]), created_at=recent - timedelta(days=1),
    )
    trend = ScreenshotAnalysis(
        asset="XAUUSD", image_path="trend.jpg", raw_analysis_json="{}",
        pattern_tags=json.dumps(["trend:bullish", "trend:impulse"]), created_at=recent,
    )
    db_session.add_all([setup, trend])
    db_session.commit()
    candidates = find_candidate_situations(
        db_session, ["setup:breakout_retest", "trend:bullish", "trend:impulse"],
    )
    assert [c.id for c in candidates] == [trend.id]
    assert build_candidate_payload([setup])[0]["tags"] == ["setup:breakout_retest"]
    db_session.refresh(setup)
    assert json.loads(setup.pattern_tags) == ["retest"]  # No database rewrite.


@pytest.mark.parametrize("core", ["trend:bullish", "structure:bos_up"])
def test_overlap_requires_core_match_when_query_has_core(core):
    secondary = ["setup:breakout_retest", "risk:high", "zone:premium"]
    assert score_tag_overlap([core, *secondary], ["trend:bearish", "structure:bos_down", *secondary]) == (0, [])


def test_overlap_secondary_only_query_and_legacy_core():
    assert score_tag_overlap(["setup:breakout_retest", "risk:high"], ["retest", "risk:high"])[0] == 3
    assert score_tag_overlap(["structure:bos_up", "setup:breakout_retest"], ["bos", "retest"])[0] == 4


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
        "result_amount": None,
        "result_kind": "loss",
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
