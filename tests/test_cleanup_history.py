from datetime import datetime, timedelta
from app.cleanup import cleanup_expired_data
from app.config import settings
from app.models import News, Signal, Outcome, GoldNewsCache


def test_cleanup_retains_outcomes_across_severities(db_session, monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(settings, "CLEANUP_ENABLED", True)
    old = datetime.now() - timedelta(days=1000)
    for severity in ("HIGH", "CRITICAL"):
        news = News(title=severity, link="https://example.com/" + severity, fetched_at=old,
                    summary="Raw summary", full_text="Raw full article")
        db_session.add(news)
        db_session.flush()
        signal = Signal(news_id=news.id, asset="XAUUSD", direction="UP", created_at=old)
        db_session.add(signal)
        db_session.flush()
        db_session.add_all([Outcome(signal_id=signal.id, was_correct=True, checked_at=old),
                           GoldNewsCache(news_id=news.id, severity=severity, relevant_to_gold=True)])
    db_session.commit()
    result = cleanup_expired_data(db_session)
    assert result["outcomes_removed"] == 0
    assert db_session.query(Outcome).count() == 2
    assert db_session.query(Signal).count() == 2
    assert all(row.full_text is None and row.summary is None and row.archived_at for row in db_session.query(News))
    assert cleanup_expired_data(db_session)["news_removed"] == 0
