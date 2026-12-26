"""
Historical OHLC data loader, normalizer, resampler, and local cache for XAUUSD.

Supports:
  - Standard CSV (timestamp/datetime/date, Open, High, Low, Close[, Volume])
  - Twelve Data CSV exports (semicolon or comma separated, chronological or reversed)
  - MetaTrader 5 CSV/TSV exports (<DATE>, <TIME>, <OPEN>, <HIGH>, <LOW>, <CLOSE>, ...)
  - Parquet files (when pyarrow or fastparquet is installed)
  - Resampling from a finer timeframe (e.g., 15M -> 1H, 4H, Daily)
  - Weekend / closed-market candle removal (reusing app.market_analysis rules)
"""

from __future__ import annotations

import importlib.util
import logging
from pathlib import Path
from typing import Mapping

import numpy as np
import pandas as pd

from app.market_analysis import (
    _drop_closed_market_candles,
    _merge_sunday_fragment_into_next_bar,
)
from app.market_overview import _resample_ohlc

logger = logging.getLogger(__name__)

CANONICAL_TFS: tuple[str, ...] = ("15M", "1H", "4H", "Daily")

TF_ALIASES: dict[str, str] = {
    "15m": "15M",
    "m15": "15M",
    "15min": "15M",
    "1h": "1H",
    "h1": "1H",
    "60m": "1H",
    "4h": "4H",
    "h4": "4H",
    "240m": "4H",
    "1d": "Daily",
    "d1": "Daily",
    "daily": "Daily",
    "day": "Daily",
}

TF_TO_INTERVAL: dict[str, str] = {
    "15M": "15m",
    "1H": "1h",
    "4H": "4h",
    "Daily": "1d",
}

TF_TO_PANDAS_RULE: dict[str, str] = {
    "15M": "15min",
    "1H": "1h",
    "4H": "4h",
    "Daily": "1D",
}

TF_DURATIONS: dict[str, pd.Timedelta] = {
    "15M": pd.Timedelta(minutes=15),
    "1H": pd.Timedelta(hours=1),
    "4H": pd.Timedelta(hours=4),
    "Daily": pd.Timedelta(days=1),
}


def parquet_engine_available() -> bool:
    """Return True if pandas can read/write Parquet in the current environment."""
    return (
        importlib.util.find_spec("pyarrow") is not None
        or importlib.util.find_spec("fastparquet") is not None
    )


def normalize_tf_name(tf: str) -> str:
    """Normalize timeframe labels like '15m', 'H4', 'D1' -> '15M', '4H', 'Daily'."""
    key = (tf or "").strip().lower()
    if key in TF_ALIASES:
        return TF_ALIASES[key]
    raise ValueError(f"Unsupported timeframe: {tf!r}. Expected one of {sorted(set(TF_ALIASES.values()))}")


def _clean_column_name(col: str) -> str:
    return str(col).strip().strip("<>").strip().lower()


def _detect_delimiter(sample: str) -> str:
    counts = {
        "\t": sample.count("\t"),
        ";": sample.count(";"),
        ",": sample.count(","),
    }
    best = max(counts, key=counts.get)
    return best if counts[best] > 0 else ","


def normalize_ohlc_dataframe(
    df: pd.DataFrame,
    timeframe: str = "15M",
    drop_weekends: bool = True,
) -> pd.DataFrame:
    """Normalize any OHLC DataFrame to UTC DatetimeIndex + [Open, High, Low, Close, Volume].

    Handles Twelve Data, MT5 (<DATE>/<TIME>/<OPEN>...), and standard OHLC layouts,
    sorts chronologically, drops duplicate timestamps, enforces OHLC consistency,
    and optionally strips closed-market weekend candles.
    """
    tf = normalize_tf_name(timeframe)
    if df is None or df.empty:
        return pd.DataFrame(columns=["Open", "High", "Low", "Close", "Volume"])

    frame = df.copy()
    if isinstance(frame.columns, pd.MultiIndex):
        frame.columns = frame.columns.get_level_values(0)

    col_map = {_clean_column_name(c): c for c in frame.columns}

    # Build DatetimeIndex if not already one
    if not isinstance(frame.index, pd.DatetimeIndex):
        if "date" in col_map and "time" in col_map:
            # MT5 export format: <DATE> (YYYY.MM.DD) + <TIME> (HH:MM:SS)
            date_str = frame[col_map["date"]].astype(str).str.strip().str.replace(".", "-", regex=False)
            time_str = frame[col_map["time"]].astype(str).str.strip()
            dt_index = pd.to_datetime(date_str + " " + time_str, utc=True, errors="coerce")
        else:
            ts_col = None
            for candidate in ("datetime", "timestamp", "date", "time", "unnamed: 0"):
                if candidate in col_map:
                    ts_col = col_map[candidate]
                    break
            if ts_col is None:
                raise ValueError(
                    f"Could not find datetime column in CSV/DataFrame columns: {list(frame.columns)}"
                )
            raw_ts = frame[ts_col].astype(str).str.strip().str.replace(".", "-", regex=False)
            dt_index = pd.to_datetime(raw_ts, utc=True, errors="coerce")
        frame.index = dt_index
    else:
        idx = frame.index
        frame.index = idx.tz_localize("UTC") if idx.tz is None else idx.tz_convert("UTC")

    frame = frame[~frame.index.isna()]

    required_map: dict[str, str] = {}
    for target, aliases in (
        ("Open", ("open", "o")),
        ("High", ("high", "h")),
        ("Low", ("low", "l")),
        ("Close", ("close", "c")),
    ):
        found = next((col_map[a] for a in aliases if a in col_map), None)
        if found is None:
            raise ValueError(f"Missing required column {target!r} in columns {list(frame.columns)}")
        required_map[target] = found

    vol_col = next(
        (col_map[a] for a in ("volume", "tickvol", "tick_volume", "vol", "v") if a in col_map),
        None,
    )

    out = pd.DataFrame(index=frame.index)
    for target, src in required_map.items():
        out[target] = pd.to_numeric(frame[src], errors="coerce")
    if vol_col is not None:
        out["Volume"] = pd.to_numeric(frame[vol_col], errors="coerce").fillna(0.0)
    else:
        out["Volume"] = 0.0

    out = out.dropna(subset=["Open", "High", "Low", "Close"])
    out = out[(out["Open"] > 0) & (out["High"] > 0) & (out["Low"] > 0) & (out["Close"] > 0)]

    # Ensure High >= max(Open, Close) and Low <= min(Open, Close)
    out["High"] = np.maximum(out["High"], np.maximum(out["Open"], out["Close"]))
    out["Low"] = np.minimum(out["Low"], np.minimum(out["Open"], out["Close"]))

    out = out.sort_index()
    out = out[~out.index.duplicated(keep="last")]
    out.index.name = "Date"

    if drop_weekends and not out.empty:
        interval = TF_TO_INTERVAL[tf]
        out = _drop_closed_market_candles(out, interval=interval)
        if tf == "Daily" and len(out) >= 2:
            out = _merge_sunday_fragment_into_next_bar(out)

    return out


def load_ohlc_file(
    path: str | Path,
    timeframe: str = "15M",
    drop_weekends: bool = True,
) -> pd.DataFrame:
    """Load historical XAUUSD OHLC candles from a local CSV or Parquet file."""
    file_path = Path(path)
    if not file_path.exists():
        raise FileNotFoundError(f"OHLC file not found: {file_path}")

    suffix = file_path.suffix.lower()
    if suffix in (".parquet", ".pq"):
        if not parquet_engine_available():
            raise RuntimeError(
                "Parquet file requested, but neither 'pyarrow' nor 'fastparquet' is installed. "
                "Use CSV files or install pyarrow in the virtual environment."
            )
        raw = pd.read_parquet(file_path)
    else:
        with file_path.open("r", encoding="utf-8-sig", errors="replace") as f:
            sample = "".join(f.readline() for _ in range(3))
        sep = _detect_delimiter(sample)
        raw = pd.read_csv(file_path, sep=sep)

    return normalize_ohlc_dataframe(raw, timeframe=timeframe, drop_weekends=drop_weekends)


def save_ohlc_cache(
    df: pd.DataFrame,
    cache_path: str | Path,
    fmt: str = "auto",
) -> Path:
    """Persist normalized OHLC candles to CSV or Parquet."""
    path = Path(cache_path)
    path.parent.mkdir(parents=True, exist_ok=True)

    chosen_fmt = fmt.lower()
    if chosen_fmt == "auto":
        if path.suffix.lower() in (".parquet", ".pq") and parquet_engine_available():
            chosen_fmt = "parquet"
        else:
            chosen_fmt = "csv"
            if path.suffix.lower() in (".parquet", ".pq"):
                path = path.with_suffix(".csv")

    if chosen_fmt == "parquet":
        if not parquet_engine_available():
            raise RuntimeError("Cannot write Parquet without 'pyarrow' or 'fastparquet'.")
        df.to_parquet(path)
    else:
        to_write = df.copy()
        to_write.index.name = "datetime"
        to_write.to_csv(path)

    return path


def resample_timeframes(
    base_df: pd.DataFrame,
    base_tf: str = "15M",
    target_tfs: tuple[str, ...] = CANONICAL_TFS,
    drop_weekends: bool = True,
) -> dict[str, pd.DataFrame]:
    """Build multi-timeframe dictionary from a single base OHLC frame (e.g. 15M)."""
    canonical_base = normalize_tf_name(base_tf)
    base_clean = normalize_ohlc_dataframe(base_df, timeframe=canonical_base, drop_weekends=drop_weekends)
    base_dur = TF_DURATIONS[canonical_base]

    frames: dict[str, pd.DataFrame] = {}
    for raw_tf in target_tfs:
        tf = normalize_tf_name(raw_tf)
        if tf == canonical_base:
            frames[tf] = base_clean.copy()
            continue
        if TF_DURATIONS[tf] < base_dur:
            continue
        rule = TF_TO_PANDAS_RULE[tf]
        resampled = _resample_ohlc(base_clean, rule)
        frames[tf] = normalize_ohlc_dataframe(resampled, timeframe=tf, drop_weekends=drop_weekends)
    return frames


def load_multi_timeframe_dataset(
    file_map: Mapping[str, str | Path] | None = None,
    data_dir: str | Path | None = None,
    symbol: str = "XAUUSD",
    drop_weekends: bool = True,
) -> dict[str, pd.DataFrame]:
    """Load 15M, 1H, 4H, Daily frames from explicit paths or a directory.

    Any missing coarser timeframes are automatically resampled from the finest
    available timeframe (e.g., providing only 15M builds 15M, 1H, 4H, Daily).
    """
    loaded: dict[str, pd.DataFrame] = {}

    if file_map:
        for raw_tf, path in file_map.items():
            if path is None:
                continue
            tf = normalize_tf_name(raw_tf)
            loaded[tf] = load_ohlc_file(path, timeframe=tf, drop_weekends=drop_weekends)

    if data_dir is not None:
        base_dir = Path(data_dir)
        if base_dir.exists():
            sym_lower = symbol.lower()
            candidates_by_tf = {
                "15M": ("15m", "m15", "15min"),
                "1H": ("1h", "h1"),
                "4H": ("4h", "h4"),
                "Daily": ("1d", "d1", "daily"),
            }
            extensions = (".parquet", ".pq", ".csv") if parquet_engine_available() else (".csv",)
            for tf, tags in candidates_by_tf.items():
                if tf in loaded:
                    continue
                for tag in tags:
                    for ext in extensions:
                        for pattern in (
                            f"{sym_lower}_{tag}{ext}",
                            f"{symbol}_{tag}{ext}",
                            f"{symbol}_{tag.upper()}{ext}",
                            f"{tag}{ext}",
                        ):
                            candidate = base_dir / pattern
                            if candidate.exists():
                                loaded[tf] = load_ohlc_file(
                                    candidate, timeframe=tf, drop_weekends=drop_weekends
                                )
                                break
                        if tf in loaded:
                            break
                    if tf in loaded:
                        break

    if not loaded:
        raise FileNotFoundError(
            "No historical OHLC data files were provided or discovered in data_dir."
        )

    # Fill missing coarser TFs from the finest available timeframe
    finest_tf = min(loaded.keys(), key=lambda t: TF_DURATIONS[t])
    finest_df = loaded[finest_tf]
    missing_coarser = tuple(
        tf for tf in CANONICAL_TFS
        if tf not in loaded and TF_DURATIONS[tf] > TF_DURATIONS[finest_tf]
    )
    if missing_coarser:
        derived = resample_timeframes(
            finest_df,
            base_tf=finest_tf,
            target_tfs=missing_coarser,
            drop_weekends=drop_weekends,
        )
        loaded.update(derived)

    return loaded


def fetch_and_cache_from_twelvedata(
    cache_dir: str | Path,
    symbol: str = "XAUUSD",
    timeframes: tuple[str, ...] = CANONICAL_TFS,
    outputsize: int = 5000,
) -> dict[str, pd.DataFrame]:
    """Fetch closed historical bars via existing Twelve Data client and cache locally.

    Respects the shared Twelve Data rate limiter and daily 800-request quota
    implemented in app.twelvedata_data.
    """
    from app.market_analysis import _closed_candles
    from app.twelvedata_data import get_twelvedata_ohlc

    out_dir = Path(cache_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    frames: dict[str, pd.DataFrame] = {}

    for raw_tf in timeframes:
        tf = normalize_tf_name(raw_tf)
        interval = TF_TO_INTERVAL[tf]
        raw_df = get_twelvedata_ohlc(symbol=symbol, timeframe=interval, count=outputsize)
        if raw_df is None or raw_df.empty:
            logger.warning("Twelve Data returned empty data for %s/%s", symbol, interval)
            continue
        closed = _closed_candles(raw_df, interval)
        clean = normalize_ohlc_dataframe(closed, timeframe=tf, drop_weekends=True)
        cache_file = out_dir / f"{symbol}_{interval}.csv"
        save_ohlc_cache(clean, cache_file, fmt="csv")
        frames[tf] = clean

    return frames


def generate_synthetic_xauusd_dataset(
    num_15m_bars: int = 4000,
    seed: int = 42,
    start_price: float = 2600.0,
) -> dict[str, pd.DataFrame]:
    """Generate a realistic multi-regime synthetic XAUUSD 15M dataset (no weekends)
    for offline smoke tests, benchmarks, and unit tests.

    Produces trending waves with clear pullbacks into prior S/R zones and
    pin-bar / engulfing / micro-structure reactions so the full strategy and
    validation pipeline can be exercised deterministically without network access.
    """
    rng = np.random.default_rng(seed)

    # Build business-hour timestamps (Mon-Fri, skipping Sat/Sun)
    timestamps: list[pd.Timestamp] = []
    cur = pd.Timestamp("2025-01-06 00:00:00", tz="UTC")  # Monday
    while len(timestamps) < num_15m_bars:
        wd = cur.weekday()
        # Exclude Fri >= 21:00 UTC through Sun < 22:00 UTC (NY weekend window)
        if not (wd == 5 or (wd == 4 and cur.hour >= 21) or (wd == 6 and cur.hour < 22)):
            timestamps.append(cur)
        cur += pd.Timedelta(minutes=15)

    prices_open = np.empty(num_15m_bars, dtype=float)
    prices_high = np.empty(num_15m_bars, dtype=float)
    prices_low = np.empty(num_15m_bars, dtype=float)
    prices_close = np.empty(num_15m_bars, dtype=float)

    # Build realistic multi-day XAUUSD price action:
    # A slow macro sine/triangle wave (period ~1800 bars ≈ 19 trading days) creates
    # historical strong multi-TF S/R zones above and below price, while nested
    # 4H/1H trend waves (~160 bars ≈ 40h) pull back into discount/premium zones
    # and print pin-bar / engulfing / micro-CHoCH reactions toward opposite strong zones.
    price = start_price
    prices_open = np.empty(num_15m_bars, dtype=float)
    prices_high = np.empty(num_15m_bars, dtype=float)
    prices_low = np.empty(num_15m_bars, dtype=float)
    prices_close = np.empty(num_15m_bars, dtype=float)

    # Pre-build smooth structural target path so 4H/1H swings are cleanly confirmed
    t = np.arange(num_15m_bars, dtype=float)
    macro_wave = 140.0 * np.sin(2.0 * np.pi * t / 1400.0)
    h4_wave = 42.0 * np.sin(2.0 * np.pi * t / 240.0)
    h1_wave = 14.0 * np.sin(2.0 * np.pi * t / 48.0)
    target_path = start_price + macro_wave + h4_wave + h1_wave

    for i in range(num_15m_bars):
        bar_open = price
        # Mean-revert gently toward the structural path plus realistic 15M noise
        step = (target_path[i] - bar_open) * 0.45 + float(rng.normal(0.0, 1.15))
        bar_close = max(500.0, bar_open + step)

        # Detect local turning points of the 1H pullback wave to print realistic
        # rejection candles (pin-bars / engulfing) at zone tests
        h1_phase = (i % 48) / 48.0
        macro_slope = target_path[min(num_15m_bars - 1, i + 8)] - target_path[max(0, i - 8)]
        if 0.70 <= h1_phase <= 0.82 and macro_slope > 0 and (i % 2 == 0):
            bar_close = bar_open + float(rng.uniform(1.0, 2.2))
            bar_low = min(bar_open, bar_close) - float(rng.uniform(5.0, 8.5))
            bar_high = max(bar_open, bar_close) + float(rng.uniform(0.2, 0.8))
        elif 0.20 <= h1_phase <= 0.32 and macro_slope < 0 and (i % 2 == 0):
            bar_close = bar_open - float(rng.uniform(1.0, 2.2))
            bar_high = max(bar_open, bar_close) + float(rng.uniform(5.0, 8.5))
            bar_low = min(bar_open, bar_close) - float(rng.uniform(0.2, 0.8))
        else:
            wick_up = abs(float(rng.normal(0.85, 0.55)))
            wick_down = abs(float(rng.normal(0.85, 0.55)))
            bar_high = max(bar_open, bar_close) + wick_up
            bar_low = min(bar_open, bar_close) - wick_down

        prices_open[i] = round(bar_open, 2)
        prices_high[i] = round(bar_high, 2)
        prices_low[i] = round(bar_low, 2)
        prices_close[i] = round(bar_close, 2)
        price = bar_close

    df_15m = pd.DataFrame(
        {
            "Open": prices_open,
            "High": prices_high,
            "Low": prices_low,
            "Close": prices_close,
            "Volume": rng.integers(100, 1000, size=num_15m_bars).astype(float),
        },
        index=pd.DatetimeIndex(timestamps, name="Date"),
    )
    return resample_timeframes(df_15m, base_tf="15M", target_tfs=CANONICAL_TFS, drop_weekends=True)
