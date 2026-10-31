"""
Tests for the closed-market (weekend) candle filter in app/market_analysis.py:
  - _is_closed_market_time: Friday 17:00 -- Sunday 17:00 America/New_York,
    DST-aware via zoneinfo (not a fixed UTC offset).
  - _drop_closed_market_candles: drops every candle whose OPEN time falls
    in that window; never touches candles outside it, flat or not.
  - _market_closed_banner: the "⚠️ Рынок закрыт (выходные)..." header line,
    shown only while "now" itself is inside the window.

Network-free: no Twelve Data / yfinance calls anywhere in this file.
"""
from __future__ import annotations

import pandas as pd
import pytest

from app.market_analysis import (
    _atr,
    _closed_candles,
    _detect_structure_with_recency,
    _drop_closed_market_candles,
    _is_closed_market_time,
    _is_fully_closed_span,
    _market_closed_banner,
    _merge_sunday_fragment_into_next_bar,
)


# ---------------------------------------------------------------------------
# _is_closed_market_time
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("utc_str,expected_closed", [
    ("2026-10-26T12:00:00Z", False),  # Monday
    ("2026-10-28T12:00:00Z", False),  # Wednesday
    # Friday 30 Oct 2026 -- still EDT (UTC-4): 17:00 EDT = 21:00 UTC.
    ("2026-10-30T20:59:00Z", False),  # Friday 16:59 EDT -- still open
    ("2026-10-30T21:00:00Z", True),   # Friday 17:00 EDT -- closes
    ("2026-10-31T12:00:00Z", True),   # Saturday -- always closed
    # Sunday 1 Nov 2026 is the DST-transition day itself (US "falls back"
    # at 2am local). After the transition NY is EST (UTC-5): 17:00 EST = 22:00 UTC.
    ("2026-11-01T15:00:00Z", True),   # Sunday 10:00 EST -- still closed
    ("2026-11-01T21:59:00Z", True),   # Sunday 16:59 EST -- still closed
    ("2026-11-01T22:00:00Z", False),  # Sunday 17:00 EST -- reopens
    # Friday 6 Nov 2026 -- now EST (UTC-5): 17:00 EST = 22:00 UTC, ONE
    # HOUR LATER than the pre-DST Friday boundary above -- proves the
    # window is computed via zoneinfo, not a fixed UTC offset.
    ("2026-11-06T21:59:00Z", False),  # Friday 16:59 EST -- still open
    ("2026-11-06T22:00:00Z", True),   # Friday 17:00 EST -- closes
])
def test_is_closed_market_time_weekly_boundaries_and_dst(utc_str, expected_closed):
    ts = pd.Timestamp(utc_str)
    assert _is_closed_market_time(ts) is expected_closed


def test_is_closed_market_time_naive_timestamp_treated_as_utc():
    """Matches _closed_candles' own convention: a naive timestamp is
    treated as already-UTC, not localized to the system timezone."""
    naive_saturday = pd.Timestamp("2026-10-31T12:00:00")
    assert naive_saturday.tzinfo is None
    assert _is_closed_market_time(naive_saturday) is True


# ---------------------------------------------------------------------------
# _drop_closed_market_candles
# ---------------------------------------------------------------------------


def _hourly_frame(start: str, periods: int) -> pd.DataFrame:
    idx = pd.date_range(start, periods=periods, freq="1h", tz="UTC")
    return pd.DataFrame(
        {"Open": 100.0, "High": 101.0, "Low": 99.0, "Close": 100.0}, index=idx,
    )


def test_drop_closed_market_candles_removes_only_the_weekend_window():
    """48 hourly candles spanning Thursday 00:00 UTC through Saturday
    00:00 UTC the following week (8 full days) -- exactly one full
    Friday17:00-Sunday17:00 (NY) window must be removed, everything else
    kept."""
    df = _hourly_frame("2026-10-29T00:00:00Z", periods=24 * 8)  # Thu 29 Oct .. Fri 6 Nov
    out = _drop_closed_market_candles(df)
    assert len(out) < len(df)
    for ts in out.index:
        assert _is_closed_market_time(ts) is False
    # every dropped timestamp really was inside the window
    dropped = df.index.difference(out.index)
    assert len(dropped) > 0
    for ts in dropped:
        assert _is_closed_market_time(ts) is True


def test_drop_closed_market_candles_keeps_flat_candle_on_a_weekday():
    """A flat (O==H==L==C) candle on an ordinary trading day is real
    low-volatility price action, not filler -- must be KEPT. Flatness by
    itself is never a reason to drop a candle outside the closed window."""
    idx = pd.date_range("2026-10-28T10:00:00Z", periods=3, freq="1h", tz="UTC")  # Wednesday
    df = pd.DataFrame({"Open": 100.0, "High": 100.0, "Low": 100.0, "Close": 100.0}, index=idx)
    out = _drop_closed_market_candles(df)
    assert len(out) == 3


def test_drop_closed_market_candles_drops_flat_candle_inside_the_window():
    """A flat filler candle whose open time IS inside the closed window
    must be dropped, same as any other candle there -- flatness is not
    what disqualifies it, being inside the window is."""
    idx = pd.date_range("2026-10-31T10:00:00Z", periods=3, freq="1h", tz="UTC")  # Saturday
    df = pd.DataFrame({"Open": 100.0, "High": 100.0, "Low": 100.0, "Close": 100.0}, index=idx)
    out = _drop_closed_market_candles(df)
    assert len(out) == 0


def test_drop_closed_market_candles_noop_without_a_datetime_index():
    """Synthetic frames with a plain positional index (common in other
    tests, e.g. test_premium_discount.py) have no timestamp to classify
    -- must pass through unchanged, never raise."""
    df = pd.DataFrame({"Open": [100.0] * 5, "High": [101.0] * 5, "Low": [99.0] * 5, "Close": [100.0] * 5})
    out = _drop_closed_market_candles(df)
    assert len(out) == 5


def test_drop_closed_market_candles_handles_empty_and_none():
    assert _drop_closed_market_candles(None) is None
    empty = pd.DataFrame({"Open": [], "High": [], "Low": [], "Close": []})
    assert len(_drop_closed_market_candles(empty)) == 0


def test_drop_closed_market_candles_stops_recency_counter_from_growing_over_the_weekend():
    """Live bug: the "N свечей назад" counter kept growing across the
    weekend because every new (flat/filler) 15M bar a feed emitted was
    counted like a real candle. Two snapshots that differ ONLY by extra
    trailing weekend filler rows must produce the IDENTICAL recency count
    once filtered -- proving the filler rows never reach the detector."""
    base = _hourly_frame("2026-10-26T00:00:00Z", periods=24 * 5)  # Mon 26 Oct .. Sat 31 Oct 00:00
    # Simulate the feed emitting extra Saturday "08:00, 08:15..." filler
    # bars on top of the same base data.
    filler_idx = pd.date_range("2026-10-31T08:00:00Z", periods=4, freq="1h", tz="UTC")
    filler = pd.DataFrame({"Open": 100.0, "High": 101.0, "Low": 99.0, "Close": 100.0}, index=filler_idx)
    with_filler = pd.concat([base, filler])

    label_base, ago_base = _detect_structure_with_recency(_drop_closed_market_candles(base))
    label_filled, ago_filled = _detect_structure_with_recency(_drop_closed_market_candles(with_filler))

    assert ago_filled == ago_base
    assert label_filled == label_base


# ---------------------------------------------------------------------------
# _market_closed_banner
# ---------------------------------------------------------------------------


def test_market_closed_banner_none_when_market_open():
    now = pd.Timestamp("2026-10-28T12:00:00Z")  # Wednesday
    price_time = pd.Timestamp("2026-10-28T11:45:00Z")
    assert _market_closed_banner(now, 3875.35, price_time, 5) is None


def test_market_closed_banner_shown_when_market_closed():
    now = pd.Timestamp("2026-10-31T08:15:00Z")  # Saturday -- the live bug's own timestamp
    price_time = pd.Timestamp("2026-10-30T18:45:00Z")  # Friday 23:45 GMT+5
    banner = _market_closed_banner(now, 3875.35, price_time, 5)
    assert banner == "⚠️ Рынок закрыт (выходные). Последняя свеча: 3875.35 · пт 23:45 (GMT+5)"


def test_market_closed_banner_handles_missing_price_time():
    now = pd.Timestamp("2026-10-31T08:15:00Z")  # Saturday
    banner = _market_closed_banner(now, 3875.35, None, 5)
    assert banner is not None
    assert "3875.35" in banner


def test_market_closed_banner_localizes_naive_timestamps_as_utc():
    now = pd.Timestamp("2026-10-31T08:15:00")  # naive, Saturday
    price_time = pd.Timestamp("2026-10-30T18:45:00")  # naive
    banner = _market_closed_banner(now, 3875.35, price_time, 5)
    assert banner is not None


# ---------------------------------------------------------------------------
# Live-bug follow-up: a boundary-crossing Sunday/4H fragment has REAL
# trading in it and must never be dropped outright -- only a bar FULLY
# contained in the closed window (or flat) may be. D1 merges the
# surviving fragment into the next trading day instead of leaving it as
# its own (range-understating) bar.
# ---------------------------------------------------------------------------

from datetime import timedelta  # noqa: E402


def _daily_frame(rows: list[tuple[str, float, float, float, float]]) -> pd.DataFrame:
    """rows: (iso_date, open, high, low, close), one UTC-midnight bar each."""
    idx = pd.DatetimeIndex([pd.Timestamp(r[0], tz="UTC") for r in rows])
    return pd.DataFrame(
        {"Open": [r[1] for r in rows], "High": [r[2] for r in rows],
         "Low": [r[3] for r in rows], "Close": [r[4] for r in rows]},
        index=idx,
    )


def test_is_fully_closed_span_sunday_d1_is_not_fully_closed():
    """A Sunday-dated D1 bar's 24h span runs past the Sun17:00 NY
    reopen -- it has real trading in its last ~3-7 hours, so it must NOT
    read as fully closed."""
    open_ts = pd.Timestamp("2026-10-18T00:00:00Z")  # Sunday, EDT period
    assert _is_fully_closed_span(open_ts, timedelta(days=1)) is False


def test_is_fully_closed_span_saturday_d1_is_fully_closed():
    open_ts = pd.Timestamp("2026-10-17T00:00:00Z")  # Saturday
    assert _is_fully_closed_span(open_ts, timedelta(days=1)) is True


def test_is_fully_closed_span_4h_sunday_2000_utc_not_closed_edt():
    """From the task spec: 4H bar opening Sunday 20:00 UTC during EDT —
    crosses the Sun17:00 EDT (=21:00 UTC) reopen, must not be fully closed."""
    open_ts = pd.Timestamp("2026-10-18T20:00:00Z")  # Sunday, EDT period
    assert _is_fully_closed_span(open_ts, timedelta(hours=4)) is False


def test_is_fully_closed_span_4h_sunday_2100_utc_not_closed_est():
    """Same shape, one hour later, in the EST period (after the Nov 1
    2026 DST transition) -- the window boundary itself shifted by an
    hour (22:00 UTC instead of 21:00), but the bar still crosses it."""
    open_ts = pd.Timestamp("2026-11-08T21:00:00Z")  # Sunday, EST period
    assert _is_fully_closed_span(open_ts, timedelta(hours=4)) is False


def test_is_fully_closed_span_never_true_for_weekly_duration():
    """A W1 bar's 7-day span can't ever be fully closed -- even a
    Sunday-dated or Saturday-dated one -- the window is only ~48h."""
    for open_str in ("2026-10-18T00:00:00Z", "2026-10-17T00:00:00Z"):
        assert _is_fully_closed_span(pd.Timestamp(open_str), timedelta(weeks=1)) is False


def test_drop_closed_market_candles_with_interval_keeps_sunday_d1_fragment():
    """The Sunday fragment survives the drop (not fully closed); the
    fully-closed Saturday bar is removed."""
    df = _daily_frame([
        ("2026-10-16", 4173.5, 4198.9, 4147.5, 4168.2),  # Friday
        ("2026-10-17", 4168.2, 4169.4, 4163.5, 4164.7),  # Saturday -- fully closed
        ("2026-10-18", 4164.7, 4165.7, 4164.6, 4165.5),  # Sunday fragment -- real trading
        ("2026-10-19", 4165.5, 4190.1, 4137.0, 4141.5),  # Monday
    ])
    out = _drop_closed_market_candles(df, "1d")
    assert "2026-10-17" not in [ts.strftime("%Y-%m-%d") for ts in out.index]
    assert "2026-10-18" in [ts.strftime("%Y-%m-%d") for ts in out.index]


def test_drop_closed_market_candles_with_interval_4h_sunday_not_dropped():
    idx = pd.DatetimeIndex([pd.Timestamp("2026-10-18T20:00:00Z")])
    df = pd.DataFrame({"Open": [100.0], "High": [101.0], "Low": [99.0], "Close": [100.5]}, index=idx)
    out = _drop_closed_market_candles(df, "4h")
    assert len(out) == 1


def test_merge_sunday_fragment_reduces_row_count_and_widens_monday_range():
    """Merging removes the Sunday row entirely (folded into Monday) --
    fewer rows than before -- and Monday's High/Low widen to cover
    whatever the Sunday fragment reached beyond them."""
    df = _daily_frame([
        ("2026-10-16", 4173.5, 4198.9, 4147.5, 4168.2),  # Friday
        ("2026-10-18", 4164.7, 4200.0, 4160.0, 4165.5),  # Sunday fragment: High 4200 > Monday's 4190.1
        ("2026-10-19", 4165.5, 4190.1, 4137.0, 4141.5),  # Monday
    ])
    merged = _merge_sunday_fragment_into_next_bar(df)
    assert len(merged) == 2  # Friday, Monday(merged) -- Sunday no longer its own row
    monday = merged.loc[pd.Timestamp("2026-10-19", tz="UTC")]
    assert monday["Open"] == 4164.7  # Sunday's own open
    assert monday["High"] == 4200.0  # widened by Sunday's higher high
    assert monday["Low"] == 4137.0  # Monday's own low was already lower
    assert monday["Close"] == 4141.5  # Monday's own close


def test_merge_sunday_fragment_noop_when_fragment_is_the_last_row():
    """A still-forming trailing Sunday fragment with nothing after it yet
    must be left alone, not dropped or merged into nothing."""
    df = _daily_frame([
        ("2026-10-16", 4173.5, 4198.9, 4147.5, 4168.2),  # Friday
        ("2026-10-18", 4164.7, 4165.7, 4164.6, 4165.5),  # Sunday fragment, nothing after it yet
    ])
    merged = _merge_sunday_fragment_into_next_bar(df)
    assert len(merged) == 2


def test_merge_then_atr_is_higher_than_leaving_the_fragment_as_its_own_bar():
    """ATR on a series where Sunday fragments are MERGED into Monday must
    be higher than on the same series with the fragments left as their
    own (near-zero-range) standalone rows -- a tiny fragment sitting in
    the rolling(14) window as its own sample pulls the average down."""
    data = [
        ("2026-09-28", 4000.0, 4050.0, 3995.0, 4015.0),
        ("2026-09-29", 4015.0, 4075.0, 4010.0, 4033.0),
        ("2026-09-30", 4033.0, 4078.0, 4028.0, 4046.5),
        ("2026-10-01", 4046.5, 4101.5, 4041.5, 4063.0),
        ("2026-10-02", 4063.0, 4128.0, 4058.0, 4082.5),
        ("2026-10-04", 4082.5, 4083.5, 4082.0, 4082.8),  # Sunday fragment: tiny range
        ("2026-10-05", 4082.8, 4082.0, 4027.0, 4057.8),  # Monday: High LOWER than Sunday's 4083.5
        ("2026-10-06", 4057.8, 4117.8, 4052.8, 4075.8),
        ("2026-10-07", 4075.8, 4120.8, 4070.8, 4089.3),
        ("2026-10-08", 4089.3, 4144.3, 4084.3, 4105.8),
        ("2026-10-09", 4105.8, 4170.8, 4100.8, 4125.3),
        ("2026-10-11", 4125.3, 4126.3, 4124.8, 4125.5),  # Sunday fragment: tiny range
        ("2026-10-12", 4125.5, 4175.5, 4075.5, 4100.5),
        ("2026-10-13", 4100.5, 4160.5, 4095.5, 4118.0),
        ("2026-10-14", 4118.0, 4178.0, 4113.0, 4135.5),
        ("2026-10-15", 4135.5, 4195.5, 4130.5, 4153.0),
        ("2026-10-16", 4153.0, 4213.0, 4148.0, 4170.5),
    ]
    df = _daily_frame(data)

    kept_separate = _atr(df)
    merged_df = _merge_sunday_fragment_into_next_bar(df)
    atr_merged = _atr(merged_df)

    assert len(merged_df) == len(df) - 2  # both Sunday fragments folded away
    assert atr_merged > kept_separate


def test_regression_weekday_only_daily_data_unaffected_by_new_rule():
    """No weekend bars at all -- drop + merge must be a complete no-op,
    identical to the data going in."""
    data = [
        ("2026-10-12", 4194.25, 4217.47, 4154.60, 4171.69),
        ("2026-10-13", 4171.69, 4200.64, 4147.01, 4157.95),
        ("2026-10-14", 4161.00, 4170.48, 4073.44, 4105.70),
        ("2026-10-15", 4105.20, 4177.59, 4099.77, 4156.11),
        ("2026-10-16", 4173.55, 4198.87, 4147.48, 4168.17),
    ]
    df = _daily_frame(data)
    out = _merge_sunday_fragment_into_next_bar(_drop_closed_market_candles(df, "1d"))
    pd.testing.assert_frame_equal(out, df)


def test_weekly_bars_with_sunday_or_monday_label_both_kept():
    idx = pd.DatetimeIndex([pd.Timestamp("2026-10-18T00:00:00Z"), pd.Timestamp("2026-10-19T00:00:00Z")])
    df = pd.DataFrame(
        {"Open": [4100.0, 4105.0], "High": [4250.0, 4260.0], "Low": [4050.0, 4055.0], "Close": [4150.0, 4160.0]},
        index=idx,
    )
    out = _drop_closed_market_candles(df, "1w")
    assert len(out) == 2


# ---------------------------------------------------------------------------
# Live-bug follow-up #2: the PRODUCTION pipeline is
#   _drop_closed_market_candles -> _merge_sunday_fragment_into_next_bar ->
#   _closed_candles -> _atr
# (see _build_market_analysis_impl). A trailing Sunday fragment with no
# Monday bar yet is a _merge_sunday_fragment_into_next_bar no-op (see
# test_merge_sunday_fragment_noop_when_fragment_is_the_last_row above,
# which fixes that as intentional and is NOT touched here) -- so whether
# it reaches _atr at all depends entirely on _closed_candles, which must
# drop it while it's still forming.
# ---------------------------------------------------------------------------


def _business_days_frame(end: str, n: int) -> pd.DataFrame:
    """n consecutive weekday (Mon-Fri) D1 bars ending on `end`, a steady
    uptrend with a realistic ~30-50 point daily range -- deterministic,
    no RNG, so the only thing that can move ATR between two runs is the
    trailing fragment under test."""
    dates = pd.bdate_range(end=end, periods=n)
    rows = []
    base = 4000.0
    for i, d in enumerate(dates):
        o = base + i * 3.0
        c = o + (12.0 if i % 2 == 0 else -8.0)
        h = max(o, c) + 20.0
        low = min(o, c) - 15.0
        rows.append((d.strftime("%Y-%m-%d"), o, h, low, c))
    return _daily_frame(rows)


def _production_d1_atr(df: pd.DataFrame) -> float:
    """Exactly the chain _build_market_analysis_impl runs on Daily."""
    dropped = _drop_closed_market_candles(df, "1d")
    merged = _merge_sunday_fragment_into_next_bar(dropped)
    closed = _closed_candles(merged, "1d")
    return _atr(closed)


def test_closed_candles_drops_a_still_forming_tail_fragment_before_atr(monkeypatch):
    """Sunday 1 Nov 2026 is still only 23:00 UTC -- the fragment bar
    (open 2026-11-01T00:00 UTC) hasn't closed yet (open + 1 day =
    2026-11-02T00:00 UTC > now). _closed_candles must strip it from the
    frame _atr actually sees, same as it would strip any other
    still-forming last bar -- so ATR with the fragment present in the
    raw data must come out IDENTICAL (not just close) to ATR computed
    without it at all, because after _closed_candles both chains end up
    looking at the exact same 60 closed bars."""
    base = _business_days_frame("2026-10-30", 60)  # ends Friday
    fragment = _daily_frame([("2026-11-01", 4200.0, 4201.0, 4199.0, 4200.5)])  # Sunday, tiny range
    with_fragment = pd.concat([base, fragment])

    fake_now = pd.Timestamp("2026-11-01T23:00:00Z")
    monkeypatch.setattr(pd.Timestamp, "now", staticmethod(lambda *a, **k: fake_now))

    atr_with_fragment = _production_d1_atr(with_fragment)
    atr_without_fragment = _production_d1_atr(base)

    assert atr_with_fragment is not None
    assert atr_without_fragment is not None
    assert abs(atr_with_fragment - atr_without_fragment) < 1e-9


def test_closed_tail_fragment_with_no_monday_bar_yet_skews_atr(monkeypatch):
    """Monday 2 Nov 2026, 02:00 UTC -- the Sunday fragment HAS now closed
    (open + 1 day = 2026-11-02T00:00 UTC <= now), but there's still no
    Monday bar in the data yet. _merge_sunday_fragment_into_next_bar is a
    documented no-op here (nothing to merge into -- see
    test_merge_sunday_fragment_noop_when_fragment_is_the_last_row), so
    the fragment reaches _atr as its own near-zero-range bar, pulling
    ATR down relative to a world without it.

    This is CURRENT, INTENTIONAL behavior (that other test fixes it) --
    this test only measures and records the resulting ATR skew, it does
    not assert the skew should be smaller or fix anything.

    Measured on this fixture: ATR with the closed tail fragment ≈ 43.93,
    ATR without it = 45.00 -- about a 2.4% understatement while the live
    report is briefly caught between Sunday close and the first Monday
    bar actually landing."""
    base = _business_days_frame("2026-10-30", 60)  # ends Friday
    fragment = _daily_frame([("2026-11-01", 4200.0, 4201.0, 4199.0, 4200.5)])  # Sunday, tiny range
    with_fragment = pd.concat([base, fragment])

    fake_now = pd.Timestamp("2026-11-02T02:00:00Z")
    monkeypatch.setattr(pd.Timestamp, "now", staticmethod(lambda *a, **k: fake_now))

    atr_with_fragment = _production_d1_atr(with_fragment)
    atr_without_fragment = _production_d1_atr(base)

    assert atr_with_fragment is not None
    assert atr_without_fragment is not None
    diff_pct = abs(atr_with_fragment - atr_without_fragment) / atr_without_fragment * 100
    print(
        f"\n[tail-fragment ATR skew] with={atr_with_fragment:.4f} "
        f"without={atr_without_fragment:.4f} diff={diff_pct:.2f}%"
    )
    # No assertion on the skew's size -- recording it only, per task
    # instructions ("ничего не чини, только покажи цифру в отчёте").
    assert atr_with_fragment < atr_without_fragment  # documents the direction of the skew
