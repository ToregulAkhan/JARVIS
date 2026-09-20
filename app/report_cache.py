"""Transport-independent bounded report cache and cross-loop single-flight."""
import asyncio
from concurrent.futures import Future
from copy import deepcopy
import threading
import time

VALUES = {}
_pending = {}
_lock = threading.Lock()


async def cached_report(key, ttl, generate):
    with _lock:
        cached = VALUES.get(key)
        if cached and time.monotonic() - cached[0] < ttl:
            return {**deepcopy(cached[1]), "cached": True, "cache_age_seconds": int(time.monotonic() - cached[0])}
        flight = _pending.get(key)
        leader = flight is None
        if leader:
            flight = _pending[key] = Future()
    if not leader:
        # Cancellation of one HTTP client must not cancel another client's work.
        result = await asyncio.shield(asyncio.wrap_future(flight))
        return {**deepcopy(result), "cached": True, "cache_age_seconds": 0}
    try:
        result = await generate()
        result = {**result, "cached": False, "cache_age_seconds": 0}
        with _lock:
            if not result.get("empty"):
                if len(VALUES) >= 128:
                    VALUES.pop(min(VALUES, key=lambda item: VALUES[item][0]))
                # TTL starts when generation finishes, not before the AI call.
                VALUES[key] = (time.monotonic(), deepcopy(result))
        flight.set_result(result)
        return result
    except BaseException as exc:
        flight.set_exception(exc)
        raise
    finally:
        with _lock:
            _pending.pop(key, None)
