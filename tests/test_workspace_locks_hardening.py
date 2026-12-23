from __future__ import annotations

import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from tempfile import TemporaryDirectory

import nexo.workspace_locks as wl
from nexo.workspace_locks import WorkspaceLockManager


class FakeClock:
    def __init__(self) -> None:
        self.current = datetime(2026, 1, 1, tzinfo=timezone.utc)

    def __call__(self) -> datetime:
        return self.current

    def advance(self, seconds: int) -> None:
        self.current += timedelta(seconds=seconds)


class CrossProcessLockFailClosedTests(unittest.TestCase):
    """Regression tests for the TOCTOU / cross-process-lock hardening.

    Mutating operations must fail closed when the OS-level guard is unavailable.
    Diagnostic reads may degrade to the in-process lock only.
    """

    def _mgr(self, tmp: str) -> WorkspaceLockManager:
        return WorkspaceLockManager.for_data_dir(Path(tmp))

    def test_acquire_fails_closed_when_guard_file_open_fails(self) -> None:
        """If the sidecar .lock file cannot be opened, acquire must not mutate."""
        with TemporaryDirectory() as tmp:
            mgr = self._mgr(tmp)
            guard_path = mgr._guard_file

            real_open = Path.open

            def fake_open(self_path: Path, *args, **kwargs):  # type: ignore[no-untyped-def]
                if self_path == guard_path:
                    raise OSError("guard file unavailable")
                return real_open(self_path, *args, **kwargs)

            original = Path.open
            Path.open = fake_open  # type: ignore[assignment]
            try:
                with self.assertRaises(wl.WorkspaceLockStateError):
                    mgr.acquire(job_id="A", targets=("a.py",), mode="write")
            finally:
                Path.open = original  # type: ignore[assignment]

            self.assertEqual(len(mgr.list_locks()), 0)

    def test_acquire_fails_closed_when_os_lock_primitive_raises(self) -> None:
        """If msvcrt.locking / fcntl.flock raises OSError, acquire must not mutate."""
        with TemporaryDirectory() as tmp:
            mgr = self._mgr(tmp)

            if wl.msvcrt is not None:
                owner, attr = wl.msvcrt, "locking"
            elif wl.fcntl is not None:
                owner, attr = wl.fcntl, "flock"
            else:
                self.skipTest("No OS-level file locking primitive on this platform")
                return

            original = getattr(owner, attr)

            def boom(*args, **kwargs):  # type: ignore[no-untyped-def]
                raise OSError("os lock unavailable")

            setattr(owner, attr, boom)
            try:
                with self.assertRaises(wl.WorkspaceLockStateError):
                    mgr.acquire(job_id="A", targets=("a.py",), mode="write")
            finally:
                setattr(owner, attr, original)

            self.assertEqual(len(mgr.list_locks()), 0)
            self.assertTrue(mgr.acquire(job_id="A", targets=("a.py",), mode="write").ok)
            released = mgr.release_job("A")
            self.assertEqual(len(released), 1)
            self.assertEqual(len(mgr.list_locks()), 0)

    def test_diagnostic_reads_degrade_under_persistent_os_lock_failure(self) -> None:
        """A guard failure must still allow read-only diagnostics without granting writes."""
        with TemporaryDirectory() as tmp:
            mgr = self._mgr(tmp)
            self.assertTrue(mgr.acquire(job_id="A", targets=("a.py",), mode="write").ok)

            if wl.msvcrt is not None:
                owner, attr = wl.msvcrt, "locking"
            elif wl.fcntl is not None:
                owner, attr = wl.fcntl, "flock"
            else:
                self.skipTest("No OS-level file locking primitive on this platform")
                return

            original = getattr(owner, attr)

            def boom(*args, **kwargs):  # type: ignore[no-untyped-def]
                raise OSError("os lock permanently unavailable")

            setattr(owner, attr, boom)
            try:
                self.assertEqual(len(mgr.list_locks()), 1)
                with self.assertRaises(wl.WorkspaceLockStateError):
                    mgr.acquire(job_id="B", targets=("b.py",), mode="write")
                with self.assertRaises(wl.WorkspaceLockStateError):
                    mgr.release_job("A")
            finally:
                setattr(owner, attr, original)
            self.assertEqual(len(mgr.release_job("A")), 1)


class WorkspaceLeaseFencingTests(unittest.TestCase):
    def _mgr(self, tmp: str, clock: FakeClock) -> WorkspaceLockManager:
        return WorkspaceLockManager(Path(tmp) / "workspace_locks.json", clock=clock)

    def test_clock_expired_lock_does_not_auto_admit_second_writer(self) -> None:
        with TemporaryDirectory() as tmp:
            clock = FakeClock()
            mgr = self._mgr(tmp, clock)
            acquired = mgr.acquire(job_id="A", targets=("shared.py",), mode="write", lease_seconds=5)
            self.assertTrue(acquired.ok)
            clock.advance(6)

            self.assertTrue(mgr.list_locks()[0].is_expired_at(clock()))
            blocked = mgr.acquire(job_id="B", targets=("shared.py",), mode="write", lease_seconds=5)

            self.assertFalse(blocked.ok)
            self.assertEqual(blocked.conflicts[0].owner_job_id, "A")
            self.assertTrue(mgr.validate_ownership("A", lock_result=acquired.to_dict()))

    def test_heartbeat_renews_tokenized_lease(self) -> None:
        with TemporaryDirectory() as tmp:
            clock = FakeClock()
            mgr = self._mgr(tmp, clock)
            acquired = mgr.acquire(job_id="A", targets=("shared.py",), mode="write", lease_seconds=5)
            lock_result = acquired.to_dict()
            clock.advance(4)

            renewed = mgr.heartbeat_job("A", lock_result=lock_result, lease_seconds=5)
            clock.advance(2)

            self.assertIsNotNone(renewed)
            assert renewed is not None
            self.assertEqual(len(renewed), 1)
            self.assertFalse(mgr.list_locks()[0].is_expired_at(clock()))
            self.assertFalse(mgr.acquire(job_id="B", targets=("shared.py",), mode="write").ok)

    def test_old_token_cannot_renew_release_or_validate_after_takeover_generation(self) -> None:
        with TemporaryDirectory() as tmp:
            clock = FakeClock()
            mgr = self._mgr(tmp, clock)
            first = mgr.acquire(job_id="A", targets=("shared.py",), mode="write", lease_seconds=5)
            old_result = first.to_dict()
            old_generation = first.acquired[0].generation
            clock.advance(6)
            self.assertEqual(len(mgr.prune_expired()), 1)

            second = mgr.acquire(job_id="A", targets=("shared.py",), mode="write", lease_seconds=5)

            self.assertTrue(second.ok)
            self.assertGreater(second.acquired[0].generation, old_generation)
            self.assertIsNone(mgr.heartbeat_job("A", lock_result=old_result, lease_seconds=5))
            self.assertEqual(mgr.release_job("A", lock_result=old_result), ())
            self.assertFalse(mgr.validate_ownership("A", lock_result=old_result))
            self.assertEqual(len(mgr.list_locks()), 1)
            self.assertEqual(mgr.list_locks()[0].generation, second.acquired[0].generation)

    def test_fences_survive_manager_restart(self) -> None:
        with TemporaryDirectory() as tmp:
            clock = FakeClock()
            first_manager = self._mgr(tmp, clock)
            acquired = first_manager.acquire(job_id="A", targets=("shared.py",), mode="write", lease_seconds=30)
            lock_result = acquired.to_dict()

            restarted = self._mgr(tmp, clock)
            blocked = restarted.acquire(job_id="B", targets=("shared.py",), mode="write", lease_seconds=30)

            self.assertTrue(restarted.validate_ownership("A", lock_result=lock_result))
            self.assertFalse(blocked.ok)
            self.assertEqual(blocked.conflicts[0].generation, acquired.acquired[0].generation)

    def test_generation_stays_monotonic_after_partial_prune(self) -> None:
        with TemporaryDirectory() as tmp:
            clock = FakeClock()
            mgr = self._mgr(tmp, clock)
            first = mgr.acquire(job_id="A", targets=("old.py",), mode="write", lease_seconds=5)
            second = mgr.acquire(job_id="B", targets=("live.py",), mode="write", lease_seconds=30)
            clock.advance(6)
            self.assertEqual(len(mgr.prune_expired()), 1)

            third = mgr.acquire(job_id="C", targets=("next.py",), mode="write", lease_seconds=30)

            self.assertGreater(second.acquired[0].generation, first.acquired[0].generation)
            self.assertGreater(third.acquired[0].generation, second.acquired[0].generation)

    def test_traversal_alias_targets_conflict_as_same_canonical_file(self) -> None:
        with TemporaryDirectory() as tmp:
            clock = FakeClock()
            mgr = self._mgr(tmp, clock)

            first = mgr.acquire(job_id="A", targets=("dir/../shared.py",), mode="write")
            second = mgr.acquire(job_id="B", targets=(r".\shared.py",), mode="write")

            self.assertTrue(first.ok)
            self.assertEqual(first.acquired[0].target, "shared.py")
            self.assertFalse(second.ok)
            self.assertEqual(second.conflicts[0].owner_job_id, "A")

    def test_workspace_lock_rejects_targets_traversing_above_workspace(self) -> None:
        with TemporaryDirectory() as tmp:
            clock = FakeClock()
            mgr = self._mgr(tmp, clock)

            with self.assertRaises(ValueError):
                mgr.acquire(job_id="A", targets=("nested/../../escape.py",), mode="write")
            with self.assertRaises(ValueError):
                mgr.acquire(job_id="A", targets=("C:outside.txt",), mode="write")

    def test_validate_write_access_requires_current_write_fence_covering_paths(self) -> None:
        with TemporaryDirectory() as tmp:
            clock = FakeClock()
            mgr = self._mgr(tmp, clock)
            acquired = mgr.acquire(job_id="A", targets=("src",), mode="write", lease_seconds=5)
            lock_result = acquired.to_dict()

            self.assertTrue(mgr.validate_write_access("A", targets=("src/../src/app.py",), lock_result=lock_result))
            self.assertFalse(mgr.validate_write_access("A", targets=("other.py",), lock_result=lock_result))

            clock.advance(6)
            self.assertEqual(len(mgr.prune_expired()), 1)
            replacement = mgr.acquire(job_id="A", targets=("src",), mode="write", lease_seconds=5)

            self.assertTrue(replacement.ok)
            self.assertFalse(mgr.validate_write_access("A", targets=("src/app.py",), lock_result=lock_result))

    def test_corrupt_lock_file_blocks_acquire_without_overwrite(self) -> None:
        with TemporaryDirectory() as tmp:
            clock = FakeClock()
            mgr = self._mgr(tmp, clock)
            bad_text = "{not json"
            mgr.lock_file.write_text(bad_text, encoding="utf-8")

            with self.assertRaises(wl.WorkspaceLockStateError):
                mgr.acquire(job_id="A", targets=("shared.py",), mode="write")

            self.assertEqual(mgr.lock_file.read_text(encoding="utf-8"), bad_text)

    def test_invalid_lock_document_blocks_reads(self) -> None:
        with TemporaryDirectory() as tmp:
            clock = FakeClock()
            mgr = self._mgr(tmp, clock)
            mgr.lock_file.write_text('{"locks": "not-a-list"}', encoding="utf-8")

            with self.assertRaises(wl.WorkspaceLockStateError):
                mgr.list_locks()


if __name__ == "__main__":
    unittest.main()
