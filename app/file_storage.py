from __future__ import annotations

import time
import uuid
from pathlib import Path

from app.config import settings


def save_screenshot_file(image_bytes: bytes, mime_type: str = "image/jpeg") -> str:
    """Save a screenshot under data/screenshots and return the project-relative path."""
    project_root = Path(__file__).resolve().parent.parent
    screenshots_dir = Path(settings.SCREENSHOTS_DIR)
    if not screenshots_dir.is_absolute():
        screenshots_dir = project_root / screenshots_dir
    screenshots_dir.mkdir(parents=True, exist_ok=True)

    extension = {
        "image/jpeg": "jpg",
        "image/jpg": "jpg",
        "image/png": "png",
    }.get(mime_type.lower(), "jpg")

    filename = f"{int(time.time())}_{uuid.uuid4().hex[:8]}.{extension}"
    path = screenshots_dir / filename
    path.write_bytes(image_bytes)

    try:
        rel_path = path.relative_to(project_root)
    except ValueError:
        rel_path = path

    return str(rel_path)
