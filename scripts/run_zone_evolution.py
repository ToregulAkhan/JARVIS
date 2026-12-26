"""
CLI runner for Stage 3:
  1) Champion v1 vs Challenger v2 evolution cycle (`--evolve`)
  2) Calibration grid on cached Twelve Data XAUUSD candles (`--calibrate`)

Examples:
  # Run Part B v1 vs v2 calibration grid on data/backtest_cache for intraday & swing:
  .venv\\Scripts\\python.exe scripts/run_zone_evolution.py --calibrate --data-dir data/backtest_cache --mode both --output-json tmp/v2_calibration.json

  # Run weekend Champion vs Challenger evolution cycle (respecting DB lessons/blacklist):
  .venv\\Scripts\\python.exe scripts/run_zone_evolution.py --evolve --data-dir data/backtest_cache --force --no-telegram
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

import numpy as np

_ROOT = Path(__file__).resolve().parents[1]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from app.backtest.config import ExecutionConfig, StrategyConfig, ValidationConfig
from app.backtest.data_loader import load_multi_timeframe_dataset
from app.backtest.validation import run_full_validation
from app.config import settings
from app.models import db_session
from app.zone_evolution import (
    build_v2_calibration_candidates,
    run_evolution_cycle,
    seed_v2_intraday_preset,
)


def _pf_str(pf: float) -> str:
    return "inf" if np.isinf(pf) else f"{pf:.2f}"


def run_calibration_grid(
    data_dir: str,
    modes: tuple[str, ...],
    exec_cfg: ExecutionConfig,
    val_cfg: ValidationConfig,
) -> dict:
    frames = load_multi_timeframe_dataset(data_dir=data_dir)
    results: dict[str, list[dict]] = {}

    for mode in modes:
        v1_cfg = StrategyConfig(mode=mode, trigger_mode="candlestick")
        htf_caches_by_width: dict[float, dict[tuple[int, ...], dict]] = {}
        variants: list[tuple[str, StrategyConfig]] = [
            ("v1_baseline", v1_cfg),
            *build_v2_calibration_candidates(v1_cfg),
        ]

        print("=" * 116)
        print(f"CALIBRATION v1 vs v2 | mode={mode.upper()} | spread=${exec_cfg.spread:.2f} | minRR=1:{v1_cfg.min_rr:.1f}")
        print("=" * 116)
        print(
            f"{'Variant':<28} | {'Base Tr/WR/PF/Exp/DD':<34} | {'OOS Tr/PF/DD':<17} | "
            f"{'WF Tr/PF/DD':<17} | {'MC95':>6} | {'S1.5 PF':>7}"
        )
        print("-" * 116)

        mode_rows: list[dict] = []
        for label, cfg in variants:
            rep = run_full_validation(
                frames, cfg, exec_cfg, val_cfg, htf_caches_by_width=htf_caches_by_width
            )
            b = rep.baseline.metrics
            o = rep.oos.test_metrics
            wf = rep.walk_forward.combined_oos_metrics
            mc = rep.monte_carlo
            s15 = next(
                (p.metrics for p in rep.spread_stress.points if abs(p.spread_multiplier - 1.5) < 1e-6),
                b,
            )

            base_s = f"{b.total_trades:>2}/{b.win_rate_pct:>4.1f}%/{_pf_str(b.profit_factor):>4}/{b.expectancy_r:>+5.2f}R/{b.max_drawdown_pct:>4.1f}%"
            oos_s = f"{o.total_trades:>2}/{_pf_str(o.profit_factor):>4}/{o.max_drawdown_pct:>4.1f}%"
            wf_s = f"{wf.total_trades:>2}/{_pf_str(wf.profit_factor):>4}/{wf.max_drawdown_pct:>4.1f}%"
            print(
                f"{label:<28} | {base_s:<34} | {oos_s:<17} | {wf_s:<17} | "
                f"{mc.p95_max_dd_pct:>5.2f}% | {_pf_str(s15.profit_factor):>7}"
            )
            mode_rows.append(
                {
                    "variant": label,
                    "mode": mode,
                    "baseline": b.to_dict(),
                    "oos_test": o.to_dict(),
                    "walk_forward_oos": wf.to_dict(),
                    "monte_carlo": mc.to_dict(),
                    "stress_1_5x": s15.to_dict(),
                    "param_stability_profitable": f"{rep.param_stability.profitable_variants}/{rep.param_stability.total_variants}",
                }
            )
        results[mode] = mode_rows
        print()

    return results


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="XAUUSD Zone-to-Zone Evolution & v2 Calibration CLI")
    p.add_argument("--data-dir", type=str, default=settings.ZONE_BACKTEST_CACHE_DIR)
    p.add_argument("--mode", choices=("intraday", "swing", "both"), default="both")
    p.add_argument("--calibrate", action="store_true", help="Run v1 vs v2 calibration grid")
    p.add_argument("--evolve", action="store_true", help="Run DB-backed Champion vs Challenger cycle")
    p.add_argument(
        "--seed-v2-intraday",
        action="store_true",
        help="Seed calibrated preset no_pd_tp_med2.5R_pin45 as ACTIVE v2 (archives v1 if present)",
    )
    p.add_argument("--force", action="store_true", help="Bypass >=20 closed signals threshold")
    p.add_argument("--no-telegram", action="store_true", help="Do not send Telegram proposal")
    p.add_argument("--mc-runs", type=int, default=1000)
    p.add_argument("--wf-splits", type=int, default=4)
    p.add_argument("--output-json", type=str, default=None)
    return p


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    exec_cfg = ExecutionConfig(
        initial_balance=settings.SIGNAL_ACCOUNT_BALANCE,
        risk_pct=settings.SIGNAL_RISK_PCT,
        spread=settings.ZONE_SIGNAL_SPREAD,
    )
    val_cfg = ValidationConfig(
        walk_forward_splits=args.wf_splits,
        monte_carlo_runs=args.mc_runs,
    )

    payload: dict = {}

    if args.seed_v2_intraday:
        with db_session() as db:
            ver, archived = seed_v2_intraday_preset(db)
            arch_str = ", ".join(archived) if archived else "none"
            print(
                f"Seeded {ver.version_name} (status={ver.status}) preset=no_pd_tp_med2.5R_pin45 | "
                f"archived={arch_str}"
            )
            payload["seeded_version"] = {
                "version_name": ver.version_name,
                "status": ver.status,
                "archived": archived,
                "params": json.loads(ver.params_json),
            }

    if args.calibrate or (not args.evolve and not args.seed_v2_intraday):
        modes = ("intraday", "swing") if args.mode == "both" else (args.mode,)
        payload["calibration"] = run_calibration_grid(args.data_dir, modes, exec_cfg, val_cfg)

    if args.evolve:
        frames = load_multi_timeframe_dataset(data_dir=args.data_dir)
        with db_session() as db:
            res = run_evolution_cycle(
                db,
                frames,
                exec_cfg=exec_cfg,
                val_cfg=val_cfg,
                force=args.force,
                send_telegram=not args.no_telegram,
            )
            print(
                f"Evolution result: status={res.status} champion={res.champion_version} "
                f"challenger={res.challenger_version} tested={res.tested_candidates} "
                f"skipped_blacklisted={res.skipped_blacklisted} detail={res.detail}"
            )
            payload["evolution"] = {
                "status": res.status,
                "champion_version": res.champion_version,
                "challenger_version": res.challenger_version,
                "tested_candidates": res.tested_candidates,
                "skipped_blacklisted": res.skipped_blacklisted,
                "detail": res.detail,
            }

    if args.output_json:
        out = Path(args.output_json)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"Saved JSON report to: {out}")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
