from __future__ import annotations

import time
import uuid
from pathlib import Path

from app.config import settings


def normalize_stored_path(path: str) -> Path:
    """Превратить сохранённый в БД путь в Path, независимо от того, каким
    разделителем он был записан.

    Часть записей была сохранена на Windows (разделитель "\\"), но сервис
    сейчас работает на Linux, где обратный слэш — обычный символ имени файла,
    а не разделитель директорий: Path("data\\screenshots\\x.png") на Linux
    воспринимается как ОДИН файл с именем "data\\screenshots\\x.png" и не
    находится на диске. Нормализуем оба варианта слэшей в "/", чтобы старые
    (Windows) и новые (Linux) записи одинаково резолвились в путь на диске.
    """
    return Path(path.replace("\\", "/"))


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
        "image/gif": "gif",
        "image/webp": "webp",
    }.get(mime_type.lower(), "jpg")

    filename = f"{int(time.time())}_{uuid.uuid4().hex[:8]}.{extension}"
    path = screenshots_dir / filename
    path.write_bytes(image_bytes)

    try:
        rel_path = path.relative_to(project_root)
    except ValueError:
        rel_path = path

    return str(rel_path)


def delete_screenshot_file(path: str) -> bool:
    """Delete a screenshot file (stored project-relative path).

    Безопасность: удаляем только файлы строго внутри SCREENSHOTS_DIR (тот же
    traversal-guard, что и при чтении). Если файла уже нет — не ошибка
    (missing_ok=True), возвращаем False. Возвращает True, если файл был удалён.
    """
    project_root = Path(__file__).resolve().parent.parent
    screenshots_dir = Path(settings.SCREENSHOTS_DIR)
    if not screenshots_dir.is_absolute():
        screenshots_dir = project_root / screenshots_dir
    root = screenshots_dir.resolve()

    candidate = normalize_stored_path(path)
    if not candidate.is_absolute():
        candidate = project_root / candidate
    candidate = candidate.resolve()

    if candidate != root and root not in candidate.parents:
        return False

    if not candidate.is_file():
        return False

    candidate.unlink()
    return True
