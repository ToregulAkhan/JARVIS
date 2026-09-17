from datetime import date, timedelta

import pytest

from app.cot_service import calculate_cot_index, get_cot_index
from app.models import COTReport


def reports(values):
    return [COTReport(report_date=date(2020, 1, 7) + timedelta(weeks=i),
        non_commercial_long=value, non_commercial_short=0,
        commercial_long=0, commercial_short=value) for i, value in enumerate(values)]


@pytest.mark.parametrize("values,lookback,expected", [
    ([0, 100, 75], 3, 75),
    ([-100, -20, -60], 3, 50),
    ([-100, 100, 0], 3, 50),
    ([0, 100, 100], 3, 100),
    ([100, 0, 0], 3, 0),
    ([12, 12, 12], 3, 50),
    ([42], 1, 50),
    ([42], 26, None),
    ([], 26, None),
    ([1000, 0, 100, 25], 3, 25),
])
def test_calculate_cot_index(values, lookback, expected):
    items = reports(values)
    result = calculate_cot_index(items, lookback, "non_commercial")
    if expected is None:
        assert result is None
    else:
        assert result == pytest.approx(expected)
        assert calculate_cot_index(items, lookback, "commercial") == pytest.approx(100 - expected)


def test_unsorted_input_is_not_mutated():
    items = list(reversed(reports([0, 100, 75])))
    original = items[:]
    assert calculate_cot_index(items, 3, "non_commercial") == 75
    assert items == original


def test_partial_and_full_windows():
    items = reports(list(range(52)))
    partial = get_cot_index(items, 156)
    assert partial == {
        "requested_weeks": 156, "actual_weeks_used": 52,
        "cot_index_non_commercial": None, "cot_index_commercial": None,
        "cot_index_non_commercial_available": 100,
        "cot_index_commercial_available": 0,
    }
    full = get_cot_index(items, 26)
    assert full["actual_weeks_used"] == 26
    assert full["cot_index_non_commercial"] == full["cot_index_non_commercial_available"] == 100


@pytest.mark.parametrize("lookback,field", [(0, "commercial"), (-1, "commercial"), (26, "unknown")])
def test_invalid_arguments(lookback, field):
    with pytest.raises(ValueError):
        calculate_cot_index(reports([1]), lookback, field)
