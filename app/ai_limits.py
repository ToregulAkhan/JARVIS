"""One process-wide AI call budget, shared by reports, chat and vision."""
import threading

_slots = threading.BoundedSemaphore(4)


def limited_completion(create, *args, **kwargs):
    # A thread semaphore also covers independent asyncio loops and sync callers.
    with _slots:
        return create(*args, **kwargs)


def acquire_slot(timeout: float) -> bool:
    """Take a slot for a call the CALLER releases (release_slot) — used when
    a deadline may abandon the request: the slot is freed at the deadline,
    not whenever the abandoned request finally ends."""
    return _slots.acquire(timeout=max(0.0, timeout))


def release_slot() -> None:
    _slots.release()
