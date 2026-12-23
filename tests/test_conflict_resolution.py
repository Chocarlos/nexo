from __future__ import annotations

import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from nexo.conflict_resolution import ConflictResolutionManager, ConflictStateError
from nexo.workspace_locks import WorkspaceLockManager


class ConflictResolutionManagerTests(unittest.TestCase):
    def _setup_conflict(self, tmp: str):
        root = Path(tmp)
        locks = WorkspaceLockManager.for_data_dir(root)
        locks.acquire(job_id="owner", targets=("app.py",), mode="write")
        result = locks.acquire(job_id="blocked", targets=("app.py",), mode="write")
        manager = ConflictResolutionManager.for_data_dir(root, workspace_locks=locks)
        conflict = manager.register_conflict(
            job_id="blocked",
            targets=("app.py",),
            requested_mode="write",
            action_type="patch",
            risk_class="FILE_WRITE",
            lock_result=result,
        )
        return root, locks, manager, conflict

    def test_creates_conflict_from_lock_result(self) -> None:
        with TemporaryDirectory() as tmp:
            _, _, manager, conflict = self._setup_conflict(tmp)
            self.assertEqual(conflict.blocked_job_id, "blocked")
            self.assertEqual(conflict.conflicting_job_ids, ("owner",))
            self.assertEqual(conflict.state, "pending")
            self.assertEqual(len(manager.list_conflicts()), 1)

    def test_persists_and_reloads_conflicts(self) -> None:
        with TemporaryDirectory() as tmp:
            root, locks, manager, conflict = self._setup_conflict(tmp)
            manager.resolve(conflict.conflict_id, strategy="plan_without_write", reason="default seguro")

            reloaded = ConflictResolutionManager.for_data_dir(root, workspace_locks=locks)
            saved = reloaded.get_conflict(conflict.conflict_id)
            self.assertEqual(saved.strategy, "plan_without_write")
            self.assertEqual(saved.state, "plan_without_write")

    def test_corrupt_json_fails_closed_without_overwriting_file(self) -> None:
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "workspace_conflicts.json").write_text("{not-json", encoding="utf-8")
            manager = ConflictResolutionManager.for_data_dir(root)
            with self.assertRaises(ConflictStateError):
                manager.list_conflicts()
            self.assertEqual((root / "workspace_conflicts.json").read_text(encoding="utf-8"), "{not-json")

    def test_filters_by_job_id(self) -> None:
        with TemporaryDirectory() as tmp:
            _, _, manager, _ = self._setup_conflict(tmp)
            self.assertEqual(len(manager.list_conflicts(job_id="blocked")), 1)
            self.assertEqual(manager.list_conflicts(job_id="other"), ())

    def test_filters_by_state(self) -> None:
        with TemporaryDirectory() as tmp:
            _, _, manager, conflict = self._setup_conflict(tmp)
            manager.resolve(conflict.conflict_id, strategy="wait", reason="espera")
            waiting = manager.list_conflicts(state="waiting")
            self.assertEqual(len(waiting), 1)
            self.assertEqual(waiting[0].conflict_id, conflict.conflict_id)

    def test_resolves_with_wait(self) -> None:
        with TemporaryDirectory() as tmp:
            _, _, manager, conflict = self._setup_conflict(tmp)
            resolved = manager.resolve(conflict.conflict_id, strategy="wait", reason="en cola")
            self.assertEqual(resolved.state, "waiting")
            self.assertEqual(resolved.strategy, "wait")

    def test_resolves_with_plan_without_write(self) -> None:
        with TemporaryDirectory() as tmp:
            _, _, manager, conflict = self._setup_conflict(tmp)
            resolved = manager.resolve(conflict.conflict_id, strategy="plan_without_write", reason="sin escribir")
            self.assertEqual(resolved.state, "plan_without_write")
            self.assertTrue(resolved.resolved_at)

    def test_resolves_with_cancel_blocked(self) -> None:
        with TemporaryDirectory() as tmp:
            _, _, manager, conflict = self._setup_conflict(tmp)
            resolved = manager.resolve(conflict.conflict_id, strategy="cancel_blocked", reason="cancelada")
            self.assertEqual(resolved.state, "cancelled")
            self.assertEqual(resolved.strategy, "cancel_blocked")

    def test_generates_merge_plan(self) -> None:
        with TemporaryDirectory() as tmp:
            _, _, manager, conflict = self._setup_conflict(tmp)
            resolved = manager.resolve(conflict.conflict_id, strategy="merge_plan", reason="preparar merge")
            self.assertEqual(resolved.state, "merge_planned")
            self.assertIsNotNone(resolved.merge_plan)
            self.assertFalse(resolved.merge_plan.can_auto_apply)
            self.assertEqual(resolved.merge_plan.affected_targets, ("app.py",))

    def test_rejects_unknown_strategy(self) -> None:
        with TemporaryDirectory() as tmp:
            _, _, manager, conflict = self._setup_conflict(tmp)
            with self.assertRaises(ValueError):
                manager.resolve(conflict.conflict_id, strategy="bogus")

    def test_owner_release_marks_conflict(self) -> None:
        with TemporaryDirectory() as tmp:
            _, locks, manager, conflict = self._setup_conflict(tmp)
            manager.resolve(conflict.conflict_id, strategy="wait", reason="esperando lock")
            locks.release_job("owner")
            updated = manager.mark_owner_released("owner")
            self.assertEqual(len(updated), 1)
            self.assertEqual(updated[0].state, "owner_released")

    def test_register_is_idempotent_for_same_job_and_owner(self) -> None:
        with TemporaryDirectory() as tmp:
            root, locks, manager, first = self._setup_conflict(tmp)
            result = locks.acquire(job_id="blocked", targets=("app.py",), mode="write")
            second = manager.register_conflict(
                job_id="blocked",
                targets=("app.py",),
                requested_mode="write",
                action_type="patch",
                risk_class="FILE_WRITE",
                lock_result=result,
            )
            self.assertEqual(first.conflict_id, second.conflict_id)
            self.assertEqual(
                len(ConflictResolutionManager.for_data_dir(root, workspace_locks=locks).list_conflicts()), 1
            )


if __name__ == "__main__":
    unittest.main()
