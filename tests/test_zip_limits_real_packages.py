from __future__ import annotations

import hashlib
import json
import os
import tempfile
import unittest
import zipfile
from pathlib import Path

from nexo import __version__
from nexo.archive_paths import verify_zip_archive_bounds, zip_stream_size
from nexo.bridge.handlers.library_actions_packages import preview_archive
from nexo.extras.manager import DEFAULT_EXTRA_ZIP_LIMITS, ExtraManager
from nexo.skills.installer import DEFAULT_SKILL_ZIP_LIMITS, SkillInstaller
from nexo.updater import DEFAULT_RELEASE_ZIP_LIMITS, ReleaseUpdater

REPO_ROOT = Path(__file__).resolve().parents[1]


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


class ZipLimitsRealPackagesTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_builtin_skills_packaged_as_zips_pass_default_skill_limits(self) -> None:
        builtin_dir = REPO_ROOT / "nexo" / "skills" / "builtin"
        skill_dirs = sorted(path for path in builtin_dir.iterdir() if path.is_dir())
        self.assertGreaterEqual(len(skill_dirs), 1)

        workspace = self.tmp / "ws_skills"
        workspace.mkdir(parents=True, exist_ok=True)
        installer = SkillInstaller(workspace)

        for idx, skill_dir in enumerate(skill_dirs):
            zip_path = self.tmp / f"{skill_dir.name}.zip"
            files = sorted(path for path in skill_dir.rglob("*") if path.is_file() and "__pycache__" not in path.parts)
            self.assertLessEqual(len(files), DEFAULT_SKILL_ZIP_LIMITS.max_members)
            with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED) as bundle:
                for item in files:
                    bundle.write(item, item.relative_to(skill_dir).as_posix())

            with self.subTest(skill=skill_dir.name):
                with zipfile.ZipFile(zip_path) as bundle:
                    expanded = verify_zip_archive_bounds(
                        bundle,
                        bundle.infolist(),
                        limits=DEFAULT_SKILL_ZIP_LIMITS,
                        archive_bytes=zip_stream_size(bundle),
                    )
                self.assertGreater(expanded, 0)
                preview = preview_archive(zip_path, "skill")
                self.assertEqual(preview["item_id"], skill_dir.name)
                with self.assertRaisesRegex(ValueError, "colisiona con una builtin"):
                    installer.install(zip_path, expected_sha256=_sha256_file(zip_path))

                # Repackage with a non-colliding external ID keeping all real SKILL.md & manifest fields.
                ext_id = f"ext-{skill_dir.name}"
                ext_zip = self.tmp / f"{ext_id}.zip"
                manifest_data = json.loads((skill_dir / "manifest.json").read_text(encoding="utf-8"))
                manifest_data["id"] = ext_id
                with zipfile.ZipFile(ext_zip, "w", compression=zipfile.ZIP_DEFLATED) as bundle:
                    for item in files:
                        rel = item.relative_to(skill_dir).as_posix()
                        if rel == "manifest.json":
                            bundle.writestr("manifest.json", json.dumps(manifest_data, indent=2))
                        else:
                            bundle.write(item, rel)
                installed = installer.install(ext_zip, expected_sha256=_sha256_file(ext_zip))
                self.assertEqual(installed["id"], ext_id)
                self.assertGreater(idx + 1, 0)

    def test_realistic_repo_release_bundle_passes_default_release_limits_and_rollback(self) -> None:
        install_root = self.tmp / "release_install"
        install_root.mkdir(parents=True, exist_ok=True)
        (install_root / "VERSION.txt").write_text("1.0.0\n", encoding="utf-8")

        release_zip = self.tmp / "nexo-release.zip"
        package_files = sorted(
            path
            for path in (REPO_ROOT / "nexo").rglob("*")
            if path.is_file() and "__pycache__" not in path.parts and path.suffix != ".pyc"
        )
        pyproject = REPO_ROOT / "pyproject.toml"
        self.assertTrue(pyproject.is_file())
        self.assertGreater(len(package_files), 100)
        self.assertLessEqual(len(package_files) + 1, DEFAULT_RELEASE_ZIP_LIMITS.max_members)

        with zipfile.ZipFile(release_zip, "w", compression=zipfile.ZIP_DEFLATED) as bundle:
            bundle.write(pyproject, "payload/pyproject.toml")
            for item in package_files:
                bundle.write(item, f"payload/{item.relative_to(REPO_ROOT).as_posix()}")

        archive_digest = _sha256_file(release_zip)
        with zipfile.ZipFile(release_zip) as bundle:
            expanded = verify_zip_archive_bounds(
                bundle,
                bundle.infolist(),
                limits=DEFAULT_RELEASE_ZIP_LIMITS,
                archive_bytes=zip_stream_size(bundle),
            )
        self.assertGreater(expanded, 100_000)

        manifest_path = self.tmp / "release_manifest.json"
        manifest_path.write_text(
            json.dumps(
                {
                    "product": "nexo-agent",
                    "version": "9.9.0",
                    "channel": "experimental",
                    "archive_sha256": archive_digest,
                    "platforms": ["any"],
                    "architectures": ["any"],
                    "signed": False,
                }
            ),
            encoding="utf-8",
        )
        updater = ReleaseUpdater(install_root, current_version="1.0.0")
        checked = updater.inspect(release_zip, manifest_path)
        self.assertEqual(checked.manifest.version, "9.9.0")
        applied = updater.apply(release_zip, manifest_path, allow_unsigned_experimental=True)
        self.assertEqual(applied.signature_status, "unsigned-experimental")
        self.assertTrue((install_root / "pyproject.toml").is_file())
        self.assertTrue((install_root / "nexo" / "__init__.py").is_file())
        updater.rollback("9.9.0")
        self.assertEqual((install_root / "VERSION.txt").read_text(encoding="utf-8"), "1.0.0\n")

    def test_realistic_multi_asset_extra_passes_and_bomb_leaves_no_partial_files(self) -> None:
        workspace = self.tmp / "ws_extras"
        workspace.mkdir(parents=True, exist_ok=True)
        manager = ExtraManager(workspace)

        good_zip = self.tmp / "extra-real.zip"
        manifest = {
            "id": "ocr-runtime-pack",
            "version": "1.2.0",
            "core_version": __version__,
            "api_version": "1",
            "description": "Paquete realista con modelos binarios incompresibles simulados.",
            "kind": "data",
            "platforms": ["any"],
            "architectures": ["any"],
            "trust_level": "declarative",
        }
        incompressible = os.urandom(128 * 1024)
        with zipfile.ZipFile(good_zip, "w", compression=zipfile.ZIP_DEFLATED) as bundle:
            bundle.writestr("manifest.json", json.dumps(manifest, indent=2))
            bundle.writestr("weights/model.bin", incompressible)
            for idx in range(25):
                bundle.writestr(f"configs/part_{idx:02d}.json", json.dumps({"index": idx, "ok": True}))

        self.assertLessEqual(27, DEFAULT_EXTRA_ZIP_LIMITS.max_members)
        preview = preview_archive(good_zip, "extra")
        self.assertEqual(preview["item_id"], "ocr-runtime-pack")
        record = manager.install(good_zip, expected_sha256=_sha256_file(good_zip))
        self.assertEqual(record.status, "installed")
        self.assertTrue((record.root / "weights" / "model.bin").is_file())

        bomb_zip = self.tmp / "extra-bomb.zip"
        bomb_manifest = {**manifest, "id": "bomb-pack", "version": "1.0.0"}
        with zipfile.ZipFile(bomb_zip, "w", compression=zipfile.ZIP_DEFLATED) as bundle:
            bundle.writestr("manifest.json", json.dumps(bomb_manifest))
            bundle.writestr("payload/zeros.bin", b"\x00" * (2 * 1024 * 1024))

        with self.assertRaisesRegex(ValueError, "ratio"):
            manager.install(bomb_zip)

        bomb_parent = manager.root / "bomb-pack"
        self.assertFalse(bomb_parent.exists())
        leftover_temps = [p for p in manager.root.rglob("extra-*") if p.exists()]
        self.assertEqual(leftover_temps, [])
