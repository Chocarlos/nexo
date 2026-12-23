from __future__ import annotations

import hashlib
import json
import unittest
import zipfile
from pathlib import Path
from tempfile import TemporaryDirectory

from nexo.updater import ReleaseUpdater


class ReleaseUpdaterTests(unittest.TestCase):
    def _artifact(self, root: Path, *, version: str = "1.1.0", channel: str = "experimental") -> tuple[Path, Path]:
        archive = root / "release.zip"
        with zipfile.ZipFile(archive, "w") as bundle:
            bundle.writestr("payload/app.txt", "new")
        manifest = root / "release.json"
        manifest.write_text(
            json.dumps(
                {
                    "product": "nexo-agent",
                    "version": version,
                    "channel": channel,
                    "archive_sha256": hashlib.sha256(archive.read_bytes()).hexdigest(),
                    "platforms": ["any"],
                    "architectures": ["any"],
                    "signed": False,
                }
            ),
            encoding="utf-8",
        )
        return archive, manifest

    def test_stable_unsigned_is_blocked_and_experimental_requires_opt_in(self) -> None:
        with TemporaryDirectory() as temp:
            root = Path(temp)
            archive, manifest = self._artifact(root, channel="stable")
            updater = ReleaseUpdater(root / "app", current_version="1.0.0")
            with self.assertRaises(ValueError):
                updater.apply(archive, manifest, allow_unsigned_experimental=True)

            archive, manifest = self._artifact(root, channel="experimental")
            with self.assertRaises(ValueError):
                updater.apply(archive, manifest)

    def test_experimental_update_is_transactional_and_rollback_works(self) -> None:
        with TemporaryDirectory() as temp:
            root = Path(temp)
            install = root / "app"
            install.mkdir()
            (install / "app.txt").write_text("old", encoding="utf-8")
            archive, manifest = self._artifact(root)
            updater = ReleaseUpdater(install, current_version="1.0.0")
            updater.apply(archive, manifest, allow_unsigned_experimental=True)
            self.assertEqual((install / "app.txt").read_text(encoding="utf-8"), "new")
            updater.rollback("1.1.0")
            self.assertEqual((install / "app.txt").read_text(encoding="utf-8"), "old")

    def _install(self, root: Path) -> Path:
        install = root / "app"
        install.mkdir()
        (install / "app.txt").write_text("old", encoding="utf-8")
        return install

    def test_rollback_after_restart_uses_new_instance(self) -> None:
        # ProjectMem #0002: tras reiniciar, current_version ya es la nueva y el
        # rollback debe encontrar el backup "1.0.0-1.1.0" por version objetivo.
        with TemporaryDirectory() as temp:
            root = Path(temp)
            install = self._install(root)
            archive, manifest = self._artifact(root)
            ReleaseUpdater(install, current_version="1.0.0").apply(archive, manifest, allow_unsigned_experimental=True)
            restarted = ReleaseUpdater(install, current_version="1.1.0")
            restarted.rollback("1.1.0")
            self.assertEqual((install / "app.txt").read_text(encoding="utf-8"), "old")
            entries = json.loads(restarted.rollback_manifest.read_text(encoding="utf-8"))["entries"]
            self.assertEqual(entries, [])
            with self.assertRaises(KeyError):
                restarted.rollback("1.1.0")

    def test_rollback_without_backup_raises_key_error(self) -> None:
        with TemporaryDirectory() as temp:
            install = self._install(Path(temp))
            with self.assertRaisesRegex(KeyError, "no disponible"):
                ReleaseUpdater(install, current_version="1.1.0").rollback("1.1.0")

    def test_rollback_refuses_ambiguous_backups_without_manifest(self) -> None:
        with TemporaryDirectory() as temp:
            root = Path(temp)
            install = self._install(root)
            updater = ReleaseUpdater(install, current_version="1.1.0")
            for name in ("0.9.0-1.1.0", "1.0.0-1.1.0"):
                (updater.rollback_root / name).mkdir(parents=True)
            with self.assertRaisesRegex(KeyError, "ambiguo"):
                updater.rollback("1.1.0")
            self.assertEqual((install / "app.txt").read_text(encoding="utf-8"), "old")

    def test_rollback_falls_back_to_backup_dir_when_manifest_is_corrupt(self) -> None:
        with TemporaryDirectory() as temp:
            root = Path(temp)
            install = self._install(root)
            archive, manifest = self._artifact(root)
            updater = ReleaseUpdater(install, current_version="1.0.0")
            updater.apply(archive, manifest, allow_unsigned_experimental=True)
            updater.rollback_manifest.write_text("{no es json", encoding="utf-8")
            ReleaseUpdater(install, current_version="1.1.0").rollback("1.1.0")
            self.assertEqual((install / "app.txt").read_text(encoding="utf-8"), "old")

    def test_rollback_ignores_manifest_backup_outside_rollback_root(self) -> None:
        # Revision Ola 1 (M3): rollback.json no puede redirigir el rollback fuera.
        with TemporaryDirectory() as temp:
            root = Path(temp)
            install = self._install(root)
            outside = root / "fuera"
            outside.mkdir()
            (outside / "app.txt").write_text("ajeno", encoding="utf-8")
            updater = ReleaseUpdater(install, current_version="1.1.0")
            updater.rollback_root.mkdir(parents=True, exist_ok=True)
            updater.rollback_manifest.write_text(
                json.dumps({"entries": [{"from": "1.0.0", "to": "1.1.0", "backup": str(outside)}]}), encoding="utf-8"
            )
            with self.assertRaisesRegex(KeyError, "no disponible"):
                updater.rollback("1.1.0")
            self.assertEqual((outside / "app.txt").read_text(encoding="utf-8"), "ajeno")
            self.assertEqual((install / "app.txt").read_text(encoding="utf-8"), "old")

    def test_cli_apply_then_rollback_after_restart(self) -> None:
        import contextlib
        import io
        import os
        from unittest.mock import patch

        from nexo import cli as main

        with TemporaryDirectory() as temp:
            root = Path(temp)
            install = self._install(root)
            archive, manifest = self._artifact(root)
            env = {"NEXO_EXPERIMENTAL_UNSIGNED_UPDATES": "1"}
            with patch.dict(os.environ, env), patch.object(main, "CLI_VERSION", "1.0.0"):
                with contextlib.redirect_stdout(io.StringIO()):
                    code = main._run_update_cli(
                        [
                            "apply",
                            "--archive",
                            str(archive),
                            "--manifest",
                            str(manifest),
                            "--install-root",
                            str(install),
                            "--allow-unsigned",
                        ]
                    )
            self.assertEqual(code, 0)
            self.assertEqual((install / "app.txt").read_text(encoding="utf-8"), "new")
            with patch.object(main, "CLI_VERSION", "1.1.0"):
                out = io.StringIO()
                with contextlib.redirect_stdout(out):
                    code = main._run_update_cli(["rollback", "1.1.0", "--install-root", str(install), "--json"])
            self.assertEqual(code, 0, out.getvalue())
            self.assertEqual(json.loads(out.getvalue())["status"], "rolled_back")
            self.assertEqual((install / "app.txt").read_text(encoding="utf-8"), "old")


if __name__ == "__main__":
    unittest.main()
