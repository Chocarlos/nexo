"""GAP-NEXO-004: restore gated real desde snapshots persistidos.

Verifica que apply persiste un pre-image reversible ligado al patch_id, que
restore lo revierte byte-exacto, que bloquea si el mundo cambio (hash mismatch),
que requiere aprobacion, y que el store es opt-in + content-addressable + a prueba
de corrupcion/traversal.
"""

from __future__ import annotations

import os
import shutil
import stat
import unittest
from pathlib import Path
from uuid import uuid4


def _fs_honors_chmod(directory: Path) -> bool:
    """True si el filesystem respeta chmod.

    En WSL, /mnt/c (DrvFs) NO lo respeta (reporta 0o777 y chmod es no-op), asi
    que las aserciones de modo 0o600/0o700 solo tienen sentido donde el fs puede
    enforzar permisos (ext4 en CI, POSIX real). No oculta ningun bug: en DrvFs
    los permisos no son enforzables por el SO, es una limitacion del filesystem.
    """
    if os.name != "posix":
        return False
    probe = directory / f".chmod_probe_{uuid4().hex}"
    try:
        probe.write_text("x", encoding="utf-8")
        os.chmod(probe, 0o600)
        return stat.S_IMODE(probe.stat().st_mode) == 0o600
    except OSError:
        return False
    finally:
        probe.unlink(missing_ok=True)


from nexo.activity import ActivityLogger
from nexo.inventory import ProjectInventory
from nexo.patch_record import PatchRecordStore
from nexo.patch_snapshot_store import PatchSnapshotStore, patch_snapshots_enabled
from nexo.patcher import PatchSnapshot, PendingPatch, ProposedFileChange, RepoPatcher, SnapshotEntry
from nexo.post_patch import PostPatchVerifier
from nexo.project_context import ProjectContextManager
from nexo.shell_runner import SafeShellRunner
from nexo.tools import AgentToolRegistry
from nexo.validator import ResponseValidator

_ORIGINAL = "def value():\n    return 1\n"
_PATCHED = "def value():\n    return 2\n"


class PatchRestoreTests(unittest.TestCase):
    def setUp(self) -> None:
        workspace_root = Path(__file__).resolve().parents[1]
        self.root = workspace_root / ".test_tmp" / f"restore-{uuid4().hex}"
        self.root.mkdir(parents=True, exist_ok=True)
        (self.root / ".git").mkdir()
        (self.root / "app.py").write_text(_ORIGINAL, encoding="utf-8")
        self.project_context = ProjectContextManager(self.root, ".chatbot_data")
        self.inventory = ProjectInventory(
            project_context=self.project_context,
            index_file=self.project_context.profile.index_file,
            max_file_chars=8000,
        )
        self.inventory.refresh()
        data_dir = self.project_context.profile.data_dir
        self.record_store = PatchRecordStore.for_data_dir(data_dir)
        self.snapshot_store = PatchSnapshotStore.for_data_dir(data_dir)
        self.patcher = RepoPatcher(
            self.project_context,
            record_store=self.record_store,
            snapshot_store=self.snapshot_store,
        )

    def tearDown(self) -> None:
        shutil.rmtree(self.root, ignore_errors=True)

    def _apply(self, content: str = _PATCHED) -> str:
        pending = PendingPatch(
            changes=(ProposedFileChange(path="app.py", content=content, language="python", operation="replace"),)
        )
        pre = self.patcher.pre_hashes_for(pending)
        applied = self.patcher.apply(pending)
        record = self.patcher.record_apply(pending, applied, pre_hashes=pre)
        assert record is not None
        return record.patch_id

    def test_apply_persists_snapshot(self) -> None:
        patch_id = self._apply()
        self.assertTrue(self.snapshot_store.has(patch_id))
        self.assertEqual((self.root / "app.py").read_text(encoding="utf-8"), _PATCHED)

    def test_restore_reverts_byte_exact(self) -> None:
        patch_id = self._apply()
        result, reason = self.patcher.restore_patch_by_id(patch_id)
        self.assertIsNotNone(result)
        self.assertEqual(reason, "")
        self.assertEqual((self.root / "app.py").read_text(encoding="utf-8"), _ORIGINAL)

    def test_restore_blocks_when_world_moved(self) -> None:
        patch_id = self._apply()
        # Alguien edito el archivo DESPUES del patch: restaurar clobbearia eso.
        (self.root / "app.py").write_text("def value():\n    return 999\n", encoding="utf-8")
        result, reason = self.patcher.restore_patch_by_id(patch_id)
        self.assertIsNone(result)
        self.assertEqual(reason, "hash_mismatch_world_moved")

    def test_restore_disabled_without_store(self) -> None:
        patcher = RepoPatcher(self.project_context, record_store=self.record_store)  # sin snapshot_store
        result, reason = patcher.restore_patch_by_id("patch_whatever")
        self.assertIsNone(result)
        self.assertEqual(reason, "snapshot_store_disabled")

    def test_restore_unknown_patch_id(self) -> None:
        result, reason = self.patcher.restore_patch_by_id("patch_doesnotexist")
        self.assertIsNone(result)
        self.assertEqual(reason, "snapshot_unavailable")

    # -- Store en aislamiento ------------------------------------------------ #

    def test_store_roundtrip_byte_exact(self) -> None:
        snap = PatchSnapshot(
            entries=(
                SnapshotEntry(path="a.py", existed=True, content="x = 1\n"),
                SnapshotEntry(path="new.py", existed=False, content=""),
            )
        )
        self.snapshot_store.put("patch_abc123", snap)
        loaded = self.snapshot_store.get("patch_abc123")
        self.assertIsNotNone(loaded)
        assert loaded is not None
        by_path = {e.path: e for e in loaded.entries}
        self.assertEqual(by_path["a.py"].content, "x = 1\n")
        self.assertTrue(by_path["a.py"].existed)
        self.assertFalse(by_path["new.py"].existed)

    def test_store_detects_blob_corruption(self) -> None:
        snap = PatchSnapshot(entries=(SnapshotEntry(path="a.py", existed=True, content="secret = 1\n"),))
        self.snapshot_store.put("patch_corrupt", snap)
        # Corrompe el unico blob.
        for blob in self.snapshot_store.blobs_dir.iterdir():
            blob.write_text("TAMPERED\n", encoding="utf-8")
        self.assertIsNone(self.snapshot_store.get("patch_corrupt"))

    def test_store_rejects_traversal_patch_id(self) -> None:
        snap = PatchSnapshot(entries=())
        with self.assertRaises(ValueError):
            self.snapshot_store.put("../evil", snap)
        self.assertFalse(self.snapshot_store.has("../evil"))
        self.assertIsNone(self.snapshot_store.get("../evil"))

    def test_flag_is_opt_in_off_by_default(self) -> None:
        # Sin el env var, el store no se cablea en produccion.
        self.assertFalse(patch_snapshots_enabled())

    def test_store_files_are_private(self) -> None:
        # NX-17: los pre-images pueden contener secretos -> owner-only en disco.
        snap = PatchSnapshot(entries=(SnapshotEntry(path="a.py", existed=True, content="secret = 1\n"),))
        self.snapshot_store.put("patch_priv", snap)
        # Escritura atomica: sin temporales huerfanos (en TODO filesystem).
        self.assertEqual(list(self.snapshot_store.base_dir.glob("*.tmp")), [])
        self.assertEqual(list(self.snapshot_store.blobs_dir.glob("*.tmp")), [])
        if _fs_honors_chmod(self.snapshot_store.base_dir):
            manifest = self.snapshot_store.base_dir / "patch_priv.json"
            self.assertEqual(stat.S_IMODE(manifest.stat().st_mode), 0o600)
            for blob in self.snapshot_store.blobs_dir.iterdir():
                self.assertEqual(stat.S_IMODE(blob.stat().st_mode), 0o600)
            self.assertEqual(stat.S_IMODE(self.snapshot_store.base_dir.stat().st_mode), 0o700)
            self.assertEqual(stat.S_IMODE(self.snapshot_store.blobs_dir.stat().st_mode), 0o700)

    def test_snapshot_store_not_referenced_by_egress_surfaces(self) -> None:
        # NX-17: invariante de no-egress anclada. El contenido del snapshot nunca
        # debe alcanzar reports/HTTP/MCP; ninguna superficie de egress referencia
        # el store.
        import re

        package_dir = Path(__file__).resolve().parents[1] / "nexo"
        surfaces = [
            *(package_dir / "http_handlers").glob("*.py"),
            package_dir / "reporting.py",
            package_dir / "http_routes_runtime.py",
        ]
        pattern = re.compile(r"snapshot_store|PatchSnapshotStore|blobs_dir")
        offenders = [
            path.name for path in surfaces if path.exists() and pattern.search(path.read_text(encoding="utf-8"))
        ]
        self.assertEqual(offenders, [], f"superficie de egress referencia el snapshot store: {offenders}")

    def test_restore_tool_returns_only_paths_not_content(self) -> None:
        import json

        patch_id = self._apply()
        registry = self._registry()
        ok = registry.execute("restore_patch", patch_id=patch_id, approved=True)
        self.assertTrue(ok.ok)
        # El payload es solo rutas/estado, nunca el contenido del pre-image.
        self.assertEqual(set(ok.artifacts.keys()), {"restored_paths", "patch_id"})
        serialized = json.dumps(ok.artifacts) + ok.output
        self.assertNotIn("return 1", serialized)
        self.assertNotIn("return 2", serialized)

    # -- Gate de aprobacion via el tool -------------------------------------- #

    def _registry(self) -> AgentToolRegistry:
        shell_runner = SafeShellRunner(self.project_context.profile.root_path, timeout_seconds=20)
        validator = ResponseValidator(
            project_context=self.project_context, inventory=self.inventory, patcher=self.patcher
        )
        return AgentToolRegistry(
            project_context=self.project_context,
            inventory=self.inventory,
            patcher=self.patcher,
            shell_runner=shell_runner,
            verifier=PostPatchVerifier(
                inventory=self.inventory,
                validator=validator,
                shell_runner=shell_runner,
                activity_logger=ActivityLogger(self.project_context.profile.log_file),
            ),
        )

    def test_tool_requires_approval(self) -> None:
        patch_id = self._apply()
        registry = self._registry()
        # Reach the handler's own gate; unknown/external sources hit the central backstop first.
        blocked = registry.execute("restore_patch", patch_id=patch_id, _source="turn_prepass")
        self.assertEqual(blocked.status, "blocked")
        self.assertEqual(blocked.blocked_reason, "restore_requires_approval")
        self.assertTrue(blocked.requires_approval)
        # El archivo NO se toco.
        self.assertEqual((self.root / "app.py").read_text(encoding="utf-8"), _PATCHED)

    def test_tool_external_surface_blocked_by_backstop(self) -> None:
        patch_id = self._apply()
        registry = self._registry()
        blocked = registry.execute("restore_patch", patch_id=patch_id, _source="http")
        # El backstop central (GAP-007) bloquea antes que el handler.
        self.assertEqual(blocked.status, "blocked")
        self.assertEqual(blocked.blocked_reason, "approval_required_external_surface")

    def test_tool_restores_with_approval(self) -> None:
        patch_id = self._apply()
        registry = self._registry()
        ok = registry.execute("restore_patch", patch_id=patch_id, approved=True)
        self.assertTrue(ok.ok)
        self.assertEqual((self.root / "app.py").read_text(encoding="utf-8"), _ORIGINAL)

    def test_tool_empty_patch_id_blocked(self) -> None:
        registry = self._registry()
        blocked = registry.execute("restore_patch", patch_id="", approved=True)
        self.assertEqual(blocked.status, "blocked")
        self.assertEqual(blocked.blocked_reason, "patch_id_required")

    def test_tool_unavailable_snapshot_reason_surfaced(self) -> None:
        registry = self._registry()
        blocked = registry.execute("restore_patch", patch_id="patch_nope", approved=True)
        self.assertEqual(blocked.status, "blocked")
        self.assertEqual(blocked.blocked_reason, "snapshot_unavailable")

    # -- Ramas de restore_patch_by_id ---------------------------------------- #

    def test_restore_empty_patch_id(self) -> None:
        result, reason = self.patcher.restore_patch_by_id("   ")
        self.assertIsNone(result)
        self.assertEqual(reason, "patch_id_required")

    def test_restore_blocked_by_workspace_lock(self) -> None:
        patch_id = self._apply()

        class _Locks:
            def conflicting_write_locks(self, paths, *, exclude_job_id=""):
                return [object()]  # hay conflicto

        self.patcher.workspace_locks = _Locks()
        result, reason = self.patcher.restore_patch_by_id(patch_id)
        self.assertIsNone(result)
        self.assertEqual(reason, "workspace_locked")
        # El archivo NO se restauro (sigue parcheado).
        self.assertEqual((self.root / "app.py").read_text(encoding="utf-8"), _PATCHED)

    def test_restore_lock_check_failure_fails_closed(self) -> None:
        patch_id = self._apply()

        class _BrokenLocks:
            def conflicting_write_locks(self, paths, *, exclude_job_id=""):
                raise RuntimeError("lock backend down")

        self.patcher.workspace_locks = _BrokenLocks()
        result, reason = self.patcher.restore_patch_by_id(patch_id)
        self.assertIsNone(result)
        self.assertEqual(reason, "lock_check_failed")

    def test_persist_snapshot_failure_does_not_break_apply(self) -> None:
        # _persist_apply_snapshot nunca rompe apply/record_apply (try/except).
        class _BoomStore:
            def put(self, patch_id, snapshot):
                raise OSError("disk full")

        self.patcher.snapshot_store = _BoomStore()
        patch_id = self._apply()  # no debe lanzar
        self.assertTrue(patch_id)
        self.assertEqual((self.root / "app.py").read_text(encoding="utf-8"), _PATCHED)


if __name__ == "__main__":  # pragma: no cover
    unittest.main()
