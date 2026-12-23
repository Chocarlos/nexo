from __future__ import annotations

import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from nexo.patch_record import PatchRecord, PatchRecordStore, hash_paths


class PatchRecordTests(unittest.TestCase):
    def test_create_and_change_detection(self) -> None:
        record = PatchRecord.create(
            mission_id="job_1",
            affected_paths=("a.py",),
            pre_patch_hash={"a.py": "aaa"},
            post_patch_hash={"a.py": "bbb"},
            risk_class="FILE_WRITE",
            validation_level=2,
        )
        self.assertTrue(record.patch_id.startswith("patch_"))
        self.assertTrue(record.changed)
        self.assertEqual(record.validation_level, 2)
        self.assertTrue(record.rollback_available)

    def test_no_change_when_hashes_equal(self) -> None:
        record = PatchRecord.create(
            mission_id="m",
            affected_paths=("a.py",),
            pre_patch_hash={"a.py": "x"},
            post_patch_hash={"a.py": "x"},
            risk_class="FILE_WRITE",
        )
        self.assertFalse(record.changed)

    def test_with_validation_and_rollback_transitions(self) -> None:
        record = PatchRecord.create(
            mission_id="m",
            affected_paths=("a.py",),
            pre_patch_hash={},
            post_patch_hash={},
            risk_class="FILE_WRITE",
        )
        validated = record.with_validation("PASS", validation_level=3)
        self.assertEqual(validated.validation_result, "PASS")
        self.assertEqual(validated.validation_level, 3)
        rolled = validated.with_rollback(status="rolled_back", reason="tests failed")
        self.assertEqual(rolled.rollback_status, "rolled_back")
        self.assertFalse(rolled.rollback_available)
        self.assertTrue(rolled.rollback_timestamp)

    def test_rollback_reason_is_redacted(self) -> None:
        record = PatchRecord.create(
            mission_id="m",
            affected_paths=(),
            pre_patch_hash={},
            post_patch_hash={},
            risk_class="FILE_WRITE",
        )
        rolled = record.with_rollback(
            status="rolled_back",
            reason="api_key=sk-abcdefgh12345678 leaked",
        )
        self.assertNotIn("sk-abcdefgh12345678", rolled.rollback_reason)
        self.assertIn("REDACTED", rolled.rollback_reason)

    def test_restore_metadata_checks_container_types_and_keeps_legacy_defaults(self) -> None:
        older_payload: dict[str, object] = {"post_patch_hash": {"a.py": "initial"}}
        legacy = PatchRecord.from_dict(older_payload)
        self.assertEqual(legacy.rollback_scope, ())
        self.assertEqual(legacy.expected_current_hash, {"a.py": "initial"})

        current = PatchRecord.from_dict(
            {
                **older_payload,
                "rollback_scope": ["a.py"],
                "restore_head_hash": {"a.py": "partial"},
            }
        )
        self.assertEqual(current.rollback_scope, ("a.py",))
        self.assertEqual(current.expected_current_hash, {"a.py": "partial"})
        self.assertEqual(PatchRecord.from_dict(current.to_dict()), current)

        for field, invalid in (("rollback_scope", "a.py"), ("restore_head_hash", {"a.py": True})):
            with self.subTest(field=field), self.assertRaises(ValueError):
                PatchRecord.from_dict({**older_payload, field: invalid})

    def test_hash_paths_roundtrip(self) -> None:
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "f.txt").write_text("hello", encoding="utf-8")
            digests = hash_paths(root, ("f.txt", "missing.txt"))
            self.assertTrue(digests["f.txt"])
            self.assertEqual(digests["missing.txt"], "")

    def test_store_persists_and_lists_by_mission(self) -> None:
        with TemporaryDirectory() as tmp:
            store = PatchRecordStore.for_data_dir(Path(tmp))
            r1 = PatchRecord.create(
                mission_id="job_A",
                affected_paths=("x.py",),
                pre_patch_hash={},
                post_patch_hash={},
                risk_class="FILE_WRITE",
            )
            r2 = PatchRecord.create(
                mission_id="job_B",
                affected_paths=("y.py",),
                pre_patch_hash={},
                post_patch_hash={},
                risk_class="FILE_CREATE",
            )
            store.record(r1, event="applied")
            store.record(r2, event="applied")
            store.record(r1.with_validation("PASS"), event="validated")

            for_a = store.list_for_mission("job_A")
            self.assertEqual(len(for_a), 1)
            self.assertEqual(for_a[0].validation_result, "PASS")
            self.assertEqual(len(store.list_all()), 2)
            log = store.audit_log()
            self.assertEqual(len(log), 3)
            self.assertEqual(log[-1]["event"], "validated")

    def test_store_reload_from_disk(self) -> None:
        with TemporaryDirectory() as tmp:
            store = PatchRecordStore.for_data_dir(Path(tmp))
            record = PatchRecord.create(
                mission_id="m",
                affected_paths=("z.py",),
                pre_patch_hash={},
                post_patch_hash={},
                risk_class="FILE_WRITE",
            )
            store.record(record)
            reloaded = PatchRecordStore.for_data_dir(Path(tmp))
            fetched = reloaded.get(record.patch_id)
            self.assertIsNotNone(fetched)
            assert fetched is not None
            self.assertEqual(fetched.mission_id, "m")
