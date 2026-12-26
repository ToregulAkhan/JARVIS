"""
Deterministic "Zone-to-Zone Trend" strategy for XAUUSD.

All chart geometry is computed purely in Python with zero look-ahead bias:
  1. HTF trend filter (HH/HL -> BUY only, LH/LL -> SELL only, neutral/conflict -> skip)
  2. Premium/Discount filter (BUY < 50%, SELL > 50% of current HTF impulse leg)
  3. ATR-scaled Interest Zones built from HTF swings + OB / FVG / EMA50 confluence + freshness cap
  4. Reaction trigger on candle close:
       - Mode A ("candlestick"): Pin-bar (rejection wick >= 60%, trend close) or Engulfing
       - Mode B ("choch"): micro-structure CHoCH/BOS on working TF after zone touch
     Full-body close beyond the outer edge of the zone invalidates the reaction.
  5. Levels & hard filter:
       - Entry = close of reaction candle
       - SL = beyond zone/reaction extremum + sl_atr_buffer * ATR + spread
       - TP = nearest opposite strong zone front-run by tp_atr_offset * ATR
       - Hard filter: Risk:Reward >= 2.0
       - Lot size calculator based on balance, risk %, and stop distance.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Mapping

import numpy as np
import pandas as pd

from app.backtest.config import ExecutionConfig, StrategyConfig
from app.backtest.data_loader import TF_DURATIONS
from app.market_analysis import (
    _SAME_TOUCH_CANDLE_GAP,
    _dedup_zone_events,
    _ema_value,
    _find_impulse_leg_range,
    _split_cluster_by_gap,
    _zone_confluences,
    _zone_retested,
)
from app.market_overview import _find_order_blocks, _find_swing_points, _structure_components


_STRATEGY_TF_WEIGHT = {"Weekly": 3, "Daily": 2, "4H": 1, "1H": 1}


def _fast_atr(df: pd.DataFrame, period: int = 14) -> float | None:
    """NumPy-fast Simple Moving Average True Range matching app.market_analysis._atr."""
    if df is None or len(df) < period + 1:
        return None
    tail = df.iloc[-(period + 1) :]
    high = tail["High"].to_numpy(dtype=float)
    low = tail["Low"].to_numpy(dtype=float)
    close = tail["Close"].to_numpy(dtype=float)
    prev_close = close[:-1]
    tr = np.maximum(
        high[1:] - low[1:],
        np.maximum(np.abs(high[1:] - prev_close), np.abs(low[1:] - prev_close)),
    )
    val = float(np.mean(tr))
    return val if math.isfinite(val) else None


def _fast_find_fvg(df: pd.DataFrame) -> tuple[str | None, str | None]:
    """NumPy-fast equivalent of app.market_analysis._find_fvg on the last 60 closed bars."""
    if df is None or len(df) < 10:
        return None, None
    tail = df.iloc[-60:]
    highs = tail["High"].to_numpy(dtype=float)
    lows = tail["Low"].to_numpy(dtype=float)
    n = len(highs)
    bullish_fvg: str | None = None
    bearish_fvg: str | None = None

    for i in range(1, n - 1):
        prev_high = highs[i - 1]
        prev_low = lows[i - 1]
        next_high = highs[i + 1]
        next_low = lows[i + 1]

        if prev_high < next_low:
            if i + 2 >= n or not np.any(lows[i + 2 :] <= next_low):
                bullish_fvg = f"{prev_high:.2f}-{next_low:.2f}"
        if prev_low > next_high:
            if i + 2 >= n or not np.any(highs[i + 2 :] >= next_high):
                bearish_fvg = f"{next_high:.2f}-{prev_low:.2f}"

    return bullish_fvg, bearish_fvg


def _fast_swing_masks(
    highs: np.ndarray,
    lows: np.ndarray,
    left: int = 3,
    right: int = 3,
) -> tuple[np.ndarray, np.ndarray]:
    """Vectorized NumPy equivalent of app.market_overview._find_swing_points.

    Strict '>' on the left, non-strict '>=' on the right (exact match to
    _find_swing_points plateau handling), ~50x faster than Python-loop slices.
    """
    n = len(highs)
    is_high = np.zeros(n, dtype=bool)
    is_low = np.zeros(n, dtype=bool)
    if n < left + right + 1:
        return is_high, is_low

    center_h = highs[left : n - right]
    center_l = lows[left : n - right]

    h_ok = np.ones(len(center_h), dtype=bool)
    l_ok = np.ones(len(center_l), dtype=bool)

    for offset in range(1, left + 1):
        h_ok &= center_h > highs[left - offset : n - right - offset]
        l_ok &= center_l < lows[left - offset : n - right - offset]
    for offset in range(1, right + 1):
        h_ok &= center_h >= highs[left + offset : n - right + offset]
        l_ok &= center_l <= lows[left + offset : n - right + offset]

    is_high[left : n - right] = h_ok
    is_low[left : n - right] = l_ok
    return is_high, is_low


def _fast_structure_bias(df: pd.DataFrame, left: int = 3, right: int = 3) -> tuple[str, str]:
    """Vectorized equivalent of app.market_overview._structure_components bias & label."""
    n = len(df)
    if n < left + right + 5:
        return "range", "Range"

    highs = df["High"].to_numpy(dtype=float)
    lows = df["Low"].to_numpy(dtype=float)
    is_high, is_low = _fast_swing_masks(highs, lows, left=left, right=right)
    sh_idx = np.flatnonzero(is_high)
    sl_idx = np.flatnonzero(is_low)

    if len(sh_idx) < 2 or len(sl_idx) < 2:
        return "range", "Range"

    last_high, prev_high = float(highs[sh_idx[-1]]), float(highs[sh_idx[-2]])
    last_low, prev_low = float(lows[sl_idx[-1]]), float(lows[sl_idx[-2]])
    if last_high > prev_high and last_low > prev_low:
        bias = "bullish"
    elif last_high < prev_high and last_low < prev_low:
        bias = "bearish"
    else:
        return "range", "Range"

    # Secondary EMA20/EMA50 label (only computed when directional)
    if n >= 51:
        close_s = df["Close"]
        last_close = float(close_s.iloc[-1])
        ema20 = float(close_s.ewm(span=20, adjust=False).mean().iloc[-1])
        ema50 = float(close_s.ewm(span=50, adjust=False).mean().iloc[-1])
        if bias == "bullish":
            label = "Bullish Trend" if last_close > ema20 > ema50 else "Bullish Pullback"
        else:
            label = "Bearish Trend" if last_close < ema20 < ema50 else "Bearish Pullback"
    else:
        label = "Bullish Pullback" if bias == "bullish" else "Bearish Pullback"

    return bias, label


def _fast_order_blocks(
    df: pd.DataFrame,
    left: int = 3,
    right: int = 3,
    impulse_window: int = 10,
) -> tuple[str | None, str | None]:
    """NumPy-fast equivalent of app.market_overview._find_order_blocks."""
    n = len(df)
    if n < left + right + 5:
        return None, None

    opens = df["Open"].to_numpy(dtype=float)
    highs = df["High"].to_numpy(dtype=float)
    lows = df["Low"].to_numpy(dtype=float)
    closes = df["Close"].to_numpy(dtype=float)
    current_price = float(closes[-1])

    is_high, is_low = _fast_swing_masks(highs, lows, left=left, right=right)
    sh_pos = np.flatnonzero(is_high)
    sl_pos = np.flatnonzero(is_low)

    def _scan(swing_positions: np.ndarray, ref_arr: np.ndarray, kind: str) -> str | None:
        if len(swing_positions) == 0:
            return None
        is_bull = kind == "bullish"
        color_ok = (closes < opens) if is_bull else (closes > opens)
        raw: list[tuple[float, float, int, int]] = []

        ptr = 0
        num_swings = len(swing_positions)
        for idx in range(n - 1):
            while ptr < num_swings and swing_positions[ptr] < idx:
                ptr += 1
            if not color_ok[idx] or ptr == 0:
                continue
            ref_level = float(ref_arr[swing_positions[ptr - 1]])
            end = min(n, idx + 1 + impulse_window)
            seg = closes[idx + 1 : end]
            hits = np.flatnonzero(seg > ref_level) if is_bull else np.flatnonzero(seg < ref_level)
            if len(hits) == 0:
                continue
            break_idx = idx + 1 + int(hits[0])
            raw.append((float(lows[idx]), float(highs[idx]), idx, break_idx))

        if not raw:
            return None

        filtered: list[tuple[float, float, int, int]] = []
        for ob in raw:
            if filtered and ob[2] == filtered[-1][2] + 1:
                filtered[-1] = ob
            else:
                filtered.append(ob)

        active: list[tuple[float, float, int, int]] = []
        for ob in filtered:
            lo, hi, _idx, b_idx = ob
            if is_bull:
                if hi >= current_price:
                    continue
                if b_idx + 1 < n and np.any(lows[b_idx + 1 :] <= hi):
                    continue
                active.append(ob)
            else:
                if lo <= current_price:
                    continue
                if b_idx + 1 < n and np.any(highs[b_idx + 1 :] >= lo):
                    continue
                active.append(ob)

        if not active:
            return None
        best = max(active, key=lambda ob: ob[1]) if is_bull else min(active, key=lambda ob: ob[0])
        return f"{best[0]:.2f}-{best[1]:.2f}"

    return _scan(sh_pos, highs, "bullish"), _scan(sl_pos, lows, "bearish")


def _fast_collect_zone_points(
    frames: Mapping[str, pd.DataFrame],
    atr: float | None = None,
    left: int = 3,
    right: int = 3,
) -> list[dict]:
    """Vectorized NumPy equivalent of app.market_analysis._collect_zone_points."""
    min_retracement = 0.5 * atr if atr else 0.0
    points: list[dict] = []
    window = 15

    for tf, df in frames.items():
        if df is None or df.empty or len(df) < left + right + 5:
            continue
        highs = df["High"].to_numpy(dtype=float)
        lows = df["Low"].to_numpy(dtype=float)
        times = df.index.to_numpy()
        n = len(highs)

        is_high, is_low = _fast_swing_masks(highs, lows, left=left, right=right)

        last_high_pos: int | None = None
        for i in np.flatnonzero(is_high):
            pos = int(i)
            if last_high_pos is not None and (pos - last_high_pos <= _SAME_TOUCH_CANDLE_GAP):
                continue
            hi = float(highs[pos])
            end = min(n, pos + 1 + window)
            if min_retracement <= 0.0 or (
                end > pos + 1 and (hi - float(lows[pos + 1 : end].min())) >= min_retracement
            ):
                points.append({"price": hi, "type": "high", "tf": tf, "time": times[pos]})
                last_high_pos = pos

        last_low_pos: int | None = None
        for i in np.flatnonzero(is_low):
            pos = int(i)
            if last_low_pos is not None and (pos - last_low_pos <= _SAME_TOUCH_CANDLE_GAP):
                continue
            lo = float(lows[pos])
            end = min(n, pos + 1 + window)
            if min_retracement <= 0.0 or (
                end > pos + 1 and (float(highs[pos + 1 : end].max()) - lo) >= min_retracement
            ):
                points.append({"price": lo, "type": "low", "tf": tf, "time": times[pos]})
                last_low_pos = pos

    return points


@dataclass(frozen=True)
class Zone:
    """Ranged Support / Resistance zone of interest."""

    low: float
    high: float
    mid: float
    timeframe: str
    timeframes: tuple[str, ...]
    zone_type: str                     # "support" | "resistance" | "mixed"
    strength: str                      # "сильная" | "средняя" | "слабая"
    touches: int                       # Deduped HTF swing touch count
    retested: bool
    confluences: tuple[str, ...] = field(default_factory=tuple)
    reason: str = ""
    last_event_ts: pd.Timestamp | None = None

    @property
    def width(self) -> float:
        return self.high - self.low

    def has_directional_confluence(self, direction: str) -> bool:
        """True if the zone aligns with OB, FVG, or EMA50 for the trade direction."""
        if not self.confluences:
            return False
        if direction == "BUY":
            wanted = {"Bullish OB", "Bullish FVG", "EMA50"}
        else:
            wanted = {"Bearish OB", "Bearish FVG", "EMA50"}
        return any(c in wanted for c in self.confluences)

    def is_working_entry_zone(self, direction: str, allow_medium_with_confluence: bool = True) -> bool:
        if self.strength == "сильная":
            return True
        if allow_medium_with_confluence and self.strength == "средняя":
            return self.has_directional_confluence(direction)
        return False


@dataclass(frozen=True)
class LotCalculation:
    """Deterministic position sizing result for XAUUSD."""

    lot_size: float
    raw_lot_size: float
    risk_usd_target: float
    risk_usd_actual: float
    stop_distance: float
    contract_size: float


@dataclass(frozen=True)
class SignalCandidate:
    """Validated trade signal produced on the close of a working candle."""

    timestamp: pd.Timestamp
    direction: str                     # "BUY" | "SELL"
    entry_price: float
    stop_loss: float
    take_profit: float
    rr: float
    atr: float
    lot_size: float
    risk_usd: float
    htf_bias: str                      # "bullish" | "bearish"
    htf_structures: dict[str, str]
    premium_discount_pct: float
    entry_zone: Zone
    target_zone: Zone
    trigger_type: str                  # "pinbar" | "engulfing" | "choch"
    zone_touch_number: int
    mode: str
    reason_summary: str


def calculate_lot_size(
    account_balance: float,
    risk_pct: float,
    entry_price: float,
    stop_loss: float,
    contract_size: float = 100.0,
    min_lot: float = 0.01,
    lot_step: float = 0.01,
) -> LotCalculation:
    """Compute XAUUSD lot size rounded down to broker lot step.

    Standard XAUUSD contract = 100 troy oz per 1.00 lot ($1 move = $100/lot).
    """
    stop_distance = abs(float(entry_price) - float(stop_loss))
    risk_target = max(0.0, float(account_balance) * (float(risk_pct) / 100.0))

    if stop_distance <= 0.0 or contract_size <= 0.0 or risk_target <= 0.0:
        return LotCalculation(
            lot_size=0.0,
            raw_lot_size=0.0,
            risk_usd_target=risk_target,
            risk_usd_actual=0.0,
            stop_distance=stop_distance,
            contract_size=contract_size,
        )

    raw_lot = risk_target / (stop_distance * contract_size)
    if lot_step > 0:
        floored = math.floor((raw_lot + 1e-12) / lot_step) * lot_step
    else:
        floored = raw_lot

    lot = max(min_lot, round(floored, 4)) if floored >= min_lot else min_lot
    actual_risk = lot * stop_distance * contract_size
    return LotCalculation(
        lot_size=round(lot, 2),
        raw_lot_size=round(raw_lot, 4),
        risk_usd_target=round(risk_target, 2),
        risk_usd_actual=round(actual_risk, 2),
        stop_distance=round(stop_distance, 4),
        contract_size=contract_size,
    )


def detect_htf_trend(
    htf_frames: Mapping[str, pd.DataFrame],
    cfg: StrategyConfig,
) -> tuple[str, dict[str, str]]:
    """Top-down HTF structure filter.

    Returns (overall_bias, per_tf_labels) where overall_bias is:
      - "bullish" (only BUY) when all configured HTFs are HH/HL bullish
      - "bearish" (only SELL) when all configured HTFs are LH/LL bearish
      - "neutral" (skip) on range, missing data, or HTF conflict.
    """
    per_tf_labels: dict[str, str] = {}
    biases: list[str] = []

    for tf in cfg.trend_tfs:
        df = htf_frames.get(tf)
        if df is None or len(df) < cfg.swing_left + cfg.swing_right + 5:
            per_tf_labels[tf] = "Range"
            biases.append("neutral")
            continue
        window = df.tail(cfg.htf_lookback_bars)
        bias, label = _fast_structure_bias(window, left=cfg.swing_left, right=cfg.swing_right)
        per_tf_labels[tf] = label
        biases.append(bias if bias in ("bullish", "bearish") else "neutral")

    if not biases or any(b == "neutral" for b in biases):
        return "neutral", per_tf_labels

    unique = set(biases)
    if len(unique) == 1:
        return biases[0], per_tf_labels
    return "neutral", per_tf_labels


def compute_premium_discount(
    impulse_df: pd.DataFrame | None,
    current_price: float,
    lookback: int = 100,
    swing_left: int = 3,
    swing_right: int = 3,
) -> tuple[float | None, float | None, float | None]:
    """Return (position_pct, leg_low, leg_high) for Premium/Discount filtering.

    Frames the CURRENT impulse leg using the most recent confirmed swing high
    and most recent confirmed swing low (with fractal confirmation `swing_left`
    / `swing_right`, zero look-ahead), extending the active extreme to the
    highest high / lowest low reached since that swing so pullbacks into the
    lower/upper half of the active wave are measured accurately.

    position_pct < 0.50 -> Discount (BUY allowed)
    position_pct > 0.50 -> Premium (SELL allowed)
    """
    if impulse_df is None or len(impulse_df) < 5:
        return None, None, None

    window = impulse_df.tail(lookback)
    highs = window["High"].to_numpy(dtype=float)
    lows = window["Low"].to_numpy(dtype=float)
    n = len(window)

    last_high_idx: int | None = None
    last_low_idx: int | None = None

    if n >= swing_left + swing_right + 1:
        is_high, is_low = _fast_swing_masks(highs, lows, left=swing_left, right=swing_right)
        sh_idx = np.flatnonzero(is_high)
        sl_idx = np.flatnonzero(is_low)
        if len(sh_idx) > 0:
            last_high_idx = int(sh_idx[-1])
        if len(sl_idx) > 0:
            last_low_idx = int(sl_idx[-1])

    if last_high_idx is not None and last_low_idx is not None:
        anchor = min(last_high_idx, last_low_idx)
        leg_high = float(highs[anchor:].max())
        leg_low = float(lows[anchor:].min())
        if leg_high > leg_low:
            pct = (current_price - leg_low) / (leg_high - leg_low)
            return float(pct), leg_low, leg_high

    recent = window.tail(min(30, n))
    leg_high = float(recent["High"].max())
    leg_low = float(recent["Low"].min())
    if leg_high <= leg_low:
        return None, leg_low, leg_high
    pct = (current_price - leg_low) / (leg_high - leg_low)
    return float(pct), leg_low, leg_high


def _score_strategy_zone(zone_dict: dict, confluences: list[str]) -> tuple[str, str]:
    """Classify zone strength ('сильная' / 'средняя' / 'слабая') for D1/4H/1H zones."""
    score = 0
    reasons: list[str] = []

    touches = int(zone_dict.get("touches", 1))
    if touches >= 3:
        score += 2
    elif touches == 2:
        score += 1
    reasons.append(f"{touches} кас.")

    tf = zone_dict.get("timeframe", "1H")
    if tf == "Weekly":
        score += 3
        reasons.append("W1")
    elif tf == "Daily":
        score += 2
        reasons.append("D1")
    elif tf == "4H":
        score += 1
        reasons.append("4H")
    else:
        reasons.append("1H")

    if zone_dict.get("retested"):
        score += 2
        reasons.append("flip/retest")

    if confluences:
        # Distinct confluence families (OB, FVG, EMA)
        families = set()
        for c in confluences:
            if "OB" in c:
                families.add("OB")
            elif "FVG" in c:
                families.add("FVG")
            elif "EMA" in c:
                families.add("EMA")
        score += min(2, len(families))
        reasons.append("+".join(confluences))

    tf_confs = int(zone_dict.get("tf_confirmations", 1))
    if tf_confs >= 3 and touches >= 2:
        score += 2
        reasons.append("3TF")
    elif tf_confs >= 2 and touches >= 2:
        score += 1
        reasons.append("2TF")

    if score >= 5:
        strength = "сильная"
    elif score >= 3:
        strength = "средняя"
    else:
        strength = "слабая"
    return strength, ", ".join(reasons)


_TF_BUCKET_NS: dict[str, int] = {
    "Weekly": 7 * 86400 * 1_000_000_000,
    "Daily": 86400 * 1_000_000_000,
    "4H": 4 * 3600 * 1_000_000_000,
    "1H": 3600 * 1_000_000_000,
    "15M": 15 * 60 * 1_000_000_000,
}


def _fast_dedup_zone_events(items: list[dict]) -> list[dict]:
    """Fast epoch-ns bucket dedup matching app.market_analysis._dedup_zone_events."""
    if not items:
        return []
    events: list[dict] = []
    for type_name in ("high", "low"):
        group = [it for it in items if it["type"] == type_name]
        if not group:
            continue
        all_tfs: set[str] = set()
        for it in group:
            all_tfs |= set(it["tfs"])
        coarse_tf = max(all_tfs, key=lambda t: _TF_BUCKET_NS.get(t, 86400 * 1_000_000_000))
        bucket_ns = _TF_BUCKET_NS.get(coarse_tf, 86400 * 1_000_000_000)

        buckets: dict[object, list[dict]] = {}
        order: list[object] = []
        for it in group:
            raw_t = it["time"]
            if isinstance(raw_t, np.datetime64):
                ns = int(raw_t.astype("datetime64[ns]").astype(np.int64))
                key: object = ns // bucket_ns
            elif isinstance(raw_t, pd.Timestamp):
                key = int(raw_t.value) // bucket_ns
            else:
                key = object()
            if key not in buckets:
                buckets[key] = []
                order.append(key)
            buckets[key].append(it)

        for key in order:
            members = buckets[key]
            price = max(m["price"] for m in members) if type_name == "high" else min(m["price"] for m in members)
            tfs: set[str] = set()
            for m in members:
                tfs |= set(m["tfs"])
            best = max(members, key=lambda m: max((_STRATEGY_TF_WEIGHT.get(t, 0) for t in m["tfs"]), default=0))
            events.append({"type": type_name, "price": price, "time": best["time"], "tfs": tfs})
    return events


def _cluster_strategy_zones(
    points: list[dict],
    current_price: float,
    atr_ref: float,
    zone_width_mult: float = 1.0,
) -> list[dict]:
    """ATR-scaled swing clustering with configurable width multiplier (+-15% stability tests)."""
    if not points:
        return []
    scale = max(0.25, float(zone_width_mult))
    tol = max(current_price * 0.0020, 0.50 * atr_ref) * scale
    min_width = max(current_price * 0.0005, 0.30 * atr_ref) * scale
    max_width = max(min_width * 1.25, 0.65 * atr_ref * scale)

    pts = sorted(points, key=lambda p: p["price"])
    clusters: list[list[dict]] = []
    for p in pts:
        if clusters and p["price"] - clusters[-1][0]["price"] <= tol:
            clusters[-1].append(p)
        else:
            clusters.append([p])

    split_clusters: list[list[dict]] = []
    for cluster in clusters:
        split_clusters.extend(_split_cluster_by_gap(cluster, max_width))

    zones: list[dict] = []
    for cluster in split_clusters:
        prices = [c["price"] for c in cluster]
        lo, hi = min(prices), max(prices)
        if hi - lo < min_width:
            pad = (min_width - (hi - lo)) / 2.0
            lo, hi = lo - pad, hi + pad
        tfs = sorted({c["tf"] for c in cluster}, key=lambda t: -_STRATEGY_TF_WEIGHT.get(t, 0))
        best_tf = tfs[0] if tfs else "1H"
        types = {c["type"] for c in cluster}
        zone_type = "resistance" if types == {"high"} else "support" if types == {"low"} else "mixed"
        events = _fast_dedup_zone_events(
            [{"type": c["type"], "price": c["price"], "time": c["time"], "tfs": {c["tf"]}} for c in cluster]
        )
        zones.append(
            {
                "low": float(lo),
                "high": float(hi),
                "mid": float((lo + hi) / 2.0),
                "touches": len(events),
                "timeframe": best_tf,
                "timeframes": tfs,
                "type": zone_type,
                "tf_confirmations": len(tfs),
                "_events": events,
            }
        )
    return zones


def _merge_strategy_zones(zones: list[dict], atr_ref: float, zone_width_mult: float = 1.0) -> list[dict]:
    """Merge overlapping zones while respecting the ATR width cap."""
    if not zones:
        return []
    scale = max(0.25, float(zone_width_mult))
    max_width = 0.65 * atr_ref * scale
    min_width = 0.30 * atr_ref * scale

    ordered = sorted((dict(z) for z in zones), key=lambda z: z["low"])
    merged: list[dict] = [ordered[0]]

    for z in ordered[1:]:
        last = merged[-1]
        if z["low"] > last["high"]:
            merged.append(z)
            continue
        combined_width = max(last["high"], z["high"]) - min(last["low"], z["low"])
        if combined_width > max_width:
            # Too wide to be a single zone — keep separate by trimming overlap at midpoint
            mid_boundary = (last["high"] + z["low"]) / 2.0
            if mid_boundary - last["low"] >= min_width * 0.5 and z["high"] - mid_boundary >= min_width * 0.5:
                last["high"] = mid_boundary
                last["mid"] = (last["low"] + last["high"]) / 2.0
                z["low"] = mid_boundary
                z["mid"] = (z["low"] + z["high"]) / 2.0
            merged.append(z)
            continue

        last["low"] = min(last["low"], z["low"])
        last["high"] = max(last["high"], z["high"])
        last["mid"] = (last["low"] + last["high"]) / 2.0
        last["_events"] = _fast_dedup_zone_events(last.get("_events", []) + z.get("_events", []))
        last["touches"] = len(last["_events"])
        if _STRATEGY_TF_WEIGHT.get(z["timeframe"], 0) > _STRATEGY_TF_WEIGHT.get(last["timeframe"], 0):
            last["timeframe"] = z["timeframe"]
        last["timeframes"] = sorted(
            set(last.get("timeframes", [])) | set(z.get("timeframes", [])),
            key=lambda t: -_STRATEGY_TF_WEIGHT.get(t, 0),
        )
        last["tf_confirmations"] = len(last["timeframes"])
        last["retested"] = bool(last.get("retested")) or bool(z.get("retested"))
        last["type"] = last["type"] if last["type"] == z["type"] else "mixed"
        last["confluences"] = sorted(set(last.get("confluences", [])) | set(z.get("confluences", [])))
        last["strength"], last["reason"] = _score_strategy_zone(last, last["confluences"])

    return merged


def build_strategy_zones(
    htf_frames: Mapping[str, pd.DataFrame],
    current_price: float,
    cfg: StrategyConfig,
) -> list[Zone]:
    """Construct ATR-scaled HTF interest zones with OB / FVG / EMA50 confluence."""
    zone_input: dict[str, pd.DataFrame] = {}
    for tf in cfg.zone_tfs:
        df = htf_frames.get(tf)
        if df is not None and len(df) >= 12:
            zone_input[tf] = df.tail(cfg.htf_lookback_bars)

    if not zone_input:
        return []

    # Choose reference ATR appropriate to trading style (4H for intraday, Daily for swing)
    ref_order = ("4H", "Daily", "1H") if cfg.mode == "intraday" else ("Daily", "4H")
    atr_ref: float | None = None
    retest_df: pd.DataFrame | None = None
    for tf in ref_order:
        df = zone_input.get(tf)
        if df is not None:
            if retest_df is None:
                retest_df = df
            val = _fast_atr(df, period=cfg.atr_period)
            if val is not None and val > 0:
                atr_ref = val
                break

    if atr_ref is None or atr_ref <= 0:
        atr_ref = current_price * 0.005

    points = _fast_collect_zone_points(zone_input, atr=atr_ref, left=cfg.swing_left, right=cfg.swing_right)
    raw_zones = _cluster_strategy_zones(
        points,
        current_price=current_price,
        atr_ref=atr_ref,
        zone_width_mult=cfg.zone_width_mult,
    )
    if not raw_zones:
        return []

    # Collect OB, FVG, EMA50 from primary zone timeframes
    confl_sources: list[tuple[str | None, str | None, str | None, str | None, float | None, float | None]] = []
    for tf in ref_order:
        df = zone_input.get(tf)
        if df is None or len(df) < 15:
            continue
        ob_window = df.tail(90)
        bull_ob, bear_ob = _fast_order_blocks(ob_window, left=cfg.swing_left, right=cfg.swing_right)
        bull_fvg, bear_fvg = _fast_find_fvg(df)
        ema50 = _ema_value(df, 50)
        ema200 = _ema_value(df, 200)
        confl_sources.append((bull_ob, bear_ob, bull_fvg, bear_fvg, ema50, ema200))

    for z in raw_zones:
        z["retested"] = _zone_retested(z, retest_df)
        hits: set[str] = set()
        for bull_ob, bear_ob, bull_fvg, bear_fvg, ema50, ema200 in confl_sources:
            hits.update(_zone_confluences(z, bull_ob, bear_ob, bull_fvg, bear_fvg, ema50, ema200))
        z["confluences"] = sorted(hits)
        z["strength"], z["reason"] = _score_strategy_zone(z, z["confluences"])

    merged = _merge_strategy_zones(raw_zones, atr_ref=atr_ref, zone_width_mult=cfg.zone_width_mult)

    def _extract_last_event_ts(z_dict: dict) -> pd.Timestamp | None:
        ts_list: list[pd.Timestamp] = []
        for ev in z_dict.get("_events", ()):
            raw_t = ev.get("time")
            if isinstance(raw_t, (pd.Timestamp, np.datetime64)):
                ts = pd.Timestamp(raw_t)
                ts_list.append(ts.tz_localize("UTC") if ts.tzinfo is None else ts.tz_convert("UTC"))
        return max(ts_list) if ts_list else None

    result = [
        Zone(
            low=round(float(z["low"]), 4),
            high=round(float(z["high"]), 4),
            mid=round(float(z["mid"]), 4),
            timeframe=str(z["timeframe"]),
            timeframes=tuple(z.get("timeframes", [z["timeframe"]])),
            zone_type=str(z["type"]),
            strength=str(z["strength"]),
            touches=int(z["touches"]),
            retested=bool(z.get("retested", False)),
            confluences=tuple(z.get("confluences", ())),
            reason=str(z.get("reason", "")),
            last_event_ts=_extract_last_event_ts(z),
        )
        for z in merged
    ]
    result.sort(key=lambda z: z.low)
    return result


def count_zone_visits(
    work_df: pd.DataFrame,
    zone: Zone,
    separation_bars: int = 8,
    lookback_bars: int = 200,
    min_away_distance: float = 0.0,
) -> int:
    """Count distinct price visits to `zone` on the working timeframe.

    Consecutive bars inside/hovering at the zone belong to the SAME visit.
    A new visit is counted only after price has stayed outside `zone` for at
    least `separation_bars` bars AND moved at least `min_away_distance` away
    from the zone boundary (so tiny 15M wiggles on a 4H zone never falsely
    exhaust a fresh 1st/2nd touch).
    """
    if work_df is None or work_df.empty:
        return 0
    window = work_df.tail(lookback_bars)
    lows = window["Low"].to_numpy(dtype=float)
    highs = window["High"].to_numpy(dtype=float)

    visits = 0
    in_visit = False
    bars_outside = separation_bars
    moved_away = True

    for lo, hi in zip(lows, highs):
        touches_bar = (lo <= zone.high) and (hi >= zone.low)
        if touches_bar:
            if not in_visit and bars_outside >= separation_bars and moved_away:
                visits += 1
                in_visit = True
            bars_outside = 0
            moved_away = False
        else:
            bars_outside += 1
            if min_away_distance <= 0.0:
                moved_away = True
            elif lo > zone.high + min_away_distance or hi < zone.low - min_away_distance:
                moved_away = True
            if bars_outside >= separation_bars and moved_away:
                in_visit = False

    return visits


def _is_zone_broken_by_body(candle_close: float, zone: Zone, direction: str) -> bool:
    """Return True if a closed candle broke cleanly beyond the zone's far edge."""
    if direction == "BUY":
        return candle_close < zone.low
    return candle_close > zone.high


def detect_candlestick_reaction(
    work_df: pd.DataFrame,
    zone: Zone,
    direction: str,
    atr_work: float,
    cfg: StrategyConfig,
) -> tuple[str | None, float | None]:
    """Mode A reaction detector on the last closed working candle.

    Returns (trigger_type, reaction_extremum) where trigger_type is
    'pinbar' | 'engulfing' | None, and reaction_extremum is the candle low
    (for BUY) or candle high (for SELL) used for Stop Loss placement.
    """
    if work_df is None or len(work_df) < 2:
        return None, None

    curr = work_df.iloc[-1]
    prev = work_df.iloc[-2]

    c_open = float(curr["Open"])
    c_high = float(curr["High"])
    c_low = float(curr["Low"])
    c_close = float(curr["Close"])
    c_range = c_high - c_low

    p_open = float(prev["Open"])
    p_high = float(prev["High"])
    p_low = float(prev["Low"])
    p_close = float(prev["Close"])

    # Full-body break beyond the zone invalidates any reaction
    if _is_zone_broken_by_body(c_close, zone, direction):
        return None, None

    min_candle_size = 0.20 * atr_work if atr_work > 0 else 0.0

    # --- 1. Pin-bar check ---
    if c_range > 0 and c_range >= min_candle_size:
        if direction == "BUY":
            touched = (c_low <= zone.high) and (c_high >= zone.low)
            lower_wick = min(c_open, c_close) - c_low
            wick_ratio = lower_wick / c_range
            if touched and wick_ratio >= cfg.pinbar_wick_ratio and c_close >= c_open:
                return "pinbar", c_low
        else:
            touched = (c_high >= zone.low) and (c_low <= zone.high)
            upper_wick = c_high - max(c_open, c_close)
            wick_ratio = upper_wick / c_range
            if touched and wick_ratio >= cfg.pinbar_wick_ratio and c_close <= c_open:
                return "pinbar", c_high

    # --- 2. Engulfing check ---
    prev_body = abs(p_close - p_open)
    curr_body = abs(c_close - c_open)
    if prev_body > 0 and curr_body >= prev_body and curr_body >= min_candle_size:
        tol = cfg.engulfing_open_tolerance * prev_body
        if direction == "BUY":
            touched = (min(c_low, p_low) <= zone.high) and (max(c_high, p_high) >= zone.low)
            if (
                touched
                and p_close < p_open
                and c_close > c_open
                and c_close >= p_open
                and c_open <= p_close + tol
            ):
                return "engulfing", min(c_low, p_low)
        else:
            touched = (max(c_high, p_high) >= zone.low) and (min(c_low, p_low) <= zone.high)
            if (
                touched
                and p_close > p_open
                and c_close < c_open
                and c_close <= p_open
                and c_open >= p_close - tol
            ):
                return "engulfing", max(c_high, p_high)

    return None, None


def detect_choch_reaction(
    work_df: pd.DataFrame,
    zone: Zone,
    direction: str,
    cfg: StrategyConfig,
) -> tuple[str | None, float | None]:
    """Mode B reaction detector: micro-structure CHoCH/BOS on working TF after zone touch.

    Conditions:
      1. Price touched `zone` within the last `cfg.choch_lookback_bars` bars.
      2. No bar from the touch bar through the current bar closed beyond the
         zone's outer edge (full-body break invalidates the zone).
      3. Current bar is the FIRST candle whose close breaks the latest confirmed
         micro swing high (for BUY) or micro swing low (for SELL).
    """
    min_bars = max(cfg.choch_lookback_bars + 5, cfg.choch_swing_left + cfg.choch_swing_right + 6)
    if work_df is None or len(work_df) < min_bars:
        return None, None

    window = work_df.tail(max(45, cfg.choch_lookback_bars + 25)).reset_index(drop=True)
    n = len(window)
    curr = window.iloc[-1]
    prev = window.iloc[-2]
    c_close = float(curr["Close"])
    c_open = float(curr["Open"])
    p_close = float(prev["Close"])

    if _is_zone_broken_by_body(c_close, zone, direction):
        return None, None

    # Find the most recent touch inside the lookback window
    start_scan = max(0, n - cfg.choch_lookback_bars)
    touch_idx: int | None = None
    for i in range(n - 1, start_scan - 1, -1):
        lo = float(window["Low"].iloc[i])
        hi = float(window["High"].iloc[i])
        if lo <= zone.high and hi >= zone.low:
            touch_idx = i
            break

    if touch_idx is None:
        return None, None

    # Ensure no full-body close broke the zone since the touch (and including touch)
    for i in range(touch_idx, n):
        if _is_zone_broken_by_body(float(window["Close"].iloc[i]), zone, direction):
            return None, None

    # Detect micro swings using only candles prior to current close
    w_highs = window["High"].to_numpy(dtype=float)[:-1]
    w_lows = window["Low"].to_numpy(dtype=float)[:-1]
    is_high, is_low = _fast_swing_masks(
        w_highs, w_lows, left=cfg.choch_swing_left, right=cfg.choch_swing_right
    )

    if direction == "BUY":
        sh_idx = np.flatnonzero(is_high)
        if len(sh_idx) == 0:
            return None, None
        ref_level = float(w_highs[sh_idx[-1]])
        if c_close > ref_level and p_close <= ref_level and c_close > c_open:
            reaction_low = float(window["Low"].iloc[touch_idx:n].min())
            return "choch", reaction_low
    else:
        sl_idx = np.flatnonzero(is_low)
        if len(sl_idx) == 0:
            return None, None
        ref_level = float(w_lows[sl_idx[-1]])
        if c_close < ref_level and p_close >= ref_level and c_close < c_open:
            reaction_high = float(window["High"].iloc[touch_idx:n].max())
            return "choch", reaction_high

    return None, None


class ZoneToZoneTrendStrategy:
    """Stateless/reusable deterministic Zone-to-Zone Trend strategy engine."""

    def __init__(
        self,
        config: StrategyConfig | None = None,
        exec_config: ExecutionConfig | None = None,
    ) -> None:
        self.config = config or StrategyConfig()
        self.exec_config = exec_config or ExecutionConfig()

    def build_htf_context(
        self,
        htf_frames: Mapping[str, pd.DataFrame],
        current_price: float,
    ) -> dict:
        """Compute HTF trend, impulse range, and interest zones from closed HTF bars."""
        htf_bias, htf_structures = detect_htf_trend(htf_frames, self.config)
        impulse_df = htf_frames.get(self.config.impulse_tf)
        pd_pct, leg_low, leg_high = compute_premium_discount(
            impulse_df,
            current_price,
            lookback=self.config.impulse_lookback,
            swing_left=self.config.swing_left,
            swing_right=self.config.swing_right,
        )
        zones = (
            build_strategy_zones(htf_frames, current_price, self.config)
            if htf_bias in ("bullish", "bearish")
            else []
        )
        return {
            "htf_bias": htf_bias,
            "htf_structures": htf_structures,
            "pd_pct": pd_pct,
            "leg_low": leg_low,
            "leg_high": leg_high,
            "zones": zones,
        }

    def evaluate_bar(
        self,
        work_df: pd.DataFrame,
        htf_frames: Mapping[str, pd.DataFrame],
        account_balance: float | None = None,
        spread: float | None = None,
        htf_context: dict | None = None,
        precomputed_atr: float | None = None,
    ) -> SignalCandidate | None:
        """Evaluate the last CLOSED bar of `work_df` for a valid Zone-to-Zone signal.

        `htf_frames` must contain only HTF candles already closed at or before
        the close of `work_df.iloc[-1]`.
        """
        cfg = self.config
        if work_df is None or len(work_df) < cfg.atr_period + 5:
            return None

        curr = work_df.iloc[-1]
        entry_price = float(curr["Close"])
        ts = pd.Timestamp(work_df.index[-1])

        atr_work = (
            float(precomputed_atr)
            if precomputed_atr is not None
            else _fast_atr(work_df, period=cfg.atr_period)
        )
        if atr_work is None or not math.isfinite(atr_work) or atr_work <= 0:
            return None

        ctx = htf_context if htf_context is not None else self.build_htf_context(htf_frames, entry_price)
        htf_bias = ctx["htf_bias"]
        if htf_bias not in ("bullish", "bearish"):
            return None

        direction = "BUY" if htf_bias == "bullish" else "SELL"

        # Recompute exact Premium/Discount at current bar's close
        leg_low = ctx.get("leg_low")
        leg_high = ctx.get("leg_high")
        if leg_low is not None and leg_high is not None and leg_high > leg_low:
            pd_pct = (entry_price - leg_low) / (leg_high - leg_low)
        else:
            pd_pct = 0.5

        # 2. Premium/Discount filter (optional in v2; strictly enforced by default in v1)
        if cfg.use_premium_discount:
            if leg_low is None or leg_high is None or leg_high <= leg_low:
                return None
            if direction == "BUY" and not (pd_pct < cfg.discount_threshold):
                return None
            if direction == "SELL" and not (pd_pct > cfg.premium_threshold):
                return None

        zones: list[Zone] = ctx.get("zones", [])
        if not zones:
            return None

        used_spread = self.exec_config.spread if spread is None else float(spread)
        used_balance = self.exec_config.initial_balance if account_balance is None else float(account_balance)

        # 3. Filter candidate entry zones (strength + confluence + freshness)
        working_zones = [
            z for z in zones
            if z.is_working_entry_zone(direction, cfg.allow_medium_with_confluence)
        ]
        if not working_zones:
            return None

        # Opposite zones (strong first, medium fallback for v2 when price is at extremes)
        if direction == "BUY":
            strong_targets = [z for z in zones if z.strength == "сильная" and z.low > entry_price]
            strong_targets.sort(key=lambda z: z.low)
            medium_targets = [z for z in zones if z.strength == "средняя" and z.low > entry_price]
            medium_targets.sort(key=lambda z: z.low)
        else:
            strong_targets = [z for z in zones if z.strength == "сильная" and z.high < entry_price]
            strong_targets.sort(key=lambda z: z.high, reverse=True)
            medium_targets = [z for z in zones if z.strength == "средняя" and z.high < entry_price]
            medium_targets.sort(key=lambda z: z.high, reverse=True)

        nearest_strong_target = strong_targets[0] if strong_targets else None
        if nearest_strong_target is None and cfg.tp_fallback_mode == "strong_only":
            return None

        # 4. Find best reacting fresh entry zone
        matched: list[tuple[tuple, SignalCandidate]] = []

        for entry_zone in working_zones:
            # Skip if entry_zone overlaps or lies beyond nearest strong target
            if nearest_strong_target is not None:
                if direction == "BUY" and entry_zone.high >= nearest_strong_target.low:
                    continue
                if direction == "SELL" and entry_zone.low <= nearest_strong_target.high:
                    continue

            # Fast path: reject exhausted HTF zones immediately before reaction scan
            if entry_zone.touches > cfg.max_zone_touches:
                continue

            # Check reaction trigger BEFORE expensive multi-bar visit scanning
            if cfg.trigger_mode == "candlestick":
                trigger_type, extremum = detect_candlestick_reaction(
                    work_df, entry_zone, direction, atr_work, cfg
                )
            elif cfg.trigger_mode == "choch":
                trigger_type, extremum = detect_choch_reaction(work_df, entry_zone, direction, cfg)
            elif cfg.trigger_mode == "any":
                trigger_type, extremum = detect_candlestick_reaction(
                    work_df, entry_zone, direction, atr_work, cfg
                )
                if trigger_type is None:
                    trigger_type, extremum = detect_choch_reaction(work_df, entry_zone, direction, cfg)
            else:
                raise ValueError(f"Unsupported trigger_mode: {cfg.trigger_mode!r}")

            if trigger_type is None or extremum is None:
                continue

            # Freshness check: count HTF touches + any completed post-formation
            # working-TF revisits (strictly after the zone's last HTF event so
            # pre-formation price traffic never falsely exhausts a fresh zone).
            if entry_zone.last_event_ts is not None and isinstance(work_df.index, pd.DatetimeIndex):
                w_idx = work_df.index
                ref_ts = (
                    entry_zone.last_event_ts
                    if w_idx.tz is not None
                    else entry_zone.last_event_ts.tz_localize(None)
                )
                post_df = work_df.loc[w_idx > ref_ts]
                post_visits = count_zone_visits(
                    post_df,
                    entry_zone,
                    separation_bars=cfg.zone_visit_separation_bars,
                    min_away_distance=0.5 * atr_work,
                )
                # Current visit is the active retest; prior completed revisits add to HTF touches
                touch_number = max(1, entry_zone.touches + max(0, post_visits - 1))
            else:
                work_visits = count_zone_visits(
                    work_df,
                    entry_zone,
                    separation_bars=cfg.zone_visit_separation_bars,
                    min_away_distance=0.5 * atr_work,
                )
                touch_number = max(1, work_visits, entry_zone.touches)
            if touch_number > cfg.max_zone_touches:
                continue

            # 5. Compute SL, TP (with v2 fallback when no strong opposing zone exists), and enforce RR >= min_rr
            if direction == "BUY":
                stop_loss = min(entry_zone.low, extremum) - cfg.sl_atr_buffer * atr_work - used_spread
                risk = entry_price - stop_loss
            else:
                stop_loss = max(entry_zone.high, extremum) + cfg.sl_atr_buffer * atr_work + used_spread
                risk = stop_loss - entry_price

            if risk <= 0.0:
                continue

            target_zone: Zone | None = None
            take_profit: float | None = None

            if nearest_strong_target is not None:
                strong_tp = (
                    nearest_strong_target.low - cfg.tp_atr_offset * atr_work
                    if direction == "BUY"
                    else nearest_strong_target.high + cfg.tp_atr_offset * atr_work
                )
                strong_reward = (strong_tp - entry_price) if direction == "BUY" else (entry_price - strong_tp)
                if strong_reward <= 0.0 or (strong_reward / risk) < cfg.min_rr:
                    # Opposing strong zone sits closer than min_rr (2.0R) -> blocked wall, reject!
                    continue
                target_zone = nearest_strong_target
                take_profit = strong_tp
            elif cfg.tp_fallback_mode == "medium_or_r":
                # Free space with NO opposing strong zone closer than 2.0R:
                # try nearest medium zone yielding >= min_rr, else structural target (e.g. 2.5R)
                for mz in medium_targets:
                    if direction == "BUY" and entry_zone.high >= mz.low:
                        continue
                    if direction == "SELL" and entry_zone.low <= mz.high:
                        continue
                    med_tp = (
                        mz.low - cfg.tp_atr_offset * atr_work
                        if direction == "BUY"
                        else mz.high + cfg.tp_atr_offset * atr_work
                    )
                    med_reward = (med_tp - entry_price) if direction == "BUY" else (entry_price - med_tp)
                    if med_reward > 0.0 and (med_reward / risk) >= cfg.min_rr:
                        target_zone = mz
                        take_profit = med_tp
                        break

                if target_zone is None:
                    struct_mult = max(cfg.min_rr, cfg.structural_tp_r)
                    take_profit = (
                        entry_price + struct_mult * risk
                        if direction == "BUY"
                        else entry_price - struct_mult * risk
                    )
                    half_band = max(0.25 * atr_work, 0.5)
                    target_zone = Zone(
                        low=round(take_profit - half_band, 4),
                        high=round(take_profit + half_band, 4),
                        mid=round(take_profit, 4),
                        timeframe=cfg.impulse_tf,
                        timeframes=(cfg.impulse_tf,),
                        zone_type="resistance" if direction == "BUY" else "support",
                        strength="структурная",
                        touches=0,
                        retested=False,
                        confluences=(),
                        reason=f"structural {struct_mult:.1f}R target",
                    )

            if target_zone is None or take_profit is None:
                continue

            reward = (take_profit - entry_price) if direction == "BUY" else (entry_price - take_profit)
            if reward <= 0.0:
                continue

            rr = reward / risk
            if rr < cfg.min_rr:
                continue

            lot_calc = calculate_lot_size(
                account_balance=used_balance,
                risk_pct=self.exec_config.risk_pct,
                entry_price=entry_price,
                stop_loss=stop_loss,
                contract_size=self.exec_config.contract_size,
                min_lot=self.exec_config.min_lot,
                lot_step=self.exec_config.lot_step,
            )

            reason = (
                f"{cfg.mode}/{trigger_type}: HTF={htf_bias}, P/D={pd_pct * 100:.1f}%, "
                f"zone={entry_zone.low:.2f}-{entry_zone.high:.2f} ({entry_zone.strength}, touch #{touch_number}), "
                f"target={target_zone.low:.2f}-{target_zone.high:.2f}, RR=1:{rr:.2f}"
            )

            candidate = SignalCandidate(
                timestamp=ts,
                direction=direction,
                entry_price=round(entry_price, 2),
                stop_loss=round(stop_loss, 2),
                take_profit=round(take_profit, 2),
                rr=round(rr, 3),
                atr=round(atr_work, 4),
                lot_size=lot_calc.lot_size,
                risk_usd=lot_calc.risk_usd_actual,
                htf_bias=htf_bias,
                htf_structures=dict(ctx["htf_structures"]),
                premium_discount_pct=round(pd_pct, 4),
                entry_zone=entry_zone,
                target_zone=target_zone,
                trigger_type=trigger_type,
                zone_touch_number=touch_number,
                mode=cfg.mode,
                reason_summary=reason,
            )

            # Priority: 1st/2nd touch first, then strong over medium, then higher RR
            priority_key = (
                0 if touch_number <= cfg.priority_max_touches else 1,
                0 if entry_zone.strength == "сильная" else 1,
                touch_number,
                -rr,
            )
            matched.append((priority_key, candidate))

        if not matched:
            return None
        matched.sort(key=lambda item: item[0])
        return matched[0][1]


def slice_closed_htf_frames(
    frames: Mapping[str, pd.DataFrame],
    work_tf: str,
    work_bar_open: pd.Timestamp,
    required_tfs: tuple[str, ...],
) -> dict[str, pd.DataFrame]:
    """Return strictly CLOSED HTF slices at the close of `work_bar_open` (zero look-ahead).

    An HTF candle opened at `htf_open` with duration `D_htf` is visible iff:
        htf_open + D_htf <= work_bar_open + D_work
    """
    work_close = work_bar_open + TF_DURATIONS[work_tf]
    closed: dict[str, pd.DataFrame] = {}
    for tf in required_tfs:
        df = frames.get(tf)
        if df is None or df.empty:
            continue
        cutoff_open = work_close - TF_DURATIONS[tf]
        # searchsorted(side="right") finds all bars with index <= cutoff_open in O(log N)
        end_pos = int(df.index.searchsorted(cutoff_open, side="right"))
        closed[tf] = df.iloc[:end_pos]
    return closed
