"""
Configuration dataclasses for the XAUUSD Zone-to-Zone Trend Backtest Lab.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from typing import Literal

StrategyMode = Literal["intraday", "swing"]
TriggerMode = Literal["candlestick", "choch", "any"]
IntrabarPolicy = Literal["conservative", "heuristic_open_path"]
TpFallbackMode = Literal["strong_only", "medium_or_r"]


@dataclass(frozen=True)
class StrategyConfig:
    """Deterministic parameters for ZoneToZoneTrendStrategy."""

    # "intraday": HTF = 4H + 1H (with D1 zone context) -> working TF = 15M
    # "swing":    HTF = D1 + 4H -> working TF = 1H
    mode: StrategyMode = "intraday"
    trigger_mode: TriggerMode = "candlestick"

    # Risk / reward & level geometry
    min_rr: float = 2.0
    zone_width_mult: float = 1.0          # Multiplier for ATR-linked zone width & tolerance
    sl_atr_buffer: float = 0.30           # 0.25 - 0.40 * ATR beyond zone / reaction wick
    tp_atr_offset: float = 0.15           # Front-run opposite strong zone by 0.15 * ATR
    tp_fallback_mode: TpFallbackMode = "strong_only"  # "strong_only" (v1) | "medium_or_r" (v2)
    structural_tp_r: float = 2.5          # Fallback structural R target when no blocking strong zone
    atr_period: int = 14

    # Premium / Discount filter (BUY < discount_threshold, SELL > premium_threshold)
    use_premium_discount: bool = True
    discount_threshold: float = 0.50
    premium_threshold: float = 0.50
    impulse_lookback: int = 100

    # Zone quality & freshness
    allow_medium_with_confluence: bool = True
    max_zone_touches: int = 3             # Priority 1-2; reject exhausted 4-5+ touch zones
    priority_max_touches: int = 2
    zone_visit_separation_bars: int = 8   # Working bars away from zone before a new visit counts

    # Reaction trigger parameters
    pinbar_wick_ratio: float = 0.60       # Rejection wick >= 60% of candle range
    engulfing_open_tolerance: float = 0.10
    choch_lookback_bars: int = 12         # Window after zone touch for micro-CHoCH
    choch_swing_left: int = 2
    choch_swing_right: int = 2

    # Structure detection parameters (reusing market_overview / market_analysis ideas)
    swing_left: int = 3
    swing_right: int = 3
    htf_lookback_bars: int = 260
    require_d1_alignment: bool = False    # Always true implicitly in swing mode

    # Trade management & pacing
    move_to_be_at_1r: bool = False
    cooldown_bars: int = 4                # Minimum working bars between signals

    @property
    def working_tf(self) -> str:
        return "15M" if self.mode == "intraday" else "1H"

    @property
    def trend_tfs(self) -> tuple[str, ...]:
        if self.mode == "swing":
            return ("Daily", "4H")
        return ("Daily", "4H", "1H") if self.require_d1_alignment else ("4H", "1H")

    @property
    def zone_tfs(self) -> tuple[str, ...]:
        if self.mode == "swing":
            return ("Daily", "4H")
        return ("Daily", "4H", "1H")

    @property
    def impulse_tf(self) -> str:
        return "4H" if self.mode == "intraday" else "Daily"

    def with_overrides(self, **kwargs) -> "StrategyConfig":
        return replace(self, **kwargs)


@dataclass(frozen=True)
class ExecutionConfig:
    """Trade execution and simulation costs for XAUUSD."""

    initial_balance: float = 10_000.0
    risk_pct: float = 1.0
    spread: float = 0.30                  # USD/oz (~30 cents typical XAUUSD spread)
    slippage: float = 0.10                # USD/oz per market fill / stop fill
    contract_size: float = 100.0          # 100 troy oz per 1.00 standard XAUUSD lot
    min_lot: float = 0.01
    lot_step: float = 0.01
    allow_overlapping_trades: bool = False
    max_hold_bars: int | None = 250
    intrabar_policy: IntrabarPolicy = "conservative"

    def with_overrides(self, **kwargs) -> "ExecutionConfig":
        return replace(self, **kwargs)


@dataclass(frozen=True)
class ValidationConfig:
    """Parameters for the 6-filter validation pipeline."""

    oos_train_ratio: float = 0.70
    walk_forward_splits: int = 4
    walk_forward_train_ratio: float = 0.65
    monte_carlo_runs: int = 1000
    monte_carlo_seed: int = 42
    param_shift_pct: float = 0.15         # +-15% on zone_width_mult & sl_atr_buffer
    stress_spread_multipliers: tuple[float, ...] = (1.5, 2.0)
