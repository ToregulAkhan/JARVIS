"""
Clean matplotlib candlestick chart renderer for XAUUSD Zone-to-Zone signals.

Thread-safe and headless (matplotlib Agg + FigureCanvasAgg, no global pyplot
state). Draws:
  - OHLC candlesticks on the working timeframe
  - Entry Zone (shaded band)
  - Target Zone (shaded band)
  - Entry, Stop Loss, and Take Profit horizontal levels with price badges
  - Reaction candle arrow (Pin-bar / Engulfing / CHoCH)
"""

from __future__ import annotations

from io import BytesIO

import matplotlib

matplotlib.use("Agg")
from matplotlib.backends.backend_agg import FigureCanvasAgg
from matplotlib.figure import Figure
from matplotlib.patches import Rectangle
import numpy as np
import pandas as pd

from app.backtest.strategy import SignalCandidate

_BG_COLOR = "#0f172a"
_AX_BG = "#111827"
_GRID_COLOR = "#1f2937"
_TEXT_COLOR = "#e2e8f0"
_BULL_COLOR = "#22c55e"
_BEAR_COLOR = "#ef4444"
_ENTRY_LINE_COLOR = "#38bdf8"
_SL_LINE_COLOR = "#f43f5e"
_TP_LINE_COLOR = "#10b981"
_ENTRY_ZONE_BUY = "#22c55e"
_ENTRY_ZONE_SELL = "#ef4444"
_TARGET_ZONE_COLOR = "#f59e0b"


def render_zone_signal_chart(
    work_df: pd.DataFrame,
    signal: SignalCandidate,
    asset: str = "XAUUSD",
    bars_to_show: int = 75,
) -> bytes:
    """Render a PNG candlestick chart illustrating the Zone-to-Zone signal."""
    if work_df is None or work_df.empty:
        raise ValueError("Cannot render chart from empty DataFrame")

    df = work_df.tail(max(20, bars_to_show)).copy()
    n = len(df)
    x = np.arange(n, dtype=float)

    opens = df["Open"].to_numpy(dtype=float)
    highs = df["High"].to_numpy(dtype=float)
    lows = df["Low"].to_numpy(dtype=float)
    closes = df["Close"].to_numpy(dtype=float)

    fig = Figure(figsize=(11, 6.2), dpi=130, facecolor=_BG_COLOR)
    canvas = FigureCanvasAgg(fig)
    ax = fig.add_subplot(111, facecolor=_AX_BG)

    right_pad = 10.0
    x_max = float(n - 1) + right_pad

    # 1. Shaded Entry Zone and Target Zone
    is_buy = signal.direction == "BUY"
    ez_color = _ENTRY_ZONE_BUY if is_buy else _ENTRY_ZONE_SELL

    ax.axhspan(
        signal.entry_zone.low,
        signal.entry_zone.high,
        color=ez_color,
        alpha=0.18,
        zorder=1,
    )
    ax.axhline(signal.entry_zone.low, color=ez_color, linestyle=":", linewidth=0.9, alpha=0.65, zorder=2)
    ax.axhline(signal.entry_zone.high, color=ez_color, linestyle=":", linewidth=0.9, alpha=0.65, zorder=2)
    ax.text(
        0.5,
        signal.entry_zone.high if is_buy else signal.entry_zone.low,
        f"  Entry Zone ({signal.entry_zone.low:.2f}-{signal.entry_zone.high:.2f}, #{signal.zone_touch_number})",
        color=ez_color,
        fontsize=8.5,
        fontweight="bold",
        va="bottom" if is_buy else "top",
        zorder=6,
    )

    ax.axhspan(
        signal.target_zone.low,
        signal.target_zone.high,
        color=_TARGET_ZONE_COLOR,
        alpha=0.16,
        zorder=1,
    )
    ax.axhline(signal.target_zone.low, color=_TARGET_ZONE_COLOR, linestyle=":", linewidth=0.9, alpha=0.65, zorder=2)
    ax.axhline(signal.target_zone.high, color=_TARGET_ZONE_COLOR, linestyle=":", linewidth=0.9, alpha=0.65, zorder=2)
    ax.text(
        0.5,
        signal.target_zone.low if is_buy else signal.target_zone.high,
        f"  Target Zone ({signal.target_zone.low:.2f}-{signal.target_zone.high:.2f})",
        color=_TARGET_ZONE_COLOR,
        fontsize=8.5,
        fontweight="bold",
        va="top" if is_buy else "bottom",
        zorder=6,
    )

    # 2. Candlesticks
    body_w = 0.62
    for i in range(n):
        o, h, l, c = opens[i], highs[i], lows[i], closes[i]
        color = _BULL_COLOR if c >= o else _BEAR_COLOR
        ax.plot([x[i], x[i]], [l, h], color=color, linewidth=1.0, zorder=3)
        body_bottom = min(o, c)
        body_height = max(abs(c - o), (h - l) * 0.03, 0.05)
        ax.add_patch(
            Rectangle(
                (x[i] - body_w / 2.0, body_bottom),
                body_w,
                body_height,
                facecolor=color,
                edgecolor=color,
                linewidth=0.6,
                zorder=4,
            )
        )

    # 3. Entry / SL / TP lines (projected from reaction candle to right edge)
    react_idx = n - 1
    if isinstance(df.index, pd.DatetimeIndex):
        sig_ts = pd.Timestamp(signal.timestamp)
        if df.index.tz is not None and sig_ts.tzinfo is None:
            sig_ts = sig_ts.tz_localize("UTC")
        elif df.index.tz is None and sig_ts.tzinfo is not None:
            sig_ts = sig_ts.tz_localize(None)
        matches = np.flatnonzero(df.index == sig_ts)
        if len(matches) > 0:
            react_idx = int(matches[-1])

    levels = [
        (signal.entry_price, _ENTRY_LINE_COLOR, f"ENTRY {signal.entry_price:.2f}", "-"),
        (signal.stop_loss, _SL_LINE_COLOR, f"SL {signal.stop_loss:.2f}", "--"),
        (signal.take_profit, _TP_LINE_COLOR, f"TP {signal.take_profit:.2f} (1:{signal.rr:.1f})", "--"),
    ]
    for price, color, label, style in levels:
        ax.plot([react_idx, x_max - 0.5], [price, price], color=color, linestyle=style, linewidth=1.5, zorder=5)
        ax.text(
            x_max - 0.4,
            price,
            label,
            color="#ffffff",
            fontsize=8.2,
            fontweight="bold",
            va="center",
            ha="right",
            bbox={"boxstyle": "round,pad=0.22", "facecolor": color, "edgecolor": "none", "alpha": 0.92},
            zorder=7,
        )

    # 4. Reaction candle arrow
    y_all = np.concatenate(
        [
            highs,
            lows,
            np.array(
                [
                    signal.entry_price,
                    signal.stop_loss,
                    signal.take_profit,
                    signal.entry_zone.low,
                    signal.entry_zone.high,
                    signal.target_zone.low,
                    signal.target_zone.high,
                ],
                dtype=float,
            ),
        ]
    )
    y_min, y_max = float(np.min(y_all)), float(np.max(y_all))
    y_span = max(y_max - y_min, 1.0)
    y_pad = y_span * 0.08
    ax.set_ylim(y_min - y_pad, y_max + y_pad)

    arrow_offset = y_span * 0.08
    if is_buy:
        xy = (react_idx, lows[react_idx])
        xytext = (react_idx, lows[react_idx] - arrow_offset)
        va = "top"
    else:
        xy = (react_idx, highs[react_idx])
        xytext = (react_idx, highs[react_idx] + arrow_offset)
        va = "bottom"

    ax.annotate(
        f"Reaction ({signal.trigger_type})",
        xy=xy,
        xytext=xytext,
        color="#facc15",
        fontsize=8.5,
        fontweight="bold",
        ha="center",
        va=va,
        arrowprops={"arrowstyle": "->", "color": "#facc15", "lw": 1.6},
        zorder=8,
    )

    # 5. Axes styling & X tick labels
    ax.set_xlim(-1.0, x_max)
    ax.grid(True, color=_GRID_COLOR, linestyle="-", linewidth=0.6, alpha=0.8)
    ax.tick_params(colors=_TEXT_COLOR, labelsize=8.5)
    for spine in ax.spines.values():
        spine.set_color("#334155")

    step = max(1, n // 7)
    tick_positions = list(range(0, n, step))
    if isinstance(df.index, pd.DatetimeIndex):
        tick_labels = [pd.Timestamp(df.index[pos]).strftime("%d.%m %H:%M") for pos in tick_positions]
    else:
        tick_labels = [str(pos) for pos in tick_positions]
    ax.set_xticks(tick_positions)
    ax.set_xticklabels(tick_labels, rotation=20, ha="right")

    tf_label = "15M" if signal.mode == "intraday" else "1H"
    dir_tag = "BUY" if is_buy else "SELL"
    ax.set_title(
        f"{asset} ({tf_label}) — Zone-to-Zone {dir_tag} | Trigger: {signal.trigger_type.upper()} | "
        f"RR 1:{signal.rr:.2f} | Lot: {signal.lot_size:.2f}",
        color=_TEXT_COLOR,
        fontsize=11,
        fontweight="bold",
        pad=10,
    )

    fig.tight_layout()
    buf = BytesIO()
    canvas.print_png(buf)
    buf.seek(0)
    return buf.getvalue()
