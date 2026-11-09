"""app/manual_events.py — hand-added, DISPLAY-ONLY macro events (e.g. US
midterms) in the "События недели" block. Fixed clocks only (no real time),
no network: the feed (get_current_week_events) is mocked with synthetic rows."""
from __future__ import annotations

import copy
from datetime import datetime, timedelta, timezone
from unittest.mock import MagicMock

import pytest

import app.manual_events as me
import app.market_analysis as ma

KZ = timezone(timedelta(hours=5))
TITLE = "Выборы в Конгресс США (midterms)"


def _kz(y, mo, d, h, mi, s=0):
    return datetime(y, mo, d, h, mi, s, tzinfo=KZ).astimezone(timezone.utc)


def _row(title, stars, time_utc, forecast="0.3%", previous="0.2%", actual=""):
    return {
        "time": time_utc.astimezone(KZ).strftime("%H:%M"), "time_utc": time_utc,
        "country": "США", "currency": "USD", "event": title, "importance": "High", "stars": stars,
        "forecast": forecast, "previous": previous, "actual": actual,
    }


def _feed_rows():
    """Synthetic week 02.11–08.11.2026: one released (02.11), one upcoming
    on the SAME date as the midterms (03.11 evening), two later ones."""
    return [
        _row("ISM Manufacturing PMI", 2, _kz(2026, 11, 2, 19, 0), forecast="54.5", previous="52.0", actual="55.5"),
        _row("JOLTS Job Openings", 2, _kz(2026, 11, 3, 19, 0), forecast="7.2M", previous="7.0M"),
        _row("ISM Services PMI", 2, _kz(2026, 11, 4, 19, 0), forecast="52.0", previous="51.0"),
        _row("Non-Farm Payrolls", 3, _kz(2026, 11, 6, 17, 30), forecast="180K", previous="150K"),
    ]


def _block(monkeypatch, now_utc, rows=None):
    rows = _feed_rows() if rows is None else rows
    monkeypatch.setattr(ma, "get_current_week_events", MagicMock(return_value=(copy.deepcopy(rows), True)))
    return ma.build_calendar_impact_block(db=None, m15_frame=None, h1_frame=None, now_utc=now_utc, offset_hours=5)


def _text(block, now_utc):
    return "\n".join(ma._format_calendar_impact_ru(block, now_utc))


def _manual_lines(block):
    return [line for m in block["manual_events"] for line in ma._format_manual_event_lines(m)]


# (а) shown on 03.11, in the upcoming part
def test_shown_on_election_day_among_upcoming(monkeypatch):
    now = _kz(2026, 11, 3, 12, 0)
    block = _block(monkeypatch, now)
    assert [m["title"] for m in block["manual_events"]] == [TITLE]
    m = block["manual_events"][0]
    assert m["stars"] == 3 and m["date_local"] == "03.11"

    items = ma._calendar_display_items(block["events"], block["manual_events"])
    kinds = [(k, it["title"] if k == "manual" else it[0]["title"]) for k, it in items]
    idx = kinds.index(("manual", TITLE))
    # everything before the manual event that is released stays before it;
    # it sits in the upcoming part (after the first upcoming feed event)
    released_before = [t for k, t in kinds[:idx] if k == "group"]
    assert "ISM Manufacturing PMI" in released_before


# (б) still shown 04.11 up to 23:59 local (boundary 23:58)
@pytest.mark.parametrize("now", [_kz(2026, 11, 4, 9, 0), _kz(2026, 11, 4, 23, 58), _kz(2026, 11, 4, 23, 59)])
def test_shown_on_04_11_until_hide_after(monkeypatch, now):
    assert [m["title"] for m in _block(monkeypatch, now)["manual_events"]] == [TITLE]


# (в) hidden after 04.11 23:59 local; the feed events are unaffected
@pytest.mark.parametrize("now", [_kz(2026, 11, 4, 23, 59, 30), _kz(2026, 11, 5, 0, 0), _kz(2026, 11, 6, 12, 0)])
def test_hidden_after_hide_after(monkeypatch, now):
    block = _block(monkeypatch, now)
    assert block["manual_events"] == []
    assert len(block["events"]) == 4
    assert TITLE not in _text(block, now)
    assert "Non-Farm Payrolls" in _text(block, now)


# (г) an event dated outside the shown week is not shown
def test_event_outside_shown_week_is_not_shown(monkeypatch):
    entries = [{"date": "2026-11-12", "title": "Next-week thing", "importance": 3,
                "note": "x", "hide_after": "2026-11-20 23:59"},
               {"date": "2026-10-28", "title": "Last-week thing", "importance": 3,
                "note": "x", "hide_after": "2026-11-20 23:59"}]
    monkeypatch.setattr(me, "MANUAL_EVENTS", entries)
    now = _kz(2026, 11, 3, 12, 0)
    assert _block(monkeypatch, now)["manual_events"] == []
    # and the midterms entry itself, seen from the NEXT week (10.11), is gone
    monkeypatch.setattr(me, "MANUAL_EVENTS", me.MANUAL_EVENTS[:0] + [
        {"date": "2026-11-03", "title": TITLE, "importance": 3, "note": "", "hide_after": "2026-12-31 23:59"}])
    assert _block(monkeypatch, _kz(2026, 11, 10, 12, 0))["manual_events"] == []


# (д) no numbers / expectation / hint / verdict / reaction / crowd / countdown
def test_manual_event_has_no_computed_fields(monkeypatch):
    now = _kz(2026, 11, 3, 12, 0)
    block = _block(monkeypatch, now)
    m = block["manual_events"][0]
    for key in ("forecast", "previous", "actual", "verdict_emoji", "verdict_text", "mechanism",
                "surprise", "reaction", "crowd_sentiment", "expectation_lines", "pre_hint",
                "time_utc", "time_local", "polarity"):
        assert key not in m, key
    text = "\n".join(_manual_lines(block))
    for forbidden in ("Прогноз", "Пред.", "Факт", "📌", "факт >", "Плохо", "Хорошо", "плохо для золота",
                      "хорошо для золота", "Реакция", "Толпа ждёт", "через", "🔴", "🟢"):
        assert forbidden not in text, forbidden
    assert "без вердикта: влияние на золото заранее не определено" in text
    assert "Итоги придут ночью и утром 04.11 по Казахстану" in text


# (е) calculations identical with and without the manual event — compare RESULTS
def test_feed_events_and_risk_note_identical_with_and_without_manual(monkeypatch):
    now = _kz(2026, 11, 3, 15, 0)  # JOLTS < 6h away -> risk note fires
    with_manual = _block(monkeypatch, now)
    monkeypatch.setattr(me, "MANUAL_EVENTS", [])
    without = _block(monkeypatch, now)
    assert with_manual["manual_events"] and not without["manual_events"]
    assert with_manual["events"] == without["events"]
    note = ma.false_breakout_risk_note(with_manual, now)
    assert note is not None and note == ma.false_breakout_risk_note(without, now)
    assert TITLE not in note


@pytest.mark.asyncio
async def test_full_analysis_identical_with_and_without_manual(monkeypatch):
    """End to end through build_market_analysis_async (real technical
    engine on synthetic OHLC, real calendar block on a mocked feed, fixed
    clock): verdict, scenarios, probabilities, zones, ATR, alignment and
    the AI summary are the same whether or not a manual event exists."""
    import app.async_helpers as ah
    from tests.test_build_market_analysis_smoke import _FREQ_BY_INTERVAL, _zigzag_ohlc

    fixed_now = _kz(2026, 11, 3, 15, 0)

    class _FixedDatetime(datetime):
        @classmethod
        def now(cls, tz=None):
            return fixed_now if tz is None else fixed_now.astimezone(tz)

    monkeypatch.setattr(ah, "datetime", _FixedDatetime)
    monkeypatch.setattr(ma, "_download_ohlc",
                        lambda asset, period="60d", interval="1h", source="auto":
                        (_zigzag_ohlc(2400.0, 2.0, 220, _FREQ_BY_INTERVAL.get(interval, "1h")), "yfinance"))
    monkeypatch.setattr(ma, "_ai_summarize", lambda data, fallback: fallback)
    monkeypatch.setattr(ma, "_ai_describe_scenarios", lambda payload, price, fallback: fallback)
    monkeypatch.setattr(ma, "_news_risk_block", lambda: "No High Impact News")
    monkeypatch.setattr(ma, "get_current_week_events", lambda **kw: (copy.deepcopy(_feed_rows()), True))

    async def _noop(*args, **kwargs):
        return None

    monkeypatch.setattr(ah, "_maybe_refresh_rss", _noop)
    monkeypatch.setattr(ah, "_fill_calendar_actuals_from_news", _noop)
    monkeypatch.setattr(ah, "_build_crowd_sentiment_for_upcoming_events", _noop)
    import app.cot_service as cot
    monkeypatch.setattr(cot, "latest_cot_summary", lambda db: None)

    def _calc_view(result):
        # Timings are wall-clock measurements, not calculations.
        skip = ("_charts_data", "calendar_impact", "timings", "timings_text", "_started_monotonic")
        return {k: v for k, v in result.items() if k not in skip}

    with_manual = await ah.build_market_analysis_async(None)
    monkeypatch.setattr(me, "MANUAL_EVENTS", [])
    without = await ah.build_market_analysis_async(None)

    assert with_manual["calendar_impact"]["manual_events"]
    assert not without["calendar_impact"]["manual_events"]
    assert with_manual["calendar_impact"]["events"] == without["calendar_impact"]["events"]
    a, b = _calc_view(with_manual), _calc_view(without)
    for key in ("verdict_label", "scenarios", "zones", "atr", "ai_summary"):
        assert key in a, key
    assert a == b
    assert TITLE not in str(a)


# (ж) a second manual event = one more entry, no other file touched
def test_second_manual_event_is_one_entry(monkeypatch):
    monkeypatch.setattr(me, "MANUAL_EVENTS", me.MANUAL_EVENTS + [{
        "date": "2026-11-05", "title": "Second macro event", "importance": 2,
        "note": "synthetic", "hide_after": "2026-11-05 23:59",
    }])
    now = _kz(2026, 11, 3, 12, 0)
    block = _block(monkeypatch, now)
    assert [m["title"] for m in block["manual_events"]] == [TITLE, "Second macro event"]
    text = _text(block, now)
    assert "⭐⭐ ⏳ ⚪ Second macro event — 05.11" in text
    # by date: after the 04.11 ISM Services row, before the 06.11 NFP row
    assert text.index("ISM Services PMI") < text.index("Second macro event") < text.index("Non-Farm Payrolls")


def test_broken_entry_is_skipped_without_breaking_others(monkeypatch):
    monkeypatch.setattr(me, "MANUAL_EVENTS", me.MANUAL_EVENTS + [{"date": "not-a-date", "title": "bad"}])
    block = _block(monkeypatch, _kz(2026, 11, 3, 12, 0))
    assert [m["title"] for m in block["manual_events"]] == [TITLE]


# (з) the Telegram text carries the line, in date order
def test_telegram_text_contains_manual_line_in_order(monkeypatch):
    now = _kz(2026, 11, 3, 12, 0)
    block = _block(monkeypatch, now)
    lines = ma._format_calendar_impact_ru(block, now)
    text = "\n".join(lines)
    assert f"⭐⭐⭐ ⏳ ⚪ {TITLE} — 03.11" in lines
    assert "   ⚪ без вердикта: влияние на золото заранее не определено" in lines
    # same date: the feed's own 03.11 event is NOT pushed down
    assert text.index("JOLTS Job Openings") < text.index(TITLE) < text.index("ISM Services PMI")
    assert "<" not in "\n".join(_manual_lines(block))  # no HTML in the manual line


def test_telegram_text_with_only_manual_events(monkeypatch):
    now = _kz(2026, 11, 3, 12, 0)
    block = _block(monkeypatch, now, rows=[])
    text = _text(block, now)
    assert TITLE in text
    assert "Важных событий на этой неделе нет" not in text


# (к) feed events neither lost nor reordered
def test_feed_events_not_lost_or_reordered(monkeypatch):
    now = _kz(2026, 11, 3, 12, 0)
    with_manual = _block(monkeypatch, now)
    monkeypatch.setattr(me, "MANUAL_EVENTS", [])
    without = _block(monkeypatch, now)
    titles = [e["title"] for e in without["events"]]
    assert [e["title"] for e in with_manual["events"]] == titles
    items = ma._calendar_display_items(with_manual["events"], with_manual["manual_events"])
    feed_order = [t["title"] for k, g in items if k == "group" for t in g]
    assert feed_order == titles
    text_with, text_without = _text(with_manual, now), _text(without, now)
    stripped = "\n".join(l for l in text_with.split("\n") if l not in _manual_lines(with_manual))
    assert stripped == text_without


# (л) 04.11 14:00: the 03.11 date is behind, hide_after (04.11 23:59) not
# yet — the row moves to the PAST part, labelled "итоги подводятся".
def test_past_date_before_hide_after_shown_among_past_with_status(monkeypatch):
    now = _kz(2026, 11, 4, 14, 0)
    block = _block(monkeypatch, now)
    m = block["manual_events"][0]
    assert m["past"] is True and m["status_label"] == "итоги подводятся"

    items = ma._calendar_display_items(block["events"], block["manual_events"])
    kinds = [(k, it["title"] if k == "manual" else it[0]["title"]) for k, it in items]
    idx = kinds.index(("manual", TITLE))
    released = {e["title"] for e in block["events"] if e["released"]}
    upcoming = [t for k, t in kinds if k == "group" and t not in released]
    # after the released 02.11 event, before every upcoming feed event
    assert ("group", "ISM Manufacturing PMI") in kinds[:idx]
    assert all(kinds.index(("group", t)) > idx for t in upcoming)

    lines = ma._format_calendar_impact_ru(block, now)
    assert f"⭐⭐⭐ ⚪ {TITLE} — 03.11 · итоги подводятся" in lines
    assert not any(line.startswith("⭐⭐⭐ ⏳") and TITLE in line for line in lines)


def test_not_past_on_event_day(monkeypatch):
    m = _block(monkeypatch, _kz(2026, 11, 3, 23, 0))["manual_events"][0]
    assert m["past"] is False and m["status_label"] == ""
