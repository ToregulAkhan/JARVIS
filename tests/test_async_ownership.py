import asyncio
import threading

import pytest

from app.async_helpers import run_blocking
from app.models import Trade


@pytest.mark.asyncio
async def test_worker_uses_distinct_session_and_drains_on_cancel(db_session):
    started = threading.Event()
    release = threading.Event()
    finished = threading.Event()
    def work(owned):
        assert owned is not db_session
        started.set()
        assert release.wait(5)
        assert owned.query(Trade).count() == 0
        finished.set()
    task = asyncio.create_task(run_blocking(work, db_session))
    try:
        for _ in range(100):
            if started.is_set():
                break
            await asyncio.sleep(0.01)
        assert started.is_set()
        task.cancel()
        await asyncio.sleep(0.02)
        assert not task.done()
    finally:
        release.set()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert finished.is_set()
