from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from scripts import build_desktop_sidecar as build


class DesktopSidecarBuildTests(unittest.TestCase):
    def test_main_sets_reproducibility_flags_and_writes_manifest_without_building(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            binary_dir = root / "resources" / "bin" / "win"
            work = root / "build" / "work" / "nexo-bridge"
            binary = binary_dir / build._binary_name()
            xref = work / "xref-nexo-bridge.html"

            def fake_run(command: list[str], **kwargs: object) -> mock.Mock:
                if "--version" in command:
                    return mock.Mock(stdout="6.22.3")
                dist_dir = Path(command[command.index("--distpath") + 1])
                xref_path = Path(command[command.index("--workpath") + 1]) / "nexo-bridge" / "xref-nexo-bridge.html"
                dist_dir.mkdir(parents=True, exist_ok=True)
                xref_path.parent.mkdir(parents=True, exist_ok=True)
                (dist_dir / binary.name).write_bytes(b"frozen fixture")
                xref_path.write_bytes(b"xref fixture")
                env = kwargs["env"]
                assert isinstance(env, dict)
                assert env["SOURCE_DATE_EPOCH"] == build.SOURCE_DATE_EPOCH
                assert env["PYTHONHASHSEED"] == "0"
                assert "--collect-submodules" not in command
                return mock.Mock()

            with (
                mock.patch.object(build, "CONSTRAINTS", root / "constraints.txt"),
                mock.patch.object(build, "DESKTOP_ROOT", root),
                mock.patch.object(build, "BUILD_ROOT", root / "build"),
                mock.patch.object(build, "_platform_dir", return_value="win"),
                mock.patch.object(build, "_assert_no_machine_path"),
                mock.patch.object(build, "_pyz_sha256", return_value="pyz-hash"),
                mock.patch.object(build.subprocess, "run", side_effect=fake_run),
            ):
                (root / "constraints.txt").write_text("pyinstaller==6.22.3\n", encoding="utf-8")
                self.assertEqual(build.main(), 0)

            manifest = json.loads((binary_dir / (binary.name + ".manifest.json")).read_text(encoding="utf-8"))
            self.assertEqual(manifest["pyinstaller"], "6.22.3")
            self.assertEqual(manifest["sha256"], build._sha256(binary))
            self.assertEqual(manifest["pyz_sha256"], "pyz-hash")

    def test_rejects_machine_path_in_bundle_or_xref(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            artifact = Path(temp) / "artifact"
            artifact.write_bytes(str(Path.home()).encode())
            with self.assertRaises(SystemExit):
                build._assert_no_machine_path(artifact)

    def test_sanitizes_user_path_in_xref_and_preserves_import_graph(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            artifact = Path(temp) / "xref.html"
            artifact.write_bytes(str(Path.home()).encode() + b" module nexo.cli")
            build._sanitize_xref(artifact)
            self.assertNotIn(str(Path.home()).lower().encode(), artifact.read_bytes().lower())
            self.assertIn(b"module nexo.cli", artifact.read_bytes())

    def test_rejects_unpinned_pyinstaller_version(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            constraints = Path(temp) / "constraints.txt"
            constraints.write_text("pyinstaller==6.22.3\n", encoding="utf-8")
            with (
                mock.patch.object(build, "CONSTRAINTS", constraints),
                mock.patch.object(build.subprocess, "run", return_value=mock.Mock(stdout="6.11.0")),
            ):
                with self.assertRaisesRegex(SystemExit, "no coincide con el pin"):
                    build._pyinstaller_version()


if __name__ == "__main__":
    unittest.main()
