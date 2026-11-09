"""build_calendar_impact_block (app/market_analysis.py): verdicts from
get_current_week_events + gold's reaction read off already-loaded 15M/1H
candles only — never a new Twelve Data call."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from unittest.mock import MagicMock

import numpy as np
import pandas as pd
import pytest

import app.market_analysis as ma


def _m15_frame(anchor: datetime, n=40):
    idx = pd.date_range(anchor - timedelta(hours=2), periods=n, freq="15min", tz="UTC")
    close = np.linspace(2600.0, 2600.0 - n * 0.05, n)  # gentle downtrend after the event
    return pd.DataFrame({"Open": close + 0.1, "High": close + 0.3, "Low": close - 0.3, "Close": close}, index=idx)


def test_build_calendar_impact_block_never_calls_twelve_data(monkeypatch):
    released_at = datetime(2026, 10, 29, 13, 0, tzinfo=timezone.utc)
    now = released_at + timedelta(hours=5)
    rows = [{
        "time": "18:00", "time_utc": released_at, "country": "США", "currency": "USD",
        "event": "Core PCE Price Index m/m", "importance": "High", "stars": 3,
        "forecast": "0.3%", "previous": "0.3%", "actual": "0.4%",
    }]
    monkeypatch.setattr(ma, "get_current_week_events", MagicMock(return_value=(rows, True)))

    td_mock = MagicMock()
    monkeypatch.setattr("app.twelvedata_data.get_twelvedata_ohlc", td_mock)

    frame = _m15_frame(released_at)
    block = ma.build_calendar_impact_block(db=None, m15_frame=frame, h1_frame=None, now_utc=now)

    td_mock.assert_not_called()
    assert block["events"][0]["verdict_emoji"] == "🔴"
    assert block["events"][0]["reaction"] is not None
    assert block["events"][0]["reaction"]["status"] == "ok"
    # 15m/1h/4h windows should be present (0.25h bars support all three).
    hours_seen = {w["hours"] for w in block["events"][0]["reaction"]["windows"]}
    assert hours_seen == {0.25, 1, 4}


def test_build_calendar_impact_block_handles_tz_naive_twelvedata_frame(monkeypatch):
    """Twelve Data/yfinance frames from _download_ohlc() come back with a
    tz-NAIVE index (values already UTC) — this crashed with
    'Invalid comparison between dtype=datetime64[ns] and Timestamp' before
    _ensure_utc_index(), caught only by a live run against real data."""
    released_at = datetime(2026, 10, 29, 13, 0, tzinfo=timezone.utc)
    now = released_at + timedelta(hours=5)
    rows = [{
        "time": "18:00", "time_utc": released_at, "country": "США", "currency": "USD",
        "event": "Core PCE Price Index m/m", "importance": "High", "stars": 3,
        "forecast": "0.3%", "previous": "0.3%", "actual": "0.4%",
    }]
    monkeypatch.setattr(ma, "get_current_week_events", MagicMock(return_value=(rows, True)))

    frame = _m15_frame(released_at)
    frame.index = frame.index.tz_localize(None)  # simulate Twelve Data's naive-but-UTC index
    assert frame.index.tz is None

    block = ma.build_calendar_impact_block(db=None, m15_frame=frame, h1_frame=None, now_utc=now)
    assert block["events"][0]["reaction"]["status"] == "ok"


def test_build_calendar_impact_block_not_released_has_pre_hint_and_no_reaction():
    now = datetime(2026, 10, 29, 13, 0, tzinfo=timezone.utc)
    rows = [{
        "time": "18:00", "time_utc": now + timedelta(hours=5), "country": "США", "currency": "USD",
        "event": "CPI m/m", "importance": "High", "stars": 3,
        "forecast": "0.3%", "previous": "0.2%", "actual": "",
    }]
    import unittest.mock as mock
    with mock.patch.object(ma, "get_current_week_events", return_value=(rows, True)):
        block = ma.build_calendar_impact_block(db=None, m15_frame=None, h1_frame=None, now_utc=now)

    ev = block["events"][0]
    assert ev["released"] is False
    assert ev["pre_hint"] == "факт > прогноза → 🔴, < → 🟢"  # shortened hint
    assert ev["reaction"] is None
    assert ev["verdict_emoji"] is None


def test_build_calendar_impact_block_pre_hint_inverted_for_non_fed_rate(monkeypatch):
    """Live bug: BOJ Policy Rate (not yet released) showed the Fed's own
    hike=🔴 wording before the currency was threaded into pre_release_hint()."""
    now = datetime(2026, 10, 29, 13, 0, tzinfo=timezone.utc)
    rows = [_row("BOJ Policy Rate", 3, now + timedelta(hours=5), currency="JPY", country="Япония",
                 forecast="<1.25%", previous="<1.25%", actual="")]
    monkeypatch.setattr(ma, "get_current_week_events", MagicMock(return_value=(rows, True)))

    block = ma.build_calendar_impact_block(db=None, m15_frame=None, h1_frame=None, now_utc=now)
    ev = block["events"][0]
    assert ev["pre_hint"] == "повышение ставки → 🟢, снижение → 🔴, без изменений → ⚪"


def test_build_calendar_impact_block_actual_not_available_yet():
    now = datetime(2026, 10, 29, 13, 0, tzinfo=timezone.utc)
    rows = [{
        "time": "18:00", "time_utc": now - timedelta(minutes=10), "country": "США", "currency": "USD",
        "event": "CPI m/m", "importance": "High", "stars": 3,
        "forecast": "0.3%", "previous": "0.2%", "actual": "",
    }]
    import unittest.mock as mock
    with mock.patch.object(ma, "get_current_week_events", return_value=(rows, True)):
        block = ma.build_calendar_impact_block(db=None, m15_frame=None, h1_frame=None, now_utc=now)

    ev = block["events"][0]
    assert ev["released"] is True
    assert ev["available"] is False
    assert ev["verdict_text"] == "факт ещё не доступен"
    assert ev["reaction"] is None


def _row(title, stars, time_utc, currency="USD", country="США", forecast="0.3%", previous="0.2%", actual=""):
    return {
        "time": time_utc.strftime("%H:%M"), "time_utc": time_utc, "country": country, "currency": currency,
        "event": title, "importance": "High", "stars": stars,
        "forecast": forecast, "previous": previous, "actual": actual,
    }


def test_select_top_events_prioritizes_three_star_then_closeness():
    now = datetime(2026, 10, 29, 13, 0, tzinfo=timezone.utc)
    rows = [
        _row("two-star far", 2, now + timedelta(hours=1)),
        _row("three-star near-1", 3, now + timedelta(hours=10)),
        _row("three-star near-2", 3, now + timedelta(hours=2)),
        _row("two-star near", 2, now + timedelta(hours=3)),
        _row("three-star near-3", 3, now - timedelta(hours=1)),
        _row("three-star near-4", 3, now + timedelta(hours=20)),
        _row("three-star near-5", 3, now + timedelta(hours=30)),
        _row("two-star closest", 2, now + timedelta(minutes=5)),
    ]
    selected = ma._select_top_events(rows, now, limit=6)
    titles = [r["event"] for r in selected]
    assert len(titles) == 6
    # All 5 three-star events must be kept (priority tier), + the single
    # closest two-star event fills the last slot.
    assert titles.count("two-star closest") == 1
    assert "two-star far" not in titles and "two-star near" not in titles
    assert all("three-star" in t for t in titles if t != "two-star closest")
    # Final order is chronological, not priority order.
    assert titles == sorted(titles, key=lambda t: next(r["time_utc"] for r in rows if r["event"] == t))


def test_build_calendar_impact_block_caps_at_ten_events(monkeypatch):
    now = datetime(2026, 10, 29, 13, 0, tzinfo=timezone.utc)
    # Distinct, non-combo titles (GDP has no combo definition) so the cap
    # is exercised on 15 independent rows, not collapsed by combo-merging.
    rows = [_row(f"GDP #{i}", 3, now + timedelta(hours=i)) for i in range(15)]
    monkeypatch.setattr(ma, "get_current_week_events", MagicMock(return_value=(rows, True)))

    block = ma.build_calendar_impact_block(db=None, m15_frame=None, h1_frame=None, now_utc=now)
    assert len(block["events"]) == 10


def test_build_calendar_impact_block_uses_current_week_events(monkeypatch):
    now = datetime(2026, 10, 29, 13, 0, tzinfo=timezone.utc)
    mock_window = MagicMock(return_value=([], True))
    monkeypatch.setattr(ma, "get_current_week_events", mock_window)

    block = ma.build_calendar_impact_block(db=None, m15_frame=None, h1_frame=None, now_utc=now)

    assert mock_window.call_args.kwargs["offset_hours"] == 5
    assert block["week_start_local"] == "26.10"
    assert block["week_end_local"] == "01.11"


def test_build_calendar_impact_block_reports_feed_not_loaded_for_this_week(monkeypatch):
    now = datetime(2026, 10, 29, 13, 0, tzinfo=timezone.utc)
    monkeypatch.setattr(ma, "get_current_week_events", MagicMock(return_value=([], False)))

    block = ma.build_calendar_impact_block(db=None, m15_frame=None, h1_frame=None, now_utc=now)
    assert block["events"] == []
    assert block["feed_has_week_data"] is False


def test_cpi_and_core_cpi_merge_into_one_combo_row(monkeypatch):
    """CPI + Core CPI release at the same minute on ForexFactory — they
    must collapse into ONE row, showing Core CPI's own fact/forecast
    (inflation combos prefer Core) and a single reaction."""
    released_at = datetime(2026, 10, 29, 12, 30, tzinfo=timezone.utc)
    now = released_at + timedelta(hours=5)
    rows = [
        _row("CPI m/m", 3, released_at, forecast="0.3%", previous="0.2%", actual="0.5%"),
        _row("Core CPI m/m", 3, released_at, forecast="0.2%", previous="0.2%", actual="0.4%"),
    ]
    monkeypatch.setattr(ma, "get_current_week_events", MagicMock(return_value=(rows, True)))
    frame = _m15_frame(released_at)

    block = ma.build_calendar_impact_block(db=None, m15_frame=frame, h1_frame=None, now_utc=now)
    events = block["events"]
    assert len(events) == 1
    ev = events[0]
    assert ev["title"] == "Core CPI m/m + CPI m/m"  # main (Core) member first
    # Core CPI's own figures (0.4% vs 0.2% forecast), not plain CPI's.
    assert ev["actual"] == "0.4%"
    assert ev["forecast"] == "0.2%"
    assert ev["verdict_emoji"] == "🔴"  # 0.4 > 0.2 forecast -> higher_bad -> 🔴
    assert ev["reaction"] is not None


def test_fed_decision_combo_merges_rate_statement_and_press_conference(monkeypatch):
    rate_time = datetime(2026, 10, 28, 18, 0, tzinfo=timezone.utc)
    presser_time = rate_time + timedelta(minutes=30)
    now = rate_time + timedelta(hours=5)
    rows = [
        _row("Federal Funds Rate", 3, rate_time, forecast="4.50%", previous="4.25%", actual="4.50%"),
        _row("FOMC Statement", 3, rate_time, forecast="", previous="", actual=""),
        _row("FOMC Press Conference", 3, presser_time, forecast="", previous="", actual=""),
    ]
    monkeypatch.setattr(ma, "get_current_week_events", MagicMock(return_value=(rows, True)))

    block = ma.build_calendar_impact_block(db=None, m15_frame=None, h1_frame=None, now_utc=now)
    events = block["events"]
    assert len(events) == 1
    ev = events[0]
    assert ev["title"] == "ФРС: ставка + заявление + пресс-конференция"
    assert ev["actual"] == "4.50%"
    assert ev["verdict_emoji"] == "🔴"  # hike -> bad for gold (USD/Fed polarity)
    assert ev["time_utc"] == rate_time.isoformat()  # anchored on the rate, not the (later) press conference


def test_employment_report_combo_merges_on_nfp(monkeypatch):
    t = datetime(2026, 10, 29, 12, 30, tzinfo=timezone.utc)
    now = t + timedelta(hours=5)
    rows = [
        _row("Non-Farm Payrolls", 3, t, forecast="150K", previous="142K", actual="200K"),
        _row("Unemployment Rate", 3, t, forecast="4.1%", previous="4.0%", actual="4.5%"),
        _row("Average Hourly Earnings m/m", 3, t, forecast="0.3%", previous="0.2%", actual="0.2%"),
    ]
    monkeypatch.setattr(ma, "get_current_week_events", MagicMock(return_value=(rows, True)))

    block = ma.build_calendar_impact_block(db=None, m15_frame=None, h1_frame=None, now_utc=now)
    events = block["events"]
    assert len(events) == 1
    assert events[0]["actual"] == "200K"  # NFP's own figure, not Unemployment Rate's or AHE's
    assert events[0]["forecast"] == "150K"


def test_combo_with_single_member_present_stays_standalone(monkeypatch):
    """If only Core PCE is in the window (PCE itself fell outside it), it's
    shown as its own row — nothing to merge with."""
    t = datetime(2026, 10, 29, 12, 30, tzinfo=timezone.utc)
    now = t + timedelta(hours=5)
    rows = [_row("Core PCE Price Index m/m", 3, t, forecast="0.3%", previous="0.2%", actual="0.4%")]
    monkeypatch.setattr(ma, "get_current_week_events", MagicMock(return_value=(rows, True)))

    block = ma.build_calendar_impact_block(db=None, m15_frame=None, h1_frame=None, now_utc=now)
    assert block["events"][0]["title"] == "Core PCE Price Index m/m"


def test_bare_tone_dependent_entry_without_a_fact_is_dropped_entirely(monkeypatch):
    """A tone-dependent event that ends up alone (its rate/main sibling
    fell outside the window) carries no fact and no useful verdict — it
    must not appear as its own row at all, per the "no bare зависит от
    тона line" rule."""
    t = datetime(2026, 10, 29, 12, 15, tzinfo=timezone.utc)
    now = t + timedelta(hours=5)
    rows = [_row("FOMC Press Conference", 3, t, forecast="", previous="", actual="")]
    monkeypatch.setattr(ma, "get_current_week_events", MagicMock(return_value=(rows, True)))

    block = ma.build_calendar_impact_block(db=None, m15_frame=None, h1_frame=None, now_utc=now)
    assert block["events"] == []


def test_group_simultaneous_events_excludes_tone_dependent_from_combined_verdict():
    """Direct unit test of the grouping safety net (same-exact-timestamp,
    non-combo events): a tone-dependent member must never count towards
    the combined verdict, even if (hypothetically) it carried a
    verdict_emoji — only the real numeric participants matter."""
    shared_time = "2026-10-29T12:15:00+00:00"
    events = [
        {"released": True, "available": True, "time_utc": shared_time, "verdict_emoji": "🔴",
         "polarity": "higher_bad", "reaction": {"status": "ok", "windows": []}},
        {"released": True, "available": True, "time_utc": shared_time, "verdict_emoji": "🔴",
         "polarity": "higher_bad", "reaction": None},
        # Hypothetical tone-dependent member that somehow carries an emoji —
        # must still be excluded from the agreement check.
        {"released": True, "available": True, "time_utc": shared_time, "verdict_emoji": "⚪",
         "polarity": "tone_dependent", "reaction": None},
    ]
    ma._group_simultaneous_events(events)
    assert events[0]["group_verdict"] == {"size": 2, "emoji": "🔴"}
    assert events[0]["reaction"]["shared_news_count"] == 3


def test_group_backfills_shared_reaction_onto_available_member_with_no_own_reaction():
    """Live bug: three events released at the same minute (Core PCE, GDP,
    GDP Price Index) — the third had a known verdict but its OWN
    measure_reaction() call came back empty, so it silently showed NO
    reaction at all even though its siblings did. Any AVAILABLE member
    must receive the group's shared reaction, not just members whose own
    computation happened to succeed."""
    shared_time = "2026-10-29T12:30:00+00:00"
    shared = {"status": "ok", "windows": [{"hours": 1, "change_pct": 0.5}]}
    events = [
        {"released": True, "available": True, "time_utc": shared_time,
         "verdict_emoji": "🔴", "polarity": "higher_bad", "reaction": shared},
        {"released": True, "available": True, "time_utc": shared_time,
         "verdict_emoji": "🔴", "polarity": "higher_bad", "reaction": None},
        {"released": True, "available": False, "time_utc": shared_time,
         "verdict_emoji": None, "polarity": "higher_bad", "reaction": None},
    ]
    ma._group_simultaneous_events(events)
    assert events[1]["reaction"] is events[0]["reaction"]
    assert events[1]["reaction"]["shared_news_count"] == 3
    # The still-unavailable member (no fact yet) correctly gets nothing.
    assert events[2]["reaction"] is None


def test_simultaneous_events_with_mixed_verdicts_have_no_combined_emoji(monkeypatch):
    released_at = datetime(2026, 10, 29, 12, 30, tzinfo=timezone.utc)
    now = released_at + timedelta(hours=5)
    rows = [
        # CPI higher_bad: above forecast -> 🔴
        _row("CPI m/m", 3, released_at, forecast="0.3%", previous="0.2%", actual="0.5%"),
        # Unemployment Rate higher_good: above forecast -> 🟢
        _row("Unemployment Rate", 3, released_at, forecast="4.1%", previous="4.0%", actual="4.5%"),
    ]
    monkeypatch.setattr(ma, "get_current_week_events", MagicMock(return_value=(rows, True)))

    block = ma.build_calendar_impact_block(db=None, m15_frame=None, h1_frame=None, now_utc=now)
    assert block["events"][0]["group_verdict"] == {"size": 2, "emoji": None}


def test_tone_dependent_sibling_dropped_leaves_rate_decision_standalone(monkeypatch):
    """ECB's "Main Refinancing Rate" and "Monetary Policy Statement" don't
    match our Fed-specific combo (that one is intentionally USD-only), but
    the statement is still tone_dependent with no fact — it gets dropped
    entirely, leaving just the rate decision on its own (no group_verdict
    needed for a single row)."""
    released_at = datetime(2026, 10, 29, 12, 15, tzinfo=timezone.utc)
    now = released_at + timedelta(hours=5)
    rows = [
        _row("Main Refinancing Rate", 3, released_at, currency="EUR", country="Еврозона",
             forecast="2.65%", previous="2.65%", actual="2.65%"),
        _row("Monetary Policy Statement", 3, released_at, currency="EUR", country="Еврозона", actual=""),
    ]
    monkeypatch.setattr(ma, "get_current_week_events", MagicMock(return_value=(rows, True)))

    block = ma.build_calendar_impact_block(db=None, m15_frame=None, h1_frame=None, now_utc=now)
    events = block["events"]
    assert len(events) == 1
    assert events[0]["title"] == "Main Refinancing Rate"
    assert "group_verdict" not in events[0]


def test_non_simultaneous_non_combo_events_are_not_grouped(monkeypatch):
    t1 = datetime(2026, 10, 29, 12, 30, tzinfo=timezone.utc)
    t2 = t1 + timedelta(minutes=5)
    now = t1 + timedelta(hours=5)
    rows = [
        _row("GDP", 3, t1, actual="3.0%"),
        _row("Retail Sales", 3, t2, actual="0.4%"),
    ]
    monkeypatch.setattr(ma, "get_current_week_events", MagicMock(return_value=(rows, True)))

    block = ma.build_calendar_impact_block(db=None, m15_frame=None, h1_frame=None, now_utc=now)
    assert len(block["events"]) == 2
    assert "group_verdict" not in block["events"][0]
    assert "group_verdict" not in block["events"][1]


def test_group_trailer_same_verdict_shows_one_reaction_after_last_member_no_combined_line(monkeypatch):
    """Live bug: the shared reaction and combined verdict used to print
    right after the FIRST member, before the second member's own line even
    appeared. They must come after the LAST member instead — and since
    both participants agree (both 🔴), the combined-verdict line is pure
    duplication and must not be shown at all."""
    t = datetime(2026, 10, 29, 12, 30, tzinfo=timezone.utc)
    now = t + timedelta(hours=5)
    rows = [
        _row("ISM Manufacturing PMI", 2, t, forecast="50", previous="49", actual="55"),
        _row("Retail Sales m/m", 2, t, forecast="0.3%", previous="0.2%", actual="0.6%"),
    ]
    monkeypatch.setattr(ma, "get_current_week_events", MagicMock(return_value=(rows, True)))
    frame = _m15_frame(t)

    block = ma.build_calendar_impact_block(db=None, m15_frame=frame, h1_frame=None, now_utc=now)
    assert block["events"][0]["verdict_emoji"] == "🔴"
    assert block["events"][1]["verdict_emoji"] == "🔴"

    lines = ma._format_calendar_impact_ru(block, now)
    text = "\n".join(lines)
    assert "Общий вердикт" not in text
    assert text.count("📊 Реакция золота") == 1
    idx_ism = text.index("ISM Manufacturing PMI")
    idx_retail = text.index("Retail Sales m/m")
    idx_reaction = text.index("📊 Реакция золота")
    assert idx_ism < idx_retail < idx_reaction


def test_group_trailer_different_verdicts_shows_combined_line_after_reaction(monkeypatch):
    """When participants genuinely disagree, the combined-verdict line IS
    useful and must still print — after the shared reaction, after both
    members' own lines."""
    t = datetime(2026, 10, 29, 12, 30, tzinfo=timezone.utc)
    now = t + timedelta(hours=5)
    rows = [
        _row("CPI m/m", 3, t, forecast="0.3%", previous="0.2%", actual="0.5%"),  # higher_bad, above -> 🔴
        _row("Unemployment Rate", 3, t, forecast="4.1%", previous="4.0%", actual="4.5%"),  # higher_good, above -> 🟢
    ]
    monkeypatch.setattr(ma, "get_current_week_events", MagicMock(return_value=(rows, True)))
    frame = _m15_frame(t)

    block = ma.build_calendar_impact_block(db=None, m15_frame=frame, h1_frame=None, now_utc=now)
    assert block["events"][0]["verdict_emoji"] == "🔴"
    assert block["events"][1]["verdict_emoji"] == "🟢"

    lines = ma._format_calendar_impact_ru(block, now)
    text = "\n".join(lines)
    assert text.count("📊 Реакция золота") == 1
    assert text.count("Общий вердикт") == 1
    idx_cpi = text.index("CPI m/m")
    idx_unemp = text.index("Unemployment Rate")
    idx_reaction = text.index("📊 Реакция золота")
    idx_group = text.index("Общий вердикт")
    assert idx_cpi < idx_unemp < idx_reaction < idx_group


def test_group_trailer_neutral_mixed_with_directional_shows_combined_line(monkeypatch):
    """A ⚪ (in-line, numeric) verdict mixed with a directional 🔴/🟢
    sibling is still a disagreement worth flagging."""
    t = datetime(2026, 10, 29, 12, 30, tzinfo=timezone.utc)
    now = t + timedelta(hours=5)
    rows = [
        _row("CPI m/m", 3, t, forecast="0.3%", previous="0.2%", actual="0.5%"),  # higher_bad, above -> 🔴
        _row("Consumer Confidence", 1, t, forecast="100", previous="95", actual="100"),  # in-line -> ⚪
    ]
    monkeypatch.setattr(ma, "get_current_week_events", MagicMock(return_value=(rows, True)))
    frame = _m15_frame(t)

    block = ma.build_calendar_impact_block(db=None, m15_frame=frame, h1_frame=None, now_utc=now)
    assert block["events"][0]["verdict_emoji"] == "🔴"
    assert block["events"][1]["verdict_emoji"] == "⚪"

    lines = ma._format_calendar_impact_ru(block, now)
    text = "\n".join(lines)
    assert text.count("Общий вердикт") == 1
    assert "⚪ неоднозначно" in text


def test_group_trailer_single_event_format_unchanged(monkeypatch):
    """A standalone (non-grouped) event must still show its own reaction
    line, exactly as before this fix — no group_verdict line, no
    duplication, no regression from always calling the trailer helper."""
    t = datetime(2026, 10, 29, 12, 30, tzinfo=timezone.utc)
    now = t + timedelta(hours=5)
    rows = [_row("Core PCE Price Index m/m", 3, t, forecast="0.3%", previous="0.2%", actual="0.5%")]
    monkeypatch.setattr(ma, "get_current_week_events", MagicMock(return_value=(rows, True)))
    frame = _m15_frame(t)

    block = ma.build_calendar_impact_block(db=None, m15_frame=frame, h1_frame=None, now_utc=now)
    assert len(block["events"]) == 1

    lines = ma._format_calendar_impact_ru(block, now)
    text = "\n".join(lines)
    assert text.count("📊 Реакция золота") == 1
    assert "Общий вердикт" not in text


def _minimal_full_ma(calendar_impact, now):
    """Just enough of a build_market_analysis()-shaped dict for
    format_market_analysis() to render without crashing — mirrors
    tests/test_report_formatting.py's _base_ma(), kept local here so this
    file's real-path test doesn't depend on importing from another test
    module."""
    return {
        "data_source": "twelvedata",
        "verdict_label": "⏳ Better to Wait", "verdict_reason": "тест",
        "premium_discount": "Equilibrium", "momentum_label": "Neutral",
        "confluence_text": None, "divergence_text": None,
        "structures": {"Weekly": "Range", "Daily": "Range", "4H": "Range", "1H": "Range", "15M": "Range"},
        "recency": {"Weekly": 0, "Daily": 0, "4H": 0, "1H": 0, "15M": 0},
        "alignment_text": "0/5 Neutral — смешанно",
        "ai_summary": "test summary",
        "price": 2410.0, "price_time_utc": "01.01 00:00", "atr": 2.0,
        "zones": [], "vulnerable_zones": [], "reversal_zones": [], "scenarios": [],
        "scenarios_ai_summary": "",
        "bullish_ob": None, "bearish_ob": None, "bullish_fvg": None, "bearish_fvg": None,
        "buy_liquidity": "—", "sell_liquidity": "—",
        "calendar_impact": calendar_impact,
        "cot_summary": None,
    }


def test_real_telegram_report_path_orders_group_trailer_after_last_member(monkeypatch):
    """End-to-end regression for the live bug report: exercises the exact
    function app/bot/handlers/market.py's show_market_analysis_handler
    calls (format_market_analysis), not just the isolated formatter — a
    second formatter, stale cache, or anything else sitting between
    build_calendar_impact_block and the Telegram text would show up here
    even if _format_calendar_impact_ru alone looked correct."""
    t = datetime(2026, 10, 29, 17, 30, tzinfo=timezone.utc)
    now = t + timedelta(hours=5)
    rows = [
        _row("Core PCE Price Index m/m", 3, t, forecast="0.3%", previous="0.2%", actual="0.5%"),  # 🔴
        _row("Advance GDP q/q", 2, t, forecast="3.2%", previous="1.5%", actual="3.4%"),  # 🔴
    ]
    monkeypatch.setattr(ma, "get_current_week_events", MagicMock(return_value=(rows, True)))
    frame = _m15_frame(t)

    block = ma.build_calendar_impact_block(db=None, m15_frame=frame, h1_frame=None, now_utc=now)
    assert block["events"][0]["verdict_emoji"] == "🔴"
    assert block["events"][1]["verdict_emoji"] == "🔴"

    full_ma = _minimal_full_ma(block, now)
    text = ma.format_market_analysis(full_ma)

    assert "Общий вердикт" not in text, "same-verdict group must not show the redundant combined line"
    assert text.count("📊 Реакция золота") == 1, "the shared reaction must print once, not once per member"
    idx_pce = text.index("Core PCE Price Index m/m")
    idx_gdp = text.index("Advance GDP q/q")
    idx_reaction = text.index("📊 Реакция золота")
    assert idx_pce < idx_gdp < idx_reaction, (
        "reaction/combined-verdict must come after BOTH members, not between them"
    )


def test_false_breakout_risk_note_within_6h_only():
    now = datetime(2026, 10, 29, 13, 0, tzinfo=timezone.utc)
    near_block = {"events": [{
        "released": False, "time_utc": (now + timedelta(hours=3)).isoformat(),
        "title": "NFP", "country": "США",
    }]}
    far_block = {"events": [{
        "released": False, "time_utc": (now + timedelta(hours=20)).isoformat(),
        "title": "NFP", "country": "США",
    }]}
    assert "ложного пробоя" in ma.false_breakout_risk_note(near_block, now)
    assert ma.false_breakout_risk_note(far_block, now) is None
    assert ma.false_breakout_risk_note(None, now) is None
    assert ma.false_breakout_risk_note({"events": []}, now) is None


def test_plural_events_ru_genitive_case():
    """Governed by "для" -> genitive: 1 -> "события" (genitive singular),
    2+ ALWAYS "событий" (genitive plural) -- not the nominative-plural
    "события" count-agreement would normally use for 2-4."""
    assert ma._plural_events_ru(1) == "1 события"
    assert ma._plural_events_ru(2) == "2 событий"
    assert ma._plural_events_ru(3) == "3 событий"
    assert ma._plural_events_ru(4) == "4 событий"
    assert ma._plural_events_ru(5) == "5 событий"
    assert ma._plural_events_ru(11) == "11 событий"
    assert ma._plural_events_ru(21) == "21 события"


def test_format_reaction_hours_ru_shows_minutes_under_an_hour():
    assert ma._format_reaction_hours_ru(0.25) == "15м"
    assert ma._format_reaction_hours_ru(0.5) == "30м"
    assert ma._format_reaction_hours_ru(1) == "1ч"
    assert ma._format_reaction_hours_ru(4) == "4ч"


def test_calendar_reaction_line_uses_minutes_for_sub_hour_window():
    reaction = {"status": "ok", "reaction_type": "consistent",
                "windows": [{"hours": 0.25, "change_pct": 0.5}, {"hours": 1, "change_pct": 0.8}]}
    line = ma._format_calendar_reaction_line(reaction)
    assert "за 15м" in line
    assert "за 1ч" in line
    assert "0.25ч" not in line


def test_calendar_reaction_line_shows_no_verdict_instead_of_neutral_expectation():
    """A ⚪ verdict (e.g. "в рамках ожиданий") feeds NEUTRAL as the expected
    direction into the reaction measurement -- there was never a directional
    expectation to react to, so the label must say "без вердикта", not the
    shared "нейтральное ожидание" (which fits a genuinely neutral-expected
    News item instead)."""
    reaction = {"status": "ok", "reaction_type": "neutral",
                "windows": [{"hours": 1, "change_pct": 0.1}]}
    line = ma._format_calendar_reaction_line(reaction, verdict_emoji="⚪")
    assert "без вердикта" in line
    assert "нейтральное ожидание" not in line


def test_calendar_reaction_line_keeps_neutral_label_without_verdict_emoji():
    """Without a verdict_emoji argument (back-compat / other callers), the
    label falls back to the original shared wording."""
    reaction = {"status": "ok", "reaction_type": "neutral",
                "windows": [{"hours": 1, "change_pct": 0.1}]}
    line = ma._format_calendar_reaction_line(reaction)
    assert "нейтральное ожидание" in line


def test_event_title_used_for_classification_not_combo_display_label(monkeypatch):
    """A merged combo row's "title" is a display label ("CPI m/m + Core CPI
    m/m") that must NEVER be fed to classify_event/verdict_for_event or
    persisted as an EconomicEvent title — "event_title" (the real
    ForexFactory title of the main member) is what those need."""
    released_at = datetime(2026, 10, 29, 12, 30, tzinfo=timezone.utc)
    now = released_at + timedelta(hours=5)
    rows = [
        _row("CPI m/m", 3, released_at, forecast="0.3%", previous="0.2%", actual="0.5%"),
        _row("Core CPI m/m", 3, released_at, forecast="0.2%", previous="0.2%", actual="0.4%"),
    ]
    monkeypatch.setattr(ma, "get_current_week_events", MagicMock(return_value=(rows, True)))

    block = ma.build_calendar_impact_block(db=None, m15_frame=None, h1_frame=None, now_utc=now)
    ev = block["events"][0]
    assert ev["title"] == "Core CPI m/m + CPI m/m"  # main (Core) member first
    assert ev["event_title"] == "Core CPI m/m"


def test_format_countdown_ru_under_a_day_shows_hours_and_minutes():
    assert ma._format_countdown_ru(3 * 3600 + 20 * 60) == "через 3ч 20м"
    assert ma._format_countdown_ru(0) == "через 0ч 0м"


def test_format_countdown_ru_over_a_day_shows_days_and_hours():
    assert ma._format_countdown_ru(2 * 86400 + 16 * 3600) == "через 2 дн 16ч"
    assert ma._format_countdown_ru(6 * 86400 + 23 * 3600) == "через 6 дн 23ч"


def test_released_event_line_shows_check_mark_and_upcoming_shows_hourglass(monkeypatch):
    now = datetime(2026, 10, 29, 13, 0, tzinfo=timezone.utc)
    rows = [
        _row("GDP", 2, now - timedelta(hours=1), actual="3.0%"),
        _row("Retail Sales", 2, now + timedelta(days=2, hours=16)),
    ]
    monkeypatch.setattr(ma, "get_current_week_events", MagicMock(return_value=(rows, True)))

    block = ma.build_calendar_impact_block(db=None, m15_frame=None, h1_frame=None, now_utc=now)
    lines = ma._format_calendar_impact_ru(block, now)
    text = "\n".join(lines)
    assert "✅" in text
    assert "⏳" in text
    assert "через 2 дн 16ч" in text


def test_week_header_shows_date_range(monkeypatch):
    now = datetime(2026, 10, 29, 13, 0, tzinfo=timezone.utc)
    monkeypatch.setattr(ma, "get_current_week_events", MagicMock(return_value=([], True)))

    block = ma.build_calendar_impact_block(db=None, m15_frame=None, h1_frame=None, now_utc=now)
    lines = ma._format_calendar_impact_ru(block, now)
    assert lines[0] == "📅 <b>События недели</b> (26.10 – 01.11)"
    assert lines[1] == "Важных событий на этой неделе нет"


def test_week_header_shows_not_loaded_message_when_feed_missing(monkeypatch):
    now = datetime(2026, 10, 29, 13, 0, tzinfo=timezone.utc)
    monkeypatch.setattr(ma, "get_current_week_events", MagicMock(return_value=([], False)))

    block = ma.build_calendar_impact_block(db=None, m15_frame=None, h1_frame=None, now_utc=now)
    lines = ma._format_calendar_impact_ru(block, now)
    assert lines[1] == "календарь этой недели ещё не загружен"


# --- "📌 Ожидание по прогнозу" для ожидаемых событий ---

def test_two_star_upcoming_event_gets_expectation_line(monkeypatch):
    now = datetime(2026, 10, 29, 13, 0, tzinfo=timezone.utc)
    rows = [_row("ISM Manufacturing PMI", 2, now + timedelta(hours=5), forecast="50.5", previous="49.0")]
    monkeypatch.setattr(ma, "get_current_week_events", MagicMock(return_value=(rows, True)))
    ev = ma.build_calendar_impact_block(db=None, m15_frame=None, h1_frame=None, now_utc=now)["events"][0]
    assert ev["stars"] == 2
    assert ev["expectation_lines"] == [
        "📌 Ожидание по прогнозу: прогноз 50.5 против пред. 49.0, рост → давление на золото 🔴"
    ]


def test_three_star_upcoming_event_gets_expectation_line(monkeypatch):
    now = datetime(2026, 10, 29, 13, 0, tzinfo=timezone.utc)
    rows = [_row("CPI m/m", 3, now + timedelta(hours=5), forecast="0.3%", previous="0.1%")]
    monkeypatch.setattr(ma, "get_current_week_events", MagicMock(return_value=(rows, True)))
    ev = ma.build_calendar_impact_block(db=None, m15_frame=None, h1_frame=None, now_utc=now)["events"][0]
    assert len(ev["expectation_lines"]) == 1
    assert "ускорение → давление на золото 🔴" in ev["expectation_lines"][0]


def test_upcoming_event_without_previous_has_no_expectation_line(monkeypatch):
    now = datetime(2026, 10, 29, 13, 0, tzinfo=timezone.utc)
    rows = [_row("CPI m/m", 3, now + timedelta(hours=5), forecast="0.3%", previous="")]
    monkeypatch.setattr(ma, "get_current_week_events", MagicMock(return_value=(rows, True)))
    block = ma.build_calendar_impact_block(db=None, m15_frame=None, h1_frame=None, now_utc=now)
    assert block["events"][0]["expectation_lines"] == []
    text = "\n".join(ma._format_calendar_event_line(block["events"][0], now))
    assert "Ожидание" not in text


def test_released_event_has_no_expectation_line(monkeypatch):
    now = datetime(2026, 10, 29, 13, 0, tzinfo=timezone.utc)
    rows = [_row("CPI m/m", 3, now - timedelta(hours=1), forecast="0.3%", previous="0.1%", actual="0.4%")]
    monkeypatch.setattr(ma, "get_current_week_events", MagicMock(return_value=(rows, True)))
    ev = ma.build_calendar_impact_block(db=None, m15_frame=None, h1_frame=None, now_utc=now)["events"][0]
    assert ev["expectation_lines"] == []


def test_composite_upcoming_event_gets_one_line_per_indicator(monkeypatch):
    now = datetime(2026, 10, 29, 13, 0, tzinfo=timezone.utc)
    t = now + timedelta(hours=5)
    rows = [
        _row("Average Hourly Earnings m/m", 3, t, forecast="0.4%", previous="0.2%"),
        _row("Unemployment Rate", 3, t, forecast="4.3%", previous="4.1%"),
    ]
    monkeypatch.setattr(ma, "get_current_week_events", MagicMock(return_value=(rows, True)))
    events = ma.build_calendar_impact_block(db=None, m15_frame=None, h1_frame=None, now_utc=now)["events"]
    assert len(events) == 1
    ev = events[0]
    assert ev["title"] == "Average Hourly Earnings m/m + Unemployment Rate"
    assert len(ev["expectation_lines"]) == 2
    assert "(Average Hourly Earnings m/m)" in ev["expectation_lines"][0]
    assert "🔴" in ev["expectation_lines"][0]
    assert "(Unemployment Rate)" in ev["expectation_lines"][1]
    assert "🟢" in ev["expectation_lines"][1]


def test_text_order_expectation_then_hint_then_crowd(monkeypatch):
    now = datetime(2026, 10, 29, 13, 0, tzinfo=timezone.utc)
    rows = [_row("CPI m/m", 3, now + timedelta(hours=5), forecast="0.3%", previous="0.1%")]
    monkeypatch.setattr(ma, "get_current_week_events", MagicMock(return_value=(rows, True)))
    ev = ma.build_calendar_impact_block(db=None, m15_frame=None, h1_frame=None, now_utc=now)["events"][0]
    ev["crowd_sentiment"] = {"gold_direction": "DOWN", "reason": "горячая инфляция",
                             "materials_count": 3, "agree_count": 2}
    text = "\n".join(ma._format_calendar_event_line(ev, now))
    i_exp = text.index("📌 Ожидание по прогнозу")
    i_hint = text.index("факт > прогноза → 🔴, < → 🟢")
    i_crowd = text.index("🗣 Толпа ждёт")
    assert i_exp < i_hint < i_crowd


def test_released_pmi_one_point_above_forecast_is_red(monkeypatch):
    now = datetime(2026, 10, 29, 13, 0, tzinfo=timezone.utc)
    rows = [_row("ISM Manufacturing PMI", 2, now - timedelta(hours=1), forecast="54.5", previous="52.0", actual="55.5")]
    monkeypatch.setattr(ma, "get_current_week_events", MagicMock(return_value=(rows, True)))
    ev = ma.build_calendar_impact_block(db=None, m15_frame=None, h1_frame=None, now_utc=now)["events"][0]
    assert ev["verdict_emoji"] == "🔴"
    assert ev["verdict_text"] == "выше прогноза"
