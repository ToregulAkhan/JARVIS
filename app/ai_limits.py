"""One process-wide AI call budget, shared by reports, chat and vision."""
import threading

_slots = threading.BoundedSemaphore(4)


def limited_completion(create, *args, **kwargs):
    # A thread semaphore also covers independent asyncio loops and sync callers.
    with _slots:
        return create(*args, **kwargs)
