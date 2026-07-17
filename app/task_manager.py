"""
app/task_manager.py

Generic per-key background task manager for asyncio applications.

Problem it solves
------------------
python-telegram-bot (PTB) processes updates for a given chat sequentially:
it awaits the registered handler coroutine to completion before it will
dispatch the *next* update for that same chat. If a handler `await`s a
long-running operation directly (AI analysis, RSS fetch, yfinance download,
chart rendering...), the whole bot becomes unresponsive for that chat until
the operation finishes — PTB is still sitting inside the first handler's
`await`.

The fix is not "make the handler faster" — it's "never let the handler
await the long operation at all". Instead, the handler launches the
operation as an independent `asyncio.Task` via `create_task` and returns
immediately. That frees PTB's dispatch loop right away so it can process
the next update (e.g. the user tapping a different button) with no delay.

TaskManager additionally enforces "one active long task per user": when a
new long operation is requested, any previous one for that user is
cancelled first, so a stale/abandoned run can never race with — or
overwrite results from — the new one.

Cancellation caveat
--------------------
`asyncio.Task.cancel()` can only interrupt a coroutine at an `await` point.
Anything that blocks synchronously (requests.get, yfinance, matplotlib,
time.sleep, the OpenAI SDK's HTTP call...) does NOT yield control to the
event loop and therefore cannot be interrupted mid-call. To make
cancellation actually responsive, every blocking call in this project is
executed via `loop.run_in_executor(...)` (see app/async_helpers.py) and
multi-item loops are broken into a sequence of small executor calls with
an `await` between each one. That gives asyncio a cancellation point
roughly once per RSS feed / per news item / per chart, so switching
screens interrupts within a fraction of a second instead of "whenever the
whole operation happens to finish on its own."

Note: cancelling the asyncio Task does not kill the OS thread running the
blocking call in the executor's thread pool — Python cannot forcibly kill
threads. The orphaned thread keeps running to completion in the
background and its result is simply discarded when it finishes. This is
the standard, accepted way to get UI-level responsiveness around blocking
libraries in Python.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Awaitable, Callable, Hashable

logger = logging.getLogger(__name__)


class TaskManager:
    """Keeps at most one running asyncio.Task per key (e.g. per Telegram chat)."""

    def __init__(self) -> None:
        self._tasks: dict[Hashable, asyncio.Task] = {}
        self._lock = asyncio.Lock()

    async def start(
        self,
        key: Hashable,
        coro_factory: Callable[[], Awaitable[None]],
        *,
        label: str = "task",
    ) -> asyncio.Task:
        """
        Cancel any task currently running for `key`, then start a new one.

        `coro_factory` must be a zero-arg callable that RETURNS a fresh
        coroutine (e.g. `lambda: my_async_fn(update, context, asset)`),
        not an already-created coroutine object — that way a fresh one can
        always be built exactly when needed.
        """
        async with self._lock:
            await self._cancel_locked(key, reason=f"superseded by '{label}'")

            async def runner() -> None:
                try:
                    logger.info(f"[TaskManager] '{label}' started for {key}")
                    await coro_factory()
                    logger.info(f"[TaskManager] '{label}' completed for {key}")
                except asyncio.CancelledError:
                    logger.info(f"[TaskManager] '{label}' cancelled for {key}")
                    raise
                except Exception:
                    logger.exception(f"[TaskManager] '{label}' failed for {key}")
                finally:
                    # Only clear the registry slot if it still points at
                    # *this* task — a newer task may already have replaced
                    # it by the time we get here.
                    if self._tasks.get(key) is asyncio.current_task():
                        self._tasks.pop(key, None)

            task = asyncio.create_task(runner())
            self._tasks[key] = task
            return task

    async def cancel(self, key: Hashable, *, reason: str = "cancelled") -> None:
        """Cancel and await the current task for `key`, if any. Safe to call
        even when nothing is running."""
        async with self._lock:
            await self._cancel_locked(key, reason=reason)

    async def _cancel_locked(self, key: Hashable, *, reason: str) -> None:
        task = self._tasks.get(key)
        if task is None or task.done():
            return
        logger.info(f"[TaskManager] cancelling previous task for {key} ({reason})")
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass
        except Exception:
            # The task's own runner() already logged the failure; don't
            # let cancelling it raise into the caller too.
            pass

    async def cancel_all(self) -> None:
        """Cancel every tracked task. Call this on application shutdown."""
        keys = list(self._tasks.keys())
        for key in keys:
            await self.cancel(key, reason="shutdown")

    def is_running(self, key: Hashable) -> bool:
        task = self._tasks.get(key)
        return task is not None and not task.done()


# Single shared instance used by the Telegram bot.
task_manager = TaskManager()