"""CFTC parsing, persistence and scheduling; no external requests."""
from contextlib import contextmanager
from datetime import date, datetime
from unittest.mock import Mock

import pytest
import requests
from sqlalchemy.exc import IntegrityError

from app import cot_service as cot
from app.models import COTReport


def source_row(day="2026-09-15", long=300000):
    return {
        "cftc_contract_market_code": "088691",
        "report_date_as_yyyy_mm_dd": day + "T00:00:00.000",
        "noncomm_positions_long_all": str(long),
        "noncomm_positions_short_all": "50000",
        "noncomm_postions_spread_all": "40000",
        "comm_positions_long_all": "100000",
        "comm_positions_short_all": "350000",
        "open_interest_all": "600000",
    }


@pytest.fixture()
def http(monkeypatch):
    get = Mock()
    get.return_value.json.return_value = [source_row(), source_row("2026-09-08", 280000)]
    monkeypatch.setattr(cot.requests, "get", get)
    return get


def test_latest_parses_delta_and_inserts_only_latest(db_session, http):
    report = cot.fetch_latest_cot(db_session)
    assert report.report_date == date(2026, 9, 15)
    assert report.non_commercial_spreading == 40000
    assert report.net_position_non_commercial == 250000
    assert report.net_position_commercial == -250000
    assert report.change_net_position == 20000
    assert report.created_at is not None
    assert db_session.query(COTReport).count() == 1
    kwargs = http.call_args.kwargs
    assert kwargs["params"]["$where"] == "cftc_contract_market_code = '088691'"
    assert kwargs["params"]["$order"] == "report_date_as_yyyy_mm_dd DESC"
    assert kwargs["params"]["$limit"] == 2
    assert kwargs["timeout"] == 10


def test_repeated_sync_does_not_duplicate_or_overwrite(db_session, http):
    cot.fetch_latest_cot(db_session)
    http.return_value.json.return_value = [source_row(long=900000)]
    report = cot.fetch_latest_cot(db_session)
    assert report.non_commercial_long == 300000
    assert db_session.query(COTReport).count() == 1


def test_backfill_sorted_limited_and_oldest_delta_seeded(db_session, http):
    http.return_value.json.return_value = [
        source_row(), source_row("2026-09-01", 310000), source_row("2026-09-08", 280000),
    ]
    assert cot.backfill_cot_history(2, db_session) == 2
    reports = cot.get_cot_history(db_session, 2)
    assert [r.report_date for r in reports] == [date(2026, 9, 8), date(2026, 9, 15)]
    assert [r.change_net_position for r in reports] == [-30000, 20000]
    assert http.call_args.kwargs["params"]["$limit"] == 3
    assert cot.backfill_cot_history(2, db_session) == 0


@pytest.mark.parametrize("payload", [[], {}, [{"cftc_contract_market_code": "123456"}],
    [source_row(long=-1)], [dict(source_row(), open_interest_all=None)],
    [dict(source_row(), report_date_as_yyyy_mm_dd="invalid")]])
def test_invalid_data_does_not_insert(db_session, http, payload):
    http.return_value.json.return_value = payload
    assert cot.fetch_latest_cot(db_session) is None
    assert db_session.query(COTReport).count() == 0


@pytest.mark.parametrize("error", [requests.Timeout(), requests.ConnectionError(),
    requests.HTTPError(response=Mock(status_code=429)), requests.HTTPError(response=Mock(status_code=500)),
    ValueError("invalid JSON")])
def test_failure_keeps_stored_report(db_session, http, error):
    previous = cot.fetch_latest_cot(db_session)
    http.return_value.json.side_effect = error
    assert cot.fetch_latest_cot(db_session).id == previous.id
    assert cot.backfill_cot_history(db=db_session) == 0


def test_network_failure_without_cache(db_session, http):
    http.side_effect = requests.Timeout()
    assert cot.fetch_latest_cot(db_session) is None


def test_missing_previous_week_is_not_zero_or_multiweek_delta(db_session, http):
    http.return_value.json.return_value = [source_row(), source_row("2026-09-01")]
    assert cot.fetch_latest_cot(db_session).change_net_position is None


def test_model_computed_fields_and_unique_date(db_session, http):
    report = cot.fetch_latest_cot(db_session)
    report.non_commercial_long = 320000
    db_session.flush()
    assert report.net_position_non_commercial == 270000
    assert db_session.query(COTReport.net_position_non_commercial).scalar() == 270000
    duplicate = {column.name: getattr(report, column.name) for column in COTReport.__table__.columns
                 if column.name not in ("id", "created_at")}
    with pytest.raises(IntegrityError):
        with db_session.begin_nested():
            db_session.add(COTReport(**duplicate))
            db_session.flush()


@pytest.mark.parametrize("now, expected", [
    ("2026-09-18T19:29:00+00:00", "2026-09-08"),
    ("2026-09-18T19:30:00+00:00", "2026-09-15"),
    ("2026-01-09T20:29:00+00:00", "2025-12-30"),
    ("2026-01-09T20:30:00+00:00", "2026-01-06"),
    ("2026-09-21T18:00:00+00:00", "2026-09-15"),
])
def test_release_boundary_est_edt_and_holiday_retry(now, expected):
    assert cot.expected_report_date(datetime.fromisoformat(now)) == date.fromisoformat(expected)


def test_job_bootstrap_retry_and_stop_when_current(db_session, http, monkeypatch):
    @contextmanager
    def session():
        yield db_session
    monkeypatch.setattr(cot, "db_session", session)
    monkeypatch.setattr(cot, "expected_report_date", lambda: date(2026, 9, 15))
    http.return_value.json.return_value = [source_row("2026-09-08", 280000)]
    cot.sync_cot_job()  # bootstrap
    assert http.call_args.kwargs["params"]["$limit"] == 53
    cot.sync_cot_job()  # delayed release, retry latest only
    assert http.call_args.kwargs["params"]["$limit"] == 2
    http.return_value.json.return_value = [source_row(), source_row("2026-09-08", 280000)]
    cot.sync_cot_job()
    http.reset_mock()
    cot.sync_cot_job()
    http.assert_not_called()


@pytest.mark.parametrize("weeks", [0, -1, 261])
def test_backfill_bounds(weeks, db_session, http):
    with pytest.raises(ValueError):
        cot.backfill_cot_history(weeks, db_session)
    http.assert_not_called()


def test_latest_cot_summary_hidden_when_report_older_than_10_days(db_session, http):
    cot.fetch_latest_cot(db_session)  # report_date = 2026-09-15
    fresh_now = datetime.fromisoformat("2026-09-23T12:00:00")   # 8 days later
    stale_now = datetime.fromisoformat("2026-09-26T12:00:00")   # 11 days later
    assert cot.latest_cot_summary(db_session, now=fresh_now) is not None
    assert cot.latest_cot_summary(db_session, now=stale_now) is None


def test_latest_cot_summary_direction_and_missing_report(db_session, http):
    assert cot.latest_cot_summary(db_session) is None  # no report at all yet
    cot.fetch_latest_cot(db_session)
    now = datetime.fromisoformat("2026-09-16T12:00:00")
    summary = cot.latest_cot_summary(db_session, now=now)
    assert summary["direction"] == "accumulating_longs"  # net position rose week over week
    assert summary["change_net_position"] > 0


def test_format_cot_line_ru_reflects_direction():
    accumulating = {"report_date": "2026-09-15", "net_position": 250000,
                     "change_net_position": 20000, "direction": "accumulating_longs"}
    reducing = {"report_date": "2026-09-15", "net_position": 100000,
                "change_net_position": -12000, "direction": "reducing_longs"}
    assert cot.format_cot_line_ru(None) is None
    assert "нарастили лонги" in cot.format_cot_line_ru(accumulating)
    assert "ждут роста" in cot.format_cot_line_ru(accumulating)
    assert "сократили лонги" in cot.format_cot_line_ru(reducing)
    assert "осторожность" in cot.format_cot_line_ru(reducing)
