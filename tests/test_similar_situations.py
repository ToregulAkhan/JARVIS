"""Tests for the "Similar situations" feature (Stage 5).

Covers the two required scenarios:
- fewer than 5 completed situations → explicit "insufficient data" message
- 5+ situations → candidates built and ranked list sorted by similarity
"""

import json
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

from app.bot.formatters import _format_similar_situations_result
from app.ai_analyzer import rank_similar_market_situations
from app.market_history_engine import (
    MIN_SIMILAR_SITUATIONS,
    build_history_candidates,
    count_completed_situations,
    insufficient_history_message,
    merge_ranked_candidates,
)
from app.models import Outcome, Signal, Trade


def _utc_now():
    return datetime.now(timezone.utc)


# ---------------------------------------------------------------------------
# Data-sufficiency guard (< 5 records → explicit message)
# ---------------------------------------------------------------------------


def test_count_completed_situations_counts_closed_trades_and_checked_outcomes(db_session):
    now = _utc_now()

    closed = Trade(asset="XAUUSD", direction="BUY", entry_price=100.0, status="CLOSED", closed_at=now)
    opened = Trade(asset="XAUUSD", direction="SELL", entry_price=200.0, status="OPEN", opened_at=now)
    db_session.add_all([closed, opened])
    db_session.commit()

    checked = Signal(asset="XAUUSD", direction="UP", confidence=70.0, reasoning="Тест")
    unchecked = Signal(asset="XAUUSD", direction="DOWN", confidence=60.0, reasoning="Тест")
    db_session.add_all([checked, unchecked])
    db_session.commit()

    db_session.add(Outcome(signal_id=checked.id, was_correct=True, checked_at=now))
    db_session.add(Outcome(signal_id=unchecked.id, was_correct=None, checked_at=None))
    db_session.commit()

    # 1 closed trade + 1 signal with a checked outcome = 2; the open trade and
    # the unchecked outcome are NOT counted.
    assert count_completed_situations(db_session) == 2


def test_zero_history_is_insufficient(db_session):
    assert count_completed_situations(db_session) == 0
    message = insufficient_history_message(0)
    assert message is not None
    assert "недостаточно данных" in message
    assert "0" in message


def test_insufficient_history_message_below_minimum(db_session):
    count = MIN_SIMILAR_SITUATIONS - 1
    message = insufficient_history_message(count)
    assert message is not None
    assert "недостаточно данных" in message
    assert str(count) in message
    assert str(MIN_SIMILAR_SITUATIONS) in message


def test_insufficient_history_message_at_or_above_minimum(db_session):
    assert insufficient_history_message(MIN_SIMILAR_SITUATIONS) is None
    assert insufficient_history_message(MIN_SIMILAR_SITUATIONS + 10) is None


# ---------------------------------------------------------------------------
# Candidate building from Trade/Signal/Outcome history
# ---------------------------------------------------------------------------


def test_build_history_candidates_from_closed_trade(db_session):
    now = _utc_now()
    trade = Trade(
        asset="XAUUSD", direction="BUY", entry_price=100.0, status="CLOSED",
        closed_at=now, result_pct=2.5, is_profit=True, reason="Брейк с ретестом",
        notes="Стоп на уровне",
    )
    db_session.add(trade)
    db_session.commit()

    candidates = build_history_candidates(db_session)
    assert len(candidates) == 1
    cand = candidates[0]
    assert cand["id"] == trade.id
    assert cand["kind"] == "trade"
    assert cand["summary"] == "Брейк с ретестом"
    assert cand["trade_context"]["result_pct"] == 2.5
    assert cand["trade_context"]["is_profit"] is True
    assert cand["trade_context"]["notes"] == "Стоп на уровне"
    assert cand["trade_context"]["date"] is not None


def test_build_history_candidates_from_signal_with_outcome(db_session):
    now = _utc_now()
    signal = Signal(asset="XAUUSD", direction="UP", confidence=70.0, reasoning="Импульсный выход")
    db_session.add(signal)
    db_session.commit()
    db_session.add(Outcome(signal_id=signal.id, was_correct=True, checked_at=now))
    db_session.commit()

    candidates = build_history_candidates(db_session)
    assert len(candidates) == 1
    cand = candidates[0]
    # Signal ids are encoded as negative so they never collide with trade ids.
    assert cand["id"] == -signal.id
    assert cand["kind"] == "signal"
    assert cand["summary"] == "Импульсный выход"
    assert cand["trade_context"]["was_correct"] is True


def test_build_history_candidates_skips_open_trades_and_unchecked_outcomes(db_session):
    now = _utc_now()
    open_trade = Trade(asset="XAUUSD", direction="BUY", entry_price=100.0, status="OPEN")
    db_session.add(open_trade)
    db_session.commit()

    signal = Signal(asset="XAUUSD", direction="DOWN", confidence=50.0, reasoning="Ретест зоны")
    db_session.add(signal)
    db_session.commit()
    db_session.add(Outcome(signal_id=signal.id, was_correct=None))
    db_session.commit()

    assert build_history_candidates(db_session) == []


# ---------------------------------------------------------------------------
# 5+ records → candidates ranked and merged in similarity order
# ---------------------------------------------------------------------------


def test_five_plus_candidates_ranked_sorted_by_similarity(db_session, monkeypatch):
    now = _utc_now()
    trades = []
    for i in range(6):
        trade = Trade(
            asset="XAUUSD",
            direction="BUY",
            entry_price=100.0 + i,
            status="CLOSED",
            closed_at=now - timedelta(days=i),
            result_pct=1.0 + i,
            is_profit=True,
            reason=f"Setup номер {i}",
        )
        trades.append(trade)
    db_session.add_all(trades)
    db_session.commit()

    candidates = build_history_candidates(db_session)
    assert len(candidates) == 6
    assert len(candidates) >= MIN_SIMILAR_SITUATIONS

    # The LLM (mocked) ranks trades 6, 2 and 4 as most similar, in that order.
    ranked_ids_order = [trades[5].id, trades[1].id, trades[3].id]
    mock_response = json.dumps(
        [
            {"id": tid, "similarity_reason": f"Похоже {i}"}
            for i, tid in enumerate(ranked_ids_order)
        ]
    )
    with patch("app.ai_analyzer._call_completion", return_value=mock_response):
        ranked = rank_similar_market_situations("Текущий setup", ["impulse_move"], candidates)

    assert ranked is not None
    assert [item["id"] for item in ranked] == ranked_ids_order

    merged = merge_ranked_candidates(ranked, candidates)
    assert [m["id"] for m in merged] == ranked_ids_order
    assert [m["similarity_reason"] for m in merged] == ["Похоже 0", "Похоже 1", "Похоже 2"]


def test_merge_ranked_candidates_ignores_unknown_ids():
    candidates = [
        {"id": 1, "summary": "A"},
        {"id": -2, "summary": "B"},
    ]
    ranked = [
        {"id": -2, "similarity_reason": "похож"},
        {"id": 999, "similarity_reason": "неизвестный"},
    ]
    merged = merge_ranked_candidates(ranked, candidates)
    assert len(merged) == 1
    assert merged[0]["id"] == -2
    assert merged[0]["similarity_reason"] == "похож"


# ---------------------------------------------------------------------------
# Formatting of the result
# ---------------------------------------------------------------------------


def test_format_similar_situations_result_shows_date_outcome_note():
    results = [
        {
            "id": 1,
            "kind": "trade",
            "summary": "Импульсный пробой с ретестом уровня",
            "tags": [],
            "similarity_reason": "Та же логика: пробой + ретест",
            "trade_context": {
                "date": "2026-07-23",
                "kind": "trade",
                "direction": "BUY",
                "result_pct": 2.5,
                "is_profit": True,
                "notes": "Входил после ретеста",
            },
        },
        {
            "id": -2,
            "kind": "signal",
            "summary": "Сигнал вверх по новостям",
            "tags": [],
            "similarity_reason": "Похожее движение после новости",
            "trade_context": {
                "date": "2026-07-20",
                "kind": "signal",
                "direction": "UP",
                "was_correct": True,
                "notes": None,
            },
        },
    ]
    text = _format_similar_situations_result(results)
    assert "Похожие ситуации" in text
    assert "2026-07-23" in text
    assert "прибыль +2.50%" in text
    assert "Входил после ретеста" in text
    assert "сигнал подтвердился" in text


def test_format_similar_situations_result_empty():
    text = _format_similar_situations_result([])
    assert "Похожих ситуаций в истории не найдено" in text
