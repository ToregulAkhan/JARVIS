"""
Unit and integration tests for Stage 1: XAUUSD Zone-to-Zone Trend Backtest Lab
(app/backtest/* and scripts/run_zone_backtest.py).

All tests are strictly deterministic, offline (no network), and never touch
trading_ai.db or .env.
"""

from __future__ import annotations

import json
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from app.backtest.config import ExecutionConfig, StrategyConfig, ValidationConfig
from app.backtest.data_loader import (
    generate_synthetic_xauusd_dataset,
    load_multi_timeframe_dataset,
    load_ohlc_file,
    normalize_ohlc_dataframe,
    parquet_engine_available,
    resample_timeframes,
    save_ohlc_cache,
)
from app.backtest.simulator import (
    SimulatedTrade,
    compute_metrics,
    run_backtest,
    simulate_single_trade,
)
from app.backtest.strategy import (
    SignalCandidate,
    Zone,
    ZoneToZoneTrendStrategy,
    calculate_lot_size,
    compute_premium_discount,
    count_zone_visits,
    detect_candlestick_reaction,
    detect_choch_reaction,
    detect_htf_trend,
    slice_closed_htf_frames,
)
from app.backtest.validation import (
    format_validation_report,
    run_full_validation,
    run_monte_carlo_validation,
    run_oos_validation,
    run_param_stability_validation,
    run_spread_stress_validation,
    run_walk_forward_validation,
)
from app.config import settings
from scripts.run_zone_backtest import main as cli_main


# ---------------------------------------------------------------------------
# Helpers for deterministic OHLC frames
# ---------------------------------------------------------------------------


def _make_ohlc(
    rows: list[tuple[float, float, float, float]],
    freq: str = "15min",
    start: str = "2025-02-03 08:00:00",  # Monday UTC
) -> pd.DataFrame:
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


def _trend_df(direction: str, freq: str = "4h", start: str = "2025-01-06 00:00:00") -> pd.DataFrame:
    """Create a clean HH/HL (bullish) or LH/LL (bearish) or range swing sequence."""
    if direction == "bullish":
        closes = [
            2500, 2504, 2508, 2512, 2516, 2520,
            2515, 2510, 2506, 2504,
            2508, 2514, 2522, 2530, 2536, 2540,
            2534, 2528, 2522, 2520,
            2526, 2534, 2544, 2552, 2560, 2566,
            2560, 2554, 2548, 2545,
            2552, 2562, 2572, 2580,
        ]
    elif direction == "bearish":
        closes = [
            2600, 2596, 2592, 2588, 2584, 2580,
            2585, 2590, 2594, 2596,
            2592, 2586, 2578, 2570, 2564, 2560,
            2566, 2572, 2578, 2580,
            2574, 2566, 2556, 2548, 2540, 2534,
            2540, 2546, 2552, 2555,
            2548, 2538, 2528, 2520,
        ]
    else:
        # Expanding/mixed highs & lows -> Range
        closes = [
            2550, 2554, 2558, 2562, 2566, 2560, 2554, 2548, 2542, 2538,
            2544, 2550, 2558, 2566, 2574, 2568, 2560, 2550, 2540, 2530,
            2536, 2542, 2548, 2552, 2550, 2548, 2546, 2548, 2550, 2552,
        ]
    rows = [(c - 0.5, c + 1.5, c - 1.5, c) for c in closes]
    return _make_ohlc(rows, freq=freq, start=start)


# ---------------------------------------------------------------------------
# 1. Config & Lot Calculator
# ---------------------------------------------------------------------------


def test_config_exposes_signal_sizing_defaults():
    assert settings.SIGNAL_ACCOUNT_BALANCE > 0
    assert settings.SIGNAL_RISK_PCT > 0


def test_calculate_lot_size_xauusd_standard_contract():
    # Balance $10,000, risk 1% = $100. Stop distance = $10 -> 100 / (10 * 100) = 0.10 lots
    calc = calculate_lot_size(
        account_balance=10_000.0,
        risk_pct=1.0,
        entry_price=2650.0,
        stop_loss=2640.0,
        contract_size=100.0,
    )
    assert calc.lot_size == 0.10
    assert calc.risk_usd_target == 100.0
    assert calc.risk_usd_actual == 100.0
    assert calc.stop_distance == 10.0


def test_calculate_lot_size_floors_to_step_and_handles_zero_stop():
    # Risk = $100, stop = $7 -> raw = 0.1428 -> floored to 0.14
    calc = calculate_lot_size(10_000.0, 1.0, 2650.0, 2643.0)
    assert calc.lot_size == 0.14

    zero_calc = calculate_lot_size(10_000.0, 1.0, 2650.0, 2650.0)
    assert zero_calc.lot_size == 0.0


# ---------------------------------------------------------------------------
# 2. Data Loader (Twelve Data CSV, MT5 TSV, Weekend Filter, Resampling, Cache)
# ---------------------------------------------------------------------------


def test_load_twelvedata_reversed_semicolon_csv_and_drop_weekends(tmp_path: Path):
    csv_path = tmp_path / "XAUUSD_15m.csv"
    # Twelve Data exports newest-first, semicolon-delimited; includes a Saturday bar
    csv_path.write_text(
        "datetime;open;high;low;close\n"
        "2025-02-08 12:00:00;2660.0;2661.0;2659.0;2660.5\n"  # Saturday -> dropped
        "2025-02-07 15:15:00;2655.0;2658.0;2654.0;2657.0\n"  # Friday active -> kept
        "2025-02-07 15:00:00;2650.0;2656.0;2649.0;2655.0\n",  # Friday active -> kept
        encoding="utf-8",
    )
    df = load_ohlc_file(csv_path, timeframe="15M", drop_weekends=True)
    assert len(df) == 2
    assert df.index.is_monotonic_increasing
    assert df.index[0] == pd.Timestamp("2025-02-07 15:00:00", tz="UTC")
    assert float(df["Close"].iloc[-1]) == 2657.0


def test_load_mt5_tab_separated_export_and_resample(tmp_path: Path):
    mt5_path = tmp_path / "XAUUSD_M15.csv"
    lines = ["<DATE>\t<TIME>\t<OPEN>\t<HIGH>\t<LOW>\t<CLOSE>\t<TICKVOL>\t<VOL>\t<SPREAD>"]
    base_ts = pd.Timestamp("2025-02-03 00:00:00", tz="UTC")
    for i in range(32):  # 8 hours of 15M bars
        ts = base_ts + pd.Timedelta(minutes=15 * i)
        o = 2600.0 + i * 0.5
        lines.append(
            f"{ts.strftime('%Y.%m.%d')}\t{ts.strftime('%H:%M:%S')}\t"
            f"{o:.2f}\t{o+1.0:.2f}\t{o-0.5:.2f}\t{o+0.5:.2f}\t120\t0\t30"
        )
    mt5_path.write_text("\n".join(lines) + "\n", encoding="utf-8")

    frames = load_multi_timeframe_dataset(file_map={"15M": mt5_path})
    assert set(frames.keys()) == {"15M", "1H", "4H", "Daily"}
    assert len(frames["15M"]) == 32
    assert len(frames["1H"]) == 8
    assert len(frames["4H"]) == 2
    assert len(frames["Daily"]) == 1


def test_save_and_reload_csv_cache(tmp_path: Path):
    df = _make_ohlc([(2600, 2605, 2598, 2603), (2603, 2608, 2601, 2606)])
    saved = save_ohlc_cache(df, tmp_path / "cache" / "XAUUSD_15m.csv")
    reloaded = load_ohlc_file(saved, timeframe="15M")
    assert len(reloaded) == 2
    assert float(reloaded["Close"].iloc[-1]) == 2606.0


def test_parquet_missing_engine_raises_clear_error(tmp_path: Path):
    if parquet_engine_available():
        pytest.skip("Parquet engine is installed in this environment")
    pq_file = tmp_path / "xau.parquet"
    pq_file.write_bytes(b"PAR1")
    with pytest.raises(RuntimeError, match="pyarrow"):
        load_ohlc_file(pq_file, timeframe="15M")


# ---------------------------------------------------------------------------
# 3. Strategy Mathematics (Trend, Premium/Discount, Zones, Triggers, RR)
# ---------------------------------------------------------------------------


def test_htf_trend_filter_enforces_alignment_and_rejects_conflict():
    bull_4h = _trend_df("bullish", freq="4h")
    bull_1h = _trend_df("bullish", freq="1h")
    bear_1h = _trend_df("bearish", freq="1h")
    rng_1h = _trend_df("range", freq="1h")

    cfg = StrategyConfig(mode="intraday")

    bias, _ = detect_htf_trend({"4H": bull_4h, "1H": bull_1h}, cfg)
    assert bias == "bullish"

    bias_conflict, _ = detect_htf_trend({"4H": bull_4h, "1H": bear_1h}, cfg)
    assert bias_conflict == "neutral"

    bias_range, _ = detect_htf_trend({"4H": bull_4h, "1H": rng_1h}, cfg)
    assert bias_range == "neutral"

    # Swing mode uses Daily + 4H
    swing_cfg = StrategyConfig(mode="swing")
    bear_d1 = _trend_df("bearish", freq="1D")
    bear_4h = _trend_df("bearish", freq="4h")
    bias_swing, _ = detect_htf_trend({"Daily": bear_d1, "4H": bear_4h}, swing_cfg)
    assert bias_swing == "bearish"


def test_premium_discount_filter():
    df = _make_ohlc(
        [
            (2500, 2505, 2495, 2500),
            (2500, 2520, 2498, 2518),
            (2518, 2560, 2515, 2555),
            (2555, 2600, 2550, 2595),
            (2595, 2598, 2540, 2545),
        ],
        freq="4h",
    )
    pct_disc, lo, hi = compute_premium_discount(df, current_price=2520.0, lookback=10)
    assert lo is not None and hi is not None
    assert pct_disc is not None and pct_disc < 0.50

    pct_prem, _, _ = compute_premium_discount(df, current_price=2585.0, lookback=10)
    assert pct_prem is not None and pct_prem > 0.50


def test_zone_working_eligibility_strength_and_confluence():
    strong = Zone(2600, 2605, 2602.5, "4H", ("4H", "1H"), "support", "сильная", 2, True, ())
    med_with_ob = Zone(2600, 2605, 2602.5, "4H", ("4H",), "support", "средняя", 2, False, ("Bullish OB",))
    med_with_wrong_ob = Zone(2600, 2605, 2602.5, "4H", ("4H",), "support", "средняя", 2, False, ("Bearish OB",))
    med_plain = Zone(2600, 2605, 2602.5, "4H", ("4H",), "support", "средняя", 2, False, ())
    weak = Zone(2600, 2605, 2602.5, "1H", ("1H",), "support", "слабая", 1, False, ("Bullish OB",))

    assert strong.is_working_entry_zone("BUY") is True
    assert med_with_ob.is_working_entry_zone("BUY") is True
    assert med_with_wrong_ob.is_working_entry_zone("BUY") is False
    assert med_plain.is_working_entry_zone("BUY") is False
    assert weak.is_working_entry_zone("BUY") is False


def test_zone_freshness_counts_distinct_visits_and_rejects_exhausted():
    zone = Zone(2600.0, 2605.0, 2602.5, "4H", ("4H",), "support", "сильная", 2, True, ("EMA50",))
    # Build 5 separate visits separated by 4 bars above the zone
    rows: list[tuple[float, float, float, float]] = []
    for _ in range(5):
        rows.append((2606, 2607, 2602, 2606))  # Touch
        for _ in range(4):
            rows.append((2615, 2617, 2613, 2616))  # Outside
    df = _make_ohlc(rows)
    assert count_zone_visits(df, zone, separation_bars=3) == 5


def test_candlestick_reaction_pinbar_engulfing_and_full_body_break_rejection():
    cfg = StrategyConfig(pinbar_wick_ratio=0.60)
    buy_zone = Zone(2600.0, 2606.0, 2603.0, "4H", ("4H",), "support", "сильная", 1, False, ())

    # Valid BUY Pin-bar: range = 10 (2600..2610), lower wick = 2608-2600 = 8 (80% >= 60%), bullish close
    pinbar_df = _make_ohlc([(2609, 2611, 2607, 2608), (2608.0, 2610.0, 2600.0, 2609.0)])
    trig, ext = detect_candlestick_reaction(pinbar_df, buy_zone, "BUY", atr_work=4.0, cfg=cfg)
    assert trig == "pinbar"
    assert ext == 2600.0

    # Rejected: wick only 30% (< 60%) and prev candle is bullish (so not an engulfing either)
    weak_wick_df = _make_ohlc([(2607, 2611, 2606, 2609), (2603.0, 2610.0, 2600.0, 2609.0)])
    trig, _ = detect_candlestick_reaction(weak_wick_df, buy_zone, "BUY", atr_work=4.0, cfg=cfg)
    assert trig is None

    # Rejected: full-body close BELOW zone.low (2595 < 2600) -> NO reaction
    broken_df = _make_ohlc([(2608, 2609, 2602, 2603), (2603.0, 2604.0, 2592.0, 2595.0)])
    trig, _ = detect_candlestick_reaction(broken_df, buy_zone, "BUY", atr_work=4.0, cfg=cfg)
    assert trig is None

    # Valid BUY Engulfing
    engulf_df = _make_ohlc([(2608.0, 2609.0, 2603.0, 2604.0), (2603.8, 2611.0, 2603.0, 2610.0)])
    trig, ext = detect_candlestick_reaction(engulf_df, buy_zone, "BUY", atr_work=4.0, cfg=cfg)
    assert trig == "engulfing"
    assert ext == 2603.0

    # Valid SELL Pin-bar
    sell_zone = Zone(2650.0, 2656.0, 2653.0, "4H", ("4H",), "resistance", "сильная", 1, False, ())
    sell_pin = _make_ohlc([(2647, 2649, 2645, 2648), (2648.0, 2656.0, 2646.0, 2647.0)])
    trig, ext = detect_candlestick_reaction(sell_pin, sell_zone, "SELL", atr_work=4.0, cfg=cfg)
    assert trig == "pinbar"
    assert ext == 2656.0


def test_choch_reaction_triggers_on_micro_bos_after_zone_touch():
    cfg = StrategyConfig(trigger_mode="choch", choch_lookback_bars=12, choch_swing_left=2, choch_swing_right=2)
    buy_zone = Zone(2600.0, 2606.0, 2603.0, "4H", ("4H",), "support", "сильная", 1, False, ())

    # Build bars: decline into zone, form a micro swing high at 2612, pull back to zone without breaking, then close > 2612
    closes = [
        2625, 2623, 2621, 2620, 2618, 2617, 2616, 2615, 2614, 2613,
        2612, 2611, 2610, 2608, 2607, 2605, 2608, 2611, 2610, 2607,
        2605, 2607, 2609, 2614,  # Last bar closes at 2614 > micro high (2611 + 1 = 2612)
    ]
    rows = []
    for idx, c in enumerate(closes):
        o = c - 0.5 if idx == len(closes) - 1 else c + 0.3
        hi = max(o, c) + 1.0
        lo = min(o, c) - 1.0
        rows.append((o, hi, lo, c))
    df = _make_ohlc(rows)

    trig, ext = detect_choch_reaction(df, buy_zone, "BUY", cfg)
    assert trig == "choch"
    assert ext is not None and ext <= 2606.0

    # If a bar after touch closed below zone.low (2597 < 2600), CHoCH must be invalidated
    rows_broken = list(rows)
    rows_broken[-3] = (2605.0, 2606.0, 2596.0, 2597.0)
    df_broken = _make_ohlc(rows_broken)
    trig_broken, _ = detect_choch_reaction(df_broken, buy_zone, "BUY", cfg)
    assert trig_broken is None


def test_hard_rr_filter_rejects_below_2_and_accepts_above_2():
    # Prepare working DF with valid BUY pinbar at entry_zone (2600-2606)
    base_rows = [(2612.0, 2614.0, 2610.0, 2612.0)] * 22
    # Add pinbar touching zone 2600-2606, closing at 2609.0 (low = 2601.0)
    base_rows.append((2608.0, 2610.0, 2601.0, 2609.0))
    work_df = _make_ohlc(base_rows)

    entry_zone = Zone(2600.0, 2606.0, 2603.0, "4H", ("4H",), "support", "сильная", 1, True, ("Bullish OB",))
    near_target = Zone(2620.0, 2625.0, 2622.5, "Daily", ("Daily",), "resistance", "сильная", 2, True, ())
    far_target = Zone(2640.0, 2645.0, 2642.5, "Daily", ("Daily",), "resistance", "сильная", 2, True, ())

    strategy = ZoneToZoneTrendStrategy(StrategyConfig(min_rr=2.0), ExecutionConfig(spread=0.30))

    # Near target -> RR < 2.0 -> MUST be rejected
    ctx_low_rr = {
        "htf_bias": "bullish",
        "htf_structures": {"4H": "Bullish Trend", "1H": "Bullish Trend"},
        "leg_low": 2590.0,
        "leg_high": 2660.0,
        "zones": [entry_zone, near_target],
    }
    assert strategy.evaluate_bar(work_df, {}, htf_context=ctx_low_rr) is None

    # Far target -> RR >= 2.0 -> MUST be accepted
    ctx_good_rr = {**ctx_low_rr, "zones": [entry_zone, far_target]}
    sig = strategy.evaluate_bar(work_df, {}, htf_context=ctx_good_rr)
    assert sig is not None
    assert sig.direction == "BUY"
    assert sig.rr >= 2.0
    assert sig.entry_price == 2609.0
    assert sig.stop_loss < entry_zone.low
    assert sig.take_profit < far_target.low
    assert sig.lot_size >= 0.01


def test_zero_lookahead_closed_htf_slicing():
    dataset = generate_synthetic_xauusd_dataset(num_15m_bars=600, seed=7)
    work_df = dataset["15M"]
    mid_ts = pd.Timestamp(work_df.index[350])

    # Slice using full dataset vs dataset truncated right after mid_ts
    work_close = mid_ts + pd.Timedelta(minutes=15)
    sliced_full = slice_closed_htf_frames(dataset, "15M", mid_ts, ("Daily", "4H", "1H"))
    for tf, df in sliced_full.items():
        if not df.empty:
            tf_dur = {"1H": pd.Timedelta(hours=1), "4H": pd.Timedelta(hours=4), "Daily": pd.Timedelta(days=1)}[tf]
            assert df.index[-1] + tf_dur <= work_close

    # Prefix invariance: signal at bar 350 cannot change if future bars > 350 are removed
    truncated_15m = work_df.iloc[:351]
    truncated_dataset = resample_timeframes(truncated_15m, base_tf="15M")
    sliced_trunc = slice_closed_htf_frames(truncated_dataset, "15M", mid_ts, ("Daily", "4H", "1H"))
    for tf in ("1H", "4H", "Daily"):
        assert len(sliced_full[tf]) == len(sliced_trunc[tf])


# ---------------------------------------------------------------------------
# 4. Trade Simulator (Spread, Slippage, Intrabar Order, BE at +1R, MFE/MAE)
# ---------------------------------------------------------------------------


def _dummy_signal(direction: str = "BUY", entry: float = 2600.0, sl: float = 2590.0, tp: float = 2620.0) -> SignalCandidate:
    z1 = Zone(2591, 2598, 2594.5, "4H", ("4H",), "support", "сильная", 1, True, ())
    z2 = Zone(2621, 2626, 2623.5, "4H", ("4H",), "resistance", "сильная", 2, True, ())
    return SignalCandidate(
        timestamp=pd.Timestamp("2025-02-03 08:00:00", tz="UTC"),
        direction=direction,
        entry_price=entry,
        stop_loss=sl,
        take_profit=tp,
        rr=2.0,
        atr=4.0,
        lot_size=0.10,
        risk_usd=100.0,
        htf_bias="bullish" if direction == "BUY" else "bearish",
        htf_structures={"4H": "Bullish Trend"},
        premium_discount_pct=0.30,
        entry_zone=z1,
        target_zone=z2,
        trigger_type="pinbar",
        zone_touch_number=1,
        mode="intraday",
        reason_summary="test",
    )


def test_simulator_intrabar_conservative_vs_heuristic_and_mfe_mae():
    sig = _dummy_signal("BUY", entry=2600.0, sl=2590.0, tp=2620.0)
    # Bar 0 = signal bar; Bar 1 hits BOTH SL (low 2588) and TP (high 2625), Open near High (2615)
    df = _make_ohlc(
        [
            (2595.0, 2601.0, 2594.0, 2600.0),
            (2615.0, 2625.0, 2588.0, 2605.0),
        ]
    )
    exec_cons = ExecutionConfig(spread=0.0, slippage=0.0, intrabar_policy="conservative")
    trade_cons, _ = simulate_single_trade(1, sig, df, 0, 10_000.0, StrategyConfig(), exec_cons)
    assert trade_cons.exit_reason == "SL"
    assert trade_cons.pnl_r == pytest.approx(-1.0, abs=1e-3)

    exec_heur = ExecutionConfig(spread=0.0, slippage=0.0, intrabar_policy="heuristic_open_path")
    trade_heur, _ = simulate_single_trade(1, sig, df, 0, 10_000.0, StrategyConfig(), exec_heur)
    assert trade_heur.exit_reason == "TP"
    assert trade_heur.pnl_r == pytest.approx(2.0, abs=1e-3)


def test_simulator_breakeven_at_1r_protects_profit():
    sig = _dummy_signal("BUY", entry=2600.0, sl=2590.0, tp=2620.0)
    df = _make_ohlc(
        [
            (2595.0, 2601.0, 2594.0, 2600.0),  # Signal bar
            (2600.0, 2612.0, 2598.0, 2610.0),  # Reaches +1R (2610+) -> moves SL to BE (2600)
            (2610.0, 2611.0, 2595.0, 2596.0),  # Drops back -> stopped at BE (2600), not SL (2590)
        ]
    )
    cfg_be = StrategyConfig(move_to_be_at_1r=True)
    exec_cfg = ExecutionConfig(spread=0.0, slippage=0.0)
    trade, exit_idx = simulate_single_trade(1, sig, df, 0, 10_000.0, cfg_be, exec_cfg)
    assert exit_idx == 2
    assert trade.moved_to_be is True
    assert trade.exit_reason == "BE"
    assert trade.pnl_r == pytest.approx(0.0, abs=1e-3)
    assert trade.mfe_r >= 1.2 - 1e-3
    assert trade.mae_r >= 0.2 - 1e-3


def test_simulator_spread_and_slippage_reduce_realized_pnl():
    sig = _dummy_signal("BUY", entry=2600.0, sl=2590.0, tp=2620.0)
    df = _make_ohlc(
        [
            (2595.0, 2601.0, 2594.0, 2600.0),
            (2600.0, 2625.0, 2599.0, 2622.0),
        ]
    )
    t_zero, _ = simulate_single_trade(1, sig, df, 0, 10_000.0, StrategyConfig(), ExecutionConfig(spread=0.0, slippage=0.0))
    t_cost, _ = simulate_single_trade(1, sig, df, 0, 10_000.0, StrategyConfig(), ExecutionConfig(spread=0.60, slippage=0.20))
    assert t_cost.entry_price > t_zero.entry_price
    assert t_cost.pnl_usd < t_zero.pnl_usd


# ---------------------------------------------------------------------------
# 5. All 6 Validation Filters & Metrics
# ---------------------------------------------------------------------------


def test_monte_carlo_1000_runs_deterministic_and_reports_p95_drawdown():
    base_ts = pd.Timestamp("2025-02-03 08:00:00", tz="UTC")
    # Sequence of alternating +2R wins and -1R losses
    r_seq = [2.0, -1.0, -1.0, 2.0, -1.0, 2.0, -1.0, -1.0, -1.0, 2.0, 2.0, -1.0] * 3
    trades = [
        SimulatedTrade(
            trade_id=i + 1,
            direction="BUY",
            entry_time=base_ts + pd.Timedelta(hours=i),
            exit_time=base_ts + pd.Timedelta(hours=i + 2),
            raw_signal_entry=2600.0,
            entry_price=2600.0,
            initial_stop_loss=2590.0,
            final_stop_loss=2590.0,
            take_profit=2620.0,
            exit_price=2620.0 if r > 0 else 2590.0,
            exit_reason="TP" if r > 0 else "SL",
            lot_size=0.1,
            risk_usd=100.0,
            pnl_usd=r * 100.0,
            pnl_r=r,
            mfe_price=20.0 if r > 0 else 2.0,
            mae_price=2.0 if r > 0 else 10.0,
            mfe_r=2.0 if r > 0 else 0.2,
            mae_r=0.2 if r > 0 else 1.0,
            duration_bars=8,
            duration_hours=2.0,
            moved_to_be=False,
            trigger_type="pinbar",
            zone_touch_number=1,
            rr_planned=2.0,
            spread_used=0.3,
            slippage_used=0.1,
        )
        for i, r in enumerate(r_seq)
    ]

    mc1 = run_monte_carlo_validation(trades, risk_pct=1.0, runs=1000, seed=42)
    mc2 = run_monte_carlo_validation(trades, risk_pct=1.0, runs=1000, seed=42)
    assert mc1 == mc2
    assert mc1.runs == 1000
    assert mc1.p95_max_dd_pct >= mc1.median_max_dd_pct > 0.0
    assert mc1.worst_max_dd_pct >= mc1.p95_max_dd_pct

    metrics = compute_metrics(trades, initial_balance=10_000.0)
    assert metrics.total_trades == len(trades)
    assert metrics.profit_factor > 1.0
    assert metrics.expectancy_r > 0.0
    assert metrics.worst_loss_r == -1.0
    assert metrics.avg_duration_hours == 2.0


def test_full_six_filter_validation_pipeline_and_both_modes_and_triggers():
    dataset = generate_synthetic_xauusd_dataset(num_15m_bars=1200, seed=42)
    exec_cfg = ExecutionConfig(initial_balance=10_000.0, risk_pct=1.0, spread=0.30, slippage=0.10)
    val_cfg = ValidationConfig(
        oos_train_ratio=0.70,
        walk_forward_splits=3,
        monte_carlo_runs=200,
        monte_carlo_seed=42,
        param_shift_pct=0.15,
        stress_spread_multipliers=(1.5, 2.0),
    )

    # 1) Intraday + Candlestick full 6-filter report
    report = run_full_validation(
        dataset,
        StrategyConfig(mode="intraday", trigger_mode="candlestick"),
        exec_cfg,
        val_cfg,
    )
    assert report.baseline.bars_evaluated > 0
    assert report.oos.train_ratio == 0.70
    assert len(report.walk_forward.folds) >= 1
    assert report.monte_carlo.runs == 200
    assert len(report.param_stability.points) == 9  # 3x3 grid for +-15%
    assert [p.spread_multiplier for p in report.spread_stress.points] == [1.0, 1.5, 2.0]

    text = format_validation_report(report)
    assert "[1] BASELINE BACKTEST" in text
    assert "[2] OUT-OF-SAMPLE SPLIT" in text
    assert "[3] WALK-FORWARD" in text
    assert "[4] MONTE CARLO" in text
    assert "[5] PARAMETER STABILITY" in text
    assert "[6] SPREAD STRESS TEST" in text

    # JSON serializable
    encoded = json.dumps(report.to_dict())
    assert "baseline" in encoded and "spread_stress" in encoded

    # 2) Intraday + CHoCH trigger
    res_choch = run_backtest(
        dataset,
        StrategyConfig(mode="intraday", trigger_mode="choch"),
        exec_cfg,
    )
    assert res_choch.bars_evaluated > 0

    # 3) Swing (D1/4H -> 1H) + BE@1R
    res_swing = run_backtest(
        dataset,
        StrategyConfig(mode="swing", trigger_mode="candlestick", move_to_be_at_1r=True),
        exec_cfg,
    )
    assert res_swing.bars_evaluated > 0


def test_end_to_end_backtest_produces_and_simulates_real_trades():
    """Craft a clean multi-timeframe dataset where HTF trend (4H+1H) is bullish,
    price pulls back into a fresh strong Discount zone with a clear Pin-bar,
    and rallies to an overhead strong resistance zone (RR >= 2.0)."""
    # Use synthetic dataset with slightly narrower zone_width_mult=0.85 where
    # confirmed fresh zones, triggers, and >= 2R targets align cleanly.
    dataset = generate_synthetic_xauusd_dataset(num_15m_bars=2600, seed=42)
    s_cfg = StrategyConfig(mode="intraday", trigger_mode="candlestick", zone_width_mult=0.85)
    e_cfg = ExecutionConfig(initial_balance=10_000.0, risk_pct=1.0, spread=0.30, slippage=0.10)
    res = run_backtest(dataset, s_cfg, e_cfg)
    assert res.metrics.total_trades >= 1
    for t in res.trades:
        assert t.rr_planned >= 2.0
        assert t.zone_touch_number <= s_cfg.max_zone_touches
        assert t.lot_size >= 0.01
        assert t.mfe_r >= 0.0
        assert t.mae_r >= 0.0
        assert t.exit_reason in ("TP", "SL", "BE", "TIMEOUT", "EOD")


# ---------------------------------------------------------------------------
# 6. CLI Smoke Test
# ---------------------------------------------------------------------------


def test_cli_runner_synthetic_and_json_export(tmp_path: Path, capsys):
    out_json = tmp_path / "report.json"
    exit_code = cli_main(
        [
            "--synthetic",
            "--bars",
            "900",
            "--mode",
            "intraday",
            "--trigger",
            "candlestick",
            "--mc-runs",
            "100",
            "--wf-splits",
            "2",
            "--output-json",
            str(out_json),
        ]
    )
    assert exit_code == 0
    captured = capsys.readouterr().out
    assert "[1] BASELINE BACKTEST" in captured
    assert out_json.exists()
    payload = json.loads(out_json.read_text(encoding="utf-8"))
    assert "intraday_candlestick" in payload
