from __future__ import annotations

import shutil
import unittest
from pathlib import Path
from uuid import uuid4

from nexo.activity import ActivityLogger
from nexo.inventory import ProjectInventory
from nexo.patcher import RepoPatcher
from nexo.post_patch import PostPatchVerifier
from nexo.project_context import ProjectContextManager
from nexo.shell_runner import SafeShellRunner
from nexo.validator import ResponseValidator


class PostPatchVerifierTests(unittest.TestCase):
    def setUp(self) -> None:
        workspace_root = Path(__file__).resolve().parents[1]
        self.root = workspace_root / ".test_tmp" / f"post-patch-{uuid4().hex}"
        self.root.mkdir(parents=True, exist_ok=True)
        (self.root / ".git").mkdir(parents=True, exist_ok=True)
        (self.root / "chatbot").mkdir(parents=True, exist_ok=True)
        (self.root / "chatbot" / "__init__.py").write_text("", encoding="utf-8")
        (self.root / "chatbot" / "storage.py").write_text("def load():\n    return {}\n", encoding="utf-8")
        self.context = ProjectContextManager(self.root, ".chatbot_data")
        self.inventory = ProjectInventory(
            project_context=self.context,
            index_file=self.context.profile.index_file,
            max_file_chars=12000,
        )
        self.inventory.refresh()
        self.patcher = RepoPatcher(self.context)
        self.validator = ResponseValidator(
            project_context=self.context,
            inventory=self.inventory,
            patcher=self.patcher,
        )
        self.verifier = PostPatchVerifier(
            inventory=self.inventory,
            validator=self.validator,
            shell_runner=SafeShellRunner(self.root, timeout_seconds=10),
            activity_logger=ActivityLogger(self.context.profile.log_file),
        )

    def tearDown(self) -> None:
        shutil.rmtree(self.root, ignore_errors=True)

    def test_verify_skips_semantic_when_no_tests_exist(self) -> None:
        report = self.verifier.verify(applied_paths=("chatbot/storage.py",))

        self.assertTrue(report.structural.passed)
        self.assertFalse(report.semantic.attempted)
        self.assertTrue(report.passed)

    def test_verify_fails_structural_for_invalid_python(self) -> None:
        (self.root / "chatbot" / "storage.py").write_text("def broken(:\n    pass\n", encoding="utf-8")

        report = self.verifier.verify(applied_paths=("chatbot/storage.py",))

        self.assertFalse(report.structural.passed)
        self.assertFalse(report.passed)
        self.assertFalse(report.semantic.attempted)

    def test_verify_allows_deleted_applied_path(self) -> None:
        target = self.root / "obsolete.py"
        target.write_text("print('old')\n", encoding="utf-8")
        target.unlink()

        report = self.verifier.verify(applied_paths=("obsolete.py",))

        self.assertTrue(report.structural.passed)


if __name__ == "__main__":
    unittest.main()
