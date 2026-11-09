"""Labor-market releases get labor-market wording, not "инфляция/данные"."""
import pytest

from app.calendar_impact import verdict_for_event

STRONG = "рынок труда сильнее ожиданий → ФРС жёстче → доллар↑ → золото↓"
WEAK = "рынок труда слабее ожиданий → ожидания смягчения ФРС растут → золото↑"


@pytest.mark.parametrize("title", ["JOLTS Job Openings", "Non-Farm Employment Change",
                                   "Non-Farm Payrolls", "ADP Non-Farm Employment Change"])
def test_jobs_above_forecast_is_strong_labor_market(title):
    v = verdict_for_event(title, "7.6M", "7.2M", "7.1M")
    assert v["mechanism"] == STRONG
    assert v["emoji"] == "🔴"


@pytest.mark.parametrize("title", ["JOLTS Job Openings", "Non-Farm Employment Change"])
def test_jobs_below_forecast_is_weak_labor_market(title):
    v = verdict_for_event(title, "6.8M", "7.2M", "7.1M")
    assert v["mechanism"] == WEAK
    assert v["emoji"] == "🟢"


@pytest.mark.parametrize("title", ["Unemployment Rate", "Initial Jobless Claims"])
def test_unemployment_mirrors(title):
    assert verdict_for_event(title, "5%", "3%", "3%")["mechanism"] == WEAK    # more unemployed
    assert verdict_for_event(title, "1%", "3%", "3%")["mechanism"] == STRONG  # fewer unemployed


def test_wages_stay_inflation():
    assert "инфляция горячее" in verdict_for_event("Average Hourly Earnings m/m", "0.5%", "0.3%", "0.3%")["mechanism"]
