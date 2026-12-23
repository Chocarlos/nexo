from __future__ import annotations

import json
import os
import unittest
import zipfile
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import PropertyMock, patch

from nexo import __version__
from nexo.commands.base import CommandResult
from nexo.commands.extension_commands import handle_extras_command, handle_skills_command
from nexo.extras.manager import ExtraManager, ExtraManifest, ExtraRecord, _architecture_name, _safe_member
from nexo.http_handlers.extra_payloads import extra_catalog_payload
from nexo.skills.manifest import SkillManifest
from nexo.telemetry import TechnicalTelemetry


def _context(root: Path) -> SimpleNamespace:
    return SimpleNamespace(project_context=SimpleNamespace(root_path=root))


def _skill_archive(root: Path, skill_id: str = "custom-skill") -> Path:
    archive = root / f"{skill_id}.zip"
    manifest = {
        "id": skill_id,
        "name": "Custom skill",
        "version": "1.0.0",
        "api_version": "1",
        "description": "A test declarative skill",
        "instructions": "SKILL.md",
        "allowed_modes": ["ANY"],
        "output_contract": "report",
        "scope": "workspace",
        "platforms": ["any"],
        "architectures": ["any"],
    }
    with zipfile.ZipFile(archive, "w") as bundle:
        bundle.writestr("manifest.json", json.dumps(manifest))
        bundle.writestr("SKILL.md", "# custom\n")
    return archive


def _extra_archive(root: Path, extra_id: str = "custom-extra") -> Path:
    archive = root / f"{extra_id}.zip"
    manifest = {
        "id": extra_id,
        "version": "1.0.0",
        "core_version": __version__,
        "description": "A test extra",
    }
    with zipfile.ZipFile(archive, "w") as bundle:
        bundle.writestr("manifest.json", json.dumps(manifest))
        bundle.writestr("payload/data.txt", "ok")
    return archive


class ExtensionCommandTests(unittest.TestCase):
    def test_skills_commands_cover_catalog_lifecycle_and_errors(self) -> None:
        with TemporaryDirectory() as temp:
            root = Path(temp)
            context = _context(root)

            listed = handle_skills_command("/skills list", context, CommandResult)
            self.assertTrue(listed.handled)
            self.assertIn("Skills disponibles", listed.user_message or "")
            self.assertIn("planning", listed.user_message or "")

            info = handle_skills_command("/skills info planning", context, CommandResult)
            self.assertIn("planning", info.user_message or "")
            self.assertTrue(info.memory_note)
            verified = handle_skills_command("/skills verify planning", context, CommandResult)
            self.assertIn("Skill verificada", verified.user_message or "")
            enabled = handle_skills_command("/skills enable planning", context, CommandResult)
            disabled = handle_skills_command("/skills disable planning", context, CommandResult)
            self.assertIn("habilitada", enabled.user_message or "")
            self.assertIn("deshabilitada", disabled.user_message or "")
            with patch("nexo.skills.load_skill", return_value=SimpleNamespace(status="incompatible")):
                incompatible = handle_skills_command("/skills enable planning", context, CommandResult)
            self.assertIn("No pude cambiar", incompatible.user_message or "")

            archive = _skill_archive(root)
            installed = handle_skills_command(f"/skills install {archive}", context, CommandResult)
            self.assertIn("Skill instalada", installed.user_message or "")
            duplicate = handle_skills_command(f"/skills install {archive}", context, CommandResult)
            self.assertIn("No pude instalar", duplicate.user_message or "")
            removed = handle_skills_command("/skills remove custom-skill", context, CommandResult)
            self.assertIn("eliminada", removed.user_message or "")
            removed_again = handle_skills_command("/skills remove custom-skill", context, CommandResult)
            self.assertIn("No pude eliminar", removed_again.user_message or "")

            invalid_dir = root / "skills" / "invalid"
            invalid_dir.mkdir(parents=True)
            (invalid_dir / "manifest.json").write_text("{not json", encoding="utf-8")
            listed_with_error = handle_skills_command("/skills list", context, CommandResult)
            self.assertIn("razon:", listed_with_error.user_message or "")

            messages = [
                handle_skills_command(command, context, CommandResult).user_message or ""
                for command in (
                    "/skills install",
                    "/skills remove",
                    "/skills enable",
                    "/skills info missing",
                    "/skills verify missing",
                    "/skills unknown",
                )
            ]
            self.assertTrue(all(messages))
            self.assertIn("invalida", messages[-1])

    def test_extras_commands_cover_install_verify_remove_rollback_and_errors(self) -> None:
        with TemporaryDirectory() as temp:
            root = Path(temp)
            context = _context(root)
            listed = handle_extras_command("/extras list", context, CommandResult)
            self.assertIn("Ningun extra instalado", listed.user_message or "")
            self.assertIn("document-conversion", listed.user_message or "")
            named_install = handle_extras_command("/extras install document-conversion", context, CommandResult)
            self.assertIn("no tiene un ZIP descargable", named_install.user_message or "")
            archive = _extra_archive(root)
            installed = handle_extras_command(f"/extras install {archive}", context, CommandResult)
            self.assertIn("Extra instalado", installed.user_message or "")
            duplicate = handle_extras_command(f"/extras install {archive}", context, CommandResult)
            self.assertIn("No pude instalar", duplicate.user_message or "")
            listed_with_record = handle_extras_command("/extras list", context, CommandResult)
            self.assertIn("custom-extra", listed_with_record.user_message or "")
            verified = handle_extras_command("/extras verify custom-extra", context, CommandResult)
            self.assertIn("Extra verificado", verified.user_message or "")
            removed = handle_extras_command("/extras remove custom-extra", context, CommandResult)
            self.assertIn("eliminado", removed.user_message or "")

            _extra_archive(root)
            handle_extras_command(f"/extras install {root / 'custom-extra.zip'}", context, CommandResult)
            rolled_back = handle_extras_command("/extras rollback custom-extra", context, CommandResult)
            self.assertIn("revertido", rolled_back.user_message or "")
            messages = [
                handle_extras_command(command, context, CommandResult).user_message or ""
                for command in (
                    "/extras install",
                    "/extras verify missing",
                    "/extras remove",
                    "/extras rollback missing",
                    "/extras unknown",
                )
            ]
            self.assertTrue(all(messages))
            self.assertIn("invalida", messages[-1])

    def test_extra_catalog_payload_exposes_only_verified_records(self) -> None:
        with TemporaryDirectory() as temp:
            root = Path(temp)
            context = _context(root)
            archive = _extra_archive(root)
            handle_extras_command(f"/extras install {archive}", context, CommandResult)
            payload = extra_catalog_payload(SimpleNamespace(_project_root=lambda: root))
            self.assertEqual(payload["schema"], "nexo.extra_catalog")
            self.assertEqual(payload["summary"]["total"], 1)
            self.assertFalse(payload["trust_boundary"]["installation_executes_code"])


class SkillManifestValidationTests(unittest.TestCase):
    def test_manifest_rejects_invalid_paths_scopes_and_tools(self) -> None:
        base = {
            "id": "valid",
            "name": "Valid",
            "version": "1",
            "description": "valid",
        }
        for update in (
            {"id": "../bad"},
            {"api_version": "9"},
            {"trust_level": "native"},
            {"scope": "project"},
            {"output_contract": "binary"},
            {"instructions": "../SKILL.md"},
            {"resources": ["./secret.txt"]},
            {"tools": ["bad tool"]},
            {"tool_scopes": {"missing": "read"}},
            {"tool_scopes": {"read_file": "execute"}},
        ):
            payload = {**base, **update}
            with self.assertRaises(ValueError):
                SkillManifest.from_object(payload)


class ExtraManifestValidationTests(unittest.TestCase):
    def test_manifest_values_compatibility_and_record_rendering(self) -> None:
        base = {
            "id": "valid-extra",
            "version": "1.0.0",
            "core_version": __version__,
            "description": "valid",
        }
        self.assertEqual(ExtraManifest.from_object({**base, "platforms": "any"}).platforms, ("any",))
        self.assertEqual(ExtraManifest.from_object({**base, "architectures": ("any",)}).architectures, ("any",))
        for update in (
            {"id": "../bad"},
            {"version": ""},
            {"core_version": "9.9.9"},
            {"description": ""},
            {"api_version": "9"},
            {"kind": "unknown"},
            {"trust_level": "native"},
            {"platforms": ["plan9"]},
            {"architectures": ["mips"]},
            {"archive_sha256": "bad"},
            {"platforms": {"not": "a list"}},
        ):
            with self.assertRaises(ValueError):
                ExtraManifest.from_object({**base, **update})
        for member in ("", "../x", "x/../y", "C:\\x"):
            with self.assertRaises(ValueError):
                _safe_member(member)
        with patch.object(Path, "parts", new_callable=PropertyMock, return_value=("x", "")):
            with self.assertRaises(ValueError):
                _safe_member("x/y")
        manifest = ExtraManifest.from_object(base)
        record = ExtraRecord(manifest, Path("/outside"), "tree", "archive")
        self.assertEqual(record.to_dict(workspace=Path("/workspace"))["path"], str(Path("/outside")))
        with TemporaryDirectory() as temp:
            workspace = Path(temp)
            inside = workspace / "installed"
            inside.mkdir()
            inside_record = ExtraRecord(manifest, inside, "tree")
            self.assertEqual(inside_record.to_dict(workspace=workspace)["path"], "installed")
        with patch("nexo.extras.manager.platform.machine", return_value="aarch64"):
            self.assertTrue(ExtraManifest.from_object({**base, "architectures": ["arm64"]}).compatible())
        with patch("nexo.extras.manager.platform.machine", return_value="mystery"):
            self.assertEqual(_architecture_name(), "mystery")
        with self.assertRaises(ValueError):
            ExtraManifest.from_object(None)

    def test_telemetry_keeps_only_allowlisted_technical_fields(self) -> None:
        with TemporaryDirectory() as temp, patch.dict(os.environ, {"NEXO_DIAGNOSTICS_ENABLED": "1"}):
            telemetry = TechnicalTelemetry(Path(temp))
            self.assertTrue(
                telemetry.record(
                    "release_check",
                    {"enabled": True, "platform": "windows", "status": "ok", "secret": "redact"},
                )
            )
            payload = json.loads(telemetry.path.read_text(encoding="utf-8"))
            self.assertEqual(payload["fields"], {"enabled": True, "platform": "windows", "status": "ok"})

    def test_extra_manager_handles_corrupt_state_and_empty_sources(self) -> None:
        with TemporaryDirectory() as temp:
            root = Path(temp)
            manager = ExtraManager(root)
            with self.assertRaises(ValueError):
                manager.install(root / "missing.zip")
            with self.assertRaises(KeyError):
                manager.verify("missing")
            manager.root.mkdir(parents=True)
            manager.state_path.write_text(
                json.dumps(
                    [
                        {
                            "manifest": {
                                "id": "valid-extra",
                                "version": "1",
                                "core_version": __version__,
                                "description": "x",
                            }
                        }
                    ]
                ),
                encoding="utf-8",
            )
            self.assertEqual(manager.list_installed(), ())


if __name__ == "__main__":
    unittest.main()
