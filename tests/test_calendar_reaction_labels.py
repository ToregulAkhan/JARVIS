"""Calendar reaction label: direction vs expectation, per-window strength,
and "откатилось" when the move faded. No "уже в цене" (unproven claim)."""
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

import app.market_analysis as ma
from app import news_market_context as nmc

ROOT = Path(__file__).resolve().parents[1]


def _windows(*pairs):
    return [{"hours": h, "change_pct": c} for h, c in pairs]


@pytest.mark.parametrize("name,windows,label", [
    ("ISM", _windows((0.25, -0.22), (1, -0.22), (4, -0.29)), "совпало, слабо"),
    ("JOLTS", _windows((0.25, -0.18), (1, -0.20), (4, -0.41)), "совпало, слабо"),
    ("NFP", _windows((0.25, -0.42), (1, -0.71), (4, -0.05)), "откатилось"),
    ("strong", _windows((0.25, -0.30), (1, -0.40), (4, -0.60)), "совпало"),
    ("against", _windows((0.25, 0.20), (1, 0.30), (4, 0.60)), "против ожидания"),
    ("against weak", _windows((0.25, 0.05), (1, 0.10), (4, 0.20)), "против ожидания, слабо"),
    ("flat", _windows((1, 0.0)), "нейтрально"),
])
def test_calendar_reaction_label(name, windows, label):
    kind = nmc.calendar_reaction_type(windows, "DOWN")
    assert nmc.CALENDAR_REACTION_LABELS[kind] == label, name


def test_calendar_reaction_without_direction():
    assert nmc.calendar_reaction_type(_windows((1, 0.5)), "NEUTRAL") == "neutral"
    assert nmc.calendar_reaction_type(_windows((1, 0.5)), None) == "unknown"


def test_calendar_labels_drop_priced_in_claim():
    assert not any("уже в цене" in v for v in nmc.CALENDAR_REACTION_LABELS.values())


def test_reaction_for_event_uses_calendar_label():
    event = datetime(2026, 11, 4, 15, 0, tzinfo=timezone.utc)
    idx = pd.date_range(event - timedelta(hours=2), periods=40, freq="15min", tz="UTC")
    close = np.where(idx < event, 2000.0, 2000.0 - 4.4)  # -0.22% right after, then flat
    frame = pd.DataFrame({"Open": close, "High": close + .1, "Low": close - .1, "Close": close}, index=idx)
    reaction = ma._reaction_for_event(event, "DOWN", frame, None, event + timedelta(hours=6))
    assert reaction["reaction_type"] == "matched_weak"
    line = ma._format_calendar_reaction_line(reaction, verdict_emoji="🟢")
    assert line.endswith("· совпало, слабо")


def test_news_period_report_labels_unchanged():
    # The News period report keeps its own rule and tests.
    assert nmc.reaction_type(0.3, "UP") == "dampened"
    assert nmc.reaction_type(0.8, "UP") == "consistent"


def _js_object(path, var_name):
    src = (ROOT / path).read_text(encoding="utf-8")
    m = re.search(var_name + r"\s*=\s*\{(.*?)\};", src, re.S)
    assert m, f"{var_name} not found in {path}"
    return dict(re.findall(r'(\w+)\s*:\s*"([^"]*)"', m.group(1)))


def test_js_calendar_labels_match_python():
    assert _js_object("app/static/js/screens/analysis.js", "CALENDAR_REACTION_LABELS_RU") == nmc.CALENDAR_REACTION_LABELS


def test_js_news_labels_match_python():
    assert _js_object("app/static/js/screens/news.js", "reactionLabels") == nmc.REACTION_LABELS
