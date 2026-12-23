from __future__ import annotations

import os
import subprocess
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from nexo.extras.manager import _safe_member as _safe_extra_member
from nexo.project_context import ProjectContextManager
from nexo.skills.installer import _safe_member


class SkillArchivePathSecurityTests(unittest.TestCase):
    def test_extras_share_skills_zip_path_rejections(self) -> None:
        for name in ("../outside", "folder\\..\\outside", "CON.txt", "COM1.log", "file::$DATA", "trail. "):
            with self.subTest(name=name), self.assertRaises(ValueError):
                _safe_extra_member(name)

    def test_mixed_separator_traversal_and_windows_devices_are_rejected(self) -> None:
        rejected = (
            "../outside.txt",
            "..\\outside.txt",
            "folder/..\\outside.txt",
            "folder\\../outside.txt",
            r"C:\\outside.txt",
            "C:relative.txt",
            r"\\?\C:\outside.txt",
            r"\\server\share\outside.txt",
            "file.txt::$DATA",
            "CON",
            "NUL.txt",
            "COM1.log",
            "LPT9.txt",
            "folder. ",
            "CONIN$",
            "conout$.txt",
            "CLOCK$",
            "COM0.log",
            "dir/LPT0",
            "dir/COM¹.txt",
        )
        for name in rejected:
            with self.subTest(name=name), self.assertRaises(ValueError):
                _safe_member(name)

    def test_unicode_names_remain_relative_workspace_members(self) -> None:
        # NFC/NFD and homoglyph names are valid names, but must stay ordinary
        # relative paths; they must never be interpreted as separators or roots.
        names = ("caf\u00e9/readme.txt", "cafe\u0301/readme.txt", "сonfig.txt")
        for name in names:
            with self.subTest(name=name):
                member = _safe_member(name)
                self.assertFalse(member.is_absolute())
                self.assertNotIn("..", member.parts)
                self.assertTrue((Path("workspace") / member).is_relative_to("workspace"))

    def test_workspace_resolver_rejects_mixed_traversal_and_foreign_roots(self) -> None:
        with TemporaryDirectory() as directory:
            base = Path(directory)
            workspace = base / "workspace"
            workspace.mkdir()
            context = ProjectContextManager(workspace, ".nexo_data")
            rejected: tuple[str, ...] = ("../outside.txt",)
            if os.name == "nt":
                # En POSIX `\` y `C:` son caracteres de nombre normales: estas rutas
                # son relativas validas dentro del workspace, no escapes.
                rejected += (
                    "folder/..\\..\\outside.txt",
                    "C:\\Windows\\win.ini",
                    "D:\\outside.txt",
                    r"\\?\C:\Windows\win.ini",
                    r"\\server\share\outside.txt",
                )
            for raw_path in rejected:
                with self.subTest(raw_path=raw_path), self.assertRaises((ValueError, OSError, RuntimeError)):
                    context.resolve_path(raw_path)
            drive_relative = context.resolve_path("C:relative.txt")
            # resolve(): en los runners de Windows el tmp llega como nombre corto (RUNNER~1).
            self.assertTrue(drive_relative.resolve().is_relative_to(workspace.resolve()))

    @unittest.skipUnless(os.name == "nt", "junctions solo existen en Windows")
    def test_workspace_resolver_rejects_junction_escape_when_available(self) -> None:
        with TemporaryDirectory() as directory:
            base = Path(directory)
            workspace = base / "workspace"
            outside = base / "outside"
            workspace.mkdir()
            outside.mkdir()
            junction = workspace / "linked-outside"
            result = subprocess.run(
                ["cmd.exe", "/d", "/c", "mklink", "/J", str(junction), str(outside)],
                capture_output=True,
                text=True,
                check=False,
            )
            if result.returncode != 0:
                self.skipTest(f"no se pudo crear junction: {result.stderr.strip() or result.stdout.strip()}")
            try:
                context = ProjectContextManager(workspace, ".nexo_data")
                with self.assertRaises(ValueError):
                    context.resolve_path("linked-outside/secret.txt")
            finally:
                junction.rmdir()


if __name__ == "__main__":
    unittest.main()
