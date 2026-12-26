"""
Deterministic trade simulator and performance metrics for XAUUSD Zone-to-Zone backtesting.

Features:
  - Realistic bid/ask spread + entry/stop slippage model
  - Intrabar SL/TP hit order (conservative SL-first default, or heuristic Open-path)
  - Optional move-to-breakeven at +1R
  - MFE / MAE tracking in price and R-multiples
  - Zero look-ahead HTF slicing with per-HTF-bar context caching for speed
"""

from __future__ import annotations

from dataclasses import asdict, dataclass
from typing import Mapping

import numpy as np
import pandas as pd

from app.backtest.config import ExecutionConfig, StrategyConfig
from app.backtest.data_loader import TF_DURATIONS
from app.backtest.strategy import (
    SignalCandidate,
    ZoneToZoneTrendStrategy,
    calculate_lot_size,
    slice_closed_htf_frames,
)


@dataclass(frozen=True)
class SimulatedTrade:
    """Completed simulated trade with execution details and excursions."""

    trade_id: int
    direction: str                     # "BUY" | "SELL"
    entry_time: pd.Timestamp
    exit_time: pd.Timestamp
    raw_signal_entry: float
    entry_price: float                 # Actual fill including spread/2 + slippage
    initial_stop_loss: float
    final_stop_loss: float
    take_profit: float
    exit_price: float
    exit_reason: str                   # "TP" | "SL" | "BE" | "TIMEOUT" | "EOD"
    lot_size: float
    risk_usd: float
    pnl_usd: float
    pnl_r: float
    mfe_price: float
    mae_price: float
    mfe_r: float
    mae_r: float
    duration_bars: int
    duration_hours: float
    moved_to_be: bool
    trigger_type: str
    zone_touch_number: int
    rr_planned: float
    spread_used: float
    slippage_used: float

    def to_dict(self) -> dict:
        data = asdict(self)
        data["entry_time"] = self.entry_time.isoformat()
        data["exit_time"] = self.exit_time.isoformat()
        return data


@dataclass(frozen=True)
class BacktestMetrics:
    """Summary performance report metrics."""

    total_trades: int
    wins: int
    losses: int
    breakevens: int
    win_rate_pct: float
    profit_factor: float
    expectancy_r: float
    total_return_r: float
    total_pnl_usd: float
    total_return_pct: float
    max_drawdown_pct: float
    max_drawdown_r: float
    worst_loss_r: float
    worst_loss_usd: float
    avg_duration_hours: float
    avg_duration_bars: float
    avg_mfe_r: float
    avg_mae_r: float
    initial_balance: float
    final_balance: float

    def to_dict(self) -> dict:
        data = asdict(self)
        if np.isinf(data["profit_factor"]):
            data["profit_factor"] = None
        return data


@dataclass(frozen=True)
class BacktestResult:
    """Full output of a single backtest run."""

    strategy_config: StrategyConfig
    exec_config: ExecutionConfig
    trades: list[SimulatedTrade]
    metrics: BacktestMetrics
    equity_curve: list[tuple[pd.Timestamp, float, float]]
    bars_evaluated: int
    signals_generated: int

    def to_dict(self) -> dict:
        return {
            "strategy_config": asdict(self.strategy_config),
            "exec_config": asdict(self.exec_config),
            "metrics": self.metrics.to_dict(),
            "bars_evaluated": self.bars_evaluated,
            "signals_generated": self.signals_generated,
            "trades_count": len(self.trades),
            "trades": [t.to_dict() for t in self.trades],
        }


def compute_metrics(
    trades: list[SimulatedTrade],
    initial_balance: float,
    equity_curve: list[tuple[pd.Timestamp, float, float]] | None = None,
) -> BacktestMetrics:
    """Calculate standard performance metrics from simulated trades."""
    total = len(trades)
    if total == 0:
        return BacktestMetrics(
            total_trades=0,
            wins=0,
            losses=0,
            breakevens=0,
            win_rate_pct=0.0,
            profit_factor=0.0,
            expectancy_r=0.0,
            total_return_r=0.0,
            total_pnl_usd=0.0,
            total_return_pct=0.0,
            max_drawdown_pct=0.0,
            max_drawdown_r=0.0,
            worst_loss_r=0.0,
            worst_loss_usd=0.0,
            avg_duration_hours=0.0,
            avg_duration_bars=0.0,
            avg_mfe_r=0.0,
            avg_mae_r=0.0,
            initial_balance=round(initial_balance, 2),
            final_balance=round(initial_balance, 2),
        )

    pnls_usd = [t.pnl_usd for t in trades]
    pnls_r = [t.pnl_r for t in trades]

    wins = sum(1 for p in pnls_usd if p > 1e-9)
    losses = sum(1 for p in pnls_usd if p < -1e-9)
    breakevens = total - wins - losses

    gross_profit = sum(p for p in pnls_usd if p > 0)
    gross_loss = abs(sum(p for p in pnls_usd if p < 0))

    if gross_loss > 0:
        pf = gross_profit / gross_loss
    elif gross_profit > 0:
        pf = float("inf")
    else:
        pf = 0.0

    # Equity and R drawdown
    balance = float(initial_balance)
    peak_balance = balance
    max_dd_pct = 0.0
    cum_r = 0.0
    peak_r = 0.0
    max_dd_r = 0.0

    for t in trades:
        balance += t.pnl_usd
        if balance > peak_balance:
            peak_balance = balance
        if peak_balance > 0:
            dd_pct = (peak_balance - balance) / peak_balance * 100.0
            if dd_pct > max_dd_pct:
                max_dd_pct = dd_pct

        cum_r += t.pnl_r
        if cum_r > peak_r:
            peak_r = cum_r
        dd_r = peak_r - cum_r
        if dd_r > max_dd_r:
            max_dd_r = dd_r

    if equity_curve:
        curve_max_dd = max((pt[2] for pt in equity_curve), default=0.0)
        max_dd_pct = max(max_dd_pct, curve_max_dd)

    total_pnl_usd = sum(pnls_usd)
    final_balance = initial_balance + total_pnl_usd
    total_return_pct = (total_pnl_usd / initial_balance * 100.0) if initial_balance > 0 else 0.0

    worst_loss_r = min(0.0, min(pnls_r))
    worst_loss_usd = min(0.0, min(pnls_usd))

    return BacktestMetrics(
        total_trades=total,
        wins=wins,
        losses=losses,
        breakevens=breakevens,
        win_rate_pct=round(wins / total * 100.0, 2),
        profit_factor=round(pf, 3) if np.isfinite(pf) else float("inf"),
        expectancy_r=round(float(np.mean(pnls_r)), 4),
        total_return_r=round(float(np.sum(pnls_r)), 3),
        total_pnl_usd=round(total_pnl_usd, 2),
        total_return_pct=round(total_return_pct, 2),
        max_drawdown_pct=round(max_dd_pct, 2),
        max_drawdown_r=round(max_dd_r, 3),
        worst_loss_r=round(worst_loss_r, 3),
        worst_loss_usd=round(worst_loss_usd, 2),
        avg_duration_hours=round(float(np.mean([t.duration_hours for t in trades])), 2),
        avg_duration_bars=round(float(np.mean([t.duration_bars for t in trades])), 2),
        avg_mfe_r=round(float(np.mean([t.mfe_r for t in trades])), 3),
        avg_mae_r=round(float(np.mean([t.mae_r for t in trades])), 3),
        initial_balance=round(initial_balance, 2),
        final_balance=round(final_balance, 2),
    )


def simulate_single_trade(
    trade_id: int,
    signal: SignalCandidate,
    work_df: pd.DataFrame,
    entry_idx: int,
    account_balance: float,
    strategy_cfg: StrategyConfig,
    exec_cfg: ExecutionConfig,
) -> tuple[SimulatedTrade, int] | None:
    """Simulate a single trade starting from the bar AFTER `entry_idx`.

    Returns (SimulatedTrade, exit_bar_idx), or None if no subsequent bar exists.
    """
    n = len(work_df)
    if entry_idx >= n - 1:
        return None

    half_spread = exec_cfg.spread / 2.0
    slippage = exec_cfg.slippage
    is_buy = signal.direction == "BUY"

    # Execution price at close of reaction candle
    if is_buy:
        entry_fill = signal.entry_price + half_spread + slippage
        initial_risk = entry_fill - signal.stop_loss
    else:
        entry_fill = signal.entry_price - half_spread - slippage
        initial_risk = signal.stop_loss - entry_fill

    if initial_risk <= 0.0:
        return None

    lot_calc = calculate_lot_size(
        account_balance=account_balance,
        risk_pct=exec_cfg.risk_pct,
        entry_price=entry_fill,
        stop_loss=signal.stop_loss,
        contract_size=exec_cfg.contract_size,
        min_lot=exec_cfg.min_lot,
        lot_step=exec_cfg.lot_step,
    )
    lot_size = lot_calc.lot_size
    if lot_size <= 0.0:
        return None

    current_sl = float(signal.stop_loss)
    tp = float(signal.take_profit)
    moved_to_be = False

    max_favorable = 0.0
    max_adverse = 0.0

    opens = work_df["Open"].to_numpy(dtype=float)
    highs = work_df["High"].to_numpy(dtype=float)
    lows = work_df["Low"].to_numpy(dtype=float)
    closes = work_df["Close"].to_numpy(dtype=float)
    index = work_df.index

    last_bar_idx = n - 1
    if exec_cfg.max_hold_bars is not None:
        last_bar_idx = min(last_bar_idx, entry_idx + exec_cfg.max_hold_bars)

    exit_idx = last_bar_idx
    exit_price: float | None = None
    exit_reason = "EOD"

    for j in range(entry_idx + 1, last_bar_idx + 1):
        o, h, l, c = opens[j], highs[j], lows[j], closes[j]

        if is_buy:
            # Closing a BUY sells at Bid (= mid - half_spread)
            b_open = o - half_spread
            b_high = h - half_spread
            b_low = l - half_spread
            b_close = c - half_spread

            # 1. Gap open checks
            if b_open <= current_sl:
                exit_price = b_open - slippage
                exit_reason = "BE" if moved_to_be else "SL"
                exit_idx = j
                max_adverse = max(max_adverse, max(0.0, entry_fill - exit_price))
                break
            if b_open >= tp:
                exit_price = b_open
                exit_reason = "TP"
                exit_idx = j
                max_favorable = max(max_favorable, max(0.0, exit_price - entry_fill))
                break

            hit_sl = b_low <= current_sl
            hit_tp = b_high >= tp

            if hit_sl and hit_tp:
                if exec_cfg.intrabar_policy == "heuristic_open_path":
                    # Whichever extreme is closer to Open is assumed visited first
                    sl_first = abs(o - l) <= abs(o - h)
                else:
                    sl_first = True

                if sl_first:
                    exit_price = current_sl - slippage
                    exit_reason = "BE" if moved_to_be else "SL"
                    max_adverse = max(max_adverse, max(0.0, entry_fill - exit_price))
                else:
                    exit_price = tp
                    exit_reason = "TP"
                    max_favorable = max(max_favorable, max(0.0, exit_price - entry_fill))
                exit_idx = j
                break

            if hit_sl:
                exit_price = current_sl - slippage
                exit_reason = "BE" if moved_to_be else "SL"
                exit_idx = j
                max_adverse = max(max_adverse, max(0.0, entry_fill - exit_price))
                break

            if hit_tp:
                exit_price = tp
                exit_reason = "TP"
                exit_idx = j
                max_favorable = max(max_favorable, max(0.0, exit_price - entry_fill))
                break

            # Still open through bar j: update excursions
            max_favorable = max(max_favorable, max(0.0, b_high - entry_fill))
            max_adverse = max(max_adverse, max(0.0, entry_fill - b_low))

            # Optional move to breakeven at +1R (takes effect from next bar)
            if strategy_cfg.move_to_be_at_1r and not moved_to_be:
                if b_high >= entry_fill + initial_risk:
                    current_sl = entry_fill
                    moved_to_be = True

            if j == last_bar_idx:
                exit_price = b_close - slippage
                exit_reason = "TIMEOUT" if (exec_cfg.max_hold_bars is not None and j < n - 1) else "EOD"
                exit_idx = j
        else:
            # Closing a SELL buys at Ask (= mid + half_spread)
            a_open = o + half_spread
            a_high = h + half_spread
            a_low = l + half_spread
            a_close = c + half_spread

            # 1. Gap open checks
            if a_open >= current_sl:
                exit_price = a_open + slippage
                exit_reason = "BE" if moved_to_be else "SL"
                exit_idx = j
                max_adverse = max(max_adverse, max(0.0, exit_price - entry_fill))
                break
            if a_open <= tp:
                exit_price = a_open
                exit_reason = "TP"
                exit_idx = j
                max_favorable = max(max_favorable, max(0.0, entry_fill - exit_price))
                break

            hit_sl = a_high >= current_sl
            hit_tp = a_low <= tp

            if hit_sl and hit_tp:
                if exec_cfg.intrabar_policy == "heuristic_open_path":
                    sl_first = abs(o - h) <= abs(o - l)
                else:
                    sl_first = True

                if sl_first:
                    exit_price = current_sl + slippage
                    exit_reason = "BE" if moved_to_be else "SL"
                    max_adverse = max(max_adverse, max(0.0, exit_price - entry_fill))
                else:
                    exit_price = tp
                    exit_reason = "TP"
                    max_favorable = max(max_favorable, max(0.0, entry_fill - exit_price))
                exit_idx = j
                break

            if hit_sl:
                exit_price = current_sl + slippage
                exit_reason = "BE" if moved_to_be else "SL"
                exit_idx = j
                max_adverse = max(max_adverse, max(0.0, exit_price - entry_fill))
                break

            if hit_tp:
                exit_price = tp
                exit_reason = "TP"
                exit_idx = j
                max_favorable = max(max_favorable, max(0.0, entry_fill - exit_price))
                break

            max_favorable = max(max_favorable, max(0.0, entry_fill - a_low))
            max_adverse = max(max_adverse, max(0.0, a_high - entry_fill))

            if strategy_cfg.move_to_be_at_1r and not moved_to_be:
                if a_low <= entry_fill - initial_risk:
                    current_sl = entry_fill
                    moved_to_be = True

            if j == last_bar_idx:
                exit_price = a_close + slippage
                exit_reason = "TIMEOUT" if (exec_cfg.max_hold_bars is not None and j < n - 1) else "EOD"
                exit_idx = j

    assert exit_price is not None
    price_diff = (exit_price - entry_fill) if is_buy else (entry_fill - exit_price)
    pnl_usd = price_diff * lot_size * exec_cfg.contract_size
    pnl_r = price_diff / initial_risk

    entry_time = pd.Timestamp(index[entry_idx])
    exit_time = pd.Timestamp(index[exit_idx])
    duration_bars = exit_idx - entry_idx
    duration_hours = max(0.0, (exit_time - entry_time).total_seconds() / 3600.0)

    trade = SimulatedTrade(
        trade_id=trade_id,
        direction=signal.direction,
        entry_time=entry_time,
        exit_time=exit_time,
        raw_signal_entry=round(signal.entry_price, 2),
        entry_price=round(entry_fill, 2),
        initial_stop_loss=round(signal.stop_loss, 2),
        final_stop_loss=round(current_sl, 2),
        take_profit=round(tp, 2),
        exit_price=round(exit_price, 2),
        exit_reason=exit_reason,
        lot_size=lot_size,
        risk_usd=round(initial_risk * lot_size * exec_cfg.contract_size, 2),
        pnl_usd=round(pnl_usd, 2),
        pnl_r=round(pnl_r, 4),
        mfe_price=round(max_favorable, 4),
        mae_price=round(max_adverse, 4),
        mfe_r=round(max_favorable / initial_risk, 4),
        mae_r=round(max_adverse / initial_risk, 4),
        duration_bars=duration_bars,
        duration_hours=round(duration_hours, 2),
        moved_to_be=moved_to_be,
        trigger_type=signal.trigger_type,
        zone_touch_number=signal.zone_touch_number,
        rr_planned=signal.rr,
        spread_used=exec_cfg.spread,
        slippage_used=exec_cfg.slippage,
    )
    return trade, exit_idx


def run_backtest(
    frames: Mapping[str, pd.DataFrame],
    strategy_cfg: StrategyConfig | None = None,
    exec_cfg: ExecutionConfig | None = None,
    start_ts: pd.Timestamp | None = None,
    end_ts: pd.Timestamp | None = None,
    htf_ctx_cache: dict[tuple[int, ...], dict] | None = None,
) -> BacktestResult:
    """Execute a chronological, leak-free backtest over `frames`.

    `start_ts` / `end_ts` restrict the active trading window while keeping
    earlier bars available for HTF/ATR warmup (essential for OOS and Walk-Forward).
    `htf_ctx_cache` optionally shares leak-free closed-HTF context dicts across
    validation runs that share the same StrategyConfig geometry.
    """
    s_cfg = strategy_cfg or StrategyConfig()
    e_cfg = exec_cfg or ExecutionConfig()
    strategy = ZoneToZoneTrendStrategy(config=s_cfg, exec_config=e_cfg)

    work_tf = s_cfg.working_tf
    full_work_df = frames.get(work_tf)
    if full_work_df is None or full_work_df.empty:
        raise ValueError(f"Missing working timeframe {work_tf!r} in dataset.")

    # Slice working frame up to end_ts so trades cannot bleed past a validation fold
    if end_ts is not None:
        end_pos = int(full_work_df.index.searchsorted(end_ts, side="right"))
        work_df = full_work_df.iloc[:end_pos]
    else:
        work_df = full_work_df

    n = len(work_df)
    warmup = max(60, s_cfg.atr_period + 25)
    start_idx = warmup
    if start_ts is not None:
        ts_idx = int(work_df.index.searchsorted(start_ts, side="left"))
        start_idx = max(warmup, ts_idx)

    required_htfs = tuple(dict.fromkeys((*s_cfg.trend_tfs, *s_cfg.zone_tfs, s_cfg.impulse_tf)))

    balance = float(e_cfg.initial_balance)
    peak_balance = balance
    equity_curve: list[tuple[pd.Timestamp, float, float]] = []
    trades: list[SimulatedTrade] = []

    bars_evaluated = 0
    signals_generated = 0
    next_allowed_idx = start_idx

    # Precompute causal rolling ATR(period) once over work_df (zero look-ahead)
    w_high = work_df["High"].to_numpy(dtype=float)
    w_low = work_df["Low"].to_numpy(dtype=float)
    w_close = work_df["Close"].to_numpy(dtype=float)
    tr = np.empty(n, dtype=float)
    tr[0] = w_high[0] - w_low[0] if n > 0 else 0.0
    if n > 1:
        tr[1:] = np.maximum(
            w_high[1:] - w_low[1:],
            np.maximum(np.abs(w_high[1:] - w_close[:-1]), np.abs(w_low[1:] - w_close[:-1])),
        )
    atr_series = pd.Series(tr).rolling(s_cfg.atr_period).mean().to_numpy(dtype=float)

    local_cache: dict[tuple[int, ...], dict] = htf_ctx_cache if htf_ctx_cache is not None else {}

    work_index = work_df.index

    for i in range(start_idx, n - 1):
        if i < next_allowed_idx:
            continue

        bars_evaluated += 1
        bar_ts = pd.Timestamp(work_index[i])
        htf_slices = slice_closed_htf_frames(frames, work_tf, bar_ts, required_htfs)
        htf_key = tuple(len(htf_slices.get(tf, ())) for tf in required_htfs)

        ctx = local_cache.get(htf_key)
        if ctx is None:
            ctx = strategy.build_htf_context(htf_slices, float(w_close[i]))
            local_cache[htf_key] = ctx

        if ctx["htf_bias"] not in ("bullish", "bearish"):
            continue

        work_slice = work_df.iloc[max(0, i - 240) : i + 1]
        signal = strategy.evaluate_bar(
            work_df=work_slice,
            htf_frames=htf_slices,
            account_balance=balance,
            spread=e_cfg.spread,
            htf_context=ctx,
            precomputed_atr=float(atr_series[i]),
        )
        if signal is None:
            continue

        signals_generated += 1
        sim = simulate_single_trade(
            trade_id=len(trades) + 1,
            signal=signal,
            work_df=work_df,
            entry_idx=i,
            account_balance=balance,
            strategy_cfg=s_cfg,
            exec_cfg=e_cfg,
        )
        if sim is None:
            continue

        trade, exit_idx = sim
        trades.append(trade)
        balance += trade.pnl_usd
        if balance > peak_balance:
            peak_balance = balance
        dd_pct = ((peak_balance - balance) / peak_balance * 100.0) if peak_balance > 0 else 0.0
        equity_curve.append((trade.exit_time, round(balance, 2), round(dd_pct, 2)))

        if not e_cfg.allow_overlapping_trades:
            next_allowed_idx = max(exit_idx + 1, i + s_cfg.cooldown_bars)
        else:
            next_allowed_idx = i + s_cfg.cooldown_bars

    metrics = compute_metrics(trades, initial_balance=e_cfg.initial_balance, equity_curve=equity_curve)
    return BacktestResult(
        strategy_config=s_cfg,
        exec_config=e_cfg,
        trades=trades,
        metrics=metrics,
        equity_curve=equity_curve,
        bars_evaluated=bars_evaluated,
        signals_generated=signals_generated,
    )
