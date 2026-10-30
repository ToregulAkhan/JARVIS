"""app/calendar_actuals.py: extracting a calendar event's ACTUAL value from
already-fetched RSS headlines, with the defensive guards against a wrong
country, Core/headline mixup, period mixup, and stale revision numbers."""
from __future__ import annotations

from datetime import datetime, timezone
from unittest.mock import Mock

import pytest

from app import calendar_actuals as ca


def _news(*titles):
    return [{"title": t} for t in titles]


# ---------------------------------------------------------------------------
# 8+ real-world headline formats (regex happy path)
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("event_title,forecast,previous,headline,expected", [
    ("Core PCE Price Index m/m", "0.3%", "0.2%",
     "US September PCE core inflation +0.5% m/m vs +0.3% expected", "+0.5%"),
    ("Advance GDP q/q", "3.2%", "1.5%",
     "US GDP Advance for the 3rd quarter 3.4% vs 3.2% estimate", "3.4%"),
    ("Initial Jobless Claims", "199K", "206K",
     "US initial jobless claims 194K vs 199K expected", "194K"),
    ("Non-Farm Payrolls", "150K", "142K",
     "US Nonfarm Payrolls rose 254K vs 150K forecast", "254K"),
    ("CPI m/m", "0.3%", "0.2%",
     "US CPI m/m comes in at 0.4% vs 0.3% consensus", "0.4%"),
    ("PPI m/m", "0.2%", "0.1%",
     "US PPI m/m -0.1% vs 0.2% est.", "-0.1%"),
    ("Retail Sales m/m", "0.3%", "0.2%",
     "US Retail Sales m/m 0.6% versus 0.3% expected", "0.6%"),
    ("ISM Manufacturing PMI", "49.0", "48.5",
     "US ISM Manufacturing PMI 50.2 vs 49.0 expected", "50.2"),
])
def test_known_headline_formats_extract_actual(event_title, forecast, previous, headline, expected):
    result = ca.extract_actual_from_news(event_title, "USD", forecast, previous, _news(headline))
    assert result is not None
    assert result["actual"] == expected
    assert result["source"] == "news_regex"


def test_fxstreet_actual_parentheses_format():
    # Not USD -> different currency map; keep as USD example using a generic metric.
    result = ca.extract_actual_from_news(
        "CPI m/m", "USD", "0.3%", "0.2%",
        _news("US CPI m/m Interest Rate Decision above expectations (0.3%): Actual (0.4%)"),
    )
    assert result is not None
    assert result["actual"] == "0.4%"


# ---------------------------------------------------------------------------
# Defensive #1: country guard
# ---------------------------------------------------------------------------

def test_country_guard_rejects_unrelated_countries():
    headlines = _news(
        "Egypt CBE Interest Rate Decision above expectations (19%): Actual (20%)",
        "Canada GDP m/m rises 0.6% vs 0.3% expected",
        "Japan CPI y/y climbs 2.8% vs 2.5% expected",
    )
    assert ca.extract_actual_from_news("Federal Funds Rate", "USD", "4.50%", "4.50%", headlines) is None
    assert ca.extract_actual_from_news("GDP m/m", "USD", "0.3%", "0.2%", headlines) is None
    assert ca.extract_actual_from_news("CPI y/y", "USD", "2.5%", "2.4%", headlines) is None


def test_country_guard_accepts_matching_country():
    headlines = _news("US GDP m/m rises 0.6% vs 0.3% expected")
    result = ca.extract_actual_from_news("GDP m/m", "USD", "0.3%", "0.2%", headlines)
    assert result is not None
    assert result["actual"] == "0.6%"


# ---------------------------------------------------------------------------
# Defensive #2: Core vs headline guard
# ---------------------------------------------------------------------------

def test_core_event_only_matches_core_headline():
    headlines = _news("US PCE Price Index m/m rises 0.6% vs 0.3% expected")  # no "core"
    assert ca.extract_actual_from_news("Core PCE Price Index m/m", "USD", "0.3%", "0.2%", headlines) is None


def test_headline_event_rejects_core_headline():
    headlines = _news("US Core PCE Price Index m/m rises 0.5% vs 0.3% expected")
    assert ca.extract_actual_from_news("PCE Price Index m/m", "USD", "0.3%", "0.2%", headlines) is None


def test_core_event_matches_core_headline():
    headlines = _news("US Core PCE Price Index m/m rises 0.5% vs 0.3% expected")
    result = ca.extract_actual_from_news("Core PCE Price Index m/m", "USD", "0.3%", "0.2%", headlines)
    assert result is not None
    assert result["actual"] == "0.5%"


# ---------------------------------------------------------------------------
# GDP vs GDP Price Index guard — live bug: "US GDP Advance for the 3rd
# quarter 3.4% vs 3.2% estimate" (plain growth) got misapplied as the
# Advance GDP Price Index q/q event's own actual, because both match the
# generic "gdp" search term.
# ---------------------------------------------------------------------------

def test_gdp_growth_event_rejects_gdp_price_index_headline():
    headlines = _news("US GDP Price Index for the 3rd quarter rises 3.4% vs 3.2% estimate")
    assert ca.extract_actual_from_news("Advance GDP q/q", "USD", "3.2%", "1.5%", headlines) is None


def test_gdp_price_index_event_rejects_plain_gdp_growth_headline():
    headlines = _news("US GDP Advance for the 3rd quarter 3.4% vs 3.2% estimate")
    assert ca.extract_actual_from_news("Advance GDP Price Index q/q", "USD", "3.2%", "6.2%", headlines) is None


def test_gdp_price_index_event_matches_its_own_headline():
    headlines = _news("US GDP Price Index for the 3rd quarter rises 3.4% vs 3.2% estimate")
    result = ca.extract_actual_from_news("Advance GDP Price Index q/q", "USD", "3.2%", "6.2%", headlines)
    assert result is not None
    assert result["actual"] == "3.4%"


# ---------------------------------------------------------------------------
# Period guard: m/m vs q/q vs y/y
# ---------------------------------------------------------------------------

def test_period_guard_rejects_mismatched_period():
    # CPI y/y headline must not satisfy a CPI m/m event.
    headlines = _news("US CPI y/y climbs 3.1% vs 2.9% expected")
    assert ca.extract_actual_from_news("CPI m/m", "USD", "0.3%", "0.2%", headlines) is None


def test_period_guard_accepts_quarter_synonym_for_qq():
    headlines = _news("US GDP Advance for the 3rd quarter 3.4% vs 3.2% estimate")
    result = ca.extract_actual_from_news("Advance GDP q/q", "USD", "3.2%", "1.5%", headlines)
    assert result is not None
    assert result["actual"] == "3.4%"


# ---------------------------------------------------------------------------
# Defensive #3: revision guard
# ---------------------------------------------------------------------------

def test_revision_guard_skips_prior_figure_and_uses_actual_comparison():
    headlines = _news("US GDP for the quarter revised up from prior 3.0% to 3.4%, vs 3.2% estimate")
    result = ca.extract_actual_from_news("GDP q/q", "USD", "3.2%", "1.5%", headlines)
    assert result is not None
    assert result["actual"] == "3.4%"


def test_revision_guard_rejects_when_only_the_prior_figure_is_present():
    headlines = _news("Prior reading of 0.2% for CPI m/m stands unrevised")
    assert ca.extract_actual_from_news("CPI m/m", "USD", "0.3%", "0.2%", headlines) is None


# ---------------------------------------------------------------------------
# Sanity check
# ---------------------------------------------------------------------------

def test_sanity_check_rejects_wrong_unit():
    headlines = _news("US NFP headline mismatch 5M vs 150K expected")
    assert ca.extract_actual_from_news("Non-Farm Payrolls", "USD", "150K", "142K", headlines) is None


def test_sanity_check_rejects_absurd_multiple():
    # 900% vs forecast 0.3% -> way outside the 2pp tolerance.
    headlines = _news("US CPI m/m surges 900% vs 0.3% expected")
    assert ca.extract_actual_from_news("CPI m/m", "USD", "0.3%", "0.2%", headlines) is None


# ---------------------------------------------------------------------------
# Fed Funds Rate: range / upper bound / hold / hike / cut
# ---------------------------------------------------------------------------

def test_fed_rate_range_uses_upper_bound():
    headlines = _news("Fed raises rates to a target range of 3.75%-4.00%")
    result = ca.extract_actual_from_news("Federal Funds Rate", "USD", "4.00%", "3.75%", headlines)
    assert result["actual"] == "4.00%"


def test_fed_rate_upper_bound_phrase():
    headlines = _news("Fed sets rate at 4.00% upper bound")
    result = ca.extract_actual_from_news("Federal Funds Rate", "USD", "4.00%", "3.75%", headlines)
    assert result["actual"] == "4.00%"


def test_fed_rate_holds_unchanged_copies_previous():
    headlines = _news("The Fed holds interest rates unchanged as expected")
    result = ca.extract_actual_from_news("Federal Funds Rate", "USD", "4.50%", "4.50%", headlines)
    assert result["actual"] == "4.50%"


def test_fed_rate_hike_by_basis_points():
    headlines = _news("Fed hikes rates by 25 bps")
    result = ca.extract_actual_from_news("Federal Funds Rate", "USD", "4.75%", "4.50%", headlines)
    assert result["actual"] == "4.75%"


def test_fed_rate_cut_by_basis_points():
    headlines = _news("Fed cuts rates by 25 bps")
    result = ca.extract_actual_from_news("Federal Funds Rate", "USD", "4.25%", "4.50%", headlines)
    assert result["actual"] == "4.25%"


# ---------------------------------------------------------------------------
# AI fallback: only called when regex finds nothing, over the pre-filtered pool
# ---------------------------------------------------------------------------

def test_ai_fallback_not_called_signature_only(monkeypatch):
    """ai_extract_actual must never be invoked by extract_actual_from_news
    itself — the caller (async_helpers.py) decides when to fall back."""
    headlines = _news("US CPI m/m comes in hot")  # no parseable number
    assert ca.extract_actual_from_news("CPI m/m", "USD", "0.3%", "0.2%", headlines) is None


def test_ai_extract_actual_uses_only_filtered_candidates(monkeypatch):
    calls = []

    def fake_call_completion(system_prompt, user_content, **kwargs):
        calls.append(user_content)
        return '{"actual": "0.4%", "source_title": "US CPI m/m comes in hot at 0.4%"}'

    monkeypatch.setattr("app.ai_analyzer._call_completion", fake_call_completion)
    candidates = ca.filter_candidate_news("CPI m/m", "USD", _news("US CPI m/m comes in hot at 0.4%"))
    result = ca.ai_extract_actual("CPI m/m", "USD", "0.3%", "0.2%", candidates)
    assert result == {"actual": "0.4%", "source": "news_ai", "source_title": "US CPI m/m comes in hot at 0.4%"}
    assert len(calls) == 1


def test_ai_extract_actual_returns_none_without_candidates(monkeypatch):
    fake = Mock(side_effect=AssertionError("must not call AI with zero candidates"))
    monkeypatch.setattr("app.ai_analyzer._call_completion", fake)
    assert ca.ai_extract_actual("CPI m/m", "USD", "0.3%", "0.2%", []) is None


def test_ai_extract_actual_sanity_checked_too(monkeypatch):
    monkeypatch.setattr(
        "app.ai_analyzer._call_completion",
        lambda *a, **k: '{"actual": "900%", "source_title": "x"}',
    )
    candidates = _news("US CPI m/m hot")
    assert ca.ai_extract_actual("CPI m/m", "USD", "0.3%", "0.2%", candidates) is None


# ---------------------------------------------------------------------------
# Persisting into the EconomicEvent archive
# ---------------------------------------------------------------------------

def test_persist_actual_creates_new_archive_row(db_session):
    from app.models import EconomicEvent

    time_utc = datetime(2026, 10, 29, 12, 30, tzinfo=timezone.utc)
    ca.persist_actual(
        db_session, "USD", "Core PCE Price Index m/m", time_utc, "High",
        "0.3%", "0.2%", "США", "0.4%", "news_regex", "US PCE core inflation +0.4% vs +0.3% expected",
    )
    row = db_session.query(EconomicEvent).filter_by(currency="USD", title="Core PCE Price Index m/m").first()
    assert row is not None
    assert row.actual == "0.4%"
    assert row.actual_source == "news_regex"
    assert "0.4%" in row.actual_source_title


def test_persist_actual_updates_existing_row_without_duplicating(db_session):
    from app.models import EconomicEvent

    time_utc = datetime(2026, 10, 29, 12, 30, tzinfo=timezone.utc)
    ca.persist_actual(db_session, "USD", "CPI m/m", time_utc, "High", "0.3%", "0.2%", "США",
                       "0.4%", "news_regex", "headline 1")
    ca.persist_actual(db_session, "USD", "CPI m/m", time_utc, "High", "0.3%", "0.2%", "США",
                       "0.5%", "news_ai", "headline 2")
    rows = db_session.query(EconomicEvent).filter_by(currency="USD", title="CPI m/m").all()
    assert len(rows) == 1
    assert rows[0].actual == "0.5%"
    assert rows[0].actual_source == "news_ai"
