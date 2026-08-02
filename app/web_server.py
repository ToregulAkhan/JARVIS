"""
Локальный веб-сервер JARVIS (Этап 1).

Только сайт: REST API поверх движков + статика + POST /api/voice.
Telegram-бот, планировщики и cleanup здесь НЕ поднимаются — они живут в
app/main.py (порт 8000). Сайт слушает 127.0.0.1:8001 и не публикуется наружу.

Запуск:
    uvicorn app.web_server:app --host 127.0.0.1 --port 8001

JWT-готовность: роутер использует Depends(get_db); при добавлении авторизации
(Этап 2) на app/api/routes.py навешивается Depends(require_user) — схемы
ответов уже чистые, без поля "user".
"""
from __future__ import annotations

from pathlib import Path

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from app.api.routes import router as api_router
from app.models import init_db

BASE_DIR = Path(__file__).resolve().parent
STATIC_DIR = BASE_DIR / "static"

app = FastAPI(title="Trading AI Assistant — Web JARVIS", version="0.1.0")

# CORS: локальный сайт на том же origin не нуждается в CORS, но браузерные
# автотесты/другие localhost-страницы могут обращаться к API напрямую.
# Ограничено loopback-ориджинами, никаких "*" с произвольными хостами.
app.add_middleware(
    CORSMiddleware,
    allow_origins=[
        "http://127.0.0.1:8001",
        "http://localhost:8001",
    ],
    allow_methods=["GET", "POST", "OPTIONS"],
    allow_headers=["*"],
)


@app.on_event("startup")
def _startup() -> None:
    """Создать таблицы, если их ещё нет (локальный сайт)."""
    init_db()


app.include_router(api_router, prefix="/api")


@app.get("/", include_in_schema=False)
def index() -> FileResponse:
    return FileResponse(STATIC_DIR / "jarvis.html")


app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")
