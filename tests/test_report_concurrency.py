import asyncio
import pytest
from app.api import service
from app.report_cache import VALUES


@pytest.mark.asyncio
async def test_report_single_flight_and_full_cache_key(monkeypatch):
    VALUES.clear()
    calls = []
    async def generate(db, ticker, window):
        calls.append((ticker, window))
        await asyncio.sleep(0.01)
        return {"ticker": ticker, "window": window}
    monkeypatch.setattr(service, "async_generate_asset_report", generate)
    results = await asyncio.gather(*(service.get_asset_report_service(None, "XAUUSD", 50) for _ in range(5)))
    assert calls == [("XAUUSD", 50)]
    assert sum(not result["cached"] for result in results) == 1
    other = await service.get_asset_report_service(None, "XAUUSD", 100)
    assert other["window"] == 100
    assert len(calls) == 2
    VALUES.clear()
