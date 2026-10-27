"""
Unit tests for app.single_flight.single_flight: concurrent callers with
the same key must coalesce into one execution; different keys must run
independently; exceptions propagate to every waiter; the key must be
cleaned up (not stuck "in flight" forever) after the leader finishes.
"""
from __future__ import annotations

import threading
import time

import pytest

from app.single_flight import single_flight


def test_single_caller_runs_fn_and_returns_result():
    calls = {"n": 0}

    def fn():
        calls["n"] += 1
        return 42

    assert single_flight("key1", fn) == 42
    assert calls["n"] == 1


def test_concurrent_callers_same_key_run_fn_only_once():
    calls = {"n": 0}
    lock = threading.Lock()
    barrier = threading.Barrier(5, timeout=5)

    def fn():
        with lock:
            calls["n"] += 1
        time.sleep(0.1)
        return "result"

    results = []

    def _run():
        barrier.wait()
        results.append(single_flight("shared-key", fn))

    threads = [threading.Thread(target=_run) for _ in range(5)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=5)

    assert calls["n"] == 1
    assert results == ["result"] * 5


def test_different_keys_do_not_coalesce():
    calls = {"n": 0}
    lock = threading.Lock()

    def fn():
        with lock:
            calls["n"] += 1
        return calls["n"]

    r1 = single_flight("key-a", fn)
    r2 = single_flight("key-b", fn)
    assert calls["n"] == 2
    assert r1 != r2 or r1 == 1  # each ran independently


def test_exception_propagates_to_all_waiters():
    barrier = threading.Barrier(3, timeout=5)

    def fn():
        time.sleep(0.1)
        raise ValueError("boom")

    results = []

    def _run():
        barrier.wait()
        try:
            single_flight("boom-key", fn)
            results.append("no error")
        except ValueError as e:
            results.append(str(e))

    threads = [threading.Thread(target=_run) for _ in range(3)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=5)

    assert results == ["boom"] * 3


def test_key_is_cleaned_up_after_leader_finishes():
    from app.single_flight import _boxes

    single_flight("cleanup-key", lambda: 1)
    assert "cleanup-key" not in _boxes


def test_sequential_calls_with_same_key_both_run():
    """Once the leader has finished and the key is cleaned up, a LATER
    (non-concurrent) call with the same key must run fn again — this is
    single-flight dedup for genuinely concurrent callers, not a cache."""
    calls = {"n": 0}

    def fn():
        calls["n"] += 1
        return calls["n"]

    assert single_flight("seq-key", fn) == 1
    assert single_flight("seq-key", fn) == 2
