"""Task verification: read original only via copy2, operate on a disposable copy.

No direct dotenv read, original SQL connection, messaging, or production migration. Reports
contain selected news/context only. The source database's WAL is not read.
"""
from contextlib import ExitStack
from datetime import datetime, timezone, timedelta
import asyncio
import html
import json
import logging
import os
from pathlib import Path
import re
import shutil
import sys
import tempfile
import threading
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
ORIGINAL = ROOT / "trading_ai.db"
OUTPUT = ROOT / "artifacts" / "news-analysis"
OUTPUT.mkdir(parents=True, exist_ok=True)


_PERIOD_HOURS = {"24h": 24, "5d": 120, "15d": 360, "30d": 720}


def main():
    use_ai = "--ai" in sys.argv
    finish_synthesis = "--finish-synthesis" in sys.argv
    ai_budget = next((int(a.split("=", 1)[1]) for a in sys.argv if a.startswith("--ai-budget=")), 10)
    period_labels = next((a.split("=", 1)[1].split(",") for a in sys.argv if a.startswith("--periods=")),
                          ["24h", "5d"])
    periods = [(_PERIOD_HOURS[label], label) for label in period_labels]
    # Reserve calls for synthesis (synthesize_news_period_report retries once on
    # invalid/truncated JSON, then runs one cheap editor pass) - up to 3 per period;
    # the rest go to per-headline classification.
    classification_budget = max(ai_budget - 3, 0)
    prior_check = json.loads((OUTPUT / "live-check.json").read_text(encoding="utf-8")) if finish_synthesis else None
    source_before = ORIGINAL.stat() if ORIGINAL.exists() else None
    temporary = tempfile.TemporaryDirectory(prefix="jarvis-news-review-")
    temp_root = Path(temporary.name).resolve()
    copy_path = temp_root / "report-copy.db"
    copy_in_progress = False
    settings_loading = False
    protected = [ROOT / p for p in ("backups", "data", "logs", "app/static/.visual-browser")]

    def audit(event, args):
        if event not in ("open", "sqlite3.connect") or not args or not isinstance(args[0], (str, bytes, os.PathLike)):
            return
        p = Path(os.fsdecode(args[0])).resolve()
        if p == ORIGINAL and copy_in_progress and event == "open" and args[1] == "r":
            return  # shutil.copy2 opens source rb, audit reports mode r.
        if p == ROOT / ".env" and settings_loading and event == "open" and args[1] == "r":
            return  # Only the project's standard app.config -> load_dotenv path.
        if temp_root in p.parents:
            return
        if p.name == ".env" or p.name.endswith((".db", ".db-wal")) or any(p == d or d in p.parents for d in protected):
            raise PermissionError("Protected source access blocked")

    sys.addaudithook(audit)
    copy_used = False
    engine = None
    try:
        try:
            copy_in_progress = True
            shutil.copy2(ORIGINAL, copy_path)
            copy_used = True
        except OSError as exc:
            print("Copy unavailable:", type(exc).__name__, flush=True)
        finally:
            copy_in_progress = False
        os.environ["DATABASE_URL"] = "sqlite:///:memory:"
        with ExitStack() as stack:
            # Disable all diagnostic logging before config imports (including SDK
            # HTTP diagnostics). The only request log below prints a model name.
            logging.disable(logging.CRITICAL)
            if not use_ai:
                stack.enter_context(patch("dotenv.load_dotenv", return_value=False))
            else:
                standard_getenv = os.getenv
                def settings_getenv(name, default=None):
                    if name == "OPENROUTER_API_KEY":
                        return standard_getenv(name, default)
                    if name == "DATABASE_URL":
                        return "sqlite:///:memory:"
                    # Other project settings use defaults: no Telegram, Twelve
                    # Data, JWT or MT5 credential lookups in this verification.
                    return default
                settings_loading = True
                try:
                    with patch("os.getenv", settings_getenv):
                        from app.config import settings
                finally:
                    settings_loading = False
            import yfinance.cache as yf_cache
            stack.enter_context(patch.object(yf_cache, "get_tz_cache", return_value=yf_cache._TzCacheDummy()))
            stack.enter_context(patch.object(yf_cache, "get_cookie_cache", return_value=yf_cache._CookieCacheDummy()))
            stack.enter_context(patch.object(yf_cache, "get_isin_cache", return_value=yf_cache._ISINCacheDummy()))
            from sqlalchemy import create_engine, text, func
            from sqlalchemy.orm import Session
            from sqlalchemy.pool import StaticPool
            from app.migrate import upgrade_database
            from app.models import News
            from app.config import settings
            from app.async_helpers import async_generate_news_period_report
            from app.bot.formatters import _build_news_period_report_text
            from app.news_market_context import get_news_market_context
            from app import ai_analyzer

            # Count actual SDK calls, with SDK-internal retries disabled. Reserve
            # two of ai_budget calls for synthesis. Application retries share the cap.
            budget = {"calls": 0, "classification_calls": 0}
            budget_lock = threading.Lock()
            local = threading.local()
            standard_completion = ai_analyzer._call_completion
            limited_client = ai_analyzer.client.with_options(max_retries=0)
            stack.enter_context(limited_client)
            def bounded_create(**kwargs):
                synthesis = getattr(local, "synthesis", False)
                with budget_lock:
                    if budget["calls"] >= ai_budget or (not synthesis and budget["classification_calls"] >= classification_budget):
                        raise RuntimeError("Verification AI budget exhausted")
                    budget["calls"] += 1
                    if not synthesis:
                        budget["classification_calls"] += 1
                    print("OpenRouter request", budget["calls"], "model", kwargs.get("model"), flush=True)
                return limited_client.chat.completions.create(**kwargs)
            def bounded_completion(*args, **kwargs):
                synthesis = kwargs.get("label", "").startswith(("period report synthesis", "period report editor"))
                with budget_lock:
                    if budget["calls"] >= ai_budget or (not synthesis and budget["classification_calls"] >= classification_budget):
                        return None
                local.synthesis = synthesis
                try:
                    candidate = standard_completion(*args, **kwargs)
                    if synthesis and candidate:
                        if settings.OPENROUTER_API_KEY and settings.OPENROUTER_API_KEY in candidate:
                            raise RuntimeError("Unsafe response blocked")
                        (OUTPUT / f"live-{label}-ai-candidate.txt").write_text(candidate, encoding="utf-8")
                    return candidate
                finally:
                    local.synthesis = False
            stack.enter_context(patch.object(ai_analyzer, "_call_completion", bounded_completion))
            stack.enter_context(patch.object(ai_analyzer, "limited_completion", lambda create, **kwargs: bounded_create(**kwargs)))

            logging.getLogger().setLevel(logging.ERROR)
            url = "sqlite:///" + copy_path.as_posix() if copy_used else "sqlite:///:memory:"
            engine = create_engine(url, connect_args={"check_same_thread": False}, poolclass=StaticPool)
            if copy_used:
                with engine.connect() as conn:
                    if conn.execute(text("PRAGMA quick_check")).scalar() != "ok":
                        raise RuntimeError("Copied snapshot failed integrity check")
            upgrade_database(engine)
            print("Copied DB:", copy_used, "AI key available:", bool(settings.OPENROUTER_API_KEY), flush=True)
            summaries = []
            for hours, label in periods:
                previous = next((p for p in prior_check["reports"] if p["period_hours"] == hours), {}) if prior_check else {}
                budget.update(calls=previous.get("ai_calls",0), classification_calls=previous.get("classification_calls",0))
                print("Generating", label, flush=True)
                if finish_synthesis:
                    result = json.loads((OUTPUT / f"live-{label}.json").read_text(encoding="utf-8"))
                    old_report = result["report"]
                    # Same real source/price snapshot; no new classification calls.
                    result["report"] = ai_analyzer.synthesize_news_period_report(result["selected_news"],
                        technical=old_report["technical_period"],cross_asset=old_report["cross_asset"])
                    oldest, newest, count = previous["oldest"],previous["newest"],previous["available_news"]
                else:
                    with Session(engine) as db:
                        result = asyncio.run(async_generate_news_period_report(db, hours))
                        cutoff = datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(hours=hours)
                        oldest, newest, count = db.query(func.min(News.published_at), func.max(News.published_at), func.count(News.id)).filter(News.published_at >= cutoff).one()
                if result.get("empty"):
                    rendered = result.get("message", "Нет данных")
                else:
                    period_label = {"24h": "Последние 24 часа", "5d": "Последние 5 дней",
                        "15d": "Последние 15 дней", "30d": "Последние 30 дней"}[label]
                    rendered = _build_news_period_report_text(result["report"], period_label,
                        result["selected_count"], selected=result["selected_news"], hours=hours)
                rendered = html.unescape(re.sub(r"<[^>]+>", "", rendered))
                metadata = {"period_hours": hours, "copy_used": copy_used, "ai_key_available": bool(settings.OPENROUTER_API_KEY),
                    "ai_calls": budget["calls"], "classification_calls": budget["classification_calls"],
                    "available_news": count, "oldest": str(oldest), "newest": str(newest),
                    "selected_count": result.get("selected_count", 0), "numeric_validation": (result.get("report") or {}).get("numeric_validation")}
                note = (f"Проверка на {'временной копии БД' if copy_used else 'БД в памяти'}. "
                    f"Доступно новостей: {count}; даты: {oldest} — {newest} UTC.\n"
                    "Копирование copy2 не включает незаписанные изменения WAL.\n"
                    f"AI-вызовов: {budget['calls']} (лимит {ai_budget}); классификация ограничена бюджетом, покрытие неполное.\n\n")
                (OUTPUT / f"live-{label}.md").write_text(note + rendered + "\n", encoding="utf-8")
                (OUTPUT / f"live-{label}.json").write_text(json.dumps(result, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
                summaries.append(metadata)
                print(json.dumps(metadata, ensure_ascii=False), flush=True)
            # Also verify provider units directly, even if selected news is empty.
            tnx = prior_check["us10y"] if prior_check else get_news_market_context([], 24)["cross_asset"]["US10Y"]
            print("US10Y unit check:", json.dumps(tnx), flush=True)
            (OUTPUT / "live-check.json").write_text(json.dumps({"reports": summaries, "us10y":tnx}, ensure_ascii=False, indent=2), encoding="utf-8")
    finally:
        if engine is not None:
            engine.dispose()
        # TemporaryDirectory owns exactly this verified task-specific directory.
        if temp_root.name.startswith("jarvis-news-review-") and temp_root.parent == Path(tempfile.gettempdir()).resolve():
            temporary.cleanup()
        else:
            raise RuntimeError("Unexpected temporary directory; refusing cleanup")
        source_after = ORIGINAL.stat() if ORIGINAL.exists() else None
        print("Temporary copy removed:", not copy_path.exists(), flush=True)
        print("Original size/mtime unchanged:", source_before is None or
              (source_before.st_size, source_before.st_mtime_ns) == (source_after.st_size, source_after.st_mtime_ns), flush=True)


if __name__ == "__main__":
    main()
