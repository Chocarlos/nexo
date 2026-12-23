from __future__ import annotations

import errno
import hashlib
import json
import os
import shutil
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

from nexo.conversation_attachments import AttachmentError, AttachmentNotFoundError, _prepare_private_directory
from nexo.project_context import ProjectContextManager
from nexo.storage import write_private_text
from nexo.updater import ReleaseUpdater


def _safe_rmtree(path: Path) -> None:
    target = path
    if os.name == "nt":
        resolved = os.path.abspath(str(path))
        if not resolved.startswith("\\\\?\\"):
            target = Path("\\\\?\\" + resolved)
    shutil.rmtree(target, ignore_errors=True)


class WindowsPathResolutionTests(unittest.TestCase):
    @unittest.skipUnless(os.name == "nt", "Windows path semantics test")
    def test_reads_absolute_and_backslash_paths_with_spaces(self) -> None:
        with tempfile.TemporaryDirectory(prefix="Nexo path ") as tmp:
            root = Path(tmp) / "workspace with spaces"
            root.mkdir()
            (root / ".git").mkdir()
            folder = root / "folder with spaces"
            folder.mkdir()
            target = folder / "file name.txt"
            target.write_text("hello windows paths", encoding="utf-8")
            context = ProjectContextManager(root, ".chatbot_data")

            absolute_path, absolute_content = context.read_text_file(str(target), max_chars=200)
            relative_path, relative_content = context.read_text_file(r"folder with spaces\file name.txt", max_chars=200)

            self.assertEqual(absolute_path, target.resolve())
            self.assertEqual(relative_path, target.resolve())
            self.assertEqual(absolute_content, "hello windows paths")
            self.assertEqual(relative_content, "hello windows paths")

    def test_rejects_path_traversal(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "workspace"
            root.mkdir()
            (root / ".git").mkdir()
            (Path(tmp) / "outside.txt").write_text("nope", encoding="utf-8")
            context = ProjectContextManager(root, ".chatbot_data")

            with self.assertRaises(ValueError):
                context.read_text_file("../outside.txt", max_chars=100)

    def test_project_context_and_attachments_translate_winerror_206(self) -> None:
        tmp = Path(tempfile.mkdtemp(prefix="nx-lp-"))
        try:
            root = tmp / "ws"
            root.mkdir()
            (root / ".git").mkdir()

            class _WinPathTooLongError(FileNotFoundError):
                winerror = 206

            too_long = _WinPathTooLongError(errno.ENOENT, "filename too long")

            with patch.object(Path, "mkdir", side_effect=too_long):
                with self.assertRaises(OSError) as ctx:
                    ProjectContextManager(root, ".chatbot_data")
            if os.name == "nt":
                self.assertEqual(ctx.exception.errno, errno.ENAMETOOLONG)
                self.assertIn("supera el limite de Windows", str(ctx.exception))

            parent = root / "conv"
            parent.mkdir()
            nested = parent / "attachments" / "sub"
            with patch.object(Path, "mkdir", side_effect=too_long):
                with self.assertRaises(AttachmentError) as att_ctx:
                    _prepare_private_directory(nested, expected_parent=parent, create_parents=True)
            self.assertNotIsInstance(att_ctx.exception, AttachmentNotFoundError)
        finally:
            _safe_rmtree(tmp)

    def test_write_private_text_succeeds_near_max_path(self) -> None:
        tmp = Path(tempfile.mkdtemp(prefix="nx-sp-"))
        try:
            deep = tmp
            while len(str(deep)) < 200:
                deep = deep / ("d" * 16)
            target = deep / "approval-1234567890abcdef.json"
            assert len(str(target)) < 258
            write_private_text(target, '{"approved": false}')
            self.assertEqual(json.loads(target.read_text(encoding="utf-8")), {"approved": False})
        finally:
            _safe_rmtree(tmp)

    def test_updater_apply_and_rollback_handle_deep_install_root(self) -> None:
        tmp = Path(tempfile.mkdtemp(prefix="nx-up-"))
        try:
            base = tmp
            while len(str(base)) < 205:
                base = base / ("u" * 16)
            base.mkdir(parents=True, exist_ok=True)
            install = base / "app"
            install.mkdir()
            (install / "nested").mkdir()
            (install / "nested" / "app.txt").write_text("old", encoding="utf-8")

            archive = tmp / "release.zip"
            manifest = tmp / "release.json"
            with zipfile.ZipFile(archive, "w") as bundle:
                bundle.writestr("payload/nested/app.txt", "new")
            manifest.write_text(
                json.dumps(
                    {
                        "product": "nexo-agent",
                        "version": "1.1.0",
                        "channel": "experimental",
                        "platforms": ["any"],
                        "architectures": ["any"],
                        "archive_sha256": hashlib.sha256(archive.read_bytes()).hexdigest(),
                        "signed": False,
                    }
                ),
                encoding="utf-8",
            )

            updater = ReleaseUpdater(install, current_version="1.0.0")
            check = updater.apply(archive, manifest, allow_unsigned_experimental=True)
            self.assertEqual(check.manifest.version, "1.1.0")
            self.assertFalse(str(updater.install_root).startswith("\\\\?\\"))
            app_file = (
                Path("\\\\?\\" + os.path.abspath(str(install / "nested" / "app.txt")))
                if os.name == "nt"
                else install / "nested" / "app.txt"
            )
            self.assertEqual(app_file.read_text(encoding="utf-8"), "new")

            updater.rollback("1.1.0")
            self.assertEqual(app_file.read_text(encoding="utf-8"), "old")
        finally:
            _safe_rmtree(tmp)


if __name__ == "__main__":
    unittest.main()
