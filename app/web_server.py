"""Local dashboard and REST API on 127.0.0.1:8010.

Background tasks run separately in app.worker. Network access requires an
 authenticating reverse proxy; production writes also require X-API-Key.
"""
from __future__ import annotations

from contextlib import asynccontextmanager
import logging
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.exceptions import ResponseValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from app.api.routes import router as api_router
from app.models import init_db

logger = logging.getLogger(__name__)

BASE_DIR = Path(__file__).resolve().parent
STATIC_DIR = BASE_DIR / "static"

@asynccontextmanager
async def lifespan(app):
    from app.api.auth import warn_auth_configuration
    warn_auth_configuration()
    init_db()
    yield


app = FastAPI(title="Trading AI Assistant — Web JARVIS", version="0.1.0", lifespan=lifespan)
from app.api.body_limit import BodyLimitMiddleware
app.add_middleware(BodyLimitMiddleware)



@app.exception_handler(ResponseValidationError)
async def _response_validation_handler(request: Request, exc: ResponseValidationError) -> JSONResponse:
    """Ошибка сериализации ответа (response_model).

    FastAPI валидирует ответ ПОСЛЕ выполнения роута — try/except внутри роута
    эту ошибку не видит. Без этого handler'а клиент получал голый текст
    «Internal Server Error», а причина терялась. Здесь: traceback всегда в
    логах, клиенту — понятный JSON detail.
    """
    logger.exception(
        "Response schema validation failed for %s %s: %s",
        request.method,
        request.url.path,
        exc,
    )
    return JSONResponse(
        status_code=500,
        content={
            "detail": (
                "Сервер не смог сформировать корректный ответ (ошибка схемы). "
                "Подробности в логах сервера."
            )
        },
    )

# CORS: локальный сайт на том же origin не нуждается в CORS, но браузерные
# автотесты/другие localhost-страницы могут обращаться к API напрямую.
# Ограничено loopback-ориджинами, никаких "*" с произвольными хостами.
app.add_middleware(
    CORSMiddleware,
    allow_origins=[
        "http://127.0.0.1:8010",
        "http://localhost:8010",
    ],
    allow_methods=["GET", "POST", "OPTIONS"],
    allow_headers=["*"],
)




app.include_router(api_router, prefix="/api")


@app.get("/", include_in_schema=False)
def index() -> FileResponse:
    return FileResponse(STATIC_DIR / "jarvis.html")


app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")
