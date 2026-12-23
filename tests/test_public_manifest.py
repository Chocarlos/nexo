"""Manifiesto de exportacion publica (Ola 2, F2.9).

Garantiza que cada archivo trackeado tenga exactamente una clasificacion en
``release/public-manifest.txt``, que el arbol exportado no contenga nada
privado y que no aparezcan rutas personales nuevas en archivos publicos.

Corre en el repo privado y dentro del arbol publico exportado: lo que necesita
que ROOT sea un checkout git se salta cuando no lo es (un arbol recien
exportado no tiene ``.git``). En ese caso ``PublicTreeTests`` revisa el propio
arbol en vez de exportar uno nuevo.
"""

from __future__ import annotations

import contextlib
import importlib.util
import io
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "export_public_tree.py"


def _load_export_module():
    spec = importlib.util.spec_from_file_location("nexo_export_public_tree", SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    # dataclasses resuelve las anotaciones a traves de sys.modules.
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


export = _load_export_module()
MANIFEST = export.load_manifest(ROOT / export.DEFAULT_MANIFEST)
IN_GIT_CHECKOUT = export.is_git_checkout(ROOT)
GIT_AVAILABLE = shutil.which("git") is not None

# Las fixtures de redaccion usan usuarios sinteticos. No se permite deuda
# de rutas personales en archivos publicos.
KNOWN_PERSONAL_PATH_DEBT: frozenset[str] = frozenset()

# Las rutas personales de ejemplo se arman por partes para que este archivo no
# coincida con el propio escaneo.
_USER = "Car" + "los"


def _assert_personal_path_ratchet(case: unittest.TestCase, hits: list[Any]) -> None:
    offending = {hit.path for hit in hits}
    new = sorted(offending - KNOWN_PERSONAL_PATH_DEBT)
    detail = "\n".join(export.format_hits([hit for hit in hits if hit.path in new]))
    case.assertEqual(new, [], f"rutas personales nuevas en archivos publicos:\n{detail}")
    cleaned = sorted(KNOWN_PERSONAL_PATH_DEBT - offending)
    case.assertEqual(cleaned, [], f"quita de KNOWN_PERSONAL_PATH_DEBT los archivos ya limpios: {cleaned}")


def _walk_files(tree: Path, *, honor_gitignore: bool) -> list[str]:
    spec = None
    if honor_gitignore:
        import pathspec

        gitignore = tree / ".gitignore"
        lines = gitignore.read_text(encoding="utf-8").splitlines() if gitignore.is_file() else []
        spec = pathspec.PathSpec.from_lines("gitwildmatch", lines)
    files: list[str] = []
    for current, dirnames, filenames in os.walk(tree):
        rel_dir = Path(current).relative_to(tree).as_posix()
        prefix = "" if rel_dir == "." else f"{rel_dir}/"
        dirnames[:] = [
            name for name in dirnames if name != ".git" and (spec is None or not spec.match_file(f"{prefix}{name}/"))
        ]
        for name in filenames:
            rel = f"{prefix}{name}"
            if spec is None or not spec.match_file(rel):
                files.append(rel)
    return sorted(files)


class ManifestSyntaxTests(unittest.TestCase):
    def test_repo_manifest_declares_the_four_sections(self) -> None:
        self.assertEqual([section.name for section in MANIFEST.sections], list(export.KNOWN_SECTIONS))
        exported = {section.name for section in MANIFEST.sections if section.exported}
        self.assertEqual(exported, set(export.EXPORTED_SECTIONS))

    def test_glob_semantics_are_anchored_and_segment_aware(self) -> None:
        manifest = export.parse_manifest("[product]\ndocs/*.md\nsrc/**\n**/keep.txt\na/**/z.py\nreq*.txt\n")

        def exported(path: str) -> bool:
            return manifest.sections_for(path) == ("product",)

        self.assertTrue(exported("docs/guide.md"))
        self.assertFalse(exported("docs/contracts/api.md"), "'*' no debe cruzar '/'")
        self.assertFalse(exported("Docs/guide.md"), "las rutas de git distinguen mayusculas")
        self.assertTrue(exported("src/a/b/c.py"))
        self.assertFalse(exported("src"))
        self.assertTrue(exported("keep.txt"))
        self.assertTrue(exported("x/y/keep.txt"))
        self.assertTrue(exported("a/z.py"))
        self.assertTrue(exported("a/b/c/z.py"))
        self.assertTrue(exported("req-dev.txt"))
        self.assertFalse(exported("sub/req.txt"), "los patrones estan anclados a la raiz")

    def test_negation_only_subtracts_inside_its_section(self) -> None:
        manifest = export.parse_manifest(
            "[dev-tooling]\ntests/**\n!tests/secret_test.py\n[private]\ntests/secret_test.py\n"
        )
        self.assertEqual(manifest.sections_for("tests/test_a.py"), ("dev-tooling",))
        self.assertEqual(manifest.sections_for("tests/secret_test.py"), ("private",))

    def test_hash_inside_a_rule_is_part_of_the_file_name(self) -> None:
        manifest = export.parse_manifest("[private]\n# comentario\ninternal/informe #1 (x).md\n")
        self.assertEqual(manifest.sections_for("internal/informe #1 (x).md"), ("private",))

    def test_invalid_manifests_are_rejected(self) -> None:
        invalid = {
            "regla fuera de seccion": "docs/*.md\n",
            "seccion desconocida": "[publico]\nx\n",
            "seccion repetida": "[product]\nx\n[product]\ny\n",
            "barra inicial": "[product]\n/x\n",
            "barra final": "[product]\ndocs/\n",
            "barra invertida": "[product]\ndocs\\x.md\n",
            "doble estrella parcial": "[product]\nsrc/**.py\n",
            "segmento vacio": "[product]\na//b\n",
            "negacion vacia": "[product]\n!\n",
            "sin secciones": "# solo comentarios\n",
        }
        for label, text in invalid.items():
            with self.subTest(label), self.assertRaises(export.ManifestError):
                export.parse_manifest(text)


class ClassificationTests(unittest.TestCase):
    def test_reports_unclassified_and_ambiguous_paths(self) -> None:
        manifest = export.parse_manifest("[product]\nsrc/**\n[private]\nsrc/secret.py\ninternal/**\n")
        result = export.classify(["src/a.py", "src/secret.py", "internal/x.md", "loose.txt"], manifest)
        self.assertFalse(result.ok)
        self.assertEqual(result.unclassified, ["loose.txt"])
        self.assertEqual(result.ambiguous, {"src/secret.py": ("product", "private")})
        self.assertEqual(result.exported(), ["src/a.py"])
        self.assertEqual(result.by_section["private"], ["internal/x.md"])

    def test_repo_manifest_routes_known_paths(self) -> None:
        expected = {
            "nexo/__init__.py": "product",
            "desktop/package.json": "product",
            "integrations/vscode/README.md": "product",
            "docs/security-model.md": "product",
            "docs/contracts/local-http.md": "product",
            "README.md": "product",
            "requirements.txt": "product",
            "tests/test_public_manifest.py": "dev-tooling",
            "tests/integration/test_agent_flow.py": "dev-tooling",
            "scripts/export_public_tree.py": "dev-tooling",
            "release/public-manifest.txt": "dev-tooling",
            ".github/workflows/tests.yml": "dev-tooling",
            "uv.lock": "dev-tooling",
            "internal/informes/README.md": "private",
            "internal/commercial/tools/issue_license.py": "private",
            "tests/test_gap_matrix.py": "private",
            "tests/tools/test_issue_license.py": "private",
            "AGENTS.md": "agent-tooling",
            "CLAUDE.md": "agent-tooling",
            "docs/agent-tools.md": "agent-tooling",
            ".beads/config.yaml": "agent-tooling",
            ".projectmem/PROJECT_MAP.md": "agent-tooling",
            ".serena/project.yml": "agent-tooling",
            ".agents/skills/nexo-spec-architect/SKILL.md": "agent-tooling",
            ".mcp.example.json": "agent-tooling",
            "tools/mcp-inspector/package.json": "agent-tooling",
        }
        for path, section in expected.items():
            with self.subTest(path):
                self.assertEqual(MANIFEST.sections_for(path), (section,))


class PersonalPathScanTests(unittest.TestCase):
    def test_detects_each_spelling(self) -> None:
        samples = (
            "C:/Users/" + _USER + "/repo",
            "C:\\Users\\" + _USER + "\\repo",
            "C:\\\\Users\\\\" + _USER + "\\\\repo",
            "c:/users/" + _USER.upper(),
            "C:/Users/Estudiante" + "-10/Documents",
            "F:\\New" + " project\\chatbot",
            "F:/New" + "%20project/x",
        )
        for sample in samples:
            with self.subTest(sample=sample):
                hits = export.scan_personal_paths([("x.md", f"linea 1\n{sample}\n".encode())])
                self.assertEqual([hit.line for hit in hits], [2])

    def test_ignores_other_users_and_paths_without_drive(self) -> None:
        clean = "\n".join(
            (
                "C:/Users/Public/x",
                "C:/Users/runneradmin/work",
                "/Users/" + _USER + "/repo",
                "New project/notas",
                "F:/Otro project",
            )
        )
        self.assertEqual(export.scan_personal_paths([("x.md", clean.encode())]), [])

    def test_export_sources_do_not_match_themselves(self) -> None:
        for rel in ("scripts/export_public_tree.py", "tests/test_public_manifest.py", "release/public-manifest.txt"):
            with self.subTest(rel):
                self.assertEqual(export.scan_personal_paths([(rel, (ROOT / rel).read_bytes())]), [])


@unittest.skipUnless(IN_GIT_CHECKOUT, "requiere un checkout git (no aplica al arbol publico recien exportado)")
class TrackedFilesTests(unittest.TestCase):
    tracked: list[str]

    @classmethod
    def setUpClass(cls) -> None:
        cls.tracked = export.tracked_files(ROOT)

    def test_every_tracked_file_has_exactly_one_section(self) -> None:
        result = export.classify(self.tracked, MANIFEST)
        self.assertEqual(result.unclassified, [], "archivos trackeados sin clasificar en release/public-manifest.txt")
        self.assertEqual(result.ambiguous, {}, "archivos trackeados en varias secciones del manifiesto")

    def test_check_command_passes(self) -> None:
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            code = export.main(["--check"], root=ROOT)
        self.assertEqual(code, export.EXIT_OK, output.getvalue())
        self.assertIn("OK: cada archivo trackeado", output.getvalue())

    def test_check_command_lists_unclassified_files(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            manifest = Path(tmp) / "manifest.txt"
            manifest.write_text("[product]\nchatbot/**\n", encoding="utf-8")
            output = io.StringIO()
            with contextlib.redirect_stdout(output):
                code = export.main(["--check", "--manifest", str(manifest)], root=ROOT)
        self.assertEqual(code, export.EXIT_FINDINGS)
        self.assertIn("sin clasificar", output.getvalue())
        self.assertIn("  pyproject.toml", output.getvalue())

    def test_tracked_public_files_have_no_new_personal_paths(self) -> None:
        items = []
        for rel in self.tracked:
            if MANIFEST.is_private_only(rel):
                continue
            path = ROOT.joinpath(*rel.split("/"))
            if path.is_file():
                items.append((rel, path.read_bytes()))
        _assert_personal_path_ratchet(self, export.scan_personal_paths(items))


def _git(repo: Path, *args: str) -> None:
    subprocess.run(
        [
            "git",
            "-c",
            "user.name=Nexo Test",
            "-c",
            "user.email=nexo-test@example.invalid",
            "-c",
            "commit.gpgsign=false",
            *args,
        ],
        cwd=repo,
        check=True,
        capture_output=True,
    )


_SYNTHETIC_MANIFEST = "[product]\npub/**\n[dev-tooling]\nrelease/**\n[private]\npriv/**\n"


@unittest.skipUnless(GIT_AVAILABLE, "requiere el binario git")
class ExportMechanicsTests(unittest.TestCase):
    """Exporta un repo sintetico: no depende del estado del repo real.

    El repo se crea una vez por clase; los tests que lo modifican trabajan
    sobre una copia (``_mutable_repo``) y cada test exporta a su propio destino.
    """

    base: Path
    template: Path

    @classmethod
    def setUpClass(cls) -> None:
        cls._tmp = tempfile.TemporaryDirectory(prefix="nexo-export-mechanics-", ignore_cleanup_errors=True)
        cls.base = Path(cls._tmp.name)
        cls.template = cls.base / "repo"
        try:
            for folder in ("pub", "priv", "release"):
                (cls.template / folder).mkdir(parents=True)
            _git(cls.template, "init", "-q")
            (cls.template / "pub" / "a.txt").write_bytes(b"uno\ndos\n")
            (cls.template / "pub" / "b.md").write_bytes(("ver C:/Users/" + _USER + "/x\n").encode())
            (cls.template / "priv" / "c.txt").write_bytes(b"privado\n")
            (cls.template / "release" / "public-manifest.txt").write_bytes(_SYNTHETIC_MANIFEST.encode())
            _git(cls.template, "add", "-A")
            _git(cls.template, "commit", "-q", "-m", "inicial")
        except BaseException:
            cls._tmp.cleanup()
            raise

    @classmethod
    def tearDownClass(cls) -> None:
        cls._tmp.cleanup()

    def setUp(self) -> None:
        self.repo = self.template
        self.manifest = export.parse_manifest(_SYNTHETIC_MANIFEST)
        self.out = self.base / f"out-{self._testMethodName}"

    def _mutable_repo(self) -> Path:
        copy = self.base / f"repo-{self._testMethodName}"
        shutil.copytree(self.template, copy)
        self.repo = copy
        return copy

    def _cli(self, *args: str) -> tuple[int, str]:
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            code = export.main(list(args), root=self.repo)
        return code, output.getvalue()

    def test_personal_paths_block_the_export_by_default(self) -> None:
        result = export.export_tree(self.repo, self.out, self.manifest)
        self.assertFalse(result.written)
        self.assertFalse(self.out.exists())
        self.assertEqual([(hit.path, hit.line) for hit in result.hits], [("pub/b.md", 1)])

    def test_allowed_export_writes_only_public_blobs(self) -> None:
        result = export.export_tree(self.repo, self.out, self.manifest, allow_personal_paths=True)
        self.assertTrue(result.written)
        expected = ["pub/a.txt", "pub/b.md", "release/public-manifest.txt"]
        self.assertEqual(result.exported, expected)
        self.assertEqual(result.excluded, 1)
        self.assertEqual(_walk_files(self.out, honor_gitignore=False), expected)
        self.assertEqual((self.out / "pub" / "a.txt").read_bytes(), b"uno\ndos\n")

    def test_clean_commit_exports_without_flag(self) -> None:
        repo = self._mutable_repo()
        (repo / "pub" / "b.md").write_bytes(b"sin rutas\n")
        _git(repo, "commit", "-q", "-am", "limpia")
        result = export.export_tree(repo, self.out, self.manifest)
        self.assertTrue(result.written)
        self.assertEqual(result.hits, [])

    def test_unclassified_file_blocks_the_export(self) -> None:
        repo = self._mutable_repo()
        (repo / "loose.txt").write_bytes(b"x\n")
        _git(repo, "add", "loose.txt")
        _git(repo, "commit", "-q", "-m", "suelto")
        with self.assertRaises(export.ExportError) as ctx:
            export.export_tree(repo, self.out, self.manifest, allow_personal_paths=True)
        self.assertEqual(ctx.exception.exit_code, export.EXIT_FINDINGS)
        self.assertIn("loose.txt", str(ctx.exception))
        self.assertFalse(self.out.exists())

    def test_refuses_non_empty_destination(self) -> None:
        self.out.mkdir()
        (self.out / "previo.txt").write_bytes(b"x")
        with self.assertRaises(export.ExportError) as ctx:
            export.export_tree(self.repo, self.out, self.manifest, allow_personal_paths=True)
        self.assertIn("no esta vacio", str(ctx.exception))

    def test_refuses_destination_inside_the_repo(self) -> None:
        with self.assertRaises(export.ExportError) as ctx:
            export.export_tree(self.repo, self.repo / "export", self.manifest, allow_personal_paths=True)
        self.assertIn("fuera del repo", str(ctx.exception))

    def test_cli_out_fails_on_personal_paths_without_flag(self) -> None:
        code, output = self._cli("--out", str(self.out))
        self.assertEqual(code, export.EXIT_FINDINGS, output)
        self.assertIn("pub/b.md: lineas 1", output)
        self.assertFalse(self.out.exists())

    def test_cli_out_uses_the_manifest_of_the_exported_commit(self) -> None:
        # Un manifiesto sin commit que lo exporta todo no debe cambiar el export de HEAD.
        repo = self._mutable_repo()
        (repo / "release" / "public-manifest.txt").write_bytes(b"[product]\n**\n")
        code, output = self._cli("--out", str(self.out), "--allow-personal-paths")
        self.assertEqual(code, export.EXIT_OK, output)
        self.assertEqual(
            _walk_files(self.out, honor_gitignore=False),
            ["pub/a.txt", "pub/b.md", "release/public-manifest.txt"],
        )
        self.assertIn("ADVERTENCIA", output)
        self.assertIn("cambios sin commit", output)

    def test_cli_out_rejects_unknown_ref(self) -> None:
        code, output = self._cli("--out", str(self.out), "--ref", "no-existe")
        self.assertEqual(code, export.EXIT_ERROR, output)
        self.assertFalse(self.out.exists())

    def test_cli_requires_a_git_checkout(self) -> None:
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            code = export.main(["--check"], root=self.out.parent)
        self.assertEqual(code, export.EXIT_ERROR)
        self.assertIn("no es la raiz de un checkout git", output.getvalue())


class PublicTreeTests(unittest.TestCase):
    """El arbol publico no contiene nada privado.

    En el repo privado exporta HEAD con el manifiesto de HEAD (export
    reproducible, ajeno a cambios sin commit) a un directorio temporal; dentro
    del arbol exportado (sin .git) revisa el propio arbol.
    """

    manifest: Any
    tree: Path
    files: list[str]
    exported: list[str] | None
    _tmp: tempfile.TemporaryDirectory[str] | None

    @classmethod
    def setUpClass(cls) -> None:
        cls._tmp = None
        if not IN_GIT_CHECKOUT:
            cls.manifest = MANIFEST
            cls.tree = ROOT
            cls.exported = None
            cls.files = _walk_files(ROOT, honor_gitignore=True)
            return
        manifest = export.manifest_at(ROOT, "HEAD")
        if manifest is None:
            raise unittest.SkipTest("HEAD aun no contiene release/public-manifest.txt")
        cls.manifest = manifest
        cls._tmp = tempfile.TemporaryDirectory(prefix="nexo-public-export-", ignore_cleanup_errors=True)
        try:
            cls.tree = Path(cls._tmp.name) / "public"
            result = export.export_tree(ROOT, cls.tree, manifest, allow_personal_paths=True)
            cls.exported = result.exported
            cls.files = _walk_files(cls.tree, honor_gitignore=False)
        except BaseException:
            cls._tmp.cleanup()
            raise

    @classmethod
    def tearDownClass(cls) -> None:
        if cls._tmp is not None:
            cls._tmp.cleanup()

    def test_tree_has_no_private_files(self) -> None:
        private = [path for path in self.files if self.manifest.is_private(path)]
        self.assertEqual(private, [], "archivos privados en el arbol publico")
        self.assertFalse((self.tree / "internal").exists(), "internal/ no debe existir en el arbol publico")
        for name in ("AGENTS.md", "CLAUDE.md", ".beads", ".projectmem", ".serena", ".agents"):
            self.assertFalse((self.tree / name).exists(), f"{name} no debe existir en el arbol publico")

    def test_export_writes_exactly_the_classified_files(self) -> None:
        if self.exported is None:
            self.skipTest("solo aplica cuando el test exporta HEAD desde un checkout git")
        self.assertEqual(self.files, self.exported)
        self.assertIn("nexo/__init__.py", self.files)
        self.assertIn("release/public-manifest.txt", self.files)


@unittest.skipIf(IN_GIT_CHECKOUT, "en un checkout git el ratchet corre sobre el arbol de trabajo (TrackedFilesTests)")
class ExportedTreePersonalPathTests(unittest.TestCase):
    def test_exported_tree_has_no_new_personal_paths(self) -> None:
        files = _walk_files(ROOT, honor_gitignore=True)
        items = [(rel, ROOT.joinpath(*rel.split("/")).read_bytes()) for rel in files if MANIFEST.is_exported(rel)]
        _assert_personal_path_ratchet(self, export.scan_personal_paths(items))


if __name__ == "__main__":
    unittest.main()
