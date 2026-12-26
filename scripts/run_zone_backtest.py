"""
CLI runner for the XAUUSD Zone-to-Zone Trend Backtest & 6-Filter Validation Lab.

Examples:
  # Run on local CSV directory (auto-discovers XAUUSD_15m.csv / 1h / 4h / 1d):
  .venv\\Scripts\\python.exe scripts/run_zone_backtest.py --data-dir data/backtest_cache --mode intraday --trigger compare

  # Run from a single 15M CSV (auto-resamples 1H, 4H, Daily):
  .venv\\Scripts\\python.exe scripts/run_zone_backtest.py --csv-15m path/to/XAUUSD_15M.csv --mode intraday --trigger candlestick --be-1r

  # Offline self-check using synthetic multi-regime XAUUSD history:
  .venv\\Scripts\\python.exe scripts/run_zone_backtest.py --synthetic --bars 2500 --mode intraday --trigger compare
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

# Ensure repository root is importable when invoked as `python scripts/run_zone_backtest.py`
_ROOT = Path(__file__).resolve().parents[1]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from app.backtest.config import ExecutionConfig, StrategyConfig, ValidationConfig
from app.backtest.data_loader import (
    fetch_and_cache_from_twelvedata,
    generate_synthetic_xauusd_dataset,
    load_multi_timeframe_dataset,
)
from app.backtest.validation import format_validation_report, run_full_validation
from app.config import settings


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        description="XAUUSD Zone-to-Zone Trend Backtest & 6-Filter Validation Lab"
    )
    # Data sources
    p.add_argument("--data-dir", type=str, default=None, help="Directory with XAUUSD CSV/Parquet files")
    p.add_argument("--csv-15m", type=str, default=None, help="Path to 15M OHLC CSV/Parquet")
    p.add_argument("--csv-1h", type=str, default=None, help="Path to 1H OHLC CSV/Parquet")
    p.add_argument("--csv-4h", type=str, default=None, help="Path to 4H OHLC CSV/Parquet")
    p.add_argument("--csv-d1", type=str, default=None, help="Path to Daily OHLC CSV/Parquet")
    p.add_argument(
        "--fetch-twelvedata",
        action="store_true",
        help="Fetch closed XAUUSD candles from Twelve Data API into --cache-dir",
    )
    p.add_argument(
        "--cache-dir",
        type=str,
        default="data/backtest_cache",
        help="Cache directory when using --fetch-twelvedata",
    )
    p.add_argument("--outputsize", type=int, default=5000, help="Bars per timeframe for Twelve Data fetch")
    p.add_argument(
        "--synthetic",
        action="store_true",
        help="Use deterministic synthetic XAUUSD dataset (offline demo / benchmark)",
    )
    p.add_argument("--bars", type=int, default=3000, help="Number of 15M bars for --synthetic")
    p.add_argument("--seed", type=int, default=42, help="RNG seed for --synthetic and Monte Carlo")

    # Strategy options
    p.add_argument(
        "--mode",
        choices=("intraday", "swing", "compare"),
        default="intraday",
        help="intraday (4H/1H->15M), swing (D1/4H->1H), or compare both",
    )
    p.add_argument(
        "--trigger",
        choices=("candlestick", "choch", "compare"),
        default="candlestick",
        help="Reaction trigger: candlestick (Pin-bar/Engulfing), choch, or compare both",
    )
    p.add_argument("--be-1r", action="store_true", help="Move stop loss to breakeven at +1R")
    p.add_argument("--min-rr", type=float, default=2.0, help="Minimum Risk:Reward ratio (default 2.0)")
    p.add_argument("--sl-buffer", type=float, default=0.30, help="SL ATR buffer (0.25-0.40)")
    p.add_argument("--tp-offset", type=float, default=0.15, help="TP ATR offset before target zone")
    p.add_argument("--zone-width-mult", type=float, default=1.0, help="Zone width ATR multiplier")
    p.add_argument("--max-touches", type=int, default=3, help="Max zone touches before rejecting")
    p.add_argument(
        "--require-d1",
        action="store_true",
        help="Also require D1 trend alignment in intraday mode",
    )

    # Execution & validation
    p.add_argument(
        "--balance",
        type=float,
        default=settings.SIGNAL_ACCOUNT_BALANCE,
        help="Starting account balance USD",
    )
    p.add_argument(
        "--risk-pct",
        type=float,
        default=settings.SIGNAL_RISK_PCT,
        help="Risk per trade in percent (default 1.0)",
    )
    p.add_argument("--spread", type=float, default=0.30, help="Base XAUUSD spread in USD/oz")
    p.add_argument("--slippage", type=float, default=0.10, help="Slippage in USD/oz")
    p.add_argument("--oos-train-ratio", type=float, default=0.70, help="OOS train split fraction")
    p.add_argument("--wf-splits", type=int, default=4, help="Walk-forward sliding windows count")
    p.add_argument("--mc-runs", type=int, default=1000, help="Monte Carlo permutations count")
    p.add_argument("--output-json", type=str, default=None, help="Optional JSON report output path")

    return p


def _load_dataset(args: argparse.Namespace):
    if args.synthetic:
        return generate_synthetic_xauusd_dataset(num_15m_bars=args.bars, seed=args.seed)

    if args.fetch_twelvedata:
        frames = fetch_and_cache_from_twelvedata(
            cache_dir=args.cache_dir,
            symbol="XAUUSD",
            outputsize=args.outputsize,
        )
        if not frames:
            raise RuntimeError("Twelve Data fetch returned no data. Check TWELVEDATA_API_KEY and quota.")
        return frames

    file_map = {
        "15M": args.csv_15m,
        "1H": args.csv_1h,
        "4H": args.csv_4h,
        "Daily": args.csv_d1,
    }
    has_explicit = any(v is not None for v in file_map.values())
    if not has_explicit and not args.data_dir:
        raise SystemExit(
            "Error: specify --data-dir, --csv-15m/--csv-1h/--csv-4h/--csv-d1, "
            "--fetch-twelvedata, or --synthetic."
        )
    return load_multi_timeframe_dataset(file_map=file_map, data_dir=args.data_dir)


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    frames = _load_dataset(args)
    modes = ("intraday", "swing") if args.mode == "compare" else (args.mode,)
    triggers = ("candlestick", "choch") if args.trigger == "compare" else (args.trigger,)

    exec_cfg = ExecutionConfig(
        initial_balance=args.balance,
        risk_pct=args.risk_pct,
        spread=args.spread,
        slippage=args.slippage,
    )
    val_cfg = ValidationConfig(
        oos_train_ratio=args.oos_train_ratio,
        walk_forward_splits=args.wf_splits,
        monte_carlo_runs=args.mc_runs,
        monte_carlo_seed=args.seed,
    )

    all_reports: dict[str, dict] = {}
    for mode in modes:
        mode_htf_cache: dict[tuple[int, ...], dict] = {}
        for trigger in triggers:
            s_cfg = StrategyConfig(
                mode=mode,
                trigger_mode=trigger,
                move_to_be_at_1r=args.be_1r,
                min_rr=args.min_rr,
                sl_atr_buffer=args.sl_buffer,
                tp_atr_offset=args.tp_offset,
                zone_width_mult=args.zone_width_mult,
                max_zone_touches=args.max_touches,
                require_d1_alignment=args.require_d1,
            )
            report = run_full_validation(
                frames, s_cfg, exec_cfg, val_cfg, shared_htf_cache=mode_htf_cache
            )
            print(format_validation_report(report))
            all_reports[f"{mode}_{trigger}"] = report.to_dict()

    if args.output_json:
        out_path = Path(args.output_json)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(json.dumps(all_reports, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"Saved JSON report to: {out_path}")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
