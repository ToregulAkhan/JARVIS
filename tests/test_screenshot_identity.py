import asyncio
import json
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from sqlalchemy import create_engine, inspect, text

from app import ai_analyzer, models
from app.api import service
from app.ai_schemas import ChartAnalysis
from app.market_history_engine import (
    cached_screenshot_analysis, compute_image_hash, save_screenshot_analysis, similarity_percent,
)


ANALYSIS = {field: "Видимый уровень 2400" for field in ChartAnalysis.model_fields}
SIGNATURE = {"tags": ["trend:bullish", "structure:bos_up"], "summary": "Пробой 2400", "direction": "BUY"}


def test_same_image_reuses_vision_and_signature(monkeypatch, db_session):
    vision = Mock(return_value=json.dumps(ANALYSIS))
    completion = Mock(return_value=json.dumps(SIGNATURE))
    monkeypatch.setattr(ai_analyzer, "_call_vision_completion", vision)
    monkeypatch.setattr(ai_analyzer, "_call_completion", completion)
    monkeypatch.setattr(service, "save_screenshot_file", lambda *a: "data/screenshots/test.jpg")
    image = b"identical image bytes"
    first = asyncio.run(service.analyze_screenshot_service(db_session, image))
    second = asyncio.run(service.analyze_screenshot_service(db_session, image))
    assert first == second
    vision.assert_called_once()
    completion.assert_called_once()
    row = db_session.query(models.ScreenshotAnalysis).one()
    assert row.image_hash == compute_image_hash(image) == compute_image_hash(bytes(image))
    assert row.pattern_direction == "BUY"

    found = asyncio.run(service.get_similar_situations_service(db_session, image_bytes=image))
    assert found["situations"][0]["similarity_pct"] == 100
    assert found["situations"][0]["screenshot_id"] == row.id
    vision.assert_called_once()
    completion.assert_called_once()


def test_legacy_image_hash_is_backfilled(monkeypatch, db_session, tmp_path):
    from app.config import settings
    monkeypatch.setattr(settings, "SCREENSHOTS_DIR", str(tmp_path))
    image = b"legacy image"
    path = tmp_path / "legacy.png"
    path.write_bytes(image)
    row = save_screenshot_analysis(db_session, str(path), ANALYSIS,
        pattern_tags=SIGNATURE["tags"], pattern_summary=SIGNATURE["summary"])
    cached = cached_screenshot_analysis(db_session, image)
    assert cached[0] == ANALYSIS
    assert cached[1]["tags"] == SIGNATURE["tags"]
    assert row.image_hash == compute_image_hash(image)


def test_trade_attachment_reuses_cached_signature(monkeypatch, db_session):
    image = b"trade image"
    save_screenshot_analysis(db_session, "data/screenshots/existing.jpg", ANALYSIS,
        image_hash=compute_image_hash(image), pattern_tags=SIGNATURE["tags"],
        pattern_summary=SIGNATURE["summary"], pattern_direction="BUY")
    trade = models.Trade(asset="XAUUSD", direction="SELL", entry_price=2400, status="CLOSED")
    db_session.add(trade)
    db_session.commit()
    analyze = Mock(side_effect=AssertionError("Cached image must not call AI"))
    monkeypatch.setattr(service, "analyze_chart_screenshot", analyze)
    monkeypatch.setattr(service, "extract_pattern_signature", analyze)
    monkeypatch.setattr(service, "save_screenshot_file", lambda *a: "data/screenshots/trade.jpg")
    result = asyncio.run(service.attach_trade_screenshot_service(db_session, trade.id, image))
    row = db_session.get(models.ScreenshotAnalysis, result["screenshot_id"])
    assert row.trade_id == trade.id
    assert row.pattern_direction == "BUY"  # Image evidence, not the journal direction.
    assert json.loads(row.pattern_tags) == SIGNATURE["tags"]
    analyze.assert_not_called()


@pytest.mark.parametrize("first,second", [
    (["trend:bullish", "structure:bos_up"], ["trend:bullish", "structure:bos_up"]),
    (["trend:bullish", "setup:breakout_retest"], ["trend:bullish", "risk:high"]),
    (["setup:breakout_retest"], ["trend:bullish", "setup:breakout_retest"]),
])
def test_jaccard_is_symmetric(first, second):
    assert similarity_percent(first, second) == similarity_percent(second, first)
    if first == second:
        assert similarity_percent(first, second) == 100


@pytest.mark.parametrize("vision", [False, True])
def test_fact_extraction_requests_zero_temperature(monkeypatch, vision):
    monkeypatch.setattr(ai_analyzer.settings, "OPENROUTER_API_KEY", "test")
    create = Mock(return_value=SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(
        content=json.dumps(ANALYSIS if vision else SIGNATURE)))]))
    monkeypatch.setattr(ai_analyzer, "client", SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create))))
    if vision:
        result = ai_analyzer.analyze_chart_screenshot(b"image")
    else:
        result = ai_analyzer.extract_pattern_signature("Пробой вверх 2400")
    assert result is not None
    assert create.call_args.kwargs["temperature"] == 0.0


def test_init_db_adds_hash_to_legacy_schema(monkeypatch):
    engine = create_engine("sqlite:///:memory:")
    with engine.begin() as conn:
        conn.execute(text("CREATE TABLE screenshot_analyses (id INTEGER PRIMARY KEY, image_path VARCHAR(500), raw_analysis_json TEXT)"))
    monkeypatch.setattr(models, "engine", engine)
    from app.migrate import upgrade_database
    upgrade_database(engine)
    upgrade_database(engine)
    models.init_db()
    columns = {c["name"] for c in inspect(engine).get_columns("screenshot_analyses")}
    assert {"image_hash", "pattern_direction"} <= columns
    assert "ix_screenshot_analyses_image_hash" in {i["name"] for i in inspect(engine).get_indexes("screenshot_analyses")}
    engine.dispose()
