from __future__ import annotations

import hashlib
import json
import unittest
import zipfile
from pathlib import Path
from tempfile import TemporaryDirectory

from nexo import __version__
from nexo.extras import (
    EXTRA_CATALOG,
    ExtraManager,
    ExtraManifest,
    OptionalExtraUnavailable,
    require_extra,
)
from nexo.extras.document_conversion import LocalDocumentConverter, create_document_converter
from nexo.extras.universal_file_extraction import UniversalFileExtractor, create_universal_file_extractor


class ExtraManagerTests(unittest.TestCase):
    def test_catalog_describes_both_heavy_capabilities(self) -> None:
        self.assertEqual({item.extra_id for item in EXTRA_CATALOG}, {"document-conversion", "universal-extraction"})
        self.assertEqual({item.approximate_size for item in EXTRA_CATALOG}, {"~365 MB", "~484 MB"})
        self.assertTrue(all(item.platforms and item.integrity and item.installation for item in EXTRA_CATALOG))

    def test_missing_extra_has_actionable_install_command(self) -> None:
        with TemporaryDirectory() as temp:
            with self.assertRaisesRegex(OptionalExtraUnavailable, r"nexo extras install <ZIP>"):
                require_extra(ExtraManager(Path(temp)), "universal-extraction")

    def test_installed_extra_is_verified_before_use(self) -> None:
        class FakeManager:
            def verify(self, extra_id: str) -> str:
                return f"verified:{extra_id}"

        self.assertEqual(require_extra(FakeManager(), "document-conversion"), "verified:document-conversion")

    def test_factories_gate_the_correct_backends_on_verified_extras(self) -> None:
        class FakeManager:
            def __init__(self) -> None:
                self.verified: list[str] = []

            def verify(self, extra_id: str) -> str:
                self.verified.append(extra_id)
                return f"verified:{extra_id}"

        manager = FakeManager()
        self.assertIsInstance(create_document_converter(manager), LocalDocumentConverter)
        self.assertIsInstance(create_universal_file_extractor(manager), UniversalFileExtractor)
        self.assertEqual(manager.verified, ["document-conversion", "universal-extraction"])

    def test_factories_reject_uninstalled_backends(self) -> None:
        with TemporaryDirectory() as temp:
            manager = ExtraManager(Path(temp))
            with self.assertRaisesRegex(OptionalExtraUnavailable, "document-conversion"):
                create_document_converter(manager)
            with self.assertRaisesRegex(OptionalExtraUnavailable, "universal-extraction"):
                create_universal_file_extractor(manager)

    def test_manifest_rejects_unsafe_values(self) -> None:
        with self.assertRaises(ValueError):
            ExtraManifest.from_object({"id": "../bad", "version": "1", "core_version": __version__, "description": "x"})
        with self.assertRaises(ValueError):
            ExtraManifest.from_object(
                {"id": "bad", "version": "1", "core_version": __version__, "description": "x", "platforms": ["plan9"]}
            )

    def test_install_verify_tamper_and_remove(self) -> None:
        with TemporaryDirectory() as temp:
            root = Path(temp)
            archive = root / "demo.zip"
            manifest = {"id": "demo", "version": "1.0.0", "core_version": __version__, "description": "demo extra"}
            with zipfile.ZipFile(archive, "w") as bundle:
                bundle.writestr("manifest.json", json.dumps(manifest))
                bundle.writestr("payload/data.txt", "ok")
            manager = ExtraManager(root)
            record = manager.install(archive)
            self.assertEqual(record.manifest.extra_id, "demo")
            self.assertEqual(manager.verify("demo").status, "installed")
            (record.root / "payload/data.txt").write_text("tampered", encoding="utf-8")
            with self.assertRaises(ValueError):
                manager.verify("demo")
            manager.remove("demo")
            self.assertEqual(manager.list_installed(), ())

    def test_archive_digest_is_enforced_when_declared(self) -> None:
        with TemporaryDirectory() as temp:
            root = Path(temp)
            archive = root / "demo.zip"
            with zipfile.ZipFile(archive, "w") as bundle:
                bundle.writestr(
                    "manifest.json",
                    json.dumps(
                        {
                            "id": "demo",
                            "version": "1",
                            "core_version": __version__,
                            "description": "demo",
                            "archive_sha256": "0" * 64,
                        }
                    ),
                )
            with self.assertRaises(ValueError):
                ExtraManager(root).install(archive)

    def test_external_archive_digest_is_enforced(self) -> None:
        with TemporaryDirectory() as temp:
            root = Path(temp)
            archive = root / "demo.zip"
            with zipfile.ZipFile(archive, "w") as bundle:
                bundle.writestr(
                    "manifest.json",
                    json.dumps({"id": "demo", "version": "1", "core_version": __version__, "description": "demo"}),
                )
            digest = hashlib.sha256(archive.read_bytes()).hexdigest()
            manager = ExtraManager(root)
            with self.assertRaises(ValueError):
                manager.install(archive, expected_sha256="0" * 64)
            record = manager.install(archive, expected_sha256=digest)
            self.assertEqual(record.archive_sha256, digest)

    def test_rollback_removes_verified_extra_and_state(self) -> None:
        with TemporaryDirectory() as temp:
            root = Path(temp)
            archive = root / "demo.zip"
            with zipfile.ZipFile(archive, "w") as bundle:
                bundle.writestr(
                    "manifest.json",
                    json.dumps({"id": "demo", "version": "1", "core_version": __version__, "description": "demo"}),
                )
                bundle.writestr("payload/data.txt", "ok")
            manager = ExtraManager(root)
            manager.install(archive)
            manager.rollback("demo")
            self.assertEqual(manager.list_installed(), ())


if __name__ == "__main__":
    unittest.main()
