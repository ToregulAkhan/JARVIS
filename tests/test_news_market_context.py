from datetime import datetime, timedelta, timezone
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import Mock
import asyncio
import json

import numpy as np
import pandas as pd
import pytest
from sqlalchemy import create_engine, inspect, text
from alembic import command

from app import news_market_context as market, ai_analyzer, async_helpers
from app.ai_analyzer import _call_completion as real_completion
from app.models import News, GoldNewsCache
from app.news_report_validation import (
    grounded_numbers, remove_unsupported_sentences,
    price_level_contradicts_technical, yield_change_stated_in_percent,
)
from app.news_sources import source_tier


def bars(start="2026-01-01", count=1000, price=2000.):
    idx = pd.date_range(start, periods=count, freq="h", tz="UTC")
    close = np.arange(count) + price
    return pd.DataFrame({"Open": close - 1, "High": close + 2, "Low": close - 2, "Close": close}, index=idx)


@pytest.fixture(autouse=True)
def fake_providers(monkeypatch):
    market._cache.clear()
    monkeypatch.setattr(market.yf, "download", Mock(return_value=bars()))
    monkeypatch.setattr(ai_analyzer, "_call_completion", Mock(return_value=None))
    yield
    market._cache.clear()


@pytest.mark.parametrize("value,size,points", [(None,"unavailable",1), (0,"minor",2), (.499,"minor",2),
    (.5,"moderate",4), (-1.499,"moderate",4), (1.5,"strong",7), (-2.999,"strong",7), (3,"extreme",10)])
def test_thresholds(value, size, points):
    assert market.magnitude(value) == (size, points)


@pytest.mark.parametrize("change,expected,kind", [(.8,"UP","consistent"), (2,"UP","amplified"),
    (.1,"DOWN","dampened"), (-.5,"UP","inverse"), (.7,None,"unknown"), (.7,"NEUTRAL","neutral")])
def test_reaction_types(change, expected, kind):
    assert market.reaction_type(change, expected) == kind


def test_hourly_windows_fresh_and_no_future_close():
    frame = bars(count=50)
    item = {"published_at": "2026-01-01T10:30:00Z", "expected_direction": "UP"}
    result = market.measure_reaction(item, frame, "2026-01-01T15:00:00Z")
    assert [w["hours"] for w in result["windows"]] == [1, 4]
    assert result["base_price"] == 2009  # close known at 10:00, not at 11:00
    assert result["windows"][0]["end_at"] == "2026-01-01T11:00:00+00:00"
    assert result["windows"][0]["elapsed_hours"] == .5
    assert market.measure_reaction(item, frame, "2026-01-01T11:00Z")["status"] == "unavailable"


# "2026-01-26" is inside the ~7-day roll window before the Feb delivery month
# (window = Jan 25-31). "2026-01-10" is a normal mid-month date, outside it.
ROLL_WINDOW_START = "2026-01-26"
NON_ROLL_WINDOW_START = "2026-01-10"


def _inject_gap(frame, at_index, gap_pct):
    """Re-base every bar from at_index onward so Open[at_index] gaps away
    from Close[at_index-1] by ~gap_pct% — an open-vs-previous-close GAP,
    not a smooth intra-bar move, matching how a GC=F contract roll actually
    shows up in the continuous series."""
    frame = frame.copy()
    frame.loc[frame.index[at_index]:, ["Open", "High", "Low", "Close"]] *= (1 + gap_pct / 100)
    return frame


def test_detect_contract_rolls_requires_roll_window():
    in_window = _inject_gap(bars(start=ROLL_WINDOW_START, count=50), 25, 5)
    assert list(market.detect_contract_rolls(in_window)) == [in_window.index[25]]
    outside_window = _inject_gap(bars(start=NON_ROLL_WINDOW_START, count=50), 25, 5)
    assert list(market.detect_contract_rolls(outside_window)) == []


def test_detect_contract_rolls_empty_on_organic_series():
    assert list(market.detect_contract_rolls(bars(start=ROLL_WINDOW_START, count=50))) == []


def test_detect_contract_rolls_1_5_pct_gap_in_window_without_gld_move_is_a_roll():
    frame = _inject_gap(bars(start=ROLL_WINDOW_START, count=50), 25, 1.5)
    gld = bars(start=ROLL_WINDOW_START, count=50)  # flat: no corroborating move
    assert list(market.detect_contract_rolls(frame, gld_frame=gld)) == [frame.index[25]]
    # No GLD data at all -> condition (c) is skipped, still flagged.
    assert list(market.detect_contract_rolls(frame, gld_frame=None)) == [frame.index[25]]


def test_detect_contract_rolls_2_5_pct_move_confirmed_by_gld_is_not_a_roll():
    frame = _inject_gap(bars(start=ROLL_WINDOW_START, count=50), 25, 2.5)
    gld = _inject_gap(bars(start=ROLL_WINDOW_START, count=50), 25, 2.5)  # GLD moved the same way
    assert list(market.detect_contract_rolls(frame, gld_frame=gld)) == []


def test_period_snapshot_flags_roll_only_when_check_roll_and_crossing():
    frame = _inject_gap(bars(start=ROLL_WINDOW_START, count=50), 25, 5)
    now = frame.index[-1] + pd.Timedelta(hours=1)
    crossing = market.period_snapshot(frame, 30, now, check_roll=True)
    assert crossing["possible_contract_roll"] is True
    not_crossing = market.period_snapshot(frame, 5, now, check_roll=True)
    assert not_crossing["possible_contract_roll"] is False
    # check_roll defaults False: key absent even when a roll genuinely occurred in-period.
    unflagged = market.period_snapshot(frame, 30, now)
    assert "possible_contract_roll" not in unflagged


def test_measure_reaction_flags_only_windows_crossing_the_roll():
    frame = _inject_gap(bars(start=ROLL_WINDOW_START, count=50), 30, 5)
    item = {"published_at": frame.index[20].isoformat(), "expected_direction": "UP"}
    now = frame.index[-1] + pd.Timedelta(hours=1)
    result = market.measure_reaction(item, frame, now)
    windows = {w["hours"]: w for w in result["windows"]}
    assert windows[1]["possible_contract_roll"] is False
    assert windows[4]["possible_contract_roll"] is False
    assert windows[24]["possible_contract_roll"] is True


def test_reaction_text_warns_on_contract_roll():
    reaction = {"status": "ok", "reaction_type": "consistent",
                "windows": [{"change_pct": 1.0, "hours": 24, "possible_contract_roll": True}]}
    assert "смены контракта" in market.reaction_text(reaction)
    clean = {"status": "ok", "reaction_type": "consistent",
             "windows": [{"change_pct": 1.0, "hours": 24, "possible_contract_roll": False}]}
    assert "смены контракта" not in market.reaction_text(clean)


def test_get_news_market_context_only_checks_roll_for_gold(monkeypatch):
    frame = _inject_gap(bars(start=ROLL_WINDOW_START, count=50), 30, 5)
    flat_gld = bars(start=ROLL_WINDOW_START, count=50)

    def download(ticker, **kwargs):
        return flat_gld if ticker == market.GLD_TICKER else frame

    monkeypatch.setattr(market.yf, "download", Mock(side_effect=download))
    market._cache.clear()
    now = frame.index[-1] + pd.Timedelta(hours=1)
    result = market.get_news_market_context([], 30, now)
    assert "possible_contract_roll" in result["cross_asset"]["gold"]
    assert result["cross_asset"]["gold"]["possible_contract_roll"] is True
    assert "possible_contract_roll" in result["technical"]
    assert "possible_contract_roll" not in result["cross_asset"]["DXY"]


def test_weekend_starts_at_open_and_groups_news(monkeypatch):
    frame = pd.concat([bars("2026-01-02T10:00", 6), bars("2026-01-04T23:00", 30)])
    monkeypatch.setattr(market.yf, "download", Mock(return_value=frame))
    news = [{"news_id": i, "published_at": f"2026-01-03T{hour}:00Z", "severity": "HIGH", "expected_direction": "UP"}
            for i, hour in [(1, "10"), (2, "11")]]
    context = market.get_news_market_context(news, 120, "2026-01-05T05:00Z")
    for item in context["news_items"]:
        reaction = item["market_reaction"]
        assert reaction["from_market_open"]
        assert reaction["anchor_at"] == "2026-01-04T23:00:00+00:00"
        assert reaction["shared_news_count"] == 2
        assert reaction["base_price"] == 1999
    assert len(market.yf.download.call_args_list) == 8  # 7 TICKERS + GLD


def test_same_hour_and_timezone_conversion():
    news = [{"severity": "HIGH", "published_at": p} for p in
            ["2026-01-10T10:05Z", "2026-01-10T15:30+05:00"]]
    result = market.get_news_market_context(news, 24, "2026-01-11T20:00Z")
    assert all(n["market_reaction"]["shared_news_count"] == 2 for n in result["news_items"])


@pytest.mark.parametrize("hours", [24, 120, 360, 720])
def test_period_exact_duration_and_range(hours):
    frame = bars()
    now = frame.index[-1] + pd.Timedelta(hours=1)
    result = market.period_snapshot(frame, hours, now)
    start = frame.Close.iloc[-hours - 1]
    assert result["change"] == pytest.approx((frame.Close.iloc[-1] / start - 1) * 100, abs=.0001)
    assert result["high"] == frame.High.iloc[-hours:].max()
    assert result["low"] == frame.Low.iloc[-hours:].min()
    assert result["range_position_pct"] == pytest.approx((2999-result["low"])/(result["high"]-result["low"])*100, abs=.01)


def test_tnx_yahoo_yield_is_percent_and_delta_is_basis_points():
    frame = bars(count=30, price=4.3)
    frame.loc[:, :] = 4.30
    frame.iloc[-1] = [4.22] * 4
    assert market.period_snapshot(frame, 24, "2026-01-02T06:00Z", yield_quote=True)["change"] == -8


def test_missing_ticker_and_incomplete_history(monkeypatch):
    def download(ticker, **kwargs):
        if ticker == "^TNX":
            raise RuntimeError("unavailable")
        return bars()
    monkeypatch.setattr(market.yf, "download", Mock(side_effect=download))
    result = market.get_news_market_context([], 24, "2026-01-20T00:00Z")
    assert result["technical"]["status"] == "ok"
    assert result["cross_asset"]["US10Y"]["status"] == "unavailable"
    assert market.period_snapshot(bars(count=3), 720, "2026-01-01T03:00Z")["status"] == "unavailable"


def test_cache_reused_across_periods_and_threads(monkeypatch):
    with ThreadPoolExecutor(4) as pool:
        list(pool.map(lambda _: market.history("GC=F"), range(8)))
    assert market.yf.download.call_count == 1
    market.get_news_market_context([], 24, "2026-01-20")
    market.get_news_market_context([], 120, "2026-01-20")
    assert market.yf.download.call_count == 8  # 7 TICKERS + GLD, GC=F already cached from the pool above
    clock, frame = market._cache["GC=F"]
    market._cache["GC=F"] = (clock - 901, frame)
    market.history("GC=F")
    assert market.yf.download.call_count == 9


def test_multiindex_and_invalid_bars():
    frame = bars(count=3)
    frame.columns = pd.MultiIndex.from_product([frame.columns, ["GC=F"]])
    frame.iloc[0, 0] = np.inf
    assert len(market.normalize_history(frame)) == 2


def test_score_formula_sorting_and_traceability():
    news = [{"news_id": 1, "market_reaction": {"status":"ok", "reaction_points":7,"reaction_type":"amplified"}},
            {"news_id": 2, "market_reaction": {"status":"ok", "reaction_points":4,"reaction_type":"consistent"}}]
    assets = {"DXY": {"status":"ok", "change":1}}
    factors = [{"news_ids":[2],"horizon":"isolated"}, {"news_ids":[1,1,2],"horizon":"trend_confirmation"},
               {"news_ids":[999],"horizon":"regime_change"}]
    result = market.score_factors(factors, news, assets)
    assert [f["score"] for f in result] == [17.5, 8]
    assert result[0]["news_ids"] == [1,2]
    assert market.breadth({}) == 1
    assert market.breadth({k:{"status":"ok","change":10} for k in ("DXY","VIX","oil")}) == 3


@pytest.mark.parametrize("name,threshold", [("DXY",.3), ("US10Y",5), ("VIX",5),
    ("oil",1), ("silver",1), ("SP500",.5)])
def test_breadth_ignores_moves_below_threshold(name, threshold):
    below = {name: {"status": "ok", "change": threshold - 0.001}}
    at = {name: {"status": "ok", "change": threshold}}
    negative_at = {name: {"status": "ok", "change": -threshold}}
    assert market.breadth(below) == 1
    assert market.breadth(at) == 2
    assert market.breadth(negative_at) == 2


@pytest.mark.parametrize("hours,scale", [(24,1), (120,1.5), (360,2), (720,2.5)])
def test_breadth_threshold_scales_with_period(hours, scale):
    threshold = market.BREADTH_THRESHOLDS["DXY"] * scale
    below = {"DXY": {"status": "ok", "change": threshold - 0.001, "hours": hours}}
    at = {"DXY": {"status": "ok", "change": threshold, "hours": hours}}
    assert market.breadth(below) == 1
    assert market.breadth(at) == 2


def test_breadth_missing_or_unavailable_quotes_do_not_count():
    assert market.breadth({"DXY": {"status": "unavailable"}}) == 1
    assert market.breadth({"DXY": {"status": "ok", "change": None}}) == 1
    assert market.breadth({"gold": {"status": "ok", "change": 100}}) == 1


def test_is_significant_move_matches_breadth_thresholds():
    assert market.is_significant_move("US10Y", {"status": "ok", "change": -0.2}) is False
    assert market.is_significant_move("US10Y", {"status": "ok", "change": 5}) is True
    assert market.is_significant_move("gold", {"status": "ok", "change": 100}) is False  # never in BREADTH_THRESHOLDS
    assert market.is_significant_move("DXY", {"status": "unavailable", "change": 10}) is False
    assert market.is_significant_move("DXY", {"status": "ok", "change": 0.45}, hours=120) is True  # 0.3 * 1.5 scale
    assert market.is_significant_move("DXY", {"status": "ok", "change": 0.3}, hours=120) is False


def test_get_news_market_context_flags_significant_moves_for_ai(monkeypatch):
    frame = bars(count=30)
    frame.loc[:, :] = 2000.0
    # Tiny delta: negligible both as a % change AND as a basis-point change
    # (US10Y's yield_quote path multiplies the raw delta by 100).
    frame.iloc[-1] = [1999.999, 2000.001, 1999.998, 1999.999]
    monkeypatch.setattr(market.yf, "download", Mock(return_value=frame))
    market._cache.clear()
    result = market.get_news_market_context([], 24, frame.index[-1] + pd.Timedelta(hours=1))
    for name, quote in result["cross_asset"].items():
        if name != "gold":
            assert quote["significant"] is False
    assert "significant" not in result["cross_asset"]["gold"]


@pytest.mark.parametrize("count,text", [(1,"1 новость"), (2,"2 новости"), (4,"4 новости"),
    (5,"5 новостей"), (11,"11 новостей"), (12,"12 новостей"), (14,"14 новостей"),
    (21,"21 новость"), (22,"22 новости"), (25,"25 новостей"), (0,"0 новостей")])
def test_plural_news(count, text):
    assert market.plural_news(count) == text


def test_format_local_time_converts_to_portfolio_timezone(monkeypatch):
    monkeypatch.setattr(market.settings, "PORTFOLIO_TIMEZONE", "Asia/Qyzylorda")
    assert market.format_local_time("2026-10-26T08:00:00Z") == "26.10 13:00 (GMT+5)"
    assert market.format_local_time(None) == "нет данных"


def test_score_factors_flags_horizon_not_from_ai():
    news = [{"news_id": 1, "market_reaction": {"status": "ok", "reaction_points": 4, "reaction_type": "consistent"}}]
    factors = [{"news_ids": [1]}, {"news_ids": [1], "horizon": "regime_change"},
               {"news_ids": [1], "horizon": "bogus"}]
    result = market.score_factors(factors, news, {})
    # Sorted by score desc: regime_change (1.5x) outranks the two isolated (1.0x) ties.
    assert [f["horizon_from_ai"] for f in result] == [True, False, False]
    assert [f["horizon"] for f in result] == ["regime_change", "isolated", "isolated"]


def test_score_factors_merges_same_story_restated_as_two_factors():
    news = [{"news_id": 1, "market_reaction": {"status": "ok", "reaction_points": 7, "reaction_type": "amplified"}}]
    factors = [
        {"text": "Геополитика на Ближнем Востоке: нефть выросла на 2% до $100.", "news_ids": [1]},
        {"text": "Нефтяной шок: нефть выросла на 2%, цена достигла $100.", "news_ids": [1]},
    ]
    result = market.score_factors(factors, news, {})
    assert len(result) == 1
    assert "Геополитика" in result[0]["text"]  # higher/first-ranked copy wins


def test_score_factors_keeps_distinct_factors_with_same_news_ids():
    news = [{"news_id": 1, "market_reaction": {"status": "ok", "reaction_points": 7, "reaction_type": "amplified"}}]
    factors = [
        {"text": "DXY укрепился на 0.3%.", "news_ids": [1]},
        {"text": "VIX упал на 5%.", "news_ids": [1]},  # same news_ids, no shared numbers -> distinct drivers
    ]
    result = market.score_factors(factors, news, {})
    assert len(result) == 2


def test_direction_backfill_selected_only_and_cache_preserved(db_session, monkeypatch):
    ids = []
    for severity in ["CRITICAL", "HIGH", "MEDIUM", "HIGH"]:
        n = News(title="Gold news", link=f"https://example.com/{len(ids)}")
        db_session.add(n)
        db_session.flush()
        ids.append(n.id)
        db_session.add(GoldNewsCache(news_id=n.id, severity=severity, relevant_to_gold=True, translated_title="Новость"))
    db_session.commit()
    call = Mock(return_value="UP")
    monkeypatch.setattr(async_helpers, "classify_gold_news_direction", call)
    selected = [{"news_id": ids[i], "title":"Gold news", "severity":s}
                for i,s in enumerate(["CRITICAL", "HIGH", "MEDIUM"])]
    asyncio.run(async_helpers._backfill_selected_directions(db_session, selected))
    asyncio.run(async_helpers._backfill_selected_directions(db_session, selected))
    assert call.call_count == 2
    db_session.expire_all()
    assert [db_session.get(GoldNewsCache, i).expected_direction for i in ids] == ["UP", "UP", None, None]
    assert all(db_session.get(GoldNewsCache, i).translated_title == "Новость" for i in ids)


def test_translation_backfill_only_non_russian_selected(db_session, monkeypatch):
    ids = []
    for severity, translated in [("CRITICAL", "Fed holds rates steady"), ("HIGH", "Уже переведено"),
                                  ("MEDIUM", "Fed holds rates steady")]:
        n = News(title="Fed holds rates steady", link=f"https://example.com/{len(ids)}")
        db_session.add(n)
        db_session.flush()
        ids.append(n.id)
        db_session.add(GoldNewsCache(news_id=n.id, severity=severity, relevant_to_gold=True, translated_title=translated))
    db_session.commit()
    call = Mock(return_value="ФРС сохранила ставку без изменений")
    monkeypatch.setattr(async_helpers, "_translate_text_to_russian_if_english", call)
    selected = [{"news_id": ids[0], "title": "Fed holds rates steady", "severity": "CRITICAL",
                 "translated_title": "Fed holds rates steady"},
                {"news_id": ids[1], "title": "Fed holds rates steady", "severity": "HIGH",
                 "translated_title": "Уже переведено"},
                {"news_id": ids[2], "title": "Fed holds rates steady", "severity": "MEDIUM",
                 "translated_title": "Fed holds rates steady"}]
    asyncio.run(async_helpers._backfill_selected_translations(db_session, selected))
    call.assert_called_once_with("Fed holds rates steady", label="gold_news_translation_backfill")
    assert selected[0]["translated_title"] == "ФРС сохранила ставку без изменений"
    assert selected[1]["translated_title"] == "Уже переведено"
    assert selected[2]["translated_title"] == "Fed holds rates steady"  # MEDIUM: not selected for backfill
    db_session.expire_all()
    assert db_session.get(GoldNewsCache, ids[0]).translated_title == "ФРС сохранила ставку без изменений"
    assert db_session.get(GoldNewsCache, ids[1]).translated_title == "Уже переведено"
    assert db_session.get(GoldNewsCache, ids[2]).translated_title == "Fed holds rates steady"


def test_additive_migration_and_downgrade():
    from app.migrate import configuration
    engine = create_engine("sqlite:///:memory:")
    with engine.begin() as conn:
        config = configuration()
        config.attributes["connection"] = conn
        command.upgrade(config, "0004_provider_usage")
        conn.execute(text("INSERT INTO gold_news_cache (news_id,relevant_to_gold,severity,translated_title) VALUES (1,1,'HIGH','old')"))
        before = inspect(conn).get_columns("gold_news_cache")
        command.upgrade(config, "head")
        after = inspect(conn).get_columns("gold_news_cache")
        assert [(c["name"],str(c["type"]),c["nullable"]) for c in before] == [(c["name"],str(c["type"]),c["nullable"]) for c in after[:-1]]
        assert after[-1]["name"] == "expected_direction" and after[-1]["nullable"]
        assert conn.execute(text("SELECT expected_direction FROM gold_news_cache")).scalar() is None
        # Old writer omits the new column successfully.
        conn.execute(text("INSERT INTO gold_news_cache (news_id,relevant_to_gold) VALUES (2,0)"))
        command.downgrade(config, "0004_provider_usage")
        assert [c["name"] for c in inspect(conn).get_columns("gold_news_cache")] == [c["name"] for c in before]
        assert conn.execute(text("SELECT translated_title FROM gold_news_cache WHERE news_id=1")).scalar() == "old"
    engine.dispose()


@pytest.mark.parametrize("claim,valid", [("Золото +0,8% и $2,415.20",True), ("Золото +9%",False),
    ("Золото −0.8%",False), ("Цена достигла 9900",False), ("US10Y −8 б.п.",True),
    ("US10Y −8%",False), ("Золото +0.83%",True), ("Нефть достигла 70",False),
    ("Золото +0,834%",True)])
def test_numeric_guard(claim, valid):
    payload = {"technical":{"last_price":2415.2, "change_pct":.834}, "cross_asset":{"US10Y":{"status":"ok","unit":"bp","change":-8}}}
    assert grounded_numbers({"general_analysis":claim}, payload) is valid


def test_hallucinated_number_falls_back_but_retains_measurements(monkeypatch):
    reply = {"main_reasons":["a","b","c"],"positive_factors":[],"negative_factors":[],
             "general_analysis":"Золото выросло на 99%", "sentiment":"BULLISH"}
    monkeypatch.setattr(ai_analyzer,"_call_completion",Mock(return_value=json.dumps(reply)))
    result = ai_analyzer.synthesize_news_period_report([{"news_id":1,"title":"Gold", "severity":"HIGH"}],
        technical={"status":"ok","change_pct":1.2})
    assert result["numeric_validation"] == "fallback"
    assert "99%" not in result["general_analysis"]
    assert result["technical_period"]["change_pct"] == 1.2


def test_synthesize_retries_once_on_invalid_json_then_uses_partial_result(monkeypatch):
    valid_reply = {"main_reasons": ["a"], "positive_factors": [], "negative_factors": [],
                   "general_analysis": "Фон нейтральный.", "sentiment": "NEUTRAL"}
    calls = Mock(side_effect=["not valid json at all {{{", json.dumps(valid_reply), None])
    monkeypatch.setattr(ai_analyzer, "_call_completion", calls)
    result = ai_analyzer.synthesize_news_period_report([{"news_id": 1, "title": "Gold", "severity": "HIGH"}])
    assert calls.call_count == 3  # synthesis x2 (retry) + editor pass (skipped: no response)
    assert result["numeric_validation"] == "passed"
    assert result["general_analysis"] == "Фон нейтральный."


def test_synthesize_falls_back_only_after_both_attempts_fail(monkeypatch):
    calls = Mock(side_effect=["garbage one {{{", "garbage two }}}"])
    monkeypatch.setattr(ai_analyzer, "_call_completion", calls)
    result = ai_analyzer.synthesize_news_period_report([{"news_id": 1, "title": "Gold", "severity": "HIGH"}])
    assert calls.call_count == 2
    assert result["numeric_validation"] == "fallback"


def test_synthesize_retries_once_when_enum_typo_is_unrecoverable_in_first_attempt(monkeypatch):
    # horizon typos are tolerated by normalize_period_report_payload, but a
    # malformed news_ids type (str instead of list[int]) is still a hard
    # validation failure that should trigger the retry, not an instant fallback.
    bad_reply = {"main_reasons": ["a"], "positive_factors": [], "negative_factors": [],
                 "general_analysis": "Плохой ответ.", "sentiment": "NEUTRAL",
                 "factors": [{"text": "x", "news_ids": "not-a-list"}]}
    good_reply = {"main_reasons": ["a"], "positive_factors": [], "negative_factors": [],
                  "general_analysis": "Хороший ответ.", "sentiment": "NEUTRAL"}
    calls = Mock(side_effect=[json.dumps(bad_reply), json.dumps(good_reply), None])
    monkeypatch.setattr(ai_analyzer, "_call_completion", calls)
    result = ai_analyzer.synthesize_news_period_report([{"news_id": 1, "title": "Gold", "severity": "HIGH"}])
    assert calls.call_count == 3  # synthesis x2 (retry) + editor pass (skipped: no response)
    assert result["general_analysis"] == "Хороший ответ."


def test_yield_level_percentage_and_basis_point_delta_are_distinct():
    inputs = {"US10Y":{"status":"ok","unit":"bp","last_price":4.986,"change":-16}}
    assert grounded_numbers({"general_analysis":"US10Y снизилась на 16 базисных пунктов до 4.99%."},inputs)
    assert not grounded_numbers({"general_analysis":"US10Y снизилась на 16%."},inputs)


def test_only_unsupported_sentence_removed(monkeypatch):
    reply = {"main_reasons":["a","b","c"],"positive_factors":[],"negative_factors":[],
             "general_analysis":"Золото выросло на 1.2%. Цель цены $9999.","sentiment":"BULLISH"}
    monkeypatch.setattr(ai_analyzer,"_call_completion",Mock(return_value=json.dumps(reply)))
    result = ai_analyzer.synthesize_news_period_report([],technical={"status":"ok","change_pct":1.2})
    assert result["numeric_validation"] == "sanitized"
    assert result["general_analysis"] == "Золото выросло на 1.2%."


def test_remove_unsupported_drops_whole_item_when_first_sentence_unsupported():
    payload = {"technical": {"change_pct": 2}}
    reply = {"main_reasons": ["a", "b", "c"], "positive_factors": [],
             "negative_factors": ["Золото выросло на 99%. ING объясняет это укреплением доллара."],
             "general_analysis": "Фон нейтральный.", "sentiment": "BULLISH"}
    result = remove_unsupported_sentences(reply, payload)
    assert result["negative_factors"] == []


def test_remove_unsupported_drops_whole_item_when_fewer_than_two_sentences_remain():
    payload = {"technical": {"change_pct": 2}}
    reply = {"main_reasons": ["a", "b", "c"], "positive_factors": [],
             "negative_factors": ["Золото выросло на 2%. Цель цены $9999."],
             "general_analysis": "Фон нейтральный.", "sentiment": "BULLISH"}
    result = remove_unsupported_sentences(reply, payload)
    assert result["negative_factors"] == []


def test_remove_unsupported_keeps_item_with_two_grounded_sentences_remaining():
    payload = {"technical": {"change_pct": 2}, "cross_asset": {"DXY": {"status": "ok", "change": 1}}}
    reply = {"main_reasons": ["a", "b", "c"], "positive_factors": [],
             "negative_factors": ["Золото выросло на 2%. DXY вырос на 1%. Цель цены $9999."],
             "general_analysis": "Фон нейтральный.", "sentiment": "BULLISH"}
    result = remove_unsupported_sentences(reply, payload)
    assert result["negative_factors"] == ["Золото выросло на 2%. DXY вырос на 1%."]


def test_remove_unsupported_general_analysis_keeps_patching_individual_sentences():
    payload = {"technical": {"change_pct": 1.2}}
    reply = {"main_reasons": ["a", "b", "c"], "positive_factors": [], "negative_factors": [],
             "general_analysis": "Золото выросло на 1.2%. Цель цены $9999.", "sentiment": "BULLISH"}
    result = remove_unsupported_sentences(reply, payload)
    assert result["general_analysis"] == "Золото выросло на 1.2%."


@pytest.mark.parametrize("text,contradicts", [
    ("Золото не смогло удержаться выше $4,000.", True),   # last (4025.8) is above 4000 -> false claim
    ("Золото удержалось выше $4,030.", True),               # last (4025.8) is below 4030 -> false claim
    ("Золото торгуется ниже $4,010.", True),                 # last (4025.8) is above 4010 -> false claim
    ("Цена пробила уровень $3,900.", True),                  # 3900 is outside [4001.6, 4044.0]
    ("Золото не смогло удержаться выше $4,030.", False),    # last (4025.8) is genuinely below 4030 -> claim is true
    ("Золото торгуется ниже $4,044.", False),                # last is below the period high -> true
])
def test_price_level_contradicts_technical(text, contradicts):
    technical = {"status": "ok", "last_price": 4025.80, "low": 4001.60, "high": 4044.0}
    assert price_level_contradicts_technical(text, technical) is contradicts


def test_price_level_check_skipped_without_technical():
    assert price_level_contradicts_technical("Золото не смогло удержаться выше $4,000.", {}) is False
    assert price_level_contradicts_technical("Золото не смогло удержаться выше $4,000.",
                                               {"status": "unavailable"}) is False


def test_remove_unsupported_drops_factor_on_stale_price_level_claim():
    payload = {"technical": {"status": "ok", "last_price": 4025.80, "low": 4001.60, "high": 4044.0}}
    reply = {"main_reasons": ["a", "b", "c"], "positive_factors": [],
             "negative_factors": ["Золото не смогло удержаться выше $4,000. ING видит в этом слабость металла."],
             "general_analysis": "Фон нейтральный.", "sentiment": "BEARISH"}
    result = remove_unsupported_sentences(reply, payload)
    assert result["negative_factors"] == []


@pytest.mark.parametrize("text,is_pct_yield_change", [
    ("Доходность 10-летних облигаций выросла на 1.42%, что укрепило доллар.", True),
    ("Yield on the 10-year rose by 1.42% amid hawkish Fed comments.", True),
    ("Доходность составляет 4.99%, около многолетних максимумов.", False),  # level, not a change
    ("US10Y снизилась на 16 базисных пунктов до 4.99%.", False),  # delta in bp, level in %
])
def test_yield_change_stated_in_percent(text, is_pct_yield_change):
    assert yield_change_stated_in_percent(text) is is_pct_yield_change


def test_remove_unsupported_drops_factor_with_yield_change_in_percent():
    payload = {"technical": {"change_pct": 1.2}, "cross_asset": {"US10Y": {"status": "ok", "unit": "bp", "change": 14.2}}}
    reply = {"main_reasons": ["a", "b", "c"], "positive_factors": [],
             "negative_factors": ["Доходность 10-летних облигаций выросла на 1.42%. Это укрепило доллар и доходности."],
             "general_analysis": "Фон нейтральный.", "sentiment": "BEARISH"}
    result = remove_unsupported_sentences(reply, payload)
    assert result["negative_factors"] == []


@pytest.mark.parametrize("text,leaks", [
    ("DXY вырос на 0.27% (cross_asset).", True),
    ("VIX и S&P 500 (significant) сдвинулись заметно.", True),
    ("Факторы ссылаются на news_ids из нескольких заголовков.", True),
    ("VIX и S&P 500 сдвинулись значимо, что указывает на risk-off.", False),
    ("Технический анализ показывает медвежий тренд.", False),  # "Технический" (Cyrillic) is not "technical"
])
def test_contains_json_field_name(text, leaks):
    from app.news_report_validation import contains_json_field_name
    assert contains_json_field_name(text) is leaks


def test_remove_unsupported_drops_factor_leaking_json_field_names():
    payload = {"technical": {"change_pct": 1.2}}
    reply = {"main_reasons": ["a", "b", "c"], "positive_factors": [],
             "negative_factors": ["Доллар укрепился на 1.2%. Это видно из поля cross_asset в данных."],
             "general_analysis": "Фон нейтральный.", "sentiment": "BEARISH"}
    result = remove_unsupported_sentences(reply, payload)
    assert result["negative_factors"] == []


def test_strip_news_id_mentions_replaces_with_source_when_not_already_named():
    from app.news_report_validation import strip_news_id_mentions
    news_items = [{"news_id": 3045, "source": "Commerzbank"}]
    text = "Доходности снизились, об этом говорится в статье (news_id 3045) напрямую."
    result = strip_news_id_mentions(text, news_items)
    assert "news_id" not in result
    assert "3045" not in result
    assert "Commerzbank" in result


def test_strip_news_id_mentions_avoids_duplicate_source_name():
    from app.news_report_validation import strip_news_id_mentions
    news_items = [{"news_id": 3045, "source": "Commerzbank"}]
    text = "Commerzbank (news_id 3045) прямо указывает на парадокс."
    result = strip_news_id_mentions(text, news_items)
    assert result == "Commerzbank прямо указывает на парадокс."


def test_strip_news_id_mentions_russian_pattern_and_unresolvable_id():
    from app.news_report_validation import strip_news_id_mentions
    text_resolvable = "Как отмечает источник (новость 3081), рынок труда слабеет."
    result = strip_news_id_mentions(text_resolvable, [{"news_id": 3081, "source": "ADP"}])
    assert "3081" not in result and "ADP" in result

    text_unresolvable = "Как отмечает источник (новость 9999), рынок труда слабеет."
    result2 = strip_news_id_mentions(text_unresolvable, [{"news_id": 3081, "source": "ADP"}])
    assert "9999" not in result2
    assert "()" not in result2


def test_strip_news_id_mentions_from_report_covers_all_text_fields():
    from app.news_report_validation import strip_news_id_mentions_from_report
    news_items = [{"news_id": 1, "source": "Reuters"}]
    report = {
        "main_reasons": ["Цена упала (news_id 1)."],
        "positive_factors": ["Рост на фоне новости (news_id 1)."],
        "negative_factors": [],
        "general_analysis": "Общий фон задан (news_id 1).",
        "factors": [{"text": "Фактор с news_id 1 внутри."}],
    }
    result = strip_news_id_mentions_from_report(report, news_items)
    for text in (result["main_reasons"][0], result["positive_factors"][0],
                 result["general_analysis"], result["factors"][0]["text"]):
        assert "news_id" not in text


def test_fix_price_pair_percent_corrects_wrong_arithmetic():
    from app.news_report_validation import fix_price_pair_percent
    text = "Золото выросло от $3,989 до $4,061 (+1%), что подтверждает отскок."
    result = fix_price_pair_percent(text)
    assert "+1.8%" in result
    assert "+1%)" not in result


def test_fix_price_pair_percent_leaves_correct_arithmetic_alone():
    from app.news_report_validation import fix_price_pair_percent
    text = "Золото выросло от $4,000 до $4,040 (+1%), что подтверждает отскок."
    assert fix_price_pair_percent(text) == text


def test_fix_price_pair_percent_handles_comma_variant():
    from app.news_report_validation import fix_price_pair_percent
    result = fix_price_pair_percent("Цена прошла с 3989 до 4061, +1%.")
    assert "+1.8%" in result


def test_fix_arithmetic_in_report_covers_all_text_fields():
    from app.news_report_validation import fix_arithmetic_in_report
    report = {
        "main_reasons": ["Золото выросло от $3,989 до $4,061 (+1%)."],
        "positive_factors": [], "negative_factors": [],
        "general_analysis": "От $3,989 до $4,061 (+1%).",
        "factors": [{"text": "От $3,989 до $4,061 (+1%)."}],
    }
    result = fix_arithmetic_in_report(report)
    assert "+1.8%" in result["main_reasons"][0]
    assert "+1.8%" in result["general_analysis"]
    assert "+1.8%" in result["factors"][0]["text"]


@pytest.mark.parametrize("text,flag", [
    ("Обзор за прошлый квартал показывает рост на 5%.", True),
    ("Итоги 2024 года подтвердили тренд.", True),
    ("В Q3 2024 золото выросло на 10%.", True),
    ("Ретроспективный анализ рынка показывает цикличность.", True),
    ("Золото выросло на 2% за последние 24 часа.", False),
    ("В прошлом месяце ФРС повысила ставку.", False),
])
def test_is_retrospective_review(text, flag):
    from app.news_report_validation import is_retrospective_review
    assert is_retrospective_review(text) is flag


def test_remove_unsupported_drops_retrospective_factor():
    payload = {"technical": {"change_pct": 2}}
    reply = {"main_reasons": ["a", "b", "c"], "positive_factors": [],
             "negative_factors": ["Обзор за прошлый квартал показывает структурное давление на золото. "
                                   "Это подтверждает текущий медвежий тренд."],
             "general_analysis": "Фон нейтральный.", "sentiment": "BEARISH"}
    result = remove_unsupported_sentences(reply, payload)
    assert result["negative_factors"] == []


def test_apply_editor_pass_moves_misplaced_polarity(monkeypatch):
    result = {"main_reasons": ["a"], "positive_factors": ["DXY укрепился, что давит на золото."],
              "negative_factors": [], "general_analysis": "Фон нейтральный.", "sentiment": "NEUTRAL",
              "factors": []}
    edited = {"main_reasons": ["a"], "positive_factors": [],
              "negative_factors": ["DXY укрепился, что давит на золото."]}
    monkeypatch.setattr(ai_analyzer, "_call_completion", Mock(return_value=json.dumps(edited)))
    out = ai_analyzer._apply_editor_pass(result, {"technical": {}}, "XAUUSD")
    assert out["positive_factors"] == []
    assert out["negative_factors"] == ["DXY укрепился, что давит на золото."]


def test_apply_editor_pass_merges_and_drops_retrospective(monkeypatch):
    payload = {"technical": {}, "cross_asset": {"DXY": {"status": "ok", "change": 0.3}}}
    result = {"main_reasons": ["a"],
              "positive_factors": ["DXY укрепился на 0.3%.", "Доллар вырос на 0.3%, что давит на золото.",
                                    "Итоги прошлого квартала показывают циклический паттерн."],
              "negative_factors": [], "general_analysis": "x", "sentiment": "NEUTRAL", "factors": []}
    edited = {"main_reasons": ["a"], "positive_factors": ["Доллар вырос на 0.3%, что давит на золото."],
              "negative_factors": []}
    monkeypatch.setattr(ai_analyzer, "_call_completion", Mock(return_value=json.dumps(edited)))
    out = ai_analyzer._apply_editor_pass(result, payload, "XAUUSD")
    assert out["positive_factors"] == ["Доллар вырос на 0.3%, что давит на золото."]


def test_apply_editor_pass_rejects_new_numbers(monkeypatch):
    result = {"main_reasons": ["Золото выросло на 2%."], "positive_factors": [], "negative_factors": [],
              "general_analysis": "x", "sentiment": "NEUTRAL", "factors": []}
    edited = {"main_reasons": ["Золото выросло на 99%."], "positive_factors": [], "negative_factors": []}
    monkeypatch.setattr(ai_analyzer, "_call_completion", Mock(return_value=json.dumps(edited)))
    out = ai_analyzer._apply_editor_pass(result, {"technical": {}}, "XAUUSD")
    assert out == result


def test_apply_editor_pass_rejects_invalid_json(monkeypatch):
    result = {"main_reasons": ["a"], "positive_factors": [], "negative_factors": [],
              "general_analysis": "x", "sentiment": "NEUTRAL", "factors": []}
    monkeypatch.setattr(ai_analyzer, "_call_completion", Mock(return_value="not json"))
    out = ai_analyzer._apply_editor_pass(result, {"technical": {}}, "XAUUSD")
    assert out == result


def test_apply_editor_pass_skipped_when_ai_unavailable(monkeypatch):
    result = {"main_reasons": ["a"], "positive_factors": [], "negative_factors": [],
              "general_analysis": "x", "sentiment": "NEUTRAL", "factors": []}
    monkeypatch.setattr(ai_analyzer, "_call_completion", Mock(return_value=None))
    out = ai_analyzer._apply_editor_pass(result, {"technical": {}}, "XAUUSD")
    assert out == result


def test_apply_editor_pass_rejects_output_that_fails_revalidation(monkeypatch):
    payload = {"technical": {"status": "ok", "last_price": 4050, "low": 4000, "high": 4060}}
    result = {"main_reasons": ["Золото торгуется у $4,000."], "positive_factors": [], "negative_factors": [],
              "general_analysis": "x", "sentiment": "NEUTRAL", "factors": []}
    edited = {"main_reasons": ["Золото не смогло удержаться выше $4,000."],
              "positive_factors": [], "negative_factors": []}
    monkeypatch.setattr(ai_analyzer, "_call_completion", Mock(return_value=json.dumps(edited)))
    out = ai_analyzer._apply_editor_pass(result, payload, "XAUUSD")
    assert out == result


def test_grounded_numbers_allows_figures_cited_from_selected_news_text():
    payload = {
        "technical": {"status": "ok", "last_price": 4025.0, "low": 4001.0, "high": 4044.0},
        "news_items": [{"title": "Brent", "article_text": "Brent достиг $117.45 за баррель."}],
        "calendar_events": [{"event": "France Confidence", "actual": "80", "forecast": "85", "previous": "85"}],
    }
    text = ("Brent достиг $117.45, максимум почти за полгода. Потребительская уверенность "
            "во Франции упала до 80 пунктов при ожиданиях 85.")
    assert grounded_numbers({"general_analysis": text}, payload) is True


def test_grounded_numbers_rejects_figure_absent_from_payload():
    payload = {
        "technical": {"status": "ok", "last_price": 4025.0, "low": 4001.0, "high": 4044.0},
        "news_items": [{"title": "Brent", "article_text": "Brent достиг $117.45 за баррель."}],
    }
    # $9999 appears nowhere in technical/news_items/calendar_events.
    assert grounded_numbers({"general_analysis": "Цель цены золота $9999."}, payload) is False


def test_remove_unsupported_drops_price_level_claim_even_when_number_is_in_article():
    payload = {
        "technical": {"status": "ok", "last_price": 4025.80, "low": 4001.60, "high": 4044.0},
        "news_items": [{"title": "Gold", "article_text": "Золото торгуется ниже $4,010 на фоне распродажи."}],
    }
    reply = {"main_reasons": ["a", "b", "c"], "positive_factors": [],
             # $4,010 IS in the article (so grounded_numbers' plain number check alone
             # would allow it) — the price-level check must still catch the stale claim,
             # since last_price (4025.80) is actually above $4,010.
             "negative_factors": ["Золото торгуется ниже $4,010. Это подтверждает слабость металла."],
             "general_analysis": "Фон нейтральный.", "sentiment": "BEARISH"}
    result = remove_unsupported_sentences(reply, payload)
    assert result["negative_factors"] == []


def test_remove_unsupported_shows_only_what_survives_no_padding():
    payload = {"technical": {"change_pct": 2}}
    reply = {
        "main_reasons": ["Золото выросло на 2%.", "Цель цены $9999 (неподтверждено).", "Другая цель $8888."],
        "positive_factors": [], "negative_factors": [],
        "general_analysis": "Фон нейтральный на 2%.", "sentiment": "BULLISH",
    }
    result = remove_unsupported_sentences(reply, payload)
    # Only 1 of 3 main_reasons survives -> shown as-is (schema min is now 1), no meta-statement padding.
    assert result is not None
    assert result["main_reasons"] == ["Золото выросло на 2%."]


def test_remove_unsupported_still_falls_back_when_main_reasons_fully_empty():
    payload = {"technical": {"change_pct": 2}}
    reply = {
        "main_reasons": ["Цель цены $9999.", "Цель цены $8888.", "Цель цены $7777."],
        "positive_factors": [], "negative_factors": [],
        "general_analysis": "Фон нейтральный на 2%.", "sentiment": "BULLISH",
    }
    assert remove_unsupported_sentences(reply, payload) is None


def test_remove_unsupported_tracks_removal_stats_by_reason():
    from app.news_report_validation import _new_stats
    payload = {"technical": {"status": "ok", "last_price": 4025.80, "low": 4001.60, "high": 4044.0}}
    reply = {"main_reasons": ["a", "b", "c"], "positive_factors": [],
             "negative_factors": [
                 "Золото выросло на 99%. ING объясняет это укреплением доллара.",
                 "Золото торгуется ниже $4,010. Это подтверждает слабость металла.",
                 "Доходность выросла на 1.42%. Это укрепило доллар.",
             ],
             "general_analysis": "Фон нейтральный.", "sentiment": "BEARISH"}
    stats = _new_stats()
    remove_unsupported_sentences(reply, payload, stats=stats)
    assert stats["dropped_items"] == 3
    assert stats["reasons"] == {"unsupported_number": 1, "price_level": 1, "yield_percent": 1,
                                 "field_name_leak": 0, "retrospective": 0}


def test_completion_error_never_logs_credential(monkeypatch, caplog):
    monkeypatch.setattr(ai_analyzer.settings,"OPENROUTER_API_KEY","test-secret-do-not-log")
    monkeypatch.setattr(ai_analyzer.settings,"OPENROUTER_MAX_RETRIES",1)
    monkeypatch.setattr(ai_analyzer,"_get_model_candidates",lambda task:["test-model"])
    monkeypatch.setattr(ai_analyzer,"limited_completion",Mock(side_effect=RuntimeError("Authorization Bearer test-secret-do-not-log")))
    assert real_completion("system","prompt",label="test") is None
    assert "test-secret-do-not-log" not in caplog.text
    assert "test-model" in caplog.text


def test_successful_ai_payload_and_server_scoring(monkeypatch):
    reaction = {"status":"ok", "reaction_points":7,"reaction_type":"amplified","change_pct":2}
    news = [{"news_id":7,"title":"Gold", "severity":"HIGH", "expected_direction":"UP",
             "source_tier":"tier2", "market_reaction":reaction}]
    def completion(prompt, content, **kwargs):
        if kwargs.get("label", "").startswith("period report editor"):
            return None  # editor pass skipped for this test; covered separately
        payload = json.loads(content)
        assert payload["news_items"][0]["market_reaction"] == reaction
        assert payload["news_items"][0]["expected_direction"] == "UP"
        assert payload["news_items"][0]["source_tier"] == "tier2"
        assert "PRIMARY DRIVERS OF GOLD" in prompt
        assert "фон, не из новостей" in prompt
        assert "не дублируй" in prompt.lower()
        assert "базисных пунктах" in prompt
        assert "never write it into prose" in prompt
        assert "ПОЛЯРНОСТЬ ПО ЧИСТОМУ ЭФФЕКТУ" in prompt
        assert "Один рыночный факт" in prompt
        assert "cross_asset" in payload
        return json.dumps({"main_reasons":["a","b","c"],"positive_factors":["Рост"],"negative_factors":[],
            "general_analysis":"Золото выросло на 2%.","sentiment":"BULLISH","sentiment_vs_technical":"ALIGNED",
            "factors":[{"text":"Рост на 2%", "news_ids":[7],"horizon":"trend_confirmation",
                        "polarity":"positive","reaction_type":"inverse"}]})
    monkeypatch.setattr(ai_analyzer,"_call_completion",completion)
    report = ai_analyzer.synthesize_news_period_report(news,
        technical={"status":"ok","change_pct":2},cross_asset={"DXY":{"status":"ok","change":-1}})
    assert report["numeric_validation"] == "passed"
    assert report["factors"][0]["score"] == 17.5
    assert report["factors"][0]["reaction_type"] == "amplified"  # observed, not the AI's inverse


def test_synthesize_strips_news_id_leak_from_ai_reply(monkeypatch):
    news = [{"news_id": 7, "title": "Gold", "source": "Commerzbank", "severity": "HIGH"}]
    reply = {"main_reasons": ["a", "b", "c"], "positive_factors": [],
             "negative_factors": ["Доллар укрепился, об этом говорится в статье (news_id 7) напрямую."],
             "general_analysis": "Фон нейтральный (news_id 7).", "sentiment": "BEARISH"}
    monkeypatch.setattr(ai_analyzer, "_call_completion", Mock(return_value=json.dumps(reply)))
    report = ai_analyzer.synthesize_news_period_report(news)
    assert "news_id" not in report["negative_factors"][0]
    assert "Commerzbank" in report["negative_factors"][0]
    assert "news_id" not in report["general_analysis"]


def test_pipeline_backfills_only_selected_critical_from_old_cache(db_session, monkeypatch):
    for i,severity in enumerate(["CRITICAL", "HIGH", "MEDIUM"]):
        n = News(title=f"Headline {i}",link=f"https://example.com/{i}",
                 published_at=datetime.now(timezone.utc).replace(tzinfo=None)-timedelta(hours=3))
        db_session.add(n)
        db_session.flush()
        db_session.add(GoldNewsCache(news_id=n.id,relevant_to_gold=True,severity=severity,translated_title="Новость"))
    db_session.commit()
    async def no_feeds(db): return []
    monkeypatch.setattr(async_helpers,"async_fetch_all_feeds",no_feeds)
    monkeypatch.setattr(async_helpers.settings,"NEWS_FULLTEXT_ENABLED",False)
    full_classification = Mock(side_effect=AssertionError("Old cache must not be reclassified"))
    direction = Mock(return_value="DOWN")
    monkeypatch.setattr(async_helpers,"classify_gold_news_item",full_classification)
    monkeypatch.setattr(async_helpers,"classify_gold_news_direction",direction)
    first = asyncio.run(async_helpers.async_generate_news_period_report(db_session,120))
    second = asyncio.run(async_helpers.async_generate_news_period_report(db_session,120))
    assert first["selected_count"] == second["selected_count"] == 1
    direction.assert_called_once_with("Headline 0")
    full_classification.assert_not_called()
    db_session.expire_all()
    assert [n.expected_direction for n in db_session.query(GoldNewsCache).order_by(GoldNewsCache.news_id)] == ["DOWN",None,None]


@pytest.mark.parametrize("link,tier", [("https://www.federalreserve.gov/a","tier1"),
    ("https://reuters.com/a","tier2"), ("https://reuters.com.evil.test/a","tier3"),
    ("https://www.fxstreet.com/a","tier3"), ("https://home.treasury.gov/a","tier1")])
def test_publisher_tiers(link,tier):
    assert source_tier(link) == tier


def test_full_pipeline_without_ai_or_yahoo_never_uses_twelve_data(db_session, monkeypatch):
    n = News(title="Gold headline", link="https://reuters.com/a", published_at=datetime.now(timezone.utc).replace(tzinfo=None)-timedelta(hours=2))
    db_session.add(n)
    db_session.flush()
    db_session.add(GoldNewsCache(news_id=n.id, relevant_to_gold=True, severity="HIGH", translated_title="Новость золота", expected_direction="UP"))
    db_session.commit()
    async def no_feeds(db): return []
    monkeypatch.setattr(async_helpers,"async_fetch_all_feeds",no_feeds)
    monkeypatch.setattr(async_helpers.settings,"NEWS_FULLTEXT_ENABLED",False)
    monkeypatch.setattr(market.yf,"download",Mock(side_effect=RuntimeError("offline")))
    td = Mock(side_effect=AssertionError("Twelve Data forbidden"))
    monkeypatch.setattr("app.twelvedata_data.get_twelvedata_ohlc",td)
    monkeypatch.setattr("app.market_overview.get_twelvedata_ohlc",td)
    result = asyncio.run(async_helpers.async_generate_news_period_report(db_session,24))
    assert not result["empty"]
    assert result["report"]["sentiment"] == "NEUTRAL"
    assert result["report"]["technical_period"]["status"] == "unavailable"
    assert result["selected_news"][0]["market_reaction"]["status"] == "unavailable"
    td.assert_not_called()
    from app.api.schemas import NewsPeriodResponse
    assert NewsPeriodResponse.model_validate(result).model_dump()["selected_news"][0]["expected_direction"] == "UP"
    from app.bot.formatters import format_news_period_report_parts
    parts = format_news_period_report_parts(result["report"],"24ч",1,selected=result["selected_news"])
    assert all(len(p) <= 4000 for p in parts)
    assert "Реакция: нет данных" in "".join(parts)
