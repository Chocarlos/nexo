"""Ola E: navegacion (definicion, referencias, simbolos) respaldada por el grafo, tools y LspManager."""

from __future__ import annotations

import unittest
from pathlib import Path

from graph_project_helpers import TempProjectCase, build_graph, write_project

from nexo.graph_navigation import GraphNavigator, as_int, render_locations
from nexo.lsp.manager import LspManager
from nexo.patcher import RepoPatcher
from nexo.shell_runner import SafeShellRunner
from nexo.tools import AgentToolRegistry

FILES = {
    "pkg/__init__.py": "",
    "pkg/base.py": (
        "class Base:\n"  # 1
        "    def run(self):\n"  # 2
        "        return helper()\n"  # 3
        "\n"  # 4
        "def helper():\n"  # 5
        "    return 1\n"  # 6
    ),
    "pkg/child.py": (
        "from pkg.base import Base, helper\n"  # 1
        "\n"  # 2
        "class Child(Base):\n"  # 3
        "    def go(self):\n"  # 4
        "        return helper()\n"  # 5
        "\n"  # 6
        "def use():\n"  # 7
        "    return Child().go()\n"  # 8
    ),
    "pkg/other.py": "def helper():\n    return 2\n",
    "loose.py": "def lonely():\n    return helper()\n",
    "tests/test_child.py": "from pkg.child import use\n\ndef test_use():\n    assert use() == 1\n",
}


class NavigationTests(TempProjectCase):
    def setUp(self) -> None:
        self.root = self.make_root()
        write_project(self.root, FILES)
        self.graph, self.inventory = build_graph(self.root)
        self.nav = GraphNavigator(self.graph, self.root)

    def test_document_symbols_in_source_order(self) -> None:
        names = [(s.name, s.line) for s in self.nav.document_symbols("pkg/base.py")]

        self.assertEqual(names, [("Base", 1), ("Base.run", 2), ("helper", 5)])

    def test_workspace_symbols_rank_exact_before_prefix_before_substring(self) -> None:
        self.assertEqual([s.name for s in self.nav.workspace_symbols("Child")][:1], ["Child"])
        found = [s.name for s in self.nav.workspace_symbols("hel")]
        self.assertEqual(found.count("helper"), 2)  # pkg/base.py y pkg/other.py
        self.assertEqual([s.name for s in self.nav.workspace_symbols("zzz-no-existe")], [])
        self.assertEqual(self.nav.workspace_symbols("   "), ())

    def test_goto_definition_prefers_same_file_then_imports(self) -> None:
        same_file = self.nav.goto_definition("pkg/base.py", 3, 16)  # `helper` dentro de Base.run
        imported = self.nav.goto_definition("pkg/child.py", 5, 18)  # `helper` importado en child.py

        self.assertEqual((same_file[0].path, same_file[0].line, same_file[0].confidence), ("pkg/base.py", 5, 0.95))
        self.assertEqual((imported[0].path, imported[0].line, imported[0].confidence), ("pkg/base.py", 5, 0.9))
        self.assertEqual(len(imported), 1)  # pkg/other.py::helper NO se mezcla: child importa pkg.base

    def test_goto_definition_of_a_base_class_and_of_a_definition_site(self) -> None:
        base = self.nav.goto_definition("pkg/child.py", 3, 13)  # `Base` en class Child(Base)
        own = self.nav.goto_definition("pkg/base.py", 5, 6)  # el propio `def helper`

        self.assertEqual((base[0].name, base[0].path), ("Base", "pkg/base.py"))
        self.assertEqual((own[0].relation, own[0].confidence, own[0].line), ("definition", 1.0, 5))

    def test_goto_definition_ambiguous_global_name_is_flagged_low_confidence(self) -> None:
        found = self.nav.goto_definition("loose.py", 2, 14)  # loose.py no importa nada

        self.assertEqual({item.path for item in found}, {"pkg/base.py", "pkg/other.py"})
        self.assertTrue(all(item.confidence == 0.3 for item in found))

    def test_goto_definition_without_a_token_or_file_is_empty(self) -> None:
        self.assertEqual(self.nav.goto_definition("pkg/base.py", 4, 1), ())  # linea en blanco
        self.assertEqual(self.nav.goto_definition("pkg/base.py", 99, 1), ())
        self.assertEqual(self.nav.goto_definition("no/existe.py", 1, 1), ())
        self.assertEqual(self.nav.goto_definition("../fuera.py", 1, 1), ())  # fuera del workspace

    def test_find_references_lists_callers_inheritors_and_importers(self) -> None:
        refs = self.nav.find_references("pkg/base.py::helper")
        by_relation = {(r.relation, r.path, r.name) for r in refs}

        self.assertIn(("calls", "pkg/base.py", "Base.run"), by_relation)
        self.assertIn(("calls", "pkg/child.py", "Child.go"), by_relation)
        self.assertIn(("imports", "pkg/child.py", "child.py"), by_relation)
        inherit = self.nav.find_references("Base")
        self.assertIn(("inherits", "pkg/child.py"), {(r.relation, r.path) for r in inherit})

    def test_find_references_from_a_position_and_for_a_file(self) -> None:
        from_position = self.nav.find_references("pkg/child.py", 5, 18)  # helper bajo el cursor
        for_file = self.nav.find_references("pkg/child.py")

        self.assertIn("pkg/child.py", {r.path for r in from_position})
        self.assertIn(("tested_by", "tests/test_child.py"), {(r.relation, r.path) for r in for_file})

    def test_limit_is_clamped(self) -> None:
        self.assertEqual(len(self.nav.workspace_symbols("e", limit=2)), 2)
        self.assertGreaterEqual(len(self.nav.workspace_symbols("e", limit=-5)), 1)

    def test_as_int_tolerates_model_arguments(self) -> None:
        self.assertEqual([as_int("7"), as_int(" 3 "), as_int("x", 9), as_int(None, 4)], [7, 3, 9, 4])

    def test_render_marks_empty_results_and_truncation(self) -> None:
        text, data = render_locations("goto_definition", ())
        self.assertIn("Sin resultados", text)
        self.assertEqual(data["count"], 0)
        many = tuple(self.nav.workspace_symbols("e", limit=100))
        rendered, payload = render_locations("workspace_symbols", many * 3)
        self.assertEqual(payload["count"], len(many) * 3)
        if len(many) * 3 > 40:
            self.assertIn("mas", rendered.splitlines()[-1])


class LspManagerNavigationTests(TempProjectCase):
    def setUp(self) -> None:
        self.root = self.make_root()
        write_project(self.root, FILES)
        self.graph, _ = build_graph(self.root)

    def test_with_a_ready_graph_navigation_is_available(self) -> None:
        manager = LspManager(self.root, code_graph=self.graph)

        definition = manager.goto_definition("pkg/child.py", 5, 18)
        symbols = manager.document_symbols("pkg/base.py")
        references = manager.find_references("pkg/base.py::helper")
        workspace = manager.workspace_symbols("Child")

        for result in (definition, symbols, references, workspace):
            self.assertTrue(result.available, result.kind)
            self.assertEqual(result.fallback_reason, "")
        self.assertEqual(definition.payload[0]["path"], "pkg/base.py")
        self.assertTrue(definition.to_dict()["payload"])  # serializable via to_dict

    def test_empty_graph_answers_degrade_with_a_reason(self) -> None:
        manager = LspManager(self.root, code_graph=self.graph)

        result = manager.goto_definition("pkg/base.py", 4, 1)

        self.assertTrue(result.available)
        self.assertEqual(result.payload, ())
        self.assertIn("busqueda textual", result.fallback_reason)

    def test_hover_stays_honestly_unavailable_and_no_graph_degrades(self) -> None:
        with_graph = LspManager(self.root, code_graph=self.graph)
        without = LspManager(self.root)

        self.assertFalse(with_graph.hover("pkg/base.py", 1, 1).available)
        for result in (
            without.goto_definition("pkg/base.py", 1, 1),
            without.find_references("helper"),
            without.workspace_symbols("helper"),
            without.document_symbols("pkg/base.py"),
        ):
            self.assertFalse(result.available)
            self.assertTrue(result.fallback_reason)


class NavigationToolTests(TempProjectCase):
    def setUp(self) -> None:
        self.root = self.make_root()
        write_project(self.root, FILES)
        self.graph, self.inventory = build_graph(self.root)

    def _registry(self, *, with_graph: bool = True) -> AgentToolRegistry:
        context = self.inventory.project_context
        return AgentToolRegistry(
            project_context=context,
            inventory=self.inventory,
            patcher=RepoPatcher(context),
            shell_runner=SafeShellRunner(Path(context.profile.root_path), timeout_seconds=20),
            code_graph=self.graph if with_graph else None,
        )

    def test_tools_are_registered_read_only_and_without_side_effects(self) -> None:
        registry = self._registry()

        for name in ("goto_definition", "find_references", "workspace_symbols", "document_symbols"):
            spec = registry.get(name)
            self.assertEqual(spec.risk_class, "READ_ONLY", name)
            self.assertFalse(spec.side_effects, name)
            self.assertFalse(spec.requires_approval, name)
            self.assertTrue(spec.allowed_in("BUILD"), name)

    def test_tools_return_graph_results_and_accept_text_arguments(self) -> None:
        registry = self._registry()

        definition = registry.execute("goto_definition", path="pkg/child.py", line="5", column="18")
        references = registry.execute("find_references", symbol="pkg/base.py::helper", limit="10")
        at_position = registry.execute("find_references", path="pkg/child.py", line=5, column=18)
        symbols = registry.execute("workspace_symbols", query="Child")
        document = registry.execute("document_symbols", path="pkg/base.py")

        self.assertTrue(definition.ok)
        self.assertIn("pkg/base.py:5", definition.output)
        self.assertEqual(definition.artifacts["results"][0]["path"], "pkg/base.py")
        self.assertIn("Child.go", references.output)
        self.assertIn("note", references.artifacts)
        self.assertTrue(at_position.ok)
        self.assertIn("pkg/child.py", symbols.output)
        self.assertIn("Base.run", document.output)

    def test_without_a_ready_graph_the_tool_fails_with_a_fallback_hint(self) -> None:
        result = self._registry(with_graph=False).execute("goto_definition", path="pkg/base.py", line=3)

        self.assertFalse(result.ok)
        self.assertEqual(result.blocked_reason, "graph_not_ready")
        self.assertIn("search_repo", result.output)

    def test_paths_outside_the_workspace_return_nothing(self) -> None:
        result = self._registry().execute("goto_definition", path="../../etc/passwd", line=1, column=1)

        self.assertTrue(result.ok)
        self.assertEqual(result.artifacts["count"], 0)


if __name__ == "__main__":
    unittest.main()
