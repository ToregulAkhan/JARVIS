"""Thread-based single-flight: coalesce concurrent callers sharing the
same key into ONE execution of `fn`, with every other caller blocking
until the leader's result (or exception) is ready — instead of each
redundantly doing the same expensive work (e.g. build_market_analysis()
hitting Twelve Data for 5 timeframes) in parallel.

Unlike app/report_cache.py's `cached_report` (asyncio-based, with a TTL
cache on top), this is synchronous/thread-based: it has no TTL and keeps
nothing cached once every caller has the result — it only protects
against genuinely CONCURRENT callers for the same key, which is exactly
what's needed for a plain `def` function invoked from both the sync
FastAPI route and the Telegram bot's thread pool (via run_blocking).
"""
from __future__ import annotations

import threading
from typing import Callable, TypeVar

T = TypeVar("T")

_lock = threading.Lock()
_boxes: dict[str, "_Box"] = {}


class _Box:
    __slots__ = ("event", "result", "exc")

    def __init__(self) -> None:
        self.event = threading.Event()
        self.result = None
        self.exc: BaseException | None = None


def single_flight(key: str, fn: Callable[[], T]) -> T:
    """Run `fn()` for `key`, or if another thread is already running it
    for the SAME key, wait for that result instead of calling `fn` again."""
    with _lock:
        box = _boxes.get(key)
        if box is None:
            box = _Box()
            _boxes[key] = box
            is_leader = True
        else:
            is_leader = False

    if not is_leader:
        box.event.wait()
        if box.exc is not None:
            raise box.exc
        return box.result

    try:
        box.result = fn()
    except BaseException as exc:
        box.exc = exc
    finally:
        with _lock:
            _boxes.pop(key, None)
        box.event.set()

    if box.exc is not None:
        raise box.exc
    return box.result
