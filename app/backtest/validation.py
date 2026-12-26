"""
6-filter validation framework for XAUUSD Zone-to-Zone Trend strategy:
  1) Baseline backtest
  2) Out-of-Sample split (chronological train / test)
  3) Walk-Forward analysis (sliding train + test windows)
  4) Monte Carlo trade-order permutation (1000 runs -> 95% worst drawdown)
  5) Parameter Stability check (zone_width_mult & sl_atr_buffer shifted +-15%)
  6) Spread Stress Test (1.5x and 2.0x spread)
"""

from __future__ import annotations

from dataclasses import asdict, dataclass
from typing import Mapping

import numpy as np
import pandas as pd

from app.backtest.config import ExecutionConfig, StrategyConfig, ValidationConfig
from app.backtest.simulator import (
    BacktestMetrics,
    BacktestResult,
    SimulatedTrade,
    compute_metrics,
    run_backtest,
)


@dataclass(frozen=True)
class OOSReport:
    split_timestamp: pd.Timestamp
    train_ratio: float
    train_metrics: BacktestMetrics
    test_metrics: BacktestMetrics

    def to_dict(self) -> dict:
        return {
            "split_timestamp": self.split_timestamp.isoformat(),
            "train_ratio": self.train_ratio,
            "train_metrics": self.train_metrics.to_dict(),
            "test_metrics": self.test_metrics.to_dict(),
        }


@dataclass(frozen=True)
class WalkForwardFold:
    fold_index: int
    train_start: pd.Timestamp
    train_end: pd.Timestamp
    test_start: pd.Timestamp
    test_end: pd.Timestamp
    train_metrics: BacktestMetrics
    test_metrics: BacktestMetrics

    def to_dict(self) -> dict:
        return {
            "fold_index": self.fold_index,
            "train_start": self.train_start.isoformat(),
            "train_end": self.train_end.isoformat(),
            "test_start": self.test_start.isoformat(),
            "test_end": self.test_end.isoformat(),
            "train_metrics": self.train_metrics.to_dict(),
            "test_metrics": self.test_metrics.to_dict(),
        }


@dataclass(frozen=True)
class WalkForwardReport:
    folds: list[WalkForwardFold]
    combined_oos_metrics: BacktestMetrics

    def to_dict(self) -> dict:
        return {
            "folds": [f.to_dict() for f in self.folds],
            "combined_oos_metrics": self.combined_oos_metrics.to_dict(),
        }


@dataclass(frozen=True)
class MonteCarloReport:
    runs: int
    seed: int
    trades_count: int
    median_max_dd_pct: float
    p95_max_dd_pct: float              # 95% worst drawdown
    p99_max_dd_pct: float
    worst_max_dd_pct: float
    p95_max_dd_r: float
    median_return_pct: float
    p05_return_pct: float
    prob_loss_pct: float

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass(frozen=True)
class ParamStabilityPoint:
    zone_width_mult: float
    sl_atr_buffer: float
    metrics: BacktestMetrics

    def to_dict(self) -> dict:
        return {
            "zone_width_mult": self.zone_width_mult,
            "sl_atr_buffer": self.sl_atr_buffer,
            "metrics": self.metrics.to_dict(),
        }


@dataclass(frozen=True)
class ParamStabilityReport:
    shift_pct: float
    points: list[ParamStabilityPoint]
    profitable_variants: int
    total_variants: int
    min_profit_factor: float
    median_profit_factor: float

    def to_dict(self) -> dict:
        return {
            "shift_pct": self.shift_pct,
            "points": [p.to_dict() for p in self.points],
            "profitable_variants": self.profitable_variants,
            "total_variants": self.total_variants,
            "min_profit_factor": None if np.isinf(self.min_profit_factor) else self.min_profit_factor,
            "median_profit_factor": None if np.isinf(self.median_profit_factor) else self.median_profit_factor,
        }


@dataclass(frozen=True)
class SpreadStressPoint:
    spread_multiplier: float
    spread_value: float
    metrics: BacktestMetrics

    def to_dict(self) -> dict:
        return {
            "spread_multiplier": self.spread_multiplier,
            "spread_value": self.spread_value,
            "metrics": self.metrics.to_dict(),
        }


@dataclass(frozen=True)
class SpreadStressReport:
    base_spread: float
    points: list[SpreadStressPoint]

    def to_dict(self) -> dict:
        return {
            "base_spread": self.base_spread,
            "points": [p.to_dict() for p in self.points],
        }


@dataclass(frozen=True)
class FullValidationReport:
    """Aggregated output of all 6 validation filters."""

    baseline: BacktestResult
    oos: OOSReport
    walk_forward: WalkForwardReport
    monte_carlo: MonteCarloReport
    param_stability: ParamStabilityReport
    spread_stress: SpreadStressReport

    def to_dict(self) -> dict:
        return {
            "baseline": self.baseline.to_dict(),
            "oos": self.oos.to_dict(),
            "walk_forward": self.walk_forward.to_dict(),
            "monte_carlo": self.monte_carlo.to_dict(),
            "param_stability": self.param_stability.to_dict(),
            "spread_stress": self.spread_stress.to_dict(),
        }


# ---------------------------------------------------------------------------
# Filter 2: Out-of-Sample (chronological train / test split)
# ---------------------------------------------------------------------------


def run_oos_validation(
    frames: Mapping[str, pd.DataFrame],
    strategy_cfg: StrategyConfig,
    exec_cfg: ExecutionConfig,
    train_ratio: float = 0.70,
    htf_ctx_cache: dict[tuple[int, ...], dict] | None = None,
) -> OOSReport:
    work_df = frames[strategy_cfg.working_tf]
    warmup = max(60, strategy_cfg.atr_period + 25)
    usable = len(work_df) - warmup
    if usable < 20:
        raise ValueError("Not enough working bars for Out-of-Sample split.")

    split_idx = warmup + int(usable * train_ratio)
    split_idx = max(warmup + 5, min(len(work_df) - 5, split_idx))
    split_ts = pd.Timestamp(work_df.index[split_idx])
    train_end_ts = pd.Timestamp(work_df.index[split_idx - 1])

    shared_cache = htf_ctx_cache if htf_ctx_cache is not None else {}
    train_res = run_backtest(
        frames, strategy_cfg, exec_cfg, end_ts=train_end_ts, htf_ctx_cache=shared_cache
    )
    test_res = run_backtest(
        frames, strategy_cfg, exec_cfg, start_ts=split_ts, htf_ctx_cache=shared_cache
    )

    return OOSReport(
        split_timestamp=split_ts,
        train_ratio=train_ratio,
        train_metrics=train_res.metrics,
        test_metrics=test_res.metrics,
    )


# ---------------------------------------------------------------------------
# Filter 3: Walk-Forward Analysis (sliding windows)
# ---------------------------------------------------------------------------


def run_walk_forward_validation(
    frames: Mapping[str, pd.DataFrame],
    strategy_cfg: StrategyConfig,
    exec_cfg: ExecutionConfig,
    splits: int = 4,
    train_ratio: float = 0.65,
    htf_ctx_cache: dict[tuple[int, ...], dict] | None = None,
) -> WalkForwardReport:
    work_df = frames[strategy_cfg.working_tf]
    warmup = max(60, strategy_cfg.atr_period + 25)
    usable = len(work_df) - warmup
    n_splits = max(1, int(splits))

    if usable < n_splits * 10:
        n_splits = max(1, usable // 10)

    # Sliding windows: each fold occupies a contiguous window of length window_len,
    # advancing by test_len so test slices partition the OOS period cleanly without overlap.
    # Total bars covered = train_len + n_splits * test_len == usable
    ratio = min(0.85, max(0.30, train_ratio))
    test_len = max(5, int(usable / (n_splits + ratio / (1.0 - ratio))))
    train_len = max(10, usable - n_splits * test_len)

    shared_cache = htf_ctx_cache if htf_ctx_cache is not None else {}
    folds: list[WalkForwardFold] = []
    all_oos_trades: list[SimulatedTrade] = []

    for fold_idx in range(n_splits):
        tr_start_i = warmup + fold_idx * test_len
        tr_end_i = min(len(work_df) - 2, tr_start_i + train_len - 1)
        te_start_i = tr_end_i + 1
        te_end_i = (
            len(work_df) - 1
            if fold_idx == n_splits - 1
            else min(len(work_df) - 1, te_start_i + test_len - 1)
        )
        if te_start_i >= te_end_i:
            break

        tr_start = pd.Timestamp(work_df.index[tr_start_i])
        tr_end = pd.Timestamp(work_df.index[tr_end_i])
        te_start = pd.Timestamp(work_df.index[te_start_i])
        te_end = pd.Timestamp(work_df.index[te_end_i])

        train_res = run_backtest(
            frames, strategy_cfg, exec_cfg, start_ts=tr_start, end_ts=tr_end, htf_ctx_cache=shared_cache
        )
        test_res = run_backtest(
            frames, strategy_cfg, exec_cfg, start_ts=te_start, end_ts=te_end, htf_ctx_cache=shared_cache
        )
        all_oos_trades.extend(test_res.trades)

        folds.append(
            WalkForwardFold(
                fold_index=fold_idx + 1,
                train_start=tr_start,
                train_end=tr_end,
                test_start=te_start,
                test_end=te_end,
                train_metrics=train_res.metrics,
                test_metrics=test_res.metrics,
            )
        )

    combined_oos = compute_metrics(all_oos_trades, initial_balance=exec_cfg.initial_balance)
    return WalkForwardReport(folds=folds, combined_oos_metrics=combined_oos)


# ---------------------------------------------------------------------------
# Filter 4: Monte Carlo (1000 permutations -> 95% worst drawdown)
# ---------------------------------------------------------------------------


def run_monte_carlo_validation(
    trades: list[SimulatedTrade],
    risk_pct: float = 1.0,
    runs: int = 1000,
    seed: int = 42,
) -> MonteCarloReport:
    n_trades = len(trades)
    if n_trades == 0 or runs <= 0:
        return MonteCarloReport(
            runs=runs,
            seed=seed,
            trades_count=n_trades,
            median_max_dd_pct=0.0,
            p95_max_dd_pct=0.0,
            p99_max_dd_pct=0.0,
            worst_max_dd_pct=0.0,
            p95_max_dd_r=0.0,
            median_return_pct=0.0,
            p05_return_pct=0.0,
            prob_loss_pct=0.0,
        )

    r_values = np.array([t.pnl_r for t in trades], dtype=float)
    risk_frac = float(risk_pct) / 100.0
    rng = np.random.default_rng(seed)

    max_dds_pct = np.empty(runs, dtype=float)
    max_dds_r = np.empty(runs, dtype=float)
    final_returns_pct = np.empty(runs, dtype=float)

    for k in range(runs):
        perm = rng.permutation(r_values)

        # Compounded equity path starting from 1.0
        factors = np.maximum(0.01, 1.0 + perm * risk_frac)
        equity = np.concatenate(([1.0], np.cumprod(factors)))
        peaks = np.maximum.accumulate(equity)
        dds = (peaks - equity) / peaks * 100.0
        max_dds_pct[k] = float(dds.max())
        final_returns_pct[k] = float((equity[-1] - 1.0) * 100.0)

        # Pure R-multiple drawdown path
        cum_r = np.concatenate(([0.0], np.cumsum(perm)))
        peaks_r = np.maximum.accumulate(cum_r)
        max_dds_r[k] = float((peaks_r - cum_r).max())

    return MonteCarloReport(
        runs=runs,
        seed=seed,
        trades_count=n_trades,
        median_max_dd_pct=round(float(np.percentile(max_dds_pct, 50)), 2),
        p95_max_dd_pct=round(float(np.percentile(max_dds_pct, 95)), 2),
        p99_max_dd_pct=round(float(np.percentile(max_dds_pct, 99)), 2),
        worst_max_dd_pct=round(float(max_dds_pct.max()), 2),
        p95_max_dd_r=round(float(np.percentile(max_dds_r, 95)), 3),
        median_return_pct=round(float(np.percentile(final_returns_pct, 50)), 2),
        p05_return_pct=round(float(np.percentile(final_returns_pct, 5)), 2),
        prob_loss_pct=round(float(np.mean(final_returns_pct < 0.0) * 100.0), 2),
    )


# ---------------------------------------------------------------------------
# Filter 5: Parameter Stability (+-15% on zone width and ATR buffer)
# ---------------------------------------------------------------------------


def run_param_stability_validation(
    frames: Mapping[str, pd.DataFrame],
    strategy_cfg: StrategyConfig,
    exec_cfg: ExecutionConfig,
    shift_pct: float = 0.15,
    base_htf_ctx_cache: dict[tuple[int, ...], dict] | None = None,
    htf_caches_by_width: dict[float, dict[tuple[int, ...], dict]] | None = None,
) -> ParamStabilityReport:
    shifts = (1.0 - shift_pct, 1.0, 1.0 + shift_pct)
    points: list[ParamStabilityPoint] = []

    for w_mult in shifts:
        new_width = round(strategy_cfg.zone_width_mult * w_mult, 4)
        # sl_atr_buffer does not alter HTF trend/zones, so all 3 buffer values share one cache
        if htf_caches_by_width is not None:
            width_cache = htf_caches_by_width.setdefault(new_width, {})
        elif abs(w_mult - 1.0) < 1e-9 and base_htf_ctx_cache is not None:
            width_cache = base_htf_ctx_cache
        else:
            width_cache = {}
        for b_mult in shifts:
            new_buf = round(strategy_cfg.sl_atr_buffer * b_mult, 4)
            cfg = strategy_cfg.with_overrides(
                zone_width_mult=new_width,
                sl_atr_buffer=new_buf,
            )
            res = run_backtest(frames, cfg, exec_cfg, htf_ctx_cache=width_cache)
            points.append(
                ParamStabilityPoint(
                    zone_width_mult=new_width,
                    sl_atr_buffer=new_buf,
                    metrics=res.metrics,
                )
            )

    pfs = [p.metrics.profit_factor for p in points if p.metrics.total_trades > 0]
    profitable = sum(
        1 for p in points if p.metrics.total_trades > 0 and p.metrics.profit_factor > 1.0
    )
    finite_pfs = [pf for pf in pfs if np.isfinite(pf)]
    if pfs:
        min_pf = min(pfs)
        med_pf = float(np.median(finite_pfs)) if finite_pfs else float("inf")
    else:
        min_pf = 0.0
        med_pf = 0.0

    return ParamStabilityReport(
        shift_pct=shift_pct,
        points=points,
        profitable_variants=profitable,
        total_variants=len(points),
        min_profit_factor=round(min_pf, 3) if np.isfinite(min_pf) else float("inf"),
        median_profit_factor=round(med_pf, 3) if np.isfinite(med_pf) else float("inf"),
    )


# ---------------------------------------------------------------------------
# Filter 6: Spread Stress Test (1.5x - 2.0x spread)
# ---------------------------------------------------------------------------


def run_spread_stress_validation(
    frames: Mapping[str, pd.DataFrame],
    strategy_cfg: StrategyConfig,
    exec_cfg: ExecutionConfig,
    multipliers: tuple[float, ...] = (1.5, 2.0),
    htf_ctx_cache: dict[tuple[int, ...], dict] | None = None,
) -> SpreadStressReport:
    all_mults = (1.0, *tuple(m for m in multipliers if abs(m - 1.0) > 1e-9))
    shared_cache = htf_ctx_cache if htf_ctx_cache is not None else {}
    points: list[SpreadStressPoint] = []
    for mult in all_mults:
        sp = round(exec_cfg.spread * mult, 4)
        cfg = exec_cfg.with_overrides(spread=sp)
        res = run_backtest(frames, strategy_cfg, cfg, htf_ctx_cache=shared_cache)
        points.append(
            SpreadStressPoint(
                spread_multiplier=mult,
                spread_value=sp,
                metrics=res.metrics,
            )
        )
    return SpreadStressReport(base_spread=exec_cfg.spread, points=points)


# ---------------------------------------------------------------------------
# Orchestrator: run all 6 validation filters
# ---------------------------------------------------------------------------


def run_full_validation(
    frames: Mapping[str, pd.DataFrame],
    strategy_cfg: StrategyConfig | None = None,
    exec_cfg: ExecutionConfig | None = None,
    val_cfg: ValidationConfig | None = None,
    shared_htf_cache: dict[tuple[int, ...], dict] | None = None,
    htf_caches_by_width: dict[float, dict[tuple[int, ...], dict]] | None = None,
) -> FullValidationReport:
    s_cfg = strategy_cfg or StrategyConfig()
    e_cfg = exec_cfg or ExecutionConfig()
    v_cfg = val_cfg or ValidationConfig()

    base_width = round(s_cfg.zone_width_mult, 4)
    if htf_caches_by_width is not None:
        base_htf_cache = htf_caches_by_width.setdefault(base_width, {})
    else:
        base_htf_cache = shared_htf_cache if shared_htf_cache is not None else {}

    baseline = run_backtest(frames, s_cfg, e_cfg, htf_ctx_cache=base_htf_cache)
    oos = run_oos_validation(
        frames, s_cfg, e_cfg, train_ratio=v_cfg.oos_train_ratio, htf_ctx_cache=base_htf_cache
    )
    wf = run_walk_forward_validation(
        frames,
        s_cfg,
        e_cfg,
        splits=v_cfg.walk_forward_splits,
        train_ratio=v_cfg.walk_forward_train_ratio,
        htf_ctx_cache=base_htf_cache,
    )
    mc = run_monte_carlo_validation(
        baseline.trades,
        risk_pct=e_cfg.risk_pct,
        runs=v_cfg.monte_carlo_runs,
        seed=v_cfg.monte_carlo_seed,
    )
    stability = run_param_stability_validation(
        frames,
        s_cfg,
        e_cfg,
        shift_pct=v_cfg.param_shift_pct,
        base_htf_ctx_cache=base_htf_cache,
        htf_caches_by_width=htf_caches_by_width,
    )
    stress = run_spread_stress_validation(
        frames,
        s_cfg,
        e_cfg,
        multipliers=v_cfg.stress_spread_multipliers,
        htf_ctx_cache=base_htf_cache,
    )

    return FullValidationReport(
        baseline=baseline,
        oos=oos,
        walk_forward=wf,
        monte_carlo=mc,
        param_stability=stability,
        spread_stress=stress,
    )


def _fmt_pf(pf: float) -> str:
    return "inf" if np.isinf(pf) else f"{pf:.2f}"


def _fmt_metrics_line(label: str, m: BacktestMetrics) -> str:
    return (
        f"{label:<22} | Trades={m.total_trades:<3} | WR={m.win_rate_pct:>5.1f}% | "
        f"PF={_fmt_pf(m.profit_factor):>5} | Exp={m.expectancy_r:>+6.2f}R | "
        f"MaxDD={m.max_drawdown_pct:>5.2f}% | Worst={m.worst_loss_r:>+5.2f}R | "
        f"AvgDur={m.avg_duration_hours:>5.1f}h"
    )


def format_validation_report(report: FullValidationReport) -> str:
    """Format a human-readable CLI report covering all 6 validation filters."""
    s_cfg = report.baseline.strategy_config
    e_cfg = report.baseline.exec_config
    b = report.baseline.metrics

    lines: list[str] = [
        "=" * 92,
        f"XAUUSD ZONE-TO-ZONE TREND BACKTEST | mode={s_cfg.mode} | trigger={s_cfg.trigger_mode} | "
        f"BE@1R={'ON' if s_cfg.move_to_be_at_1r else 'OFF'}",
        f"Execution: balance=${e_cfg.initial_balance:.0f}, risk={e_cfg.risk_pct:.2f}%, "
        f"spread=${e_cfg.spread:.2f}, slippage=${e_cfg.slippage:.2f}, minRR=1:{s_cfg.min_rr:.1f}",
        "=" * 92,
        "",
        "[1] BASELINE BACKTEST",
        _fmt_metrics_line("Full History", b),
        f"    Return={b.total_return_pct:+.2f}% (${b.total_pnl_usd:+.2f}, {b.total_return_r:+.2f}R) | "
        f"Avg MFE={b.avg_mfe_r:.2f}R | Avg MAE={b.avg_mae_r:.2f}R | "
        f"Final Balance=${b.final_balance:.2f}",
        "",
        f"[2] OUT-OF-SAMPLE SPLIT (split={report.oos.split_timestamp.strftime('%Y-%m-%d %H:%M UTC')}, "
        f"train={report.oos.train_ratio * 100:.0f}%)",
        _fmt_metrics_line("Train (IS)", report.oos.train_metrics),
        _fmt_metrics_line("Test (OOS)", report.oos.test_metrics),
        "",
        f"[3] WALK-FORWARD ({len(report.walk_forward.folds)} sliding windows)",
    ]

    for fold in report.walk_forward.folds:
        tag = f"Fold {fold.fold_index} OOS"
        lines.append(_fmt_metrics_line(tag, fold.test_metrics))
    lines.append(_fmt_metrics_line("Combined WF OOS", report.walk_forward.combined_oos_metrics))

    mc = report.monte_carlo
    lines.extend(
        [
            "",
            f"[4] MONTE CARLO ({mc.runs} permutations, seed={mc.seed}, trades={mc.trades_count})",
            f"    Median MaxDD={mc.median_max_dd_pct:.2f}% | 95% Worst DD={mc.p95_max_dd_pct:.2f}% "
            f"({mc.p95_max_dd_r:.2f}R) | 99% DD={mc.p99_max_dd_pct:.2f}% | Max DD={mc.worst_max_dd_pct:.2f}%",
            f"    Median Return={mc.median_return_pct:+.2f}% | 5% Tail Return={mc.p05_return_pct:+.2f}% | "
            f"Prob(Loss)={mc.prob_loss_pct:.1f}%",
            "",
            f"[5] PARAMETER STABILITY (+-{report.param_stability.shift_pct * 100:.0f}% zone width & ATR buffer) "
            f"— profitable {report.param_stability.profitable_variants}/{report.param_stability.total_variants}, "
            f"minPF={_fmt_pf(report.param_stability.min_profit_factor)}, "
            f"medPF={_fmt_pf(report.param_stability.median_profit_factor)}",
        ]
    )

    for pt in report.param_stability.points:
        label = f"w={pt.zone_width_mult:.2f}, buf={pt.sl_atr_buffer:.3f}"
        lines.append(_fmt_metrics_line(label, pt.metrics))

    lines.extend(["", f"[6] SPREAD STRESS TEST (base spread=${report.spread_stress.base_spread:.2f})"])
    for pt in report.spread_stress.points:
        label = f"Spread {pt.spread_multiplier:.1f}x (${pt.spread_value:.2f})"
        lines.append(_fmt_metrics_line(label, pt.metrics))

    lines.append("=" * 92)
    return "\n".join(lines)
