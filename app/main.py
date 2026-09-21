"""HTTP application and local dashboard on 127.0.0.1:8000.

Run background polling/schedulers separately with python -m app.worker.
Public access requires an authenticating reverse proxy and TLS.
"""

import logging
import os
from contextlib import asynccontextmanager
from fastapi import FastAPI, Depends, Header
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from sqlalchemy.orm import Session
from app.config import settings
from app.logging_utils import configure_logging
from app.models import init_db, get_db, Signal, News
from app.assets import normalize_ticker
from app.background_jobs import run_pipeline

configure_logging(settings)
logger = logging.getLogger(__name__)


def _require_admin_key(x_api_key: str | None) -> None:

    from app.api.auth import check_key
    check_key(x_api_key, admin=True)


@asynccontextmanager
async def lifespan(app: FastAPI):
    from app.api.auth import warn_auth_configuration
    warn_auth_configuration()
    init_db()
    # The Windows single-worker launcher retains the original all-in-one startup.
    if os.environ.get("JARVIS_EMBED_WORKER") == "1":
        from app.worker import background_lifespan
        from app.worker_lock import single_worker
        with single_worker():
            async with background_lifespan():
                yield
    else:
        yield


# ============================================================
# FASTAPI
# ============================================================

app = FastAPI(
    title="Trading AI Assistant",
    lifespan=lifespan,
)

# Both entry points serve the same UI, so relative /api URLs must work on both.
from app.api.routes import router as api_router
app.include_router(api_router, prefix="/api")
from app.api.body_limit import BodyLimitMiddleware
app.add_middleware(BodyLimitMiddleware)



# ============================================================
# STATIC FILES
# ============================================================

app.mount(
    "/static",
    StaticFiles(
        directory="app/static"
    ),
    name="static",
)


# ============================================================
# FRONTEND
# ============================================================

@app.get("/")
def root():

    return FileResponse(
        "app/static/jarvis.html"
    )


# ============================================================
# SIGNALS API
# ============================================================

@app.get("/signals")
def get_signals(
    limit: int = 20,
    asset: str | None = None,
    db: Session = Depends(get_db),
):
    """Latest signals, optionally filtered by asset ticker."""

    query = db.query(Signal)

    if asset:

        query = query.filter(
            Signal.asset == normalize_ticker(asset)
        )

    signals = (
        query
        .order_by(
            Signal.signal_strength.desc(),
            Signal.created_at.desc(),
        )
        .limit(limit)
        .all()
    )

    return [

        {
            "id": s.id,
            "asset": s.asset,
            "direction": s.direction,
            "confidence": s.confidence,
            "signal_strength": s.signal_strength,
            "reasoning": s.reasoning,
            "created_at": s.created_at,
        }

        for s in signals

    ]


# ============================================================
# NEWS API
# ============================================================

@app.get("/news")
def get_news(
    limit: int = 20,
    db: Session = Depends(get_db),
):
    """Последние собранные новости."""

    news = (
        db.query(News).filter(News.archived_at.is_(None))
        .order_by(
            News.fetched_at.desc()
        )
        .limit(limit)
        .all()
    )

    return [

        {
            "id": n.id,
            "source": n.source,
            "title": n.title,
            "link": n.link,
            "published_at": n.published_at,
        }

        for n in news

    ]


# ============================================================
# MANUAL PIPELINE
# ============================================================

@app.post("/run-now")
def run_now(
    x_api_key: str | None = Header(
        default=None,
        alias="X-API-Key",
    ),
):
    """
    Запустить цикл вручную.
    Всегда требуется X-API-Key: ADMIN_API_KEY либо сгенерированный локальный ключ.
    """

    _require_admin_key(
        x_api_key
    )

    run_pipeline()

    return {
        "status": "pipeline executed"
    }
