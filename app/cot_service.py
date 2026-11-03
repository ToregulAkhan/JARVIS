"""CFTC Legacy futures-only gold reports, independent of AI and MT5 sync.

Source: https://publicreporting.cftc.gov/d/6dca-aqww
Dates are positions as of Tuesday, not the Friday publication date.
"""
import logging
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo
from typing import Literal

import requests
from sqlalchemy.exc import IntegrityError

from app.models import COTReport, db_session

logger = logging.getLogger(__name__)
COT_URL = "https://publicreporting.cftc.gov/resource/6dca-aqww.json"
MARKET_CODE = "088691"
REQUEST_TIMEOUT = 10
MAX_WEEKS = 260
COT_INDEX_PERIODS = (26, 156)
FIELD_MAP = {
    "non_commercial_long": "noncomm_positions_long_all",
    "non_commercial_short": "noncomm_positions_short_all",
    # The misspelling 'postions' belongs to the source API.
    "non_commercial_spreading": "noncomm_postions_spread_all",
    "commercial_long": "comm_positions_long_all",
    "commercial_short": "comm_positions_short_all",
    "open_interest": "open_interest_all",
}


def _fetch_reports(limit):
    try:
        response = requests.get(COT_URL, params={
            "$where": "cftc_contract_market_code = '088691'",
            "$order": "report_date_as_yyyy_mm_dd DESC",
            "$limit": limit,
        }, timeout=REQUEST_TIMEOUT)
        response.raise_for_status()
        payload = response.json()
        if not isinstance(payload, list):
            raise ValueError("CFTC response must be a list")
        reports = {}
        for row in payload:
            if row.get("cftc_contract_market_code") != MARKET_CODE:
                raise ValueError("Unexpected CFTC market code")
            report = {"report_date": date.fromisoformat(row["report_date_as_yyyy_mm_dd"][:10])}
            for field, source in FIELD_MAP.items():
                report[field] = int(row[source])
                if report[field] < 0:
                    raise ValueError("Negative CFTC position count")
            reports[report["report_date"]] = report
        ordered = sorted(reports.values(), key=lambda r: r["report_date"])
        for report in ordered:
            previous = reports.get(report["report_date"] - timedelta(days=7))
            report["change_net_position"] = (
                report["non_commercial_long"] - report["non_commercial_short"]
                - previous["non_commercial_long"] + previous["non_commercial_short"]
                if previous else None
            )
        return ordered
    except requests.HTTPError as exc:
        status = getattr(exc.response, "status_code", None)
        logger.warning("CFTC HTTP %s; keeping stored reports for retry", status)
    except (requests.RequestException, ValueError, KeyError, TypeError, AttributeError):
        logger.warning("Could not load CFTC reports; keeping stored data", exc_info=True)
    return []


def _store_reports(db, reports):
    """Insert only unseen dates; unique constraint also protects concurrent workers."""
    inserted = 0
    for report in reports:
        if db.query(COTReport.id).filter_by(report_date=report["report_date"]).first():
            continue
        try:
            with db.begin_nested():
                db.add(COTReport(**report))
                db.flush()
            inserted += 1
        except IntegrityError:
            if not db.query(COTReport.id).filter_by(report_date=report["report_date"]).first():
                raise
    db.commit()
    return inserted


def get_cot_history(db, weeks=52):
    """Latest N weekly observations in chronological order (also during outages)."""
    return list(reversed(db.query(COTReport).order_by(COTReport.report_date.desc()).limit(weeks).all()))


def get_latest_cot(db):
    return db.query(COTReport).order_by(COTReport.report_date.desc()).first()


def calculate_cot_index(
    reports: list[COTReport], lookback_weeks: int,
    field: Literal["non_commercial", "commercial"],
) -> float | None:
    """Min-max index of the newest net position, including it in the window.

    Input order is irrelevant. Insufficient history returns None; callers can
    explicitly request the available window to obtain a labelled fallback.
    This is range normalization, not a statistical percentile rank.
    """
    if lookback_weeks < 1:
        raise ValueError("lookback_weeks must be positive")
    if field not in ("non_commercial", "commercial"):
        raise ValueError("Unknown COT index field")
    if len(reports) < lookback_weeks:
        return None
    window = sorted(reports, key=lambda report: report.report_date)[-lookback_weeks:]
    values = [getattr(report, "net_position_" + field) for report in window]
    low, high = min(values), max(values)
    return 50.0 if low == high else (values[-1] - low) / (high - low) * 100.0


def get_cot_index(reports: list[COTReport], lookback_weeks: int) -> dict:
    """Return full-window and available-history indices for a nonempty window."""
    if lookback_weeks not in COT_INDEX_PERIODS:
        raise ValueError("COT index supports 26 or 156 weeks")
    actual = min(len(reports), lookback_weeks)
    if not actual:
        raise ValueError("At least one report is required")
    result = {"requested_weeks": lookback_weeks, "actual_weeks_used": actual}
    for field in ("non_commercial", "commercial"):
        result["cot_index_" + field] = calculate_cot_index(reports, lookback_weeks, field)
        result["cot_index_" + field + "_available"] = calculate_cot_index(reports, actual, field)
    return result


def fetch_latest_cot(db=None):
    """Fetch two observations for the delta, persist ONLY the newest report.

    Network/rate-limit failures serve the last stored report, as the calendar
    serves its stale cache. The background job retries without blocking sleeps.
    """
    if db is None:
        with db_session() as session:
            return fetch_latest_cot(session)
    reports = _fetch_reports(2)
    if reports:
        _store_reports(db, reports[-1:])
    return get_latest_cot(db)


def backfill_cot_history(weeks=52, db=None):
    """Explicit history import; one extra source row seeds the oldest delta."""
    if not 1 <= weeks <= MAX_WEEKS:
        raise ValueError(f"weeks must be between 1 and {MAX_WEEKS}")
    if db is None:
        with db_session() as session:
            return backfill_cot_history(weeks, session)
    reports = _fetch_reports(weeks + 1)
    return _store_reports(db, reports[-weeks:]) if reports else 0


def expected_report_date(now=None):
    """Most recent scheduled release; ET timezone handles both EST and EDT."""
    local = (now or datetime.now(ZoneInfo("America/New_York"))).astimezone(ZoneInfo("America/New_York"))
    friday = local.date() - timedelta(days=(local.weekday() - 4) % 7)
    if local.weekday() == 4 and (local.hour, local.minute) < (15, 30):
        friday -= timedelta(days=7)
    return friday - timedelta(days=3)


COT_STALE_AFTER_DAYS = 10


def latest_cot_summary(db, now=None) -> dict | None:
    """One-line-ready COT summary for the Market Analysis calendar/sentiment
    block. Returns None when there's no report yet, or the latest report is
    older than COT_STALE_AFTER_DAYS (stale data is worse than no data)."""
    report = get_latest_cot(db)
    if report is None:
        return None
    today = (now or datetime.now(ZoneInfo("America/New_York"))).date()
    if (today - report.report_date).days > COT_STALE_AFTER_DAYS:
        return None
    change = report.change_net_position
    if change is None:
        direction = "unknown"
    elif change > 0:
        direction = "accumulating_longs"
    elif change < 0:
        direction = "reducing_longs"
    else:
        direction = "flat"
    # Separate long/short deltas vs the report one week earlier, when stored:
    # the net position also falls when shorts grow, so the text must say which.
    previous = db.query(COTReport).filter_by(report_date=report.report_date - timedelta(days=7)).first()
    change_long = change_short = None
    if previous is not None:
        change_long = report.non_commercial_long - previous.non_commercial_long
        change_short = report.non_commercial_short - previous.non_commercial_short
    return {
        "report_date": report.report_date.isoformat(),
        "net_position": report.net_position_non_commercial,
        "change_net_position": change,
        "change_long": change_long,
        "change_short": change_short,
        "direction": direction,
    }


_COT_DIRECTION_RU = {
    "accumulating_longs": "наращивают лонги → ждут роста",
    "reducing_longs": "сокращают лонги → осторожность",
    "flat": "позиция почти не изменилась",
    "unknown": "динамика недоступна",
}


def _group_ru(value: int) -> str:
    return f"{abs(value):,}".replace(",", " ")


def _signed_ru(value: int) -> str:
    return ("+" if value > 0 else "-" if value < 0 else "") + _group_ru(value)


def _long_short_what_ru(change: int, change_long: int, change_short: int) -> str:
    """What moved the net position: longs, shorts or both (facts, not the net sign)."""
    if change < 0:
        parts = (["сократили лонги"] if change_long < 0 else []) + (["нарастили шорты"] if change_short > 0 else [])
    else:
        parts = (["нарастили лонги"] if change_long > 0 else []) + (["сократили шорты"] if change_short < 0 else [])
    return " и ".join(parts) if parts else "изменили позиции"


def format_cot_line_ru(summary: dict | None) -> str | None:
    """Russian one-liner for Telegram/web, or None if there's nothing to show.

    The verb never claims "longs were cut/added" from the net sign alone: with
    separate long/short deltas it names what moved; without them it only says
    the net position fell/rose. The conclusion still follows the net direction.
    Mirrored by cotLineJs in app/static/js/screens/analysis.js.
    """
    if summary is None:
        return None
    report_date = datetime.fromisoformat(summary["report_date"]).strftime("%d.%m")
    direction = summary["direction"]
    direction_text = _COT_DIRECTION_RU.get(direction, _COT_DIRECTION_RU["unknown"])
    conclusion = direction_text.split("→")[-1].strip()
    change = summary.get("change_net_position")
    change_long, change_short = summary.get("change_long"), summary.get("change_short")
    if direction == "flat":
        return f"🏦 COT: чистая позиция крупных спекулянтов не изменилась (отчёт {report_date})"
    if direction == "unknown" or not change:
        return f"🏦 COT: изменение позиции крупных спекулянтов неизвестно (отчёт {report_date}) → {conclusion}"
    if change_long is not None and change_short is not None:
        what = _long_short_what_ru(change, change_long, change_short)
        body = (f"крупные спекулянты {what}: лонги {_signed_ru(change_long)}, шорты {_signed_ru(change_short)}, "
                f"нетто {_signed_ru(change)}")
    else:
        body = (f"чистая позиция крупных спекулянтов {'снизилась' if change < 0 else 'выросла'} "
                f"на {_group_ru(change)}")
    return f"🏦 COT: {body} (отчёт {report_date}) → {conclusion}"


def sync_cot_job():
    """Bootstrap once; poll missing releases every 15m, including holiday delays."""
    try:
        with db_session() as db:
            latest = get_latest_cot(db)
            if latest is None:
                backfill_cot_history(db=db)
            elif latest.report_date < expected_report_date():
                fetch_latest_cot(db)
    except Exception:
        logger.exception("COT sync failed; next scheduled run will retry")
