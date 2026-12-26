"""
Unit tests for Stage 3:
  - Alembic migration 0008 (ZoneSignal outcome columns + zone_lessons,
    zone_strategy_versions, zone_rejected_hypotheses)
  - Shadow outcome tracking on closed candles (conservative SL-before-TP, MFE/MAE, EXPIRED)
  - Post-Mortem classifier (MARKET_STOP vs ANALYSIS_ERROR + Hermes lesson memory)
  - Strategy version registry (v1 -> v2 activation, archival, rollback, blacklist)
  - Strict Out-of-Sample Champion vs Challenger promotion gate & evolution cycle
  - Telegram inline callbacks («✅ Активировать v2» / «❌ Отклонить»)
  - v2 strategy calibration knobs (P/D 65/35 & off, TP medium/2.5R fallback while
    respecting blocking strong zones < 2.0R, Pin-bar 45-50% & trigger='any')
"""

from __future__ import annotations

import json
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pandas as pd
import pytest
from sqlalchemy import create_engine, inspect
from sqlalchemy.orm import sessionmaker

import app.zone_evolution as zev
import app.zone_outcome_tracker as zot
from app.backtest.config import ExecutionConfig, StrategyConfig, ValidationConfig
from app.backtest.simulator import BacktestMetrics, BacktestResult
from app.backtest.strategy import Zone, ZoneToZoneTrendStrategy
from app.backtest.validation import (
    FullValidationReport,
    MonteCarloReport,
    OOSReport,
    ParamStabilityReport,
    SpreadStressReport,
    WalkForwardReport,
)
from app.bot.bot import handle_zone_version_callback
from app.config import settings
from app.migrate import check_database, upgrade_database
from app.models import ZoneLesson, ZoneRejectedHypothesis, ZoneSignal, ZoneStrategyVersion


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


def _make_bars(rows: list[tuple[float, float, float, float]], start: str = "2026-03-10 10:00:00", freq: str = "15min"):
    idx = pd.date_range(start=start, periods=len(rows), freq=freq, tz="UTC")
    return pd.DataFrame(
        {
            "Open": [r[0] for r in rows],
            "High": [r[1] for r in rows],
            "Low": [r[2] for r in rows],
            "Close": [r[3] for r in rows],
            "Volume": [100.0] * len(rows),
        },
        index=idx,
    )


def _dummy_metrics(trades: int, pf: float, dd: float, exp: float = 0.5) -> BacktestMetrics:
    return BacktestMetrics(
        total_trades=trades,
        wins=trades // 2,
        losses=trades - trades // 2,
        breakevens=0,
        win_rate_pct=50.0 if trades else 0.0,
        profit_factor=pf,
        expectancy_r=exp,
        total_return_r=exp * trades,
        total_pnl_usd=exp * trades * 100.0,
        total_return_pct=exp * trades,
        max_drawdown_pct=dd,
        max_drawdown_r=dd,
        worst_loss_r=-1.0 if trades else 0.0,
        worst_loss_usd=-100.0 if trades else 0.0,
        avg_duration_hours=4.0,
        avg_duration_bars=16.0,
        avg_mfe_r=1.5,
        avg_mae_r=0.5,
        initial_balance=10000.0,
        final_balance=10000.0 + exp * trades * 100.0,
    )


def _dummy_report(oos_trades: int, oos_pf: float, oos_dd: float) -> FullValidationReport:
    m = _dummy_metrics(oos_trades, oos_pf, oos_dd)
    ts = pd.Timestamp("2026-03-01 00:00:00", tz="UTC")
    base = BacktestResult(StrategyConfig(), ExecutionConfig(), [], m, [], 500, oos_trades)
    return FullValidationReport(
        baseline=base,
        oos=OOSReport(ts, 0.70, m, m),
        walk_forward=WalkForwardReport([], m),
        monte_carlo=MonteCarloReport(1000, 42, oos_trades, oos_dd, oos_dd * 1.2, oos_dd * 1.4, oos_dd * 1.5, oos_dd, 10.0, -2.0, 5.0),
        param_stability=ParamStabilityReport(0.15, [], 9, 9, oos_pf, oos_pf),
        spread_stress=SpreadStressReport(0.30, []),
    )


# ---------------------------------------------------------------------------
# 1. Migration 0008 schema verification
# ---------------------------------------------------------------------------


def test_migration_0008_adds_outcome_columns_and_stage3_tables():
    engine = create_engine("sqlite:///:memory:")
    upgrade_database(engine)
    check_database(engine)
    insp = inspect(engine)
    tables = set(insp.get_table_names())
    assert {"zone_signals", "zone_lessons", "zone_strategy_versions", "zone_rejected_hypotheses"} <= tables

    zs_cols = {c["name"] for c in insp.get_columns("zone_signals")}
    for col in (
        "exit_price", "closed_at", "r_multiple", "mfe_r", "mae_r",
        "post_mortem_tag", "post_mortem_note", "strategy_version", "context_snapshot_json",
    ):
        assert col in zs_cols
    engine.dispose()


# ---------------------------------------------------------------------------
# 2. Shadow Outcome Tracker & Conservative Intrabar SL-before-TP
# ---------------------------------------------------------------------------


def test_shadow_outcome_tracker_conservative_sl_before_tp_and_post_mortem_analysis_error(temp_db, monkeypatch):
    sig = ZoneSignal(
        asset="XAUUSD",
        mode="intraday",
        trigger_mode="candlestick",
        trigger_type="pinbar",
        bar_timestamp=datetime(2026, 3, 10, 10, 0),
        direction="BUY",
        entry_price=2600.0,
        stop_loss=2590.0,
        take_profit=2620.0,
        rr=2.0,
        lot_size=0.10,
        zone_touch_number=1,
        htf_bias="bullish",
        premium_discount_pct=0.35,
        news_status="🟢 Окно чистое",
        status="OPEN",
        sent_to_telegram=True,
        strategy_version="v1",
    )
    temp_db.add(sig)
    temp_db.commit()
    temp_db.refresh(sig)

    # Bar 0 == signal bar (ignored); Bar 1 touches BOTH SL (2588) and TP (2625) -> SL MUST win
    # Immediate stop on bar 1 with MFE=0 -> classified as ANALYSIS_ERROR (FALSE_REACTION_IMMEDIATE_STOP)
    bars = _make_bars(
        [
            (2598.0, 2601.0, 2595.0, 2600.0),
            (2600.0, 2625.0, 2588.0, 2615.0),
        ],
        start="2026-03-10 10:00:00",
    )

    sent_msgs: list[str] = []
    monkeypatch.setattr(zot, "send_telegram_message", lambda txt, **kw: sent_msgs.append(txt) or True)

    summary = zot.track_open_zone_signals(
        temp_db,
        frames={"15M": bars},
        now_utc=datetime(2026, 3, 10, 10, 45, tzinfo=timezone.utc),
        send_telegram=True,
        use_llm_post_mortem=False,
        spread=0.0,
    )
    assert summary == {"checked": 1, "closed": 1, "lessons_added": 1}

    temp_db.refresh(sig)
    assert sig.status == "SL"
    assert sig.exit_price == 2590.0
    assert sig.r_multiple == pytest.approx(-1.0, abs=1e-3)
    assert sig.post_mortem_tag == "ANALYSIS_ERROR"
    assert sig.context_snapshot_json is not None
    assert temp_db.query(ZoneLesson).count() == 1
    assert temp_db.query(ZoneLesson).first().error_code == "FALSE_REACTION_IMMEDIATE_STOP"
    assert len(sent_msgs) == 1
    assert "SL" in sent_msgs[0] and "ANALYSIS_ERROR" in sent_msgs[0]


def test_shadow_outcome_market_stop_does_not_add_lesson(temp_db, monkeypatch):
    sig = ZoneSignal(
        asset="XAUUSD",
        mode="intraday",
        trigger_mode="candlestick",
        trigger_type="engulfing",
        bar_timestamp=datetime(2026, 3, 10, 10, 0),
        direction="BUY",
        entry_price=2600.0,
        stop_loss=2590.0,
        take_profit=2625.0,
        rr=2.5,
        lot_size=0.10,
        zone_touch_number=2,
        htf_bias="bullish",
        premium_discount_pct=0.40,
        news_status="🟢 Окно чистое",
        status="OPEN",
        sent_to_telegram=True,
        strategy_version="v1",
    )
    temp_db.add(sig)
    temp_db.commit()

    # Moves favorably (+1.2R MFE over 3 bars) then reverses and hits SL -> normal MARKET_STOP
    bars = _make_bars(
        [
            (2596.0, 2601.0, 2595.0, 2600.0),
            (2600.0, 2608.0, 2599.0, 2607.0),
            (2607.0, 2612.0, 2605.0, 2610.0),
            (2610.0, 2611.0, 2598.0, 2599.0),
            (2599.0, 2600.0, 2588.0, 2589.0),
        ],
        start="2026-03-10 10:00:00",
    )
    monkeypatch.setattr(zot, "send_telegram_message", lambda txt, **kw: True)

    summary = zot.track_open_zone_signals(
        temp_db, frames={"15M": bars}, send_telegram=True, use_llm_post_mortem=False, spread=0.0
    )
    assert summary == {"checked": 1, "closed": 1, "lessons_added": 0}
    temp_db.refresh(sig)
    assert sig.status == "SL"
    assert sig.mfe_r >= 1.2 - 1e-3
    assert sig.post_mortem_tag == "MARKET_STOP"
    assert temp_db.query(ZoneLesson).count() == 0


def test_shadow_outcome_tp_hit_records_positive_r(temp_db, monkeypatch):
    sig = ZoneSignal(
        asset="XAUUSD",
        mode="swing",
        trigger_mode="candlestick",
        trigger_type="pinbar",
        bar_timestamp=datetime(2026, 3, 10, 10, 0),
        direction="SELL",
        entry_price=2650.0,
        stop_loss=2660.0,
        take_profit=2625.0,
        rr=2.5,
        lot_size=0.10,
        zone_touch_number=1,
        htf_bias="bearish",
        premium_discount_pct=0.72,
        news_status="🟢 Окно чистое",
        status="OPEN",
        sent_to_telegram=True,
        strategy_version="v2",
    )
    temp_db.add(sig)
    temp_db.commit()

    bars = _make_bars(
        [
            (2654.0, 2655.0, 2649.0, 2650.0),
            (2650.0, 2653.0, 2635.0, 2638.0),
            (2638.0, 2640.0, 2622.0, 2624.0),
        ],
        start="2026-03-10 10:00:00",
        freq="1h",
    )
    monkeypatch.setattr(zot, "send_telegram_message", lambda txt, **kw: True)
    summary = zot.track_open_zone_signals(
        temp_db, frames={"1H": bars}, send_telegram=True, use_llm_post_mortem=False, spread=0.0
    )
    assert summary["closed"] == 1
    temp_db.refresh(sig)
    assert sig.status == "TP"
    assert sig.r_multiple == pytest.approx(2.5, abs=1e-3)
    assert sig.post_mortem_tag is None


# ---------------------------------------------------------------------------
# 3. Version Registry, Rollback, Blacklist & Strict OOS Promotion Gate
# ---------------------------------------------------------------------------


def test_version_registry_activation_archive_rollback_and_blacklist(temp_db):
    v1 = zev.ensure_active_strategy_version(temp_db)
    assert v1.version_name == "v1"
    assert v1.status == "ACTIVE"

    v2_cfg = StrategyConfig(use_premium_discount=False, tp_fallback_mode="medium_or_r", pinbar_wick_ratio=0.50)
    v2 = ZoneStrategyVersion(
        version_name="v2",
        status="CANDIDATE",
        params_json=json.dumps(zev.strategy_config_to_dict(v2_cfg), sort_keys=True),
        oos_profit_factor=1.85,
        oos_max_drawdown_pct=4.5,
        oos_trades=12,
    )
    temp_db.add(v2)
    temp_db.commit()

    # Activate v2 -> v1 becomes ARCHIVED
    activated, msg = zev.activate_strategy_version(temp_db, "v2")
    assert activated is not None and activated.status == "ACTIVE"
    assert "v1" in msg
    temp_db.refresh(v1)
    assert v1.status == "ARCHIVED"

    active_name, active_cfg = zev.get_active_strategy_config(temp_db)
    assert active_name == "v2"
    assert active_cfg.tp_fallback_mode == "medium_or_r"

    # Rollback to archived v1 -> v1 becomes ACTIVE, v2 becomes ARCHIVED
    rolled, _ = zev.rollback_strategy_version(temp_db, "v1")
    assert rolled.version_name == "v1" and rolled.status == "ACTIVE"

    # Reject a v3 candidate -> blacklisted automatically
    v3_cfg = StrategyConfig(pinbar_wick_ratio=0.45)
    v3 = ZoneStrategyVersion(
        version_name="v3",
        status="CANDIDATE",
        params_json=json.dumps(zev.strategy_config_to_dict(v3_cfg), sort_keys=True),
    )
    temp_db.add(v3)
    temp_db.commit()
    rejected, _ = zev.reject_strategy_version(temp_db, "v3", reason="USER_REJECTED")
    assert rejected.status == "REJECTED"
    assert zev.is_hypothesis_blacklisted(temp_db, v3_cfg) is True


def test_strict_oos_promotion_gate_rules():
    champ = _dummy_report(oos_trades=10, oos_pf=1.40, oos_dd=6.0)

    # Better PF, lower DD, preserved trades -> PASS
    good = _dummy_report(oos_trades=9, oos_pf=1.75, oos_dd=5.2)
    assert zev.challenger_beats_champion(champ, good).passed is True

    # Higher PF but WORSE MaxDD -> REJECT
    worse_dd = _dummy_report(oos_trades=10, oos_pf=1.90, oos_dd=7.5)
    dec_dd = zev.challenger_beats_champion(champ, worse_dd)
    assert dec_dd.passed is False and "DRAWDOWN_WORSE" in dec_dd.reason

    # Higher PF, lower DD, but critical loss of trade count (10 -> 4) -> REJECT
    few_trades = _dummy_report(oos_trades=4, oos_pf=2.20, oos_dd=3.0)
    dec_tr = zev.challenger_beats_champion(champ, few_trades)
    assert dec_tr.passed is False and "INSUFFICIENT_TRADES" in dec_tr.reason

    # Lower PF -> REJECT
    worse_pf = _dummy_report(oos_trades=10, oos_pf=1.35, oos_dd=4.0)
    assert zev.challenger_beats_champion(champ, worse_pf).passed is False


def test_evolution_trigger_thresholds_and_blacklist_skip(temp_db, monkeypatch):
    # Initially 0 closed signals and 0 lessons -> should skip
    ok, _ = zev.should_run_evolution(temp_db, min_closed_signals=20, min_repeated_errors=3)
    assert ok is False

    # Add 3 repeated ANALYSIS_ERROR lessons -> triggers evolution even before 20 signals
    for i in range(3):
        temp_db.add(
            ZoneLesson(
                strategy_version="v1",
                error_code="FALSE_REACTION_IMMEDIATE_STOP",
                lesson_text=f"Lesson {i}",
            )
        )
    temp_db.commit()
    ok2, reason2 = zev.should_run_evolution(temp_db, min_closed_signals=20, min_repeated_errors=3)
    assert ok2 is True and "FALSE_REACTION_IMMEDIATE_STOP" in reason2

    # Mock validation reports so candidate 1 fails (blacklisted) and candidate 2 wins (proposed in Telegram)
    champ_cfg = zev.default_v1_config()
    bad_cfg = champ_cfg.with_overrides(pinbar_wick_ratio=0.50)
    win_cfg = champ_cfg.with_overrides(use_premium_discount=False, tp_fallback_mode="medium_or_r", pinbar_wick_ratio=0.45)

    def _fake_val(frames, s_cfg, *a, **k):
        if s_cfg == champ_cfg:
            return _dummy_report(oos_trades=8, oos_pf=1.20, oos_dd=6.0)
        if s_cfg == bad_cfg:
            return _dummy_report(oos_trades=8, oos_pf=0.90, oos_dd=9.0)
        return _dummy_report(oos_trades=9, oos_pf=1.85, oos_dd=4.2)

    sent_proposals: list[dict] = []
    monkeypatch.setattr(zev, "run_full_validation", _fake_val)
    monkeypatch.setattr(
        zev,
        "send_telegram_message",
        lambda text, reply_markup=None: sent_proposals.append({"text": text, "markup": reply_markup}) or True,
    )

    res = zev.run_evolution_cycle(
        temp_db,
        frames={},
        candidates=[("bad_cand", bad_cfg), ("good_v2", win_cfg)],
        force=False,
        send_telegram=True,
    )
    assert res.status == "proposed"
    assert res.challenger_version == "v2"
    assert res.tested_candidates == 2
    assert zev.is_hypothesis_blacklisted(temp_db, bad_cfg) is True
    assert len(sent_proposals) == 1
    buttons = sent_proposals[0]["markup"]["inline_keyboard"][0]
    assert buttons[0]["callback_data"] == "zone_ver_activate:v2"
    assert buttons[1]["callback_data"] == "zone_ver_reject:v2"

    # Re-running with bad_cfg skips it via blacklist!
    res2 = zev.run_evolution_cycle(
        temp_db,
        frames={},
        candidates=[("bad_cand", bad_cfg)],
        force=True,
        send_telegram=False,
    )
    assert res2.tested_candidates == 0
    assert res2.skipped_blacklisted == 1


@pytest.mark.asyncio
async def test_telegram_version_callback_activates_and_rejects(temp_db, monkeypatch):
    zev.ensure_active_strategy_version(temp_db)
    v2 = ZoneStrategyVersion(
        version_name="v2",
        status="CANDIDATE",
        params_json=json.dumps(zev.strategy_config_to_dict(StrategyConfig(pinbar_wick_ratio=0.50))),
    )
    temp_db.add(v2)
    temp_db.commit()

    @contextmanager
    def _fake_db_session():
        yield temp_db

    monkeypatch.setattr("app.bot.bot.db_session", _fake_db_session)
    monkeypatch.setattr(settings, "TELEGRAM_CHAT_ID", "777")

    fake_msg = SimpleNamespace(reply_text=AsyncMock())
    fake_query = SimpleNamespace(
        data="zone_ver_activate:v2",
        answer=AsyncMock(),
        edit_message_reply_markup=AsyncMock(),
        message=fake_msg,
    )
    fake_update = SimpleNamespace(
        callback_query=fake_query,
        effective_chat=SimpleNamespace(id=777),
        message=None,
    )
    await handle_zone_version_callback(fake_update, SimpleNamespace())

    active_name, _ = zev.get_active_strategy_config(temp_db)
    assert active_name == "v2"
    fake_query.answer.assert_awaited()
    fake_msg.reply_text.assert_awaited()


# ---------------------------------------------------------------------------
# 4. v2 Calibration Knobs: P/D 65/35 & Off, TP Fallback 2.5R, Blocking Strong Wall
# ---------------------------------------------------------------------------


def test_v2_tp_fallback_uses_structural_2_5r_only_when_no_blocking_strong_zone():
    base_rows = [(2612.0, 2614.0, 2610.0, 2612.0)] * 22
    # Pinbar with 50% wick (rejected by v1 60%, accepted by v2 50%) touching 2600-2606
    base_rows.append((2607.0, 2611.0, 2601.0, 2609.0))  # range=10, lower_wick=6 (60% -> let's test 50% below)
    base_rows[-1] = (2606.0, 2611.0, 2601.0, 2609.0)    # range=10, lower_wick=5 (50%)
    work_df = _make_bars(base_rows)

    ez = Zone(2600.0, 2606.0, 2603.0, "4H", ("4H",), "support", "сильная", 1, True, ("Bullish OB",))
    blocking_wall = Zone(2620.0, 2625.0, 2622.5, "Daily", ("Daily",), "resistance", "сильная", 2, True, ())

    # Case A: No opposing strong zone (price at ATH) + P/D = 60% (< 65%) -> v2 fires with structural 2.5R!
    v2_cfg = StrategyConfig(
        use_premium_discount=True,
        discount_threshold=0.65,
        premium_threshold=0.35,
        tp_fallback_mode="medium_or_r",
        structural_tp_r=2.5,
        pinbar_wick_ratio=0.50,
    )
    strat = ZoneToZoneTrendStrategy(v2_cfg, ExecutionConfig(spread=0.30))
    ctx_open_sky = {
        "htf_bias": "bullish",
        "htf_structures": {"4H": "Bullish Trend", "1H": "Bullish Trend"},
        "leg_low": 2550.0,
        "leg_high": 2650.0,  # entry 2609 -> 59% (< 65% allowed in v2, rejected by v1 50%)
        "zones": [ez],
    }
    sig = strat.evaluate_bar(work_df, {}, htf_context=ctx_open_sky)
    assert sig is not None
    assert sig.rr == pytest.approx(2.5, abs=0.05)
    assert sig.target_zone.strength == "структурная"

    # Case B: Opposing strong zone sits closer than 2.0R -> MUST STILL REJECT (never ignore a strong wall!)
    ctx_blocked = {**ctx_open_sky, "zones": [ez, blocking_wall]}
    assert strat.evaluate_bar(work_df, {}, htf_context=ctx_blocked) is None


# ---------------------------------------------------------------------------
# 5. CLI --seed-v2-intraday preset seeding & archiving v1
# ---------------------------------------------------------------------------


def test_cli_seed_v2_intraday_activates_preset_and_archives_v1(temp_db, monkeypatch, capsys):
    import scripts.run_zone_evolution as evo_cli

    # Pre-seed v1 as ACTIVE
    v1 = zev.ensure_active_strategy_version(temp_db)
    assert v1.version_name == "v1" and v1.status == "ACTIVE"

    @contextmanager
    def _fake_db_session():
        yield temp_db

    monkeypatch.setattr(evo_cli, "db_session", _fake_db_session)

    rc = evo_cli.main(["--seed-v2-intraday"])
    assert rc == 0
    out = capsys.readouterr().out
    assert "Seeded v2" in out and "archived=v1" in out

    temp_db.refresh(v1)
    assert v1.status == "ARCHIVED"

    active_name, active_cfg = zev.get_active_strategy_config(temp_db)
    assert active_name == "v2"
    assert active_cfg.mode == "intraday"
    assert active_cfg.trigger_mode == "candlestick"
    assert active_cfg.use_premium_discount is False
    assert active_cfg.tp_fallback_mode == "medium_or_r"
    assert active_cfg.structural_tp_r == 2.5
    assert active_cfg.pinbar_wick_ratio == 0.45
    assert active_cfg.min_rr == 2.0

    # Idempotent re-run keeps v2 ACTIVE without error or duplicate rows
    rc2 = evo_cli.main(["--seed-v2-intraday"])
    assert rc2 == 0
    assert temp_db.query(ZoneStrategyVersion).filter(ZoneStrategyVersion.version_name == "v2").count() == 1
    assert temp_db.query(ZoneStrategyVersion).filter(ZoneStrategyVersion.status == "ACTIVE").count() == 1


def test_seed_v2_intraday_works_on_empty_versions_table(temp_db):
    assert temp_db.query(ZoneStrategyVersion).count() == 0
    ver, archived = zev.seed_v2_intraday_preset(temp_db)
    assert ver.version_name == "v2"
    assert ver.status == "ACTIVE"
    assert archived == []
    active_name, cfg = zev.get_active_strategy_config(temp_db)
    assert active_name == "v2"
    assert cfg.use_premium_discount is False
    assert cfg.pinbar_wick_ratio == 0.45

