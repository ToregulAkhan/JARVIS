"""Use the actual API router with an isolated DB, as the existing API tests do."""
from datetime import date, timedelta

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.api.routes import router
from app.models import Base, COTReport, get_db


@pytest.fixture()
def cot_api():
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(engine)
    session = sessionmaker(bind=engine)()
    app = FastAPI()
    app.include_router(router, prefix="/api")
    app.dependency_overrides[get_db] = lambda: session
    with TestClient(app, headers={"X-API-Key": "test-local-key"}) as client:
        yield client, session
    session.close()
    engine.dispose()


def test_empty(cot_api):
    client, _ = cot_api
    assert client.get("/api/cot/history").json() == {"reports": []}
    response = client.get("/api/cot/latest")
    assert response.status_code == 200
    assert response.json() is None


def test_history_and_latest(cot_api):
    client, db = cot_api
    for day, long, change in [(15, 300, 20), (8, 280, None)]:
        db.add(COTReport(report_date=date(2026, 9, day), non_commercial_long=long,
            non_commercial_short=50, non_commercial_spreading=40,
            commercial_long=100, commercial_short=350, open_interest=600, change_net_position=change))
    db.commit()
    response = client.get("/api/cot/history?weeks=52")
    assert response.status_code == 200
    reports = response.json()["reports"]
    assert [r["report_date"] for r in reports] == ["2026-09-08", "2026-09-15"]
    latest = client.get("/api/cot/latest").json()
    assert {key: latest[key] for key in reports[-1]} == reports[-1]
    assert latest["cot_index_non_commercial"] is None
    assert latest["cot_index_non_commercial_available"] == 100
    assert latest["cot_index_commercial_available"] == 50
    assert latest["actual_weeks_used"] == 2
    assert latest["requested_weeks"] == 26
    assert latest["net_position_non_commercial"] == 250
    assert latest["net_position_commercial"] == -250
    assert latest["change_net_position"] == 20
    assert latest["created_at"]
    assert client.get("/api/cot/history?weeks=1").json()["reports"] == [reports[-1]]


@pytest.mark.parametrize("weeks", ["0", "-1", "261", "abc", "1.5"])
def test_history_bounds(cot_api, weeks):
    assert cot_api[0].get("/api/cot/history?weeks=" + weeks).status_code == 422


@pytest.mark.parametrize("lookback", [26, 156])
@pytest.mark.parametrize("count", [1, 52, 180])
def test_index_windows_and_available_history(cot_api, monkeypatch, lookback, count):
    from app import cot_service
    monkeypatch.setattr(cot_service.requests, "get", lambda *a, **kw: pytest.fail("CFTC must not be called"))
    client, db = cot_api
    for i in range(count):
        db.add(COTReport(report_date=date(2020, 1, 7) + timedelta(weeks=i),
            non_commercial_long=1000 + i, non_commercial_short=100,
            commercial_long=1000, commercial_short=100 + i,
            non_commercial_spreading=10, open_interest=2000))
    db.commit()
    response = client.get(f"/api/cot/latest?lookback={lookback}")
    assert response.status_code == 200
    data = response.json()
    assert data["requested_weeks"] == lookback
    assert data["actual_weeks_used"] == min(count, lookback)
    assert data["cot_index_non_commercial_available"] == (50 if count == 1 else 100)
    assert data["cot_index_commercial_available"] == (50 if count == 1 else 0)
    assert data["cot_index_non_commercial"] == (None if count < lookback else 100)
    assert data["cot_index_commercial"] == (None if count < lookback else 0)


@pytest.mark.parametrize("lookback", ["0", "52", "157", "abc", "26.5"])
def test_index_invalid_lookback(cot_api, lookback):
    assert cot_api[0].get("/api/cot/latest?lookback=" + lookback).status_code == 422
