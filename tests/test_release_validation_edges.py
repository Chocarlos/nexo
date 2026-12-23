from __future__ import annotations

import hashlib
import json
import unittest
import warnings
import zipfile
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from nexo import __version__
from nexo.extras import ExtraManager
from nexo.skills import SkillInstaller
from nexo.updater import ReleaseManifest, ReleaseUpdater, _safe_member, _version_tuple


class ReleaseValidationEdgeTests(unittest.TestCase):
    def _release(self, root: Path, *, version: str = "1.1.0", payload: str = "payload/app.txt") -> tuple[Path, Path]:
        archive = root / "release.zip"
        with zipfile.ZipFile(archive, "w") as bundle:
            bundle.writestr(payload, "new")
        manifest = root / "release.json"
        manifest.write_text(
            json.dumps(
                {
                    "product": "nexo-agent",
                    "version": version,
                    "channel": "experimental",
                    "archive_sha256": hashlib.sha256(archive.read_bytes()).hexdigest(),
                    "platforms": ["any"],
                    "architectures": ["any"],
                }
            ),
            encoding="utf-8",
        )
        return archive, manifest

    def test_manifest_and_path_validation(self) -> None:
        with self.assertRaises(ValueError):
            ReleaseManifest.from_object(None)
        base = {
            "product": "nexo-agent",
            "version": "1.0.0",
            "channel": "stable",
            "archive_sha256": "0" * 64,
            "platforms": ["any"],
            "architectures": ["any"],
        }
        for update in (
            {"product": "../bad"},
            {"version": "1"},
            {"channel": "nightly"},
            {"archive_sha256": "bad"},
            {"platforms": ["plan9"]},
            {"architectures": ["mips"]},
            {"signed": True},
        ):
            with self.assertRaises(ValueError):
                ReleaseManifest.from_object({**base, **update})
        self.assertEqual(_version_tuple("v2.3.4-beta"), (2, 3, 4))
        with self.assertRaises(ValueError):
            _version_tuple("not-a-version")
        for member in ("", "../x", "..\\x", "C:\\x"):
            with self.assertRaises(ValueError):
                _safe_member(member)

    def test_inspect_rejects_stale_product_digest_payload_and_signature(self) -> None:
        with TemporaryDirectory() as temp:
            root = Path(temp)
            updater = ReleaseUpdater(root / "app", current_version="1.0.0")
            archive, manifest = self._release(root)
            updater.inspect(archive, manifest)
            payload = json.loads(manifest.read_text(encoding="utf-8"))
            for update in (
                {"product": "other"},
                {"version": "1.0.0"},
                {"archive_sha256": "0" * 64},
            ):
                manifest.write_text(json.dumps({**payload, **update}), encoding="utf-8")
                with self.assertRaises(ValueError):
                    updater.inspect(archive, manifest)
            bad_payload = root / "bad-payload.zip"
            with zipfile.ZipFile(bad_payload, "w") as bundle:
                bundle.writestr("app.txt", "no payload")
            payload_manifest = root / "bad-payload.json"
            payload_manifest.write_text(
                json.dumps(
                    {
                        **payload,
                        "version": "1.2.0",
                        "archive_sha256": hashlib.sha256(bad_payload.read_bytes()).hexdigest(),
                    }
                ),
                encoding="utf-8",
            )
            with self.assertRaises(ValueError):
                updater.inspect(bad_payload, payload_manifest)
            signed = {**payload, "version": "1.3.0", "signed": True, "key_id": "bad", "signature": "bad"}
            manifest.write_text(json.dumps(signed), encoding="utf-8")
            with self.assertRaises(ValueError):
                updater.inspect(archive, manifest)
            with self.assertRaises(KeyError):
                updater.rollback("9.9.9")

    def test_skill_installer_rejects_unsafe_and_missing_content(self) -> None:
        with TemporaryDirectory() as temp:
            root = Path(temp)
            installer = SkillInstaller(root)
            # SKILL.md sin frontmatter ya es instalable (adaptador de mercado, informe #48):
            # nombre y descripcion caen al fallback. Lo que sigue rechazandose es el zip
            # sin manifiesto ni SKILL.md, y los contenidos inseguros.
            adaptable = root / "adaptable.zip"
            with zipfile.ZipFile(adaptable, "w") as bundle:
                bundle.writestr("SKILL.md", "x")
            record = installer.install(adaptable)
            self.assertEqual(record["id"], "adaptable")
            installer.remove("adaptable")
            empty = root / "empty.zip"
            with zipfile.ZipFile(empty, "w") as bundle:
                bundle.writestr("README.txt", "x")
            with self.assertRaises(ValueError):
                installer.install(empty)
            unsafe = root / "unsafe.zip"
            with zipfile.ZipFile(unsafe, "w") as bundle:
                bundle.writestr(
                    "manifest.json", json.dumps({"id": "x", "name": "x", "version": "1", "description": "x"})
                )
                bundle.writestr("../escape.txt", "x")
            with self.assertRaises(ValueError):
                installer.install(unsafe)
            directory = root / "directory-skill"
            directory.mkdir()
            (directory / "SKILL.md").write_text("# directory", encoding="utf-8")
            record = installer.install(directory)
            self.assertEqual(record["id"], "directory-skill")
            with self.assertRaises(FileExistsError):
                installer.install(directory)
            with self.assertRaises(KeyError):
                installer.remove("unknown")
            installer.remove("directory-skill")

    def test_skill_installer_edge_branches_and_dependency_checks(self) -> None:
        with TemporaryDirectory() as temp:
            root = Path(temp)
            installer = SkillInstaller(root)
            with self.assertRaises(ValueError):
                installer.install(root / "not-a-skill.txt")
            with self.assertRaises(ValueError):
                installer.install(root / "not-a-skill.txt", expected_sha256="bad")
            valid_archive_for_checksum = root / "checksum.zip"
            with zipfile.ZipFile(valid_archive_for_checksum, "w") as bundle:
                bundle.writestr(
                    "manifest.json",
                    json.dumps({"id": "checksum", "name": "Checksum", "version": "1", "description": "x"}),
                )
                bundle.writestr("SKILL.md", "x")
            with self.assertRaises(ValueError):
                installer.install(valid_archive_for_checksum, expected_sha256="0" * 64)
            valid_manifest = {
                "id": "edge-skill",
                "name": "Edge",
                "version": "1",
                "description": "edge",
                "requires": ["missing-dependency"],
            }
            dependency_archive = root / "dependency.zip"
            with zipfile.ZipFile(dependency_archive, "w") as bundle:
                bundle.writestr("manifest.json", json.dumps(valid_manifest))
                bundle.writestr("SKILL.md", "x")
            with self.assertRaises(ValueError):
                installer.install(dependency_archive)

            undeclared = root / "undeclared.zip"
            valid_manifest["requires"] = []
            with zipfile.ZipFile(undeclared, "w") as bundle:
                bundle.writestr("manifest.json", json.dumps(valid_manifest))
                bundle.writestr("SKILL.md", "x")
                bundle.writestr("payload/secret.txt", "not declared")
            with self.assertRaises(ValueError):
                installer.install(undeclared)

            directory_member = root / "directory-member.zip"
            with zipfile.ZipFile(directory_member, "w") as bundle:
                bundle.writestr("manifest.json", json.dumps(valid_manifest))
                bundle.writestr("SKILL.md", "x")
                bundle.writestr("resources/", "")
            installed_directory_member = installer.install(directory_member)
            self.assertEqual(installed_directory_member["id"], "edge-skill")
            installer.remove("edge-skill")

            duplicate = root / "duplicate.zip"
            with warnings.catch_warnings(), zipfile.ZipFile(duplicate, "w") as bundle:
                warnings.simplefilter("ignore", UserWarning)
                bundle.writestr("manifest.json", json.dumps(valid_manifest))
                bundle.writestr("manifest.json", json.dumps(valid_manifest))
            with self.assertRaises(ValueError):
                installer.install(duplicate)

            empty_dir = root / "empty-dir"
            empty_dir.mkdir()
            with self.assertRaises(ValueError):
                installer.install(empty_dir)
            manifest_dir = root / "manifest-dir"
            manifest_dir.mkdir()
            (manifest_dir / "manifest.json").write_text(json.dumps(valid_manifest), encoding="utf-8")
            (manifest_dir / "SKILL.md").write_text("x", encoding="utf-8")
            (manifest_dir / "ignored.py").write_text("raise RuntimeError", encoding="utf-8")
            (manifest_dir / "nested").mkdir()
            installed = installer.install(manifest_dir)
            self.assertEqual(installed["id"], "edge-skill")
            self.assertFalse((root / "skills" / "edge-skill" / "ignored.py").exists())
            installer.remove("edge-skill")

            bad_id = root / "bad-id.zip"
            valid_manifest["id"] = "bad/id"
            with zipfile.ZipFile(bad_id, "w") as bundle:
                bundle.writestr("manifest.json", json.dumps(valid_manifest))
                bundle.writestr("SKILL.md", "x")
            with self.assertRaises(ValueError):
                installer.install(bad_id)
            with self.assertRaises(ValueError):
                installer._target("../bad")
            with patch.object(Path, "is_symlink", return_value=True):
                with self.assertRaises(ValueError):
                    installer.install(manifest_dir)
            with patch("nexo.skills.manifest.SkillManifest.compatible", return_value=False):
                with self.assertRaises(ValueError):
                    installer.install(valid_archive_for_checksum)
            symlink_archive = root / "skill-symlink.zip"
            link_info = zipfile.ZipInfo("SKILL.md")
            link_info.external_attr = 0o120000 << 16
            with zipfile.ZipFile(symlink_archive, "w") as bundle:
                bundle.writestr(
                    "manifest.json",
                    json.dumps({"id": "symlink-skill", "name": "S", "version": "1", "description": "s"}),
                )
                bundle.writestr(link_info, "target")
            with self.assertRaises(ValueError):
                installer.install(symlink_archive)
            (root / "skills" / "existing").mkdir(parents=True)
            dependency_manifest = {
                "id": "dependency-skill",
                "name": "D",
                "version": "1",
                "description": "d",
                "requires": ["existing"],
            }
            dependency_installed = root / "dependency-installed.zip"
            with zipfile.ZipFile(dependency_installed, "w") as bundle:
                bundle.writestr("manifest.json", json.dumps(dependency_manifest))
                bundle.writestr("SKILL.md", "d")
            self.assertEqual(installer.install(dependency_installed)["id"], "dependency-skill")

    def test_extra_manager_rejects_corrupt_archives_and_state(self) -> None:
        with TemporaryDirectory() as temp:
            root = Path(temp)
            manager = ExtraManager(root)
            no_manifest = root / "no-manifest.zip"
            with zipfile.ZipFile(no_manifest, "w") as bundle:
                bundle.writestr("payload/data.txt", "x")
            with self.assertRaises(ValueError):
                manager.install(no_manifest)
            unsafe = root / "unsafe.zip"
            manifest = {"id": "edge", "version": "1", "core_version": __version__, "description": "edge"}
            with zipfile.ZipFile(unsafe, "w") as bundle:
                bundle.writestr("manifest.json", json.dumps(manifest))
                bundle.writestr("../escape.txt", "x")
            with self.assertRaises(ValueError):
                manager.install(unsafe)
            valid = root / "valid.zip"
            valid_manifest = {"id": "valid", "version": "1", "core_version": __version__, "description": "valid"}
            with zipfile.ZipFile(valid, "w") as bundle:
                bundle.writestr("manifest.json", json.dumps(valid_manifest))
                bundle.writestr("payload/", "")
                bundle.writestr("payload/data.txt", "ok")
            with self.assertRaises(ValueError):
                manager.install(valid, expected_sha256="bad")
            with patch("nexo.extras.manager._platform_name", return_value="plan9"):
                incompatible = root / "incompatible.zip"
                incompatible_manifest = {**valid_manifest, "id": "incompatible", "platforms": ["windows"]}
                with zipfile.ZipFile(incompatible, "w") as bundle:
                    bundle.writestr("manifest.json", json.dumps(incompatible_manifest))
                    bundle.writestr("payload/data.txt", "ok")
                with self.assertRaises(ValueError):
                    manager.install(incompatible)
            with patch.object(Path, "is_relative_to", return_value=False):
                with self.assertRaises(ValueError):
                    manager.install(valid)
            manager.root.mkdir(parents=True, exist_ok=True)
            manager.state_path.write_text(
                json.dumps([{"manifest": valid_manifest, "tree_sha256": "bad"}]), encoding="utf-8"
            )
            self.assertEqual(manager.list_installed(), ())
            duplicate = root / "duplicate-extra.zip"
            with warnings.catch_warnings(), zipfile.ZipFile(duplicate, "w") as bundle:
                warnings.simplefilter("ignore", UserWarning)
                bundle.writestr("manifest.json", json.dumps(valid_manifest))
                bundle.writestr("payload/data.txt", "a")
                bundle.writestr("payload/data.txt", "b")
            with self.assertRaises(ValueError):
                manager.install(duplicate)
            symlink = root / "symlink-extra.zip"
            link_info = zipfile.ZipInfo("payload/link")
            link_info.external_attr = 0o120000 << 16
            with zipfile.ZipFile(symlink, "w") as bundle:
                bundle.writestr("manifest.json", json.dumps({**valid_manifest, "id": "symlink"}))
                bundle.writestr(link_info, "target")
            with self.assertRaises(ValueError):
                manager.install(symlink)
            installed = manager.install(valid)
            (installed.root.parent / "keep.txt").write_text("keep", encoding="utf-8")
            manager.remove("valid")
            manager.root.mkdir(parents=True, exist_ok=True)
            manager.state_path.write_text(json.dumps({"not": "a list"}), encoding="utf-8")
            self.assertEqual(manager.list_installed(), ())
            with self.assertRaises(KeyError):
                manager.verify("missing")
            with self.assertRaises(KeyError):
                manager.remove("missing")


if __name__ == "__main__":
    unittest.main()
