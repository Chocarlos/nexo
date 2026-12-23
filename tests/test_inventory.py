from __future__ import annotations

import shutil
import unittest
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

from nexo.inventory import ProjectIndex, ProjectInventory
from nexo.project_context import ProjectContextManager
from nexo.retrieval import RetrievalEngine


class InventoryTests(unittest.TestCase):
    def setUp(self) -> None:
        workspace_root = Path(__file__).resolve().parents[1]
        self.root = workspace_root / ".test_tmp" / f"inventory-{uuid4().hex}"
        (self.root / "src").mkdir(parents=True, exist_ok=True)
        (self.root / "tests").mkdir(parents=True, exist_ok=True)
        (self.root / ".git").mkdir(parents=True, exist_ok=True)
        (self.root / "README.md").write_text("# Demo\n\nProyecto de ejemplo.\n", encoding="utf-8")
        (self.root / "main.py").write_text(
            "from src.app import run\n\nif __name__ == '__main__':\n    run()\n",
            encoding="utf-8",
        )
        (self.root / "src" / "app.py").write_text(
            "def run():\n    return 'ok'\n\nclass Worker:\n    pass\n",
            encoding="utf-8",
        )
        (self.root / "tests" / "test_app.py").write_text(
            "from src.app import run\n\ndef test_run():\n    assert run() == 'ok'\n",
            encoding="utf-8",
        )
        self.project_context = ProjectContextManager(self.root, ".chatbot_data")
        self.inventory = ProjectInventory(
            project_context=self.project_context,
            index_file=self.project_context.profile.index_file,
            max_file_chars=12000,
        )

    def tearDown(self) -> None:
        shutil.rmtree(self.root, ignore_errors=True)

    def test_refresh_classifies_entry_point_and_tests(self) -> None:
        snapshot = self.inventory.refresh()
        by_path = snapshot.by_path()
        main_path = (self.root / "main.py").relative_to(self.project_context.profile.root_path).as_posix()
        test_path = (self.root / "tests" / "test_app.py").relative_to(self.project_context.profile.root_path).as_posix()
        self.assertEqual(by_path[main_path].category, "entry_point")
        self.assertEqual(by_path[test_path].category, "test")
        self.assertEqual(snapshot.project_id, self.project_context.profile.project_id)

    def test_inventory_excludes_gitignore_paths(self) -> None:
        (self.root / ".gitignore").write_text("secret.env\n", encoding="utf-8")
        (self.root / "secret.env").write_text("TOKEN=hidden\n", encoding="utf-8")
        (self.root / "normal.env").write_text("VISIBLE=yes\n", encoding="utf-8")

        snapshot = self.inventory.refresh(force=True)
        paths = {entry.path for entry in snapshot.files}
        report = self.inventory.build_inventory_report()

        self.assertNotIn("secret.env", paths)
        self.assertNotIn("secret.env", report)
        self.assertIn("normal.env", paths)

    def test_retrieval_prioritizes_function_chunk(self) -> None:
        self.inventory.refresh()
        retrieval = RetrievalEngine(self.inventory).assemble(
            query="donde esta la funcion run",
            mode="programacion",
            active_context="",
            max_chunks=4,
            max_chars=8000,
            max_tokens=2000,
        )
        self.assertIn("src/app.py", retrieval.assembled_context)
        self.assertIn("function run", retrieval.assembled_context.lower())

    def test_retrieval_prioritizes_stack_trace_file(self) -> None:
        self.inventory.refresh()
        retrieval = RetrievalEngine(self.inventory).assemble(
            query='Traceback:\n  File "C:/demo/src/app.py", line 1, in run\nTypeError: boom',
            mode="depuracion",
            active_context="",
            max_chunks=3,
            max_chars=8000,
            max_tokens=2000,
        )
        self.assertTrue(retrieval.selected_paths)
        self.assertEqual(retrieval.selected_paths[0], "src/app.py")

    def test_index_json_contains_metadata_not_inline_code(self) -> None:
        self.inventory.refresh()
        raw = self.project_context.profile.index_file.read_text(encoding="utf-8")
        self.assertIn('"project_root": "."', raw)
        self.assertIn('"files"', raw)
        self.assertIn('"importance"', raw)
        self.assertNotIn("def run():", raw)

    def test_refresh_writes_root_summary_without_legacy_filename(self) -> None:
        stale_summary = self.project_context.profile.summaries_dir / "..md"
        stale_summary.write_text("stale", encoding="utf-8")

        self.inventory.refresh()

        summary_files = {file.name for file in self.project_context.profile.summaries_dir.glob("*.md")}
        self.assertIn("root.md", summary_files)
        self.assertIn("project.md", summary_files)
        self.assertNotIn("..md", summary_files)

    def test_js_chunking_ignores_strings_comments_and_regex(self) -> None:
        js_file = self.root / "src" / "widget.js"
        js_file.write_text(
            "function buildWidget() {\n"
            '  const template = "{";\n'
            "  const matcher = /\\{/;\n"
            "  // comment with {\n"
            "  return {\n"
            "    ready: true,\n"
            "  };\n"
            "}\n\n"
            "function nextStep() {\n"
            "  return 1;\n"
            "}\n",
            encoding="utf-8",
        )

        snapshot = self.inventory.refresh()
        entry = snapshot.by_path()["src/widget.js"]
        build_chunk = next(ref for ref in entry.chunk_refs if ref.label == "function buildWidget")
        chunk_text = self.inventory.load_chunk_content(build_chunk)

        self.assertEqual(build_chunk.end_line, 8)
        self.assertIn('const template = "{";', chunk_text)
        self.assertIn("const matcher = /\\{/;", chunk_text)
        self.assertNotIn("function nextStep()", chunk_text)

    def test_refresh_detects_cp1252_encoding_and_persists_it(self) -> None:
        legacy_file = self.root / "src" / "legacy.py"
        legacy_file.write_bytes("# Café legado\nvalue = 1\n".encode("cp1252"))

        content, detected = self.inventory._read_file_safe(legacy_file)
        snapshot = self.inventory.refresh()
        entry = snapshot.by_path()["src/legacy.py"]
        reloaded = ProjectInventory(
            project_context=self.project_context,
            index_file=self.project_context.profile.index_file,
            max_file_chars=12000,
        )

        self.assertEqual(detected, "cp1252")
        self.assertIn("Café legado", content)
        self.assertEqual(entry.encoding, "cp1252")
        self.assertEqual(reloaded.snapshot.by_path()["src/legacy.py"].encoding, "cp1252")

    def test_partial_refresh_updates_targeted_file_content_and_chunks(self) -> None:
        self.inventory.refresh()
        app_before = self.inventory.snapshot.by_path()["src/app.py"]
        test_before = self.inventory.snapshot.by_path()["tests/test_app.py"]
        app_file = self.root / "src" / "app.py"
        app_file.write_text(
            "def run():\n    return 'ok'\n\nclass Worker:\n    def build(self):\n        return 'ready'\n",
            encoding="utf-8",
        )

        snapshot = self.inventory.refresh(paths=("src/app.py",))
        app_after = snapshot.by_path()["src/app.py"]
        test_after = snapshot.by_path()["tests/test_app.py"]

        self.assertNotEqual(app_before.content_hash, app_after.content_hash)
        self.assertIn("class Worker", " ".join(ref.label for ref in app_after.chunk_refs))
        self.assertEqual(test_before.content_hash, test_after.content_hash)

    def test_forced_partial_refresh_preserves_untargeted_files(self) -> None:
        self.inventory.refresh()
        initial_paths = set(self.inventory.snapshot.by_path())
        app_file = self.root / "src" / "app.py"
        app_file.write_text("def run():\n    return 'forced'\n", encoding="utf-8")

        snapshot = self.inventory.refresh(paths=("src/app.py",), force=True)

        self.assertEqual(initial_paths, set(snapshot.by_path()))
        self.assertIn("forced", self.inventory.load_chunk_content(snapshot.by_path()["src/app.py"].chunk_refs[0]))

    def test_partial_refresh_updates_only_targeted_file(self) -> None:
        self.inventory.refresh()
        initial_mtime = self.inventory.snapshot.by_path()["main.py"].mtime

        (self.root / "src" / "new_module.py").write_text("def helper(): pass\n", encoding="utf-8")
        self.inventory.refresh(paths=["src/new_module.py"])

        by_path = self.inventory.snapshot.by_path()
        self.assertIn("src/new_module.py", by_path)
        self.assertEqual(by_path["main.py"].mtime, initial_mtime)

    def test_partial_refresh_removes_deleted_targeted_file(self) -> None:
        self.inventory.refresh()
        self.assertIn("src/app.py", self.inventory.snapshot.by_path())

        (self.root / "src" / "app.py").unlink()
        self.inventory.refresh(paths=["src/app.py"])

        self.assertNotIn("src/app.py", self.inventory.snapshot.by_path())

    def test_partial_refresh_with_empty_paths_falls_back_to_full_refresh(self) -> None:
        (self.root / "src" / "extra.py").write_text("x = 1\n", encoding="utf-8")

        result = self.inventory.refresh(paths=[])

        self.assertIn("src/extra.py", result.by_path())

    def test_partial_refresh_with_unknown_path_does_not_crash(self) -> None:
        self.inventory.refresh()

        result = self.inventory.refresh(paths=["nonexistent/path.py"])

        self.assertIsNotNone(result)
        self.assertNotIn("nonexistent/path.py", result.by_path())

    def test_index_loads_lazily_on_first_access(self) -> None:
        # PJM#0260 (follow-up): el index.json no se parsea en el constructor;
        # un comando de solo-consulta construye el engine sin leer el indice.
        # El espia vigila _load_index: no debe llamarse al construir, solo al
        # primer acceso a snapshot.
        real_load = ProjectInventory._load_index
        calls: list[ProjectInventory] = []

        def _spy(self: ProjectInventory) -> ProjectIndex:
            calls.append(self)
            return real_load(self)

        with patch.object(ProjectInventory, "_load_index", _spy):
            inventory = ProjectInventory(
                project_context=self.project_context,
                index_file=self.project_context.profile.index_file,
                max_file_chars=12000,
            )
            self.assertEqual(calls, [])
            _ = inventory.snapshot

        self.assertEqual(calls, [inventory])


if __name__ == "__main__":
    unittest.main()

    def test_inventory_excluye_backups_de_dependencias_del_cap(self) -> None:
        # NEXO-jy3: node_modules.old-* con mtime reciente no debe desplazar el codigo real
        # del indice (antes ganaba la preseleccion por relevancia y saturaba el cap).
        backup = self.root / "node_modules.old-321"
        (backup / "paquete").mkdir(parents=True, exist_ok=True)
        for i in range(20):
            (backup / "paquete" / f"modulo_{i}.py").write_text(f"# backup {i}\n", encoding="utf-8")
        (backup / "README.md").write_text("# backup\n", encoding="utf-8")
        (self.root / "dist-old").mkdir(parents=True, exist_ok=True)
        (self.root / "dist-old" / "x.js").write_text("// viejo\n", encoding="utf-8")

        snapshot = self.inventory.refresh(force=True)
        paths = {entry.path for entry in snapshot.files}

        self.assertFalse(any(path.startswith("node_modules.old-321") for path in paths))
        self.assertFalse(any(path.startswith("dist-old") for path in paths))
        self.assertIn("src/app.py", paths)
        self.assertIn("main.py", paths)
        overview = self.project_context.build_project_overview()
        self.assertNotIn("node_modules.old-321", overview)
