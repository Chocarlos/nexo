from __future__ import annotations

import shutil
import unittest
from pathlib import Path
from uuid import uuid4

from nexo.project_context import ProjectContextManager


class ProjectContextTests(unittest.TestCase):
    def setUp(self) -> None:
        workspace_root = Path(__file__).resolve().parents[1]
        self.root = workspace_root / ".test_tmp" / f"context-{uuid4().hex}"
        self.root.mkdir(parents=True, exist_ok=True)
        (self.root / ".git").mkdir(parents=True, exist_ok=True)
        (self.root / "app.py").write_text("print('hola')\n", encoding="utf-8")
        self.context = ProjectContextManager(self.root, ".chatbot_data")

    def tearDown(self) -> None:
        shutil.rmtree(self.root, ignore_errors=True)

    def test_resolve_path_blocks_paths_outside_project(self) -> None:
        outside = self.root.parent / "outside.txt"
        outside.write_text("boom", encoding="utf-8")
        try:
            with self.assertRaises(ValueError):
                self.context.resolve_path(str(outside))
        finally:
            outside.unlink(missing_ok=True)

    def test_resolve_open_target_inside_project(self) -> None:
        resolved = self.context.resolve_open_target("app.py")

        self.assertEqual(resolved, (self.root / "app.py").resolve())

    def test_read_text_file_truncates_to_requested_budget(self) -> None:
        target = self.root / "long.txt"
        target.write_text("a" * 50, encoding="utf-8")

        _, content = self.context.read_text_file("long.txt", max_chars=20)

        self.assertIn("[contenido truncado]", content)

    def test_resolve_open_target_blocks_paths_outside_project(self) -> None:
        outside = self.root.parent / "outside-open.txt"
        outside.write_text("boom", encoding="utf-8")
        try:
            # Forward-slash es traversal real en AMBAS plataformas (Windows acepta '/').
            # Antes se usaba '..\\' que en Linux es un NOMBRE de archivo literal (sin
            # traversal), por lo que el test fallaba en Ubuntu pese a estar el bloqueo OK.
            with self.assertRaises(ValueError):
                self.context.resolve_open_target("../outside-open.txt")
        finally:
            outside.unlink(missing_ok=True)

    def test_iter_project_paths_respects_gitignore_patterns(self) -> None:
        (self.root / ".gitignore").write_text(
            "node_modules/\n.venv/\ndist/\n*.log\n",
            encoding="utf-8",
        )
        (self.root / "src").mkdir(parents=True, exist_ok=True)
        (self.root / "src" / "keep.py").write_text("print('ok')\n", encoding="utf-8")
        (self.root / "node_modules").mkdir(parents=True, exist_ok=True)
        (self.root / "node_modules" / "ignored.js").write_text("console.log('x')\n", encoding="utf-8")
        (self.root / ".venv").mkdir(parents=True, exist_ok=True)
        (self.root / ".venv" / "ignored.py").write_text("print('venv')\n", encoding="utf-8")
        (self.root / "dist").mkdir(parents=True, exist_ok=True)
        (self.root / "dist" / "bundle.js").write_text("console.log('dist')\n", encoding="utf-8")
        (self.root / "debug.log").write_text("trace\n", encoding="utf-8")

        paths = {path.relative_to(self.root).as_posix() for path in self.context.iter_project_paths()}

        self.assertIn("src", paths)
        self.assertIn("src/keep.py", paths)
        self.assertNotIn("node_modules", paths)
        self.assertNotIn("node_modules/ignored.js", paths)
        self.assertNotIn(".venv", paths)
        self.assertNotIn(".venv/ignored.py", paths)
        self.assertNotIn("dist", paths)
        self.assertNotIn("dist/bundle.js", paths)
        self.assertNotIn("debug.log", paths)

    def test_list_entries_skips_ignored_paths(self) -> None:
        (self.root / ".gitignore").write_text("node_modules/\n", encoding="utf-8")
        (self.root / "src").mkdir(parents=True, exist_ok=True)
        (self.root / "src" / "keep.py").write_text("print('ok')\n", encoding="utf-8")
        (self.root / "node_modules").mkdir(parents=True, exist_ok=True)
        (self.root / "node_modules" / "ignored.js").write_text("console.log('x')\n", encoding="utf-8")

        _, entries = self.context.list_entries(None)
        rendered = "\n".join(entries)

        self.assertIn("src", rendered)
        self.assertNotIn("node_modules", rendered)
