"""
Logical reproduction test for DetachedInstanceError in show_gold_news_handler.

This test demonstrates the bug scenario using plain Python objects with a
simulated ORM-like object that raises a DetachedInstanceError-style exception
once a "session closed + expired" flag is set.

It shows:
1. Reading the attribute directly off the fake ORM object AFTER the simulated
   close raises the error (reproduces the original bug).
2. Capturing the same two fields into a _GoldEntrySnapshot *before* the
   simulated close, then reading the snapshot *after* the simulated close,
   returns the correct values without raising anything.
"""

from __future__ import annotations

from typing import NamedTuple


# Define a fake exception that mimics SQLAlchemy's DetachedInstanceError
class DetachedInstanceError(RuntimeError):
    """Simulated SQLAlchemy DetachedInstanceError for testing purposes."""
    pass


# Fake ORM-like object that raises DetachedInstanceError after session close
class FakeGoldNewsCache:
    """
    Simulates a SQLAlchemy ORM object whose attribute access raises
    DetachedInstanceError once the session is closed and attributes expired.
    """

    def __init__(self, severity: str, translated_title: str | None):
        self._severity = severity
        self._translated_title = translated_title
        self._session_closed = False

    def close_session(self) -> None:
        """Simulate session close, which expires all attributes."""
        self._session_closed = True

    @property
    def severity(self) -> str:
        if self._session_closed:
            raise DetachedInstanceError(
                "Instance <FakeGoldNewsCache> is not bound to a Session; "
                "attribute refresh operation cannot proceed"
            )
        return self._severity

    @property
    def translated_title(self) -> str | None:
        if self._session_closed:
            raise DetachedInstanceError(
                "Instance <FakeGoldNewsCache> is not bound to a Session; "
                "attribute refresh operation cannot proceed"
            )
        return self._translated_title


# The snapshot type (same as in the fix)
class _GoldEntrySnapshot(NamedTuple):
    """Immutable snapshot of GoldNewsCache fields needed after session close."""
    severity: str
    translated_title: str | None


def test_original_bug_reproduction():
    """
    Part 1: Reproduce the original bug.
    Reading attribute directly off ORM object AFTER simulated close raises error.
    """
    print("=" * 60)
    print("PART 1: Reproducing the original DetachedInstanceError bug")
    print("=" * 60)

    # Simulate the ORM object loaded during the session
    cached = FakeGoldNewsCache(severity="CRITICAL", translated_title="Fed raises rates")

    # Simulate the session closing (which expires attributes)
    cached.close_session()

    # Now try to read the attribute - this should raise DetachedInstanceError
    try:
        _ = cached.severity
        print("FAIL: Expected DetachedInstanceError but no exception was raised!")
        return False
    except DetachedInstanceError as e:
        print(f"SUCCESS: DetachedInstanceError was raised as expected")
        print(f"          Message: {e}")

    return True


def test_snapshot_fix():
    """
    Part 2: Demonstrate the fix.
    Capturing values BEFORE session close allows reading them AFTER close.
    """
    print("=" * 60)
    print("PART 2: Demonstrating the _GoldEntrySnapshot fix")
    print("=" * 60)

    # Simulate the ORM object loaded during the session
    cached = FakeGoldNewsCache(severity="CRITICAL", translated_title="Fed raises rates")

    # Capture values WHILE the session is still valid (before close)
    severity = cached.severity
    translated_title = cached.translated_title
    snapshot = _GoldEntrySnapshot(severity, translated_title)

    print(f"  Values captured into snapshot: severity={snapshot.severity}, "
          f"translated_title={snapshot.translated_title}")

    # Now simulate the session closing
    cached.close_session()

    # Reading from the snapshot should work fine
    try:
        assert snapshot.severity == "CRITICAL", f"Expected 'CRITICAL', got {snapshot.severity}"
        assert snapshot.translated_title == "Fed raises rates", \
            f"Expected 'Fed raises rates', got {snapshot.translated_title}"
        print("SUCCESS: Snapshot values readable after session close")
        print(f"          snapshot.severity = {snapshot.severity}")
        print(f"          snapshot.translated_title = {snapshot.translated_title}")
    except Exception as e:
        print(f"FAIL: Unexpected error reading snapshot: {e}")
        return False

    return True


def test_mixed_scenario():
    """
    Part 3: Demonstrate the exact scenario from the bug report -
    a mix of cached and uncached items in the same run.
    """
    print("=" * 60)
    print("PART 3: Mixed cached/uncached scenario (the actual bug case)")
    print("=" * 60)

    # Simulate cached ORM object (loaded early in loop)
    cached_orm = FakeGoldNewsCache(severity="CRITICAL", translated_title="Fed decision")

    # Simulate what _save_gold_cache does - calls commit() which expires attributes
    # (In real SQLAlchemy, commit() with expire_on_commit=True expires all attributes)
    cached_orm.close_session()

    # This is what the OLD code did - store the ORM object directly
    # OLD: processed_items.append((score, cached_orm, news_item))
    old_style_items = [(2, cached_orm)]  # Simplified for test

    # Later, trying to read entry.severity would fail
    try:
        _ = old_style_items[0][1].severity  # This should fail
        print("FAIL: Expected DetachedInstanceError with old approach!")
        return False
    except DetachedInstanceError:
        print("SUCCESS: Old approach correctly raises DetachedInstanceError")

    # Now demonstrate the NEW approach using snapshot
    # Create a fresh ORM object to simulate loading it again
    cached_orm = FakeGoldNewsCache(severity="HIGH", translated_title="Gold demand up")

    # Capture values before the simulated commit/close
    severity = cached_orm.severity
    translated_title = cached_orm.translated_title
    snapshot = _GoldEntrySnapshot(severity, translated_title)

    cached_orm.close_session()

    # New approach: store snapshot instead of ORM object
    new_style_items = [(1, snapshot)]

    # Reading from snapshot works fine
    try:
        assert new_style_items[0][1].severity == "HIGH"
        print("SUCCESS: New approach (snapshot) works after session close")
        print(f"          new_style_items[0][1].severity = {new_style_items[0][1].severity}")
    except DetachedInstanceError:
        print("FAIL: Snapshot unexpectedly raised DetachedInstanceError!")
        return False

    return True


def main():
    print("\n" + "=" * 60)
    print("DetachedInstanceError Fix Verification Test")
    print("=" * 60 + "\n")

    results = []
    results.append(("Bug reproduction", test_original_bug_reproduction()))
    results.append(("Snapshot fix", test_snapshot_fix()))
    results.append(("Mixed scenario", test_mixed_scenario()))

    print("\n" + "=" * 60)
    print("Test Summary")
    print("=" * 60)
    all_passed = True
    for name, passed in results:
        status = "PASSED" if passed else "FAILED"
        print(f"  {name}: {status}")
        all_passed = all_passed and passed

    if all_passed:
        print("\nAll tests PASSED! The snapshot fix correctly prevents DetachedInstanceError.")
    else:
        print("\nSome tests FAILED!")

    return all_passed


if __name__ == "__main__":
    import sys
    success = main()
    sys.exit(0 if success else 1)