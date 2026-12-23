from __future__ import annotations

import json
import tempfile
import unittest
import zipfile
from pathlib import Path

from nexo.skills.catalog import discover_skill_catalog
from nexo.skills.installer import SkillInstaller, _parse_skill_md_frontmatter
from nexo.skills.loader import SkillRecord, discover_skills, load_skill
from nexo.skills.manifest import SkillManifest
from nexo.skills.runtime import SkillRuntime
from nexo.skills.selector import render_skill_guidance, select_builtin_skills
from nexo.skills.state import SkillStateStore


def _manifest(**overrides: object) -> dict[str, object]:
    value: dict[str, object] = {
        "id": "sample-skill",
        "name": "Sample Skill",
        "version": "1.0.0",
        "api_version": "1",
        "description": "Skill de prueba",
        "instructions": "SKILL.md",
        "tools": ["read_file"],
        "resources": [],
        "allowed_modes": ["ANY"],
        "output_contract": "report",
        "trust_level": "declarative",
    }
    value.update(overrides)
    return value


class SkillManifestTests(unittest.TestCase):
    def test_manifest_is_validated_and_serialized(self) -> None:
        manifest = SkillManifest.from_object(_manifest())
        self.assertEqual(manifest.skill_id, "sample-skill")
        self.assertEqual(manifest.to_dict()["tools"], ["read_file"])

    def test_path_escape_is_rejected(self) -> None:
        with self.assertRaisesRegex(ValueError, "ruta relativa"):
            SkillManifest.from_object(_manifest(instructions="../secret.md"))

    def test_unknown_trust_level_is_rejected(self) -> None:
        with self.assertRaisesRegex(ValueError, "trust_level"):
            SkillManifest.from_object(_manifest(trust_level="python_in_process"))

    def test_tool_scope_cannot_escalate_a_declarative_read_skill(self) -> None:
        with self.assertRaisesRegex(ValueError, "tool_scopes"):
            SkillManifest.from_object(_manifest(tool_scopes={"write_file": "write"}))

    def test_tags_are_optional_and_capped(self) -> None:
        manifest = SkillManifest.from_object(_manifest(tags=["pdf", "informes"]))
        self.assertEqual(manifest.tags, ("pdf", "informes"))
        with self.assertRaisesRegex(ValueError, "tags"):
            SkillManifest.from_object(_manifest(tags=[f"tag-{index}" for index in range(17)]))


class SkillFrontmatterParserTests(unittest.TestCase):
    def test_reads_market_frontmatter_with_flow_list(self) -> None:
        text = (
            "---\n"
            "name: pdf-toolkit\n"
            'description: "Genera y revisa documentos PDF"\n'
            "version: 2.1.0\n"
            "tags: [pdf, informes]\n"
            "---\n"
            "# Cuerpo de la Skill\n"
        )
        fields = _parse_skill_md_frontmatter(text)
        self.assertEqual(fields["name"], "pdf-toolkit")
        self.assertEqual(fields["description"], "Genera y revisa documentos PDF")
        self.assertEqual(fields["version"], "2.1.0")
        self.assertEqual(fields["tags"], ["pdf", "informes"])

    def test_reads_block_lists_folded_description_crlf_and_bom(self) -> None:
        text = (
            "\ufeff---\r\n"
            "name: browser\r\n"
            "description: >\r\n"
            "  Controla un navegador\r\n"
            "  para pruebas web\r\n"
            "tags:\r\n"
            "  - web\r\n"
            "  - qa\r\n"
            "---\r\n"
            "cuerpo"
        )
        fields = _parse_skill_md_frontmatter(text)
        self.assertEqual(fields["name"], "browser")
        self.assertEqual(fields["description"], "Controla un navegador para pruebas web")
        self.assertEqual(fields["tags"], ["web", "qa"])

    def test_text_without_a_closed_block_is_not_frontmatter(self) -> None:
        self.assertEqual(_parse_skill_md_frontmatter("---\nname: x\nsin cierre"), {})
        self.assertEqual(_parse_skill_md_frontmatter("solo cuerpo"), {})


class SkillLoaderTests(unittest.TestCase):
    def test_builtin_catalog_contains_engineering_skills(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            result = discover_skill_catalog(Path(directory))
        ids = {str(entry["id"]) for entry in result["entries"]}
        self.assertTrue({"repository-exploration", "planning", "security-review"}.issubset(ids))
        self.assertEqual(result["trust_boundary"]["discovery_executes_code"], False)

    def test_workspace_skill_loads_without_importing_code(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            skill_dir = root / "skills" / "sample-skill"
            skill_dir.mkdir(parents=True)
            (skill_dir / "manifest.json").write_text(json.dumps(_manifest()), encoding="utf-8")
            (skill_dir / "SKILL.md").write_text("instrucciones", encoding="utf-8")
            result = discover_skills(root, include_builtins=False)
            self.assertEqual(len(result.records), 1)
            self.assertEqual(result.records[0].instructions_text, "instrucciones")
            self.assertEqual(load_skill(root, "sample-skill").manifest.name, "Sample Skill")

    def test_invalid_workspace_skill_is_reported(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            skill_dir = root / "skills" / "invalid"
            skill_dir.mkdir(parents=True)
            (skill_dir / "manifest.json").write_text("{}", encoding="utf-8")
            result = discover_skills(root, include_builtins=False)
        self.assertEqual(result.records, ())
        self.assertEqual(len(result.errors), 1)
        self.assertIn("invalid", result.errors[0])


class SkillInstallerTests(unittest.TestCase):
    def test_install_verify_remove_zip_without_importing_code(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            archive = root / "sample-skill.zip"
            with zipfile.ZipFile(archive, "w") as bundle:
                bundle.writestr("manifest.json", json.dumps(_manifest()))
                bundle.writestr("SKILL.md", "instrucciones declarativas")
            installer = SkillInstaller(root)
            result = installer.install(archive)
            self.assertEqual(result["id"], "sample-skill")
            self.assertTrue((root / "skills" / "sample-skill" / "SKILL.md").is_file())
            self.assertEqual(load_skill(root, "sample-skill").digest_sha256, result["digest_sha256"])
            installer.remove("sample-skill")
            self.assertFalse((root / "skills" / "sample-skill").exists())

    def test_external_directory_is_adapted_to_a_declarative_manifest(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            external = root / "Claude Style Skill"
            external.mkdir()
            (external / "SKILL.md").write_text("solo instrucciones", encoding="utf-8")
            result = SkillInstaller(root).install(external)
            self.assertEqual(result["id"], "claude-style-skill")
            self.assertEqual(load_skill(root, "claude-style-skill").manifest.trust_level, "declarative")

    def test_external_directory_uses_frontmatter_and_collects_safe_references(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            external = root / "Market Skill"
            for folder in ("references", "resources", "examples", "scripts"):
                (external / folder).mkdir(parents=True)
            (external / "SKILL.md").write_text(
                "---\n"
                "name: PDF Toolkit\n"
                "description: Genera y revisa documentos PDF.\n"
                "version: 2.1.0\n"
                "tags: [pdf, informes]\n"
                "---\n"
                "instrucciones reales",
                encoding="utf-8",
            )
            (external / "references" / "architecture.md").write_text("arquitectura", encoding="utf-8")
            (external / "references" / "security-risk.md").write_text("riesgos", encoding="utf-8")
            (external / "references" / "logo.png").write_bytes(b"png")
            (external / "resources" / "data.json").write_text("{}", encoding="utf-8")
            (external / "examples" / "usage.txt").write_text("uso", encoding="utf-8")
            (external / "scripts" / "run.py").write_text("print('fuera')", encoding="utf-8")
            result = SkillInstaller(root).install(external)
            self.assertEqual(result["id"], "pdf-toolkit")
            self.assertEqual(result["name"], "PDF Toolkit")
            self.assertEqual(result["description"], "Genera y revisa documentos PDF.")
            self.assertEqual(result["version"], "2.1.0")
            self.assertEqual(result["tags"], ["pdf", "informes"])
            self.assertEqual(
                result["resources"],
                [
                    "examples/usage.txt",
                    "references/architecture.md",
                    "references/security-risk.md",
                    "resources/data.json",
                ],
            )
            skill_root = root / "skills" / "pdf-toolkit"
            self.assertTrue((skill_root / "references" / "architecture.md").is_file())
            self.assertTrue((skill_root / "manifest.json").is_file())
            self.assertFalse((skill_root / "scripts").exists())
            self.assertFalse((skill_root / "references" / "logo.png").exists())
            record = load_skill(root, "pdf-toolkit")
            self.assertIn("instrucciones reales", record.instructions_text)

    def test_zip_with_skill_md_installs_adapted_manifest_and_references(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            archive = root / "market-skill.zip"
            with zipfile.ZipFile(archive, "w") as bundle:
                bundle.writestr(
                    "SKILL.md",
                    "---\nname: browser-use\ndescription: Controla un navegador para pruebas web.\n---\ninstrucciones",
                )
                bundle.writestr("references/usage.md", "guia de uso")
                bundle.writestr("scripts/run.py", "print('fuera')")
            result = SkillInstaller(root).install(archive)
            self.assertEqual(result["id"], "browser-use")
            self.assertEqual(result["resources"], ["references/usage.md"])
            skill_root = root / "skills" / "browser-use"
            self.assertTrue((skill_root / "references" / "usage.md").is_file())
            self.assertTrue((skill_root / "manifest.json").is_file())
            self.assertFalse((skill_root / "scripts").exists())

    def test_zip_without_manifest_or_skill_md_is_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            archive = root / "hollow.zip"
            with zipfile.ZipFile(archive, "w") as bundle:
                bundle.writestr("README.md", "nada util")
            with self.assertRaisesRegex(ValueError, "manifest.json ni SKILL.md"):
                SkillInstaller(root).install(archive)

    def test_adapted_zip_rejects_reference_path_escape(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            archive = root / "escape.zip"
            with zipfile.ZipFile(archive, "w") as bundle:
                bundle.writestr("SKILL.md", "---\nname: escape\ndescription: d\n---\ninstrucciones")
                bundle.writestr("references/../../evil.md", "fuera")
            with self.assertRaises(ValueError):
                SkillInstaller(root).install(archive)
            self.assertFalse((root / "skills" / "escape").exists())

    def test_adapted_zip_rejects_symlink_even_if_undeclared(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            archive = root / "linked.zip"
            link = zipfile.ZipInfo("assets/link.png")
            link.external_attr = 0o120000 << 16
            with zipfile.ZipFile(archive, "w") as bundle:
                bundle.writestr("SKILL.md", "---\nname: linked\ndescription: d\n---\ninstrucciones")
                bundle.writestr(link, "references/real.md")
            with self.assertRaisesRegex(ValueError, "enlaces simbolicos"):
                SkillInstaller(root).install(archive)
            self.assertFalse((root / "skills" / "linked").exists())

    def test_adapted_zip_rejects_oversized_skill_md(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            archive = root / "huge.zip"
            with zipfile.ZipFile(archive, "w") as bundle:
                bundle.writestr("SKILL.md", "x" * (1_048_576 + 1))
            with self.assertRaisesRegex(ValueError, "demasiado grande"):
                SkillInstaller(root).install(archive)

    def test_zip_rejects_oversized_manifest(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            archive = root / "huge-manifest.zip"
            with zipfile.ZipFile(archive, "w") as bundle:
                bundle.writestr("manifest.json", "{" + '"pad": "' + "y" * (1_048_576 + 1) + '"}')
                bundle.writestr("SKILL.md", "instrucciones")
            with self.assertRaisesRegex(ValueError, "demasiado grande"):
                SkillInstaller(root).install(archive)

    def test_install_rejects_builtin_id_collision(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            external = root / "market-planning"
            external.mkdir()
            (external / "SKILL.md").write_text(
                "---\nname: planning\ndescription: Otro planning.\n---\ninstrucciones",
                encoding="utf-8",
            )
            with self.assertRaisesRegex(ValueError, "colisiona con una builtin"):
                SkillInstaller(root).install(external)
            self.assertFalse((root / "skills" / "planning").exists())

    def test_zip_slip_is_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            archive = root / "unsafe.zip"
            with zipfile.ZipFile(archive, "w") as bundle:
                bundle.writestr("manifest.json", json.dumps(_manifest()))
                bundle.writestr("../outside.txt", "no")
            with self.assertRaises(ValueError):
                SkillInstaller(root).install(archive)


class SkillRuntimeTests(unittest.TestCase):
    class _Registry:
        def __init__(self, names: set[str]) -> None:
            self.names = names

        def get(self, name: str) -> object:
            if name not in self.names:
                raise KeyError(name)
            return object()

    def test_runtime_blocks_unavailable_declared_tool(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            skill_dir = root / "skills" / "sample-skill"
            skill_dir.mkdir(parents=True)
            (skill_dir / "manifest.json").write_text(json.dumps(_manifest(tools=["missing_tool"])), encoding="utf-8")
            (skill_dir / "SKILL.md").write_text("instrucciones", encoding="utf-8")
            record = load_skill(root, "sample-skill")
        result = SkillRuntime().prepare(record, self._Registry(set()))
        self.assertEqual(result.status, "blocked")
        self.assertEqual(result.blocked_tools, ("missing_tool",))

    def test_runtime_prepares_available_tools(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            skill_dir = root / "skills" / "sample-skill"
            skill_dir.mkdir(parents=True)
            (skill_dir / "manifest.json").write_text(json.dumps(_manifest()), encoding="utf-8")
            (skill_dir / "SKILL.md").write_text("instrucciones", encoding="utf-8")
            record = load_skill(root, "sample-skill")
        result = SkillRuntime().prepare(record, self._Registry({"read_file"}))
        self.assertTrue(result.ok)
        self.assertEqual(result.tool_names, ("read_file",))

    def test_runtime_executes_only_declared_tool(self) -> None:
        class Registry:
            def get(self, name: str) -> object:
                return object()

            def execute(self, name: str, **kwargs: object) -> dict[str, object]:
                return {"name": name, "source": kwargs.get("_source"), "status": "ok"}

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            skill_dir = root / "skills" / "sample-skill"
            skill_dir.mkdir(parents=True)
            (skill_dir / "manifest.json").write_text(json.dumps(_manifest()), encoding="utf-8")
            (skill_dir / "SKILL.md").write_text("instrucciones", encoding="utf-8")
            record = load_skill(root, "sample-skill")
        result = SkillRuntime().execute(record, Registry(), "read_file", path="README.md")
        self.assertEqual(result["status"], "ok")
        self.assertEqual(result["source"], "subagent")

        blocked = SkillRuntime().execute(record, Registry(), "apply_patch")
        self.assertEqual(blocked["status"], "blocked")

    def test_runtime_blocks_write_tool_when_skill_scope_is_read(self) -> None:
        class Spec:
            risk_class = "FILE_WRITE"
            side_effects = True

        class Registry:
            def get(self, name: str) -> object:
                return Spec()

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            skill_dir = root / "skills" / "sample-skill"
            skill_dir.mkdir(parents=True)
            (skill_dir / "manifest.json").write_text(json.dumps(_manifest(tools=["write_file"])), encoding="utf-8")
            (skill_dir / "SKILL.md").write_text("instrucciones", encoding="utf-8")
            record = load_skill(root, "sample-skill")
        result = SkillRuntime().prepare(record, Registry())
        self.assertEqual(result.status, "blocked")


class SkillSelectorTests(unittest.TestCase):
    @staticmethod
    def _install_workspace_skill(root: Path, skill_id: str, description: str, *, tags: object = None) -> None:
        skill_dir = root / "skills" / skill_id
        skill_dir.mkdir(parents=True, exist_ok=True)
        payload = _manifest(id=skill_id, name=skill_id, description=description, tags=tags or [])
        (skill_dir / "manifest.json").write_text(json.dumps(payload), encoding="utf-8")
        (skill_dir / "SKILL.md").write_text("instrucciones de la skill externa", encoding="utf-8")

    def test_selects_debugging_for_error_objective(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            selected = select_builtin_skills(Path(directory), "corrige este traceback", mode="DEBUG")
        self.assertEqual(selected[0].manifest.skill_id, "debugging")
        guidance = render_skill_guidance(selected)
        self.assertIn("Skills activas de Nexo", guidance)
        self.assertIn("causa raiz", guidance)

    def test_explicit_skill_respects_mode(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            selected = select_builtin_skills(
                Path(directory), "una tarea cualquiera", mode="REVIEW", explicit_ids=("implementation",)
            )
        self.assertEqual(selected[0].manifest.skill_id, "repository-exploration")

    def test_disabled_builtin_is_not_selected(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            SkillStateStore(root).set_enabled("debugging", False)
            selected = select_builtin_skills(root, "corrige este traceback", mode="DEBUG")
        self.assertNotEqual(selected[0].manifest.skill_id, "debugging")

    def test_enabled_workspace_skill_auto_selects_by_tokens(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            self._install_workspace_skill(root, "pdf-toolkit", "Genera y revisa documentos PDF.")
            SkillStateStore(root).set_enabled("pdf-toolkit", True)
            selected = select_builtin_skills(root, "abre el pdf del presupuesto", mode="ANY")
        ids = {record.manifest.skill_id for record in selected}
        self.assertIn("pdf-toolkit", ids)

    def test_workspace_skill_stays_out_until_enabled(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            self._install_workspace_skill(root, "pdf-toolkit", "Genera y revisa documentos PDF.")
            selected = select_builtin_skills(root, "abre el pdf del presupuesto", mode="ANY")
        ids = {record.manifest.skill_id for record in selected}
        self.assertNotIn("pdf-toolkit", ids)

    def test_single_weak_description_token_does_not_select_workspace_skill(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            self._install_workspace_skill(root, "ofimatica", "Automatiza presentaciones de diapositivas.")
            SkillStateStore(root).set_enabled("ofimatica", True)
            selected = select_builtin_skills(root, "prepara la presentacion del kickoff", mode="ANY")
        ids = {record.manifest.skill_id for record in selected}
        self.assertNotIn("ofimatica", ids)

    def test_workspace_skill_respects_mode_gate(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            skill_dir = root / "skills" / "docker-deploy"
            skill_dir.mkdir(parents=True)
            (skill_dir / "manifest.json").write_text(
                json.dumps(_manifest(id="docker-deploy", allowed_modes=["DEBUG"], tags=["docker"])),
                encoding="utf-8",
            )
            (skill_dir / "SKILL.md").write_text("instrucciones", encoding="utf-8")
            SkillStateStore(root).set_enabled("docker-deploy", True)
            in_debug = select_builtin_skills(root, "despliega con docker la release", mode="DEBUG")
            in_review = select_builtin_skills(root, "despliega con docker la release", mode="REVIEW")
        self.assertIn("docker-deploy", {record.manifest.skill_id for record in in_debug})
        self.assertNotIn("docker-deploy", {record.manifest.skill_id for record in in_review})

    def test_guidance_strips_frontmatter_from_instructions(self) -> None:
        record = SkillRecord(
            SkillManifest.from_object(_manifest()),
            Path("."),
            "workspace",
            "digest",
            "---\nname: sample-skill\ndescription: descripcion muy larga\n---\ncuerpo util",
        )
        guidance = render_skill_guidance((record,))
        self.assertNotIn("descripcion muy larga", guidance)
        self.assertIn("cuerpo util", guidance)

    def test_guidance_lists_references_for_progressive_reading(self) -> None:
        record = SkillRecord(
            SkillManifest.from_object(
                _manifest(resources=["references/architecture.md", "references/security-risk.md"])
            ),
            Path("."),
            "workspace",
            "digest",
            "instrucciones",
        )
        guidance = render_skill_guidance((record,))
        self.assertIn("via read_file: skills/sample-skill/references/architecture.md", guidance)
        self.assertIn("skills/sample-skill/references/security-risk.md", guidance)

    def test_guidance_reference_index_is_capped(self) -> None:
        resources = [f"references/part-{index:02d}.md" for index in range(10)]
        record = SkillRecord(
            SkillManifest.from_object(_manifest(resources=resources)),
            Path("."),
            "workspace",
            "digest",
            "instrucciones",
        )
        guidance = render_skill_guidance((record,))
        self.assertIn("skills/sample-skill/references/part-07.md", guidance)
        self.assertNotIn("part-08.md", guidance)
        self.assertIn("(y 2 mas)", guidance)


class SkillStateStoreTests(unittest.TestCase):
    def test_builtin_defaults_enabled_and_workspace_defaults_disabled(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            store = SkillStateStore(Path(directory))
            self.assertTrue(store.enabled("planning", source="builtin"))
            self.assertFalse(store.enabled("external", source="workspace"))

    def test_state_is_written_atomically_and_reloaded(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            store = SkillStateStore(root)
            store.set_enabled("planning", False)
            self.assertFalse(SkillStateStore(root).enabled("planning", source="builtin"))
            store.set_enabled("planning", True)
            self.assertTrue(SkillStateStore(root).enabled("planning", source="builtin"))


if __name__ == "__main__":
    unittest.main()
