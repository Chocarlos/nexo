"""Tests for the central field-aware redaction helper (GAP-NEXO-006).

Verifies:
- ``redact_before_persist`` preserves structural fields (ids/paths/hashes/digests)
  while redacting free-text and unknown fields (fail-closed);
- the storage layer (``atomic_write_json(redact=True)`` + ``JsonlStore.append``)
  no longer clobbers hashes (the latent ``prompt_prefix_hash`` bug) yet still
  redacts secrets;
- the previously-raw mission sink (``MissionController.save``) now redacts.

Secret-shaped values are synthetic placeholders, never real credentials.
"""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from nexo.autonomy import AgentMission, MissionController
from nexo.redaction import redact_before_persist
from nexo.runtime.storage import _redact_job_payload
from nexo.skills.execution import initialize_skill_artifacts, scope_for_job
from nexo.storage import JsonlStore, atomic_write_json

FAKE_TOKEN = "ghp_abc123ABC456def789GHI012jkl345MNO6"
# Well-known SHA-1 of the empty string (a hash, not a secret).
SHA1 = "da39a3ee5e6b4b0d3255bfef95601890afd80709"
# SHA-256 de b"" y de b"x": digests de integridad, no secretos.
SHA256 = "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855"
SHA256_B = "2d711642b726b04401627ca9fbac32f5c8530fb1903cc4db02258717921a4881"


class TestRedactBeforePersist(unittest.TestCase):
    def test_hash_field_preserved(self) -> None:
        out = redact_before_persist({"prompt_prefix_hash": SHA1})
        self.assertEqual(out, {"prompt_prefix_hash": SHA1})

    def test_structural_fields_preserved(self) -> None:
        payload = {"id": "job_1", "path": "a/b.py", "digest": SHA1, "token_hash": SHA1}
        self.assertEqual(redact_before_persist(payload), payload)

    def test_text_field_redacted(self) -> None:
        out = redact_before_persist({"objective": f"do {FAKE_TOKEN}"})
        self.assertNotIn(FAKE_TOKEN, out["objective"])

    def test_unknown_field_fail_closed(self) -> None:
        out = redact_before_persist({"weird_field": f"x {FAKE_TOKEN}"})
        self.assertNotIn(FAKE_TOKEN, out["weird_field"])

    def test_structural_list_items_preserved(self) -> None:
        out = redact_before_persist({"paths": ["a/b", "c/d"]})
        self.assertEqual(out["paths"], ["a/b", "c/d"])

    def test_delegated_job_payload_matches(self) -> None:
        # runtime.storage._redact_job_payload is now a thin wrapper.
        payload = {"objective": f"x {FAKE_TOKEN}", "job_id": "job_9"}
        out = _redact_job_payload(payload)
        self.assertNotIn(FAKE_TOKEN, out["objective"])
        self.assertEqual(out["job_id"], "job_9")


class TestStructuralCollections(unittest.TestCase):
    """NEXO-dqb.9 / PJM #0208: mapas y listas de digests no se clasifican por la clave de datos."""

    def test_digest_map_keyed_by_skill_id_preserved(self) -> None:
        payload = {"skill_digests": {"repository-exploration": SHA256, "code-review": SHA256_B}}
        self.assertEqual(redact_before_persist(payload), payload)

    def test_hash_maps_keyed_by_path_preserved(self) -> None:
        payload = {
            "pre_patch_hash": {"src/app.py": SHA256},
            "post_hashes": {"src/app.py": SHA256_B},
            "file_hashes": {"README.md": SHA256},
        }
        self.assertEqual(redact_before_persist(payload), payload)

    def test_digest_lists_preserved(self) -> None:
        payload = {"digests": [SHA256], "plugin_digests": [SHA256_B], "chunk_hashes": [SHA256]}
        self.assertEqual(redact_before_persist(payload), payload)

    def test_list_values_inside_structural_map_preserved(self) -> None:
        payload = {"path_hashes": {"src/app.py": [SHA256, SHA256_B]}}
        self.assertEqual(redact_before_persist(payload), payload)

    def test_structural_map_still_redacts_known_secret_shapes(self) -> None:
        out = redact_before_persist({"skill_digests": {"repository-exploration": FAKE_TOKEN}})
        self.assertNotIn(FAKE_TOKEN, json.dumps(out))

    def test_structural_map_still_redacts_nested_free_text(self) -> None:
        out = redact_before_persist({"skill_digests": {"repository-exploration": {"message": f"x {FAKE_TOKEN}"}}})
        self.assertNotIn(FAKE_TOKEN, json.dumps(out))

    def test_map_under_unknown_field_stays_fail_closed(self) -> None:
        out = redact_before_persist({"notes": {"repository-exploration": SHA256}})
        self.assertEqual(out, {"notes": {"repository-exploration": "[REDACTED_TOKEN]"}})

    def test_real_skill_artifacts_survive_the_persistence_redaction(self) -> None:
        artifacts: dict[str, object] = {}
        initialize_skill_artifacts(Path.cwd(), "inspect", artifacts, None)
        self.assertTrue(artifacts["skill_digests"])
        persisted = redact_before_persist(artifacts)
        self.assertIsInstance(persisted, dict)
        self.assertEqual(persisted["skill_digests"], artifacts["skill_digests"])  # type: ignore[index]
        self.assertEqual(persisted["skill_ids"], artifacts["skill_ids"])  # type: ignore[index]

    def test_skill_workspace_with_long_folder_name_preserved(self) -> None:
        payload = {"skill_workspace": "C:/Users/dev/Documents/mi-proyecto-con-nombre-muy-largo-2026-10-28-final"}
        self.assertEqual(redact_before_persist(payload), payload)

    def test_persisted_skill_scope_is_recoverable_in_a_long_named_workspace(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "mi-proyecto-con-nombre-muy-largo-2026-10-28-final"
            root.mkdir()
            artifacts: dict[str, object] = {}
            initialize_skill_artifacts(root, "inspect", artifacts, None)
            job = SimpleNamespace(job_id="job_1", artifacts=redact_before_persist(artifacts))
            scope = scope_for_job(job, None, root)
        self.assertEqual(scope.invalid_reason, "")
        self.assertTrue(scope.records)
        self.assertEqual(scope.root, root.resolve())


class TestStorageLayerRedaction(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_atomic_write_preserves_hash_redacts_text(self) -> None:
        target = self.tmp / "state.json"
        atomic_write_json(target, {"prompt_prefix_hash": SHA1, "summary": f"s {FAKE_TOKEN}"}, redact=True)
        data = json.loads(target.read_text(encoding="utf-8"))
        self.assertEqual(data["prompt_prefix_hash"], SHA1)  # bug fixed: hash survives
        self.assertNotIn(FAKE_TOKEN, data["summary"])

    def test_jsonl_append_preserves_hash_redacts_secret(self) -> None:
        store = JsonlStore(self.tmp / "workflow_trace.jsonl")
        store.append({"prompt_prefix_hash": SHA1, "objective": f"o {FAKE_TOKEN}"})
        raw = (self.tmp / "workflow_trace.jsonl").read_text(encoding="utf-8")
        self.assertIn(SHA1, raw)
        self.assertNotIn(FAKE_TOKEN, raw)


class TestMissionSinkRedaction(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_mission_save_redacts_and_preserves_id(self) -> None:
        controller = MissionController(data_dir=self.tmp)
        mission = AgentMission.create(
            objective=f"arreglar fuga {FAKE_TOKEN}",
            original_user_input=f"el token es {FAKE_TOKEN}",
        )
        controller.save(mission)
        path = self.tmp / "missions" / f"{mission.mission_id}.json"
        raw = path.read_text(encoding="utf-8")
        self.assertNotIn(FAKE_TOKEN, raw)  # was the one raw sink (GAP-006)
        data = json.loads(raw)
        self.assertEqual(data["mission_id"], mission.mission_id)  # structural preserved
        self.assertNotIn(FAKE_TOKEN, data["objective"])
        self.assertNotIn(FAKE_TOKEN, data["original_user_input"])


if __name__ == "__main__":  # pragma: no cover
    unittest.main()
