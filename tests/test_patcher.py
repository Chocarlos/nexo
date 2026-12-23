from __future__ import annotations

import shutil
import unittest
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

from nexo.patcher import PatchOperation, PendingPatch, ProposedFileChange, RepoPatcher
from nexo.project_context import ProjectContextManager


class PatcherTests(unittest.TestCase):
    def setUp(self) -> None:
        workspace_root = Path(__file__).resolve().parents[1]
        self.root = workspace_root / ".test_tmp" / f"patcher-{uuid4().hex}"
        self.root.mkdir(parents=True, exist_ok=True)
        (self.root / ".git").mkdir(parents=True, exist_ok=True)
        (self.root / "example.py").write_text("print('hola')\n", encoding="utf-8")
        self.context = ProjectContextManager(self.root, ".chatbot_data")
        self.patcher = RepoPatcher(self.context)

    def tearDown(self) -> None:
        shutil.rmtree(self.root, ignore_errors=True)

    def test_extract_reads_path_marked_code_blocks(self) -> None:
        response = "Fix propuesto\n\n```python path=example.py\nprint('adios')\n```\n"

        pending_patch = self.patcher.extract(response)

        self.assertIsNotNone(pending_patch)
        assert pending_patch is not None
        self.assertEqual(pending_patch.paths, ("example.py",))
        self.assertIn("adios", pending_patch.changes[0].content)

    def test_extract_preserves_code_block_whitespace(self) -> None:
        response = "```text path=example.py\n  leading\n\ntrailing blanks  \n\n```\n"

        pending_patch = self.patcher.extract(response)

        self.assertIsNotNone(pending_patch)
        assert pending_patch is not None
        self.assertEqual(pending_patch.changes[0].content, "  leading\n\ntrailing blanks  \n\n")

    def test_patcher_rejects_path_traversal(self) -> None:
        pending_patch = self.patcher.extract("```python path=../evil.py\nprint('bad')\n```")

        self.assertIsNone(pending_patch)

    def test_patcher_handles_duplicate_path_blocks(self) -> None:
        response = "```python path=example.py\nprint('uno')\n```\n```python path=example.py\nprint('dos')\n```\n"

        pending_patch = self.patcher.extract(response)

        self.assertIsNone(pending_patch)

    def test_apply_writes_patch_to_disk(self) -> None:
        pending_patch = self.patcher.extract("```python path=example.py\nprint('adios')\n```")
        assert pending_patch is not None

        result = self.patcher.apply(pending_patch)

        self.assertEqual(result.applied_paths, ("example.py",))
        self.assertEqual((self.root / "example.py").read_text(encoding="utf-8"), "print('adios')\n")

    def test_apply_rollback_on_partial_failure(self) -> None:
        pending_patch = PendingPatch(
            changes=(
                ProposedFileChange(path="example.py", content="print('primero')\n"),
                ProposedFileChange(path="broken.py", content="print('rompe')\n"),
                ProposedFileChange(path="later.py", content="print('tercero')\n"),
            )
        )
        from nexo.filesystem_scope import GuardedParent

        broken_target = self.root / "broken.py"
        original_write = GuardedParent.atomic_write_text
        failed = False

        def flaky_atomic_write(guard: GuardedParent, text: str, *args, **kwargs) -> bool:
            nonlocal failed
            if (guard.directory / guard.leaf_name) == broken_target and not failed:
                failed = True
                raise OSError("permission denied")
            return original_write(guard, text, *args, **kwargs)

        with patch.object(GuardedParent, "atomic_write_text", autospec=True, side_effect=flaky_atomic_write):
            with self.assertRaises(OSError):
                self.patcher.apply(pending_patch)

        self.assertEqual((self.root / "example.py").read_text(encoding="utf-8"), "print('hola')\n")
        self.assertFalse((self.root / "broken.py").exists())
        self.assertFalse((self.root / "later.py").exists())

    def test_apply_succeeds_all_or_nothing(self) -> None:
        pending_patch = PendingPatch(
            changes=(
                ProposedFileChange(path="example.py", content="print('uno')\n"),
                ProposedFileChange(path="package/new_file.py", content="print('dos')\n"),
            )
        )

        result = self.patcher.apply(pending_patch)

        self.assertEqual(result.applied_paths, ("example.py", "package/new_file.py"))
        self.assertEqual(result.updated_paths, ("example.py",))
        self.assertEqual(result.created_paths, ("package/new_file.py",))
        self.assertEqual((self.root / "example.py").read_text(encoding="utf-8"), "print('uno')\n")
        self.assertEqual((self.root / "package" / "new_file.py").read_text(encoding="utf-8"), "print('dos')\n")

    def test_preview_includes_unified_diff(self) -> None:
        pending_patch = self.patcher.extract("```python path=example.py\nprint('adios')\n```")
        assert pending_patch is not None

        preview = self.patcher.preview(pending_patch)

        self.assertIn("```diff", preview)
        self.assertIn("--- a/example.py", preview)
        self.assertIn("+++ b/example.py", preview)

    def test_snapshot_and_restore_revert_file_content(self) -> None:
        pending_patch = self.patcher.extract("```python path=example.py\nprint('adios')\n```")
        assert pending_patch is not None

        snapshot = self.patcher.snapshot(pending_patch)
        self.patcher.apply(pending_patch)
        self.patcher.restore(snapshot)

        self.assertEqual((self.root / "example.py").read_text(encoding="utf-8"), "print('hola')\n")

    def test_apply_create_delete_and_rename_operations(self) -> None:
        rename_source = self.root / "rename_me.py"
        rename_source.write_text("print('old')\n", encoding="utf-8")
        delete_target = self.root / "delete_me.py"
        delete_target.write_text("print('bye')\n", encoding="utf-8")
        pending_patch = PendingPatch(
            changes=(
                ProposedFileChange(path="created.py", content="print('new')\n", operation="create"),
                ProposedFileChange(path="delete_me.py", content="", operation="delete"),
                ProposedFileChange(
                    path="rename_me.py", content="print('renamed')\n", operation="rename", new_path="renamed.py"
                ),
            )
        )

        result = self.patcher.apply(pending_patch)

        self.assertIn("created.py", result.applied_paths)
        self.assertIn("delete_me.py", result.applied_paths)
        self.assertIn("renamed.py", result.applied_paths)
        self.assertTrue((self.root / "created.py").exists())
        self.assertFalse((self.root / "delete_me.py").exists())
        self.assertFalse((self.root / "rename_me.py").exists())
        self.assertEqual((self.root / "renamed.py").read_text(encoding="utf-8"), "print('renamed')\n")

    def test_patch_operation_normalizes_once_to_enum(self) -> None:
        delete = ProposedFileChange.from_dict({"path": "example.py", "content": "", "operation": " DELETE "})
        rename = ProposedFileChange.from_dict(
            {"path": "example.py", "content": "", "operation": "ReNaMe", "new_path": "renamed.py"}
        )

        self.assertIs(delete.operation, PatchOperation.DELETE)
        self.assertIs(rename.operation, PatchOperation.RENAME)
        self.assertIsInstance(delete.operation, PatchOperation)

    def test_patch_operation_rejects_unknown_or_non_string(self) -> None:
        with self.assertRaisesRegex(ValueError, "Operacion de patch no soportada"):
            ProposedFileChange.from_dict({"path": "x.py", "content": "", "operation": "move"})
        with self.assertRaisesRegex(ValueError, "operation debe ser string"):
            ProposedFileChange.from_dict({"path": "x.py", "content": "", "operation": 1})

    def test_uppercase_delete_receives_delete_risk_policy(self) -> None:
        pending = PendingPatch(
            changes=(ProposedFileChange.from_dict({"path": "example.py", "content": "", "operation": "DELETE"}),)
        )

        decision = self.patcher.assess(pending)

        self.assertEqual(decision.risk_class.value, "FILE_DELETE")
        self.assertEqual(decision.confirmation_policy, "confirm_strict")

    def test_mixed_case_rename_receives_rename_policy(self) -> None:
        pending = PendingPatch(
            changes=(
                ProposedFileChange.from_dict(
                    {"path": "example.py", "content": "", "operation": "ReNaMe", "new_path": "renamed.py"}
                ),
            )
        )

        decision = self.patcher.assess(pending)

        self.assertEqual(decision.risk_class.value, "FILE_DELETE")
        self.assertEqual(decision.confirmation_policy, "confirm_strict")

    def test_canonical_path_collision_denied_for_dotdot_and_plain_path(self) -> None:
        (self.root / "src").mkdir()
        (self.root / "config.py").write_text("old\n", encoding="utf-8")
        pending = PendingPatch(
            changes=(
                ProposedFileChange(path="src/../config.py", content="one\n"),
                ProposedFileChange(path="config.py", content="two\n"),
            )
        )

        decision = self.patcher.assess(pending)

        self.assertEqual(decision.confirmation_policy, "deny")
        self.assertIn("misma ruta canonica", decision.reason)

    def test_backslash_and_mixed_separator_collision_denied(self) -> None:
        (self.root / "src").mkdir()
        (self.root / "config.py").write_text("old\n", encoding="utf-8")
        pending = PendingPatch(
            changes=(
                ProposedFileChange(path=r"src\..\config.py", content="one\n"),
                ProposedFileChange(path="src/../config.py", content="two\n"),
            )
        )

        decision = self.patcher.assess(pending)

        self.assertEqual(decision.confirmation_policy, "deny")

    def test_destination_duplicate_and_source_destination_conflicts_are_denied(self) -> None:
        (self.root / "a.py").write_text("a\n", encoding="utf-8")
        (self.root / "b.py").write_text("b\n", encoding="utf-8")
        duplicate_destination = PendingPatch(
            changes=(
                ProposedFileChange(path="a.py", content="", operation="rename", new_path="c.py"),
                ProposedFileChange(path="b.py", content="", operation="rename", new_path="c.py"),
            )
        )
        source_destination_conflict = PendingPatch(
            changes=(
                ProposedFileChange(path="a.py", content="", operation="rename", new_path="b.py"),
                ProposedFileChange(path="b.py", content="updated\n"),
            )
        )

        self.assertEqual(self.patcher.assess(duplicate_destination).confirmation_policy, "deny")
        self.assertEqual(self.patcher.assess(source_destination_conflict).confirmation_policy, "deny")

    def test_rename_chains_and_cycles_are_denied(self) -> None:
        (self.root / "a.py").write_text("a\n", encoding="utf-8")
        (self.root / "b.py").write_text("b\n", encoding="utf-8")
        chain = PendingPatch(
            changes=(
                ProposedFileChange(path="a.py", content="", operation="rename", new_path="b.py"),
                ProposedFileChange(path="b.py", content="", operation="rename", new_path="c.py"),
            )
        )
        cycle = PendingPatch(
            changes=(
                ProposedFileChange(path="a.py", content="", operation="rename", new_path="b.py"),
                ProposedFileChange(path="b.py", content="", operation="rename", new_path="a.py"),
            )
        )

        self.assertEqual(self.patcher.assess(chain).confirmation_policy, "deny")
        self.assertEqual(self.patcher.assess(cycle).confirmation_policy, "deny")

    def test_outside_paths_via_forward_or_backslash_are_denied(self) -> None:
        for path in ("../outside.py", r"..\outside.py"):
            with self.subTest(path=path):
                pending = PendingPatch(changes=(ProposedFileChange(path=path, content="bad\n"),))
                self.assertEqual(self.patcher.assess(pending).confirmation_policy, "deny")
                with self.assertRaises(ValueError):
                    self.patcher.apply(pending)

    def test_casefold_collision_when_paths_are_case_insensitive(self) -> None:
        self.patcher._case_sensitive_paths = False
        pending = PendingPatch(
            changes=(
                ProposedFileChange(path="Case.py", content="one\n"),
                ProposedFileChange(path="case.py", content="two\n"),
            )
        )

        self.assertEqual(self.patcher.assess(pending).confirmation_policy, "deny")

    def test_invalid_multi_change_patch_does_not_partially_apply_first_change(self) -> None:
        before = (self.root / "example.py").read_text(encoding="utf-8")
        pending = PendingPatch(
            changes=(
                ProposedFileChange(path="example.py", content="changed\n"),
                ProposedFileChange(path="../outside.py", content="bad\n"),
            )
        )

        with self.assertRaises(ValueError):
            self.patcher.apply(pending)

        self.assertEqual((self.root / "example.py").read_text(encoding="utf-8"), before)
        self.assertFalse((self.root.parent / "outside.py").exists())
