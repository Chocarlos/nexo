"""Tests de la logica pura del smoke E2E del canal `nexo update` (scripts/smoke_runtime_update.py)."""

from __future__ import annotations

import json
import sys
import unittest
import zipfile
from pathlib import Path
from tempfile import TemporaryDirectory

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import smoke_runtime_update  # noqa: E402


def _write_fake_wheel(directory: Path) -> Path:
    wheel = directory / "nexo_agent-0.1.0-py3-none-any.whl"
    with zipfile.ZipFile(wheel, "w") as bundle:
        bundle.writestr("nexo/__init__.py", '__version__ = "0.1.0"\n')
        bundle.writestr("nexo/updater.py", "# runtime simulado\n")
        bundle.writestr("nexo-0.1.0.dist-info/METADATA", "Metadata-Version: 2.1\n")
    return wheel


class CraftReleaseTests(unittest.TestCase):
    def test_craft_release_builds_payload_marker_and_manifest(self) -> None:
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            wheel = _write_fake_wheel(root)
            archive, manifest_path = smoke_runtime_update._craft_release(root / "qa", wheel, version="9.9.9")
            with zipfile.ZipFile(archive) as bundle:
                names = set(bundle.namelist())
            self.assertIn("payload/nexo/__init__.py", names)
            self.assertIn("payload/nexo/_qa_update_marker_9.9.9.txt", names)
            self.assertNotIn("payload/nexo-0.1.0.dist-info/METADATA", names)
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            self.assertEqual(manifest["product"], "nexo-agent")
            self.assertEqual(manifest["version"], "9.9.9")
            self.assertEqual(manifest["channel"], "experimental")
            self.assertFalse(manifest["signed"])
            self.assertEqual(manifest["archive_sha256"], smoke_runtime_update._sha256_file(archive))

    def test_craft_release_custom_product(self) -> None:
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            wheel = _write_fake_wheel(root)
            _, manifest_path = smoke_runtime_update._craft_release(root / "qa", wheel, version="9.9.10", product="otro")
            self.assertEqual(json.loads(manifest_path.read_text(encoding="utf-8"))["product"], "otro")

    def test_wheel_members_only_runtime_package(self) -> None:
        with TemporaryDirectory() as tmp:
            wheel = _write_fake_wheel(Path(tmp))
            self.assertEqual(
                sorted(smoke_runtime_update._wheel_members(wheel)),
                ["nexo/__init__.py", "nexo/updater.py"],
            )

    def test_tamper_archive_changes_hash_without_resizing(self) -> None:
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = root / "release.zip"
            source.write_bytes(b"A" * 4096)
            target = root / "tampered.zip"
            smoke_runtime_update._tamper_archive(source, target)
            self.assertEqual(source.stat().st_size, target.stat().st_size)
            self.assertNotEqual(smoke_runtime_update._sha256_file(source), smoke_runtime_update._sha256_file(target))

    def test_seed_install_root_materializes_wheel_runtime(self) -> None:
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            wheel = _write_fake_wheel(root)
            install_root = root / "runtime"
            smoke_runtime_update._seed_install_root(install_root, wheel)
            self.assertTrue((install_root / "nexo" / "updater.py").is_file())
            self.assertFalse((install_root / "nexo-0.1.0.dist-info").exists())

    def test_update_command_places_install_root_flag(self) -> None:
        command = smoke_runtime_update._update_command(
            Path("C:/qa/nexo.exe"), "apply", "--archive=a.zip", install_root=Path("C:/qa/runtime")
        )
        self.assertEqual(command[:3], [str(Path("C:/qa/nexo.exe")), "update", "apply"])
        self.assertIn(f"--install-root={Path('C:/qa/runtime')}", command)

    def test_pipx_env_isolates_home_and_bin_and_strips_utf8(self) -> None:
        with TemporaryDirectory() as tmp:
            env = smoke_runtime_update._pipx_env(Path(tmp))
        self.assertEqual(env["PIPX_HOME"], str(Path(tmp) / "pipx-home"))
        self.assertEqual(env["PIPX_BIN_DIR"], str(Path(tmp) / "pipx-bin"))
        self.assertNotIn("PYTHONUTF8", env)
        self.assertNotIn("PYTHONIOENCODING", env)


if __name__ == "__main__":
    unittest.main()
