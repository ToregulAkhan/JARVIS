"""«🎯 Все ждут», section 2: one direction from the signals — always a guess
when at least one signal points somewhere."""
from __future__ import annotations

from app.calendar_outlook import decide_direction


def _s(kind, gold, weight):
    return {"kind": kind, "gold": gold, "weight": weight}


def test_sum_of_weights_decides():
    signals = [_s("forecast", "up", 1), _s("last_surprise", "down", 1), _s("news", "down", 2)]
    assert decide_direction(signals, "higher_bad") == "down"


def test_zero_sum_goes_to_the_heaviest_signal():
    signals = [_s("forecast", "up", 1), _s("last_surprise", "up", 1), _s("related", "down", 2)]
    assert decide_direction(signals, "higher_bad") == "down"


def test_zero_sum_between_equal_heavy_signals_goes_to_news():
    signals = [_s("related", "up", 2), _s("news", "down", 2)]
    assert decide_direction(signals, "higher_bad") == "down"


def test_zero_sum_between_forecast_and_last_surprise_goes_to_forecast():
    assert decide_direction([_s("forecast", "up", 1), _s("last_surprise", "down", 1)], "higher_bad") == "up"


def test_only_neutral_forecast_means_no_surprise():
    assert decide_direction([_s("forecast", None, 1)], "higher_bad") == "flat"
    assert decide_direction([_s("forecast", None, 1), _s("news", None, 2)], "higher_bad") == "flat"


def test_no_signals_is_unknown():
    assert decide_direction([], "higher_bad") == "unknown"
    # Only "мнения расходятся": nothing says the forecast is flat either.
    assert decide_direction([_s("news", None, 2)], "higher_bad") == "unknown"


def test_tone_event_without_preview_is_decided_by_tone():
    assert decide_direction([], "tone_dependent") == "tone"
    assert decide_direction([_s("news", None, 2)], "tone_dependent") == "tone"
    assert decide_direction([_s("news", "up", 2)], "tone_dependent") == "up"
