from __future__ import annotations

import logging
import logging.handlers
import os
import sys
from typing import Any


class ContextFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        record.module = record.module or "unknown"
        record.asset = getattr(record, "asset", "") or ""
        record.execution_time = getattr(record, "execution_time", "") or ""
        return True


STARTUP_LOGS = ("main-startup.log", "web-startup.log")


def rotate_startup_logs(
    log_dir: str | os.PathLike, names: tuple[str, ...] = STARTUP_LOGS,
    max_bytes: int = 10 * 1024 * 1024, backups: int = 3,
) -> None:
    """Rotate stdout logs that start_bot.bat appends with `>>` (cmd keeps them
    open, so RotatingFileHandler can't). Called before the servers start;
    a file still held by a running instance is skipped. Never raises."""
    from pathlib import Path

    folder = Path(log_dir)
    for name in names:
        log = folder / name
        try:
            if not log.is_file() or log.stat().st_size <= max_bytes:
                continue
            oldest = folder / f"{name}.{backups}"
            if oldest.exists():
                oldest.unlink()
            for i in range(backups - 1, 0, -1):
                src = folder / f"{name}.{i}"
                if src.exists():
                    src.replace(folder / f"{name}.{i + 1}")
            log.replace(folder / f"{name}.1")
        except OSError:
            continue


def configure_logging(settings: Any) -> None:
    log_level_name = getattr(settings, "LOG_LEVEL", "INFO").upper()
    log_level = getattr(logging, log_level_name, logging.INFO)

    root_logger = logging.getLogger()
    root_logger.setLevel(log_level)

    for existing_handler in list(root_logger.handlers):
        root_logger.removeHandler(existing_handler)
        existing_handler.close()

    formatter = logging.Formatter(
        "%(asctime)s | %(levelname)s | %(name)s | %(module)s | asset=%(asset)s | execution=%(execution_time)s | %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )

    class ExceptionAwareFormatter(logging.Formatter):
        def format(self, record: logging.LogRecord) -> str:
            message = super().format(record)
            if record.exc_info:
                message += "\n" + self.formatException(record.exc_info)
            return message

    formatter = ExceptionAwareFormatter(
        "%(asctime)s | %(levelname)s | %(name)s | %(module)s | asset=%(asset)s | execution=%(execution_time)s | %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )

    stream_handler = logging.StreamHandler(sys.stdout)
    stream_handler.setLevel(log_level)
    stream_handler.setFormatter(formatter)
    stream_handler.addFilter(ContextFilter())
    root_logger.addHandler(stream_handler)

    log_file = getattr(settings, "LOG_FILE_PATH", "logs/trading_ai.log")
    if log_file:
        log_dir = os.path.dirname(log_file)
        if log_dir:
            os.makedirs(log_dir, exist_ok=True)
        file_handler = logging.handlers.RotatingFileHandler(
            log_file,
            maxBytes=10 * 1024 * 1024,
            backupCount=5,
            encoding="utf-8",
        )
        file_handler.setLevel(log_level)
        file_handler.setFormatter(formatter)
        file_handler.addFilter(ContextFilter())
        root_logger.addHandler(file_handler)

    logging.getLogger("urllib3").setLevel(logging.WARNING)
    logging.getLogger("httpx").setLevel(logging.WARNING)
