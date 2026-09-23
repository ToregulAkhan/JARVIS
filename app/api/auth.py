"""Single-user local authentication; missing production credentials fail closed."""
import hashlib
import logging
import os
from pathlib import Path
import secrets

from fastapi import HTTPException, Request
from app.config import settings

logger = logging.getLogger(__name__)


def configured_key(admin: bool = False) -> str:
    name = "ADMIN_API_KEY" if admin else "JARVIS_API_KEY"
    explicit = getattr(settings, name, "")
    if explicit:
        return explicit
    if not admin and settings.APP_ENV != "local":
        return ""
    # Exclusive creation prevents workers from generating different credentials.
    path = Path(__file__).resolve().parents[2] / "data" / ("admin-api-key" if admin else "local-api-key")
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except FileExistsError:
        return path.read_text(encoding="utf-8").strip()
    with os.fdopen(fd, "w", encoding="utf-8") as stream:
        key = secrets.token_urlsafe(32)
        stream.write(key)
    logger.warning("%s is unset. Generated a local key in %s; copy it to your client or configure %s. Never publish this file.", name, path, name)
    return key


def check_key(supplied: str | None, *, admin: bool = False) -> str:
    key = configured_key(admin)
    if not key:
        raise HTTPException(503, "JARVIS_API_KEY must be configured in production")
    if not supplied or not secrets.compare_digest(supplied.encode("utf-8"), key.encode("utf-8")):
        raise HTTPException(401, "Invalid or missing X-API-Key")
    return hashlib.sha256(key.encode()).hexdigest()


async def require_write_key(request: Request) -> None:
    if request.method in {"POST", "PUT", "PATCH", "DELETE"}:
        if settings.APP_ENV == "local":
            request.state.principal = "local-user"
            return
        request.state.principal = check_key(request.headers.get("X-API-Key"))


def warn_auth_configuration() -> None:
    if settings.APP_ENV != "local" and not settings.JARVIS_API_KEY:
        logger.warning("JARVIS_API_KEY is unset: production writes are disabled.")
    configured_key(admin=True)
