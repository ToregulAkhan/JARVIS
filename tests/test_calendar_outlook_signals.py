"""«🎯 Все ждут», section 1: the four signals S1–S4, each a direction for GOLD.

S1 forecast vs previous (w1), S2 this event's last surprise (w1), S3 the
last surprise of a related event (w2), S4 news previews (w2). Only the
ForexFactory "previous" field and the archived forecast are used — never a
searched fact."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import app.calendar_engine as ce
from app.calendar_outlook import collect_signals, last_surprise
from app.models import EconomicEvent

T = datetime(2026, 11, 12, 13, 30, tzinfo=timezone.utc)  # Thu 12.11 18:30 GMT+5
NOW = T - timedelta(hours=20)


def _rel(time, forecast="", previous=""):
    return {"time_utc": time, "forecast": forecast, "previous": previous}


def _by_kind(signals):
    return {s["kind"]: s for s in signals}


def _news(title, hours_before=5):
    return {"title": title, "source": "FXStreet Forex & Commodities News", "published_at": NOW - timedelta(hours=hours_before)}


def test_s1_forecast_above_previous_on_inflation_is_gold_down():
    kinds = _by_kind(collect_signals("CPI m/m", "USD", "0.3%", "0.2%", T))
    assert set(kinds) == {"forecast"}
    assert (kinds["forecast"]["gold"], kinds["forecast"]["weight"]) == ("down", 1)


def test_s1_unemployment_rate_is_mirrored():
    s1 = _by_kind(collect_signals("Unemployment Rate", "USD", "4.3%", "4.2%", T))["forecast"]
    assert s1["gold"] == "up"


def test_s1_flat_forecast_is_a_neutral_signal():
    s1 = _by_kind(collect_signals("CPI m/m", "USD", "0.2%", "0.2%", T))["forecast"]
    assert s1["gold"] is None


def test_s2_previous_in_feed_vs_archived_forecast_of_last_release():
    history = {"CPI m/m": [_rel(T - timedelta(days=29), forecast="0.2%", previous="0.1%"),
                           _rel(T, forecast="0.3%", previous="0.4%")]}
    s2 = _by_kind(collect_signals("CPI m/m", "USD", "0.3%", "0.4%", T,
                                  history_for=lambda t: history.get(t, [])))["last_surprise"]
    assert (s2["gold"], s2["weight"]) == ("down", 1)
    assert (s2["fact"], s2["forecast"]) == ("0.4%", "0.2%")


def test_s3_related_event_cpi_from_ppi_weight_2():
    history = {"PPI m/m": [_rel(T - timedelta(days=28), forecast="0.2%"),
                           _rel(T + timedelta(days=1), forecast="0.3%", previous="0.5%")]}
    s3 = _by_kind(collect_signals("CPI m/m", "USD", "0.3%", "0.2%", T,
                                  history_for=lambda t: history.get(t, [])))["related"]
    assert (s3["gold"], s3["weight"], s3["related_title"]) == ("down", 2, "PPI m/m")


def test_s3_skipped_when_related_release_already_out_but_its_fact_unknown():
    # PPI came out on Tuesday (before CPI): its fact is not in the feed and is
    # never searched for, so the latest PPI surprise is unknown -> no S3.
    history = {"PPI m/m": [_rel(T - timedelta(days=30), forecast="0.2%", previous="0.1%"),
                           _rel(T - timedelta(days=2), forecast="0.3%", previous="0.5%")]}
    kinds = _by_kind(collect_signals("CPI m/m", "USD", "0.3%", "0.2%", T, history_for=lambda t: history.get(t, [])))
    assert "related" not in kinds


def test_nfp_takes_the_freshest_related_surprise():
    history = {
        "ADP Non-Farm Employment Change": [_rel(T - timedelta(days=33), forecast="50K"),
                                           _rel(T + timedelta(days=1), previous="20K")],     # weaker, older
        "ISM Services PMI": [_rel(T - timedelta(days=30), forecast="50.0"),
                             _rel(T + timedelta(days=2), previous="52.0")],                  # stronger, fresher
    }
    s3 = _by_kind(collect_signals("Non-Farm Employment Change", "USD", "60K", "30K", T,
                                  history_for=lambda t: history.get(t, [])))["related"]
    assert (s3["related_title"], s3["gold"]) == ("ISM Services PMI", "down")


def test_missing_archive_skips_s2_s3_without_errors():
    kinds = _by_kind(collect_signals("CPI m/m", "USD", "0.3%", "0.2%", T, history_for=lambda t: []))
    assert set(kinds) == {"forecast"}
    assert last_surprise([], T, "CPI m/m") is None
    assert last_surprise([_rel(T, previous="0.4%")], T, "CPI m/m") is None


def test_gap_too_long_means_a_missing_release_no_pairing():
    weekly = [_rel(T - timedelta(days=d), forecast="220K", previous="215K") for d in (28, 21, 14)]
    history = weekly + [_rel(T, forecast="225K", previous="240K")]  # week T-7 is missing in the archive
    assert last_surprise(history, T, "Unemployment Claims") is None


def test_s4_news_preview_sticky_inflation_is_gold_down():
    s4 = _by_kind(collect_signals("CPI m/m", "USD", "0.3%", "0.2%", T, news_items=[
        _news("US CPI preview: sticky inflation expected in October")], now_utc=NOW))["news"]
    assert (s4["gold"], s4["weight"]) == ("down", 2)


def test_s4_conflicting_previews_are_signal_zero():
    s4 = _by_kind(collect_signals("CPI m/m", "USD", "0.3%", "0.2%", T, news_items=[
        _news("US CPI expected to accelerate in October", 3),
        _news("US CPI expected to cool in October", 4)], now_utc=NOW))["news"]
    assert s4["gold"] is None


def test_tone_event_uses_only_news_hawk_dove():
    history = {"FOMC Statement": [_rel(T - timedelta(days=40), forecast="1"), _rel(T, previous="2")]}
    signals = collect_signals("FOMC Statement", "USD", "", "", T, history_for=lambda t: history.get(t, []),
                              news_items=[_news("Fed seen dovish at this week's FOMC meeting")], now_utc=NOW)
    assert [(s["kind"], s["gold"]) for s in signals] == [("news", "up")]


def test_rate_decision_uses_s1_and_s4_only():
    history = {"Federal Funds Rate": [_rel(T - timedelta(days=42), forecast="4.25%"), _rel(T, previous="4.00%")]}
    signals = collect_signals("Federal Funds Rate", "USD", "3.75%", "4.00%", T,
                              history_for=lambda t: history.get(t, []))
    assert [(s["kind"], s["gold"]) for s in signals] == [("forecast", "up")]


def test_unknown_event_has_no_signals():
    assert collect_signals("Congressional Elections", "USD", "", "", T) == []


def test_release_history_merges_cached_feed_and_archive(monkeypatch, db_session):
    db_session.add(EconomicEvent(event_date=datetime(2026, 10, 14, 17, 30), currency="USD", title="CPI m/m",
                                 importance="High", forecast="0.2%", previous="0.1%", actual="",
                                 dedup_key="USD|CPI m/m|2026-10-14T17:30:00+05:00"))
    db_session.commit()
    feed = [{"title": "CPI m/m", "country": "USD", "date": "2026-11-12T08:30:00-05:00", "impact": "High",
             "forecast": "0.3%", "previous": "0.4%"},
            {"title": "CPI m/m", "country": "CAD", "date": "2026-11-12T08:30:00-05:00", "impact": "High",
             "forecast": "9%", "previous": "9%"}]
    monkeypatch.setattr(ce, "_fetch_calendar_raw", lambda *a, **k: feed)  # ForexFactory network
    history = ce.release_history(db_session, "USD", "CPI m/m", offset_hours=5)
    assert history == [
        {"time_utc": datetime(2026, 10, 14, 12, 30, tzinfo=timezone.utc), "forecast": "0.2%", "previous": "0.1%"},
        {"time_utc": T, "forecast": "0.3%", "previous": "0.4%"},
    ]
