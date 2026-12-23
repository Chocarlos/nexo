from __future__ import annotations

import ast
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from scripts import check_architecture
from scripts.check_architecture import (
    GENERIC_LOC_CEILING,
    LOC_CEILINGS,
    LOC_EXEMPTIONS,
    SUBPROCESS_IMPORT_ALLOWLIST,
    _module_load_imports,
    _resolve_relative,
    _top_level_imports,
    build_import_graph,
    check_cycles,
    check_loc,
    check_subprocess_imports,
    strongly_connected_components,
)


def _module_names(source: str) -> set[str]:
    return {
        node.module
        for node in _module_load_imports(ast.parse(source).body)
        if isinstance(node, ast.ImportFrom) and node.module
    }


class ArchitectureGateTests(unittest.TestCase):
    def test_current_repo_passes_gate(self) -> None:
        cycle_errors, _ = check_cycles()
        loc_errors, _ = check_loc()
        subprocess_errors, _ = check_subprocess_imports()

        self.assertEqual(cycle_errors, [])
        self.assertEqual(loc_errors, [])
        self.assertEqual(subprocess_errors, [])

    def test_subprocess_allowlist_is_exact_ratchet(self) -> None:
        # Informe #25 item 4: sin subprocess fuera del allowlist y sin entradas
        # obsoletas (el ratchet se reduce, no se pudre).
        _, infos = check_subprocess_imports()
        self.assertEqual(infos, [])
        self.assertTrue(SUBPROCESS_IMPORT_ALLOWLIST, "el ratchet no puede quedar vacio sin decision")

    def test_tarjan_detects_synthetic_cycle(self) -> None:
        graph = {"a": {"b"}, "b": {"c"}, "c": {"a"}, "d": {"a"}}

        components = strongly_connected_components(graph)

        self.assertEqual(components, [frozenset({"a", "b", "c"})])

    def test_tarjan_without_cycles_returns_empty(self) -> None:
        graph = {"a": {"b"}, "b": set()}

        self.assertEqual(strongly_connected_components(graph), [])

    def test_resolve_relative_import_inside_module(self) -> None:
        resolved = _resolve_relative("nexo.runtime.execution", 1, "lifecycle", is_package=False)

        self.assertEqual(resolved, "nexo.runtime.lifecycle")

    def test_loc_ceilings_point_to_existing_files(self) -> None:
        loc_errors, _ = check_loc()

        self.assertEqual([error for error in loc_errors if "inexistente" in error], [])
        self.assertTrue(LOC_CEILINGS)

    def test_missing_ceiling_path_is_an_error_not_info(self) -> None:
        # F1.12: un renombre (p. ej. chatbot -> nexo) no puede desactivar un techo
        # en silencio; el gate debe fallar hasta actualizar la ruta.
        with patch.dict(LOC_CEILINGS, {"nexo/no_existe_hotspot.py": 10}):
            loc_errors, infos = check_loc()

        self.assertTrue(any("no_existe_hotspot.py" in error for error in loc_errors))
        self.assertFalse(any("no_existe_hotspot.py" in info for info in infos))

    def test_bridge_and_model_caller_hotspots_have_ceilings(self) -> None:
        for rel_path in ("nexo/bridge/session.py", "nexo/bridge/multiplexer.py", "nexo/model_caller.py"):
            self.assertIn(rel_path, LOC_CEILINGS)

    def test_imports_nested_in_runtime_blocks_are_captured(self) -> None:
        # Regresion del falso negativo adversarial: los import module-level que se
        # ejecutan al cargar el modulo pero viven dentro de try/if/with/for deben
        # contar. Antes solo se veian los hijos directos (ast.iter_child_nodes).
        source = (
            "try:\n"
            "    from pkg.a import x\n"
            "except ImportError:\n"
            "    from pkg.b import y\n"
            "if condicion:\n"
            "    from pkg.c import z\n"
            "with ctx():\n"
            "    from pkg.d import w\n"
            "for _ in range(1):\n"
            "    from pkg.e import v\n"
        )

        self.assertEqual(_module_names(source), {"pkg.a", "pkg.b", "pkg.c", "pkg.d", "pkg.e"})

    def test_type_checking_and_function_body_imports_are_excluded(self) -> None:
        # Los import bajo `if TYPE_CHECKING` y dentro de funciones NO se ejecutan
        # al importar: no deben crear aristas (evita falsos positivos por imports
        # perezosos deliberados que rompen ciclos).
        source = (
            "from typing import TYPE_CHECKING\n"
            "if TYPE_CHECKING:\n"
            "    from pkg.solo_types import T\n"
            "else:\n"
            "    from pkg.runtime_else import R\n"
            "def f():\n"
            "    from pkg.perezoso import L\n"
            "    return L\n"
        )

        names = _module_names(source)
        self.assertIn("pkg.runtime_else", names)
        self.assertNotIn("pkg.solo_types", names)
        self.assertNotIn("pkg.perezoso", names)

    def test_cycle_hidden_in_try_block_is_detected_end_to_end(self) -> None:
        # Cierra el hallazgo: un ciclo real cuyo back-edge esta en un `try:` debe
        # ser detectado por el grafo completo, no solo por hijos directos.
        import tempfile
        from pathlib import Path

        with tempfile.TemporaryDirectory() as tmp:
            pkg = Path(tmp) / "pkg"
            pkg.mkdir()
            (pkg / "__init__.py").write_text("", encoding="utf-8")
            (pkg / "x.py").write_text("from pkg import y\n", encoding="utf-8")
            (pkg / "y.py").write_text(
                "try:\n    from pkg import x\nexcept ImportError:\n    x = None\n", encoding="utf-8"
            )
            known = {"pkg", "pkg.x", "pkg.y"}
            graph = {
                "pkg.x": _top_level_imports(pkg / "x.py", "pkg.x", known),
                "pkg.y": _top_level_imports(pkg / "y.py", "pkg.y", known),
            }

        self.assertIn("pkg.x", graph["pkg.y"])  # back-edge bajo try: capturado
        self.assertEqual(strongly_connected_components(graph), [frozenset({"pkg.x", "pkg.y"})])

    def test_build_import_graph_covers_whole_package(self) -> None:
        graph = build_import_graph()

        self.assertIn("nexo.runtime.execution", graph)

    def test_pipeline_strategy_modules_are_not_in_runtime_cycles(self) -> None:
        graph = build_import_graph()
        guarded = {"nexo.pipeline", "nexo.pipeline_flow", "nexo.strategy"}
        cycles = [cycle for cycle in strongly_connected_components(graph) if cycle & guarded]

        self.assertEqual(cycles, [])

    def test_flow_modules_do_not_runtime_import_strategy(self) -> None:
        graph = build_import_graph()

        for module in ("nexo.pipeline_flow", "nexo.response_cycle_flow", "nexo.turn_model_flow"):
            with self.subTest(module=module):
                self.assertNotIn("nexo.strategy", graph[module])

    def test_p7_has_no_loc_or_cycle_exemptions(self) -> None:
        self.assertEqual(LOC_EXEMPTIONS, {})
        self.assertEqual(check_architecture.ALLOWED_CYCLES, ())
        limits = {
            "nexo/conversation_attachments.py": 1400,
            "nexo/tools.py": 1350,
            "nexo/code_graph.py": 1400,
            "nexo/model_caller.py": 1400,
        }
        for rel_path, limit in limits.items():
            with self.subTest(module=rel_path):
                self.assertLess(LOC_CEILINGS[rel_path], limit)

    def test_unlisted_module_above_generic_ceiling_fails_gate(self) -> None:
        # #0264 (a): un modulo nuevo (fuera de LOC_CEILINGS y LOC_EXEMPTIONS)
        # que supere el techo generico rompe el gate.
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            pkg = root / "nexo"
            pkg.mkdir()
            (pkg / "nuevo_grande.py").write_text("x = 1\n" * (GENERIC_LOC_CEILING + 1), encoding="utf-8")
            with patch.object(check_architecture, "ROOT", root), patch.object(check_architecture, "PACKAGE_DIR", pkg):
                loc_errors, _ = check_loc()

        self.assertTrue(any("nuevo_grande.py" in error and "techo generico" in error for error in loc_errors))

    def test_exemption_growing_over_cap_fails_gate(self) -> None:
        # #0264 (c): una exencion que crece por encima de su cap rompe el gate,
        # aunque el archivo exista y este dentro de cualquier otro listado.
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            pkg = root / "nexo"
            pkg.mkdir()
            (pkg / "exento.py").write_text("x = 1\n" * (GENERIC_LOC_CEILING + 1), encoding="utf-8")
            with patch.dict(LOC_EXEMPTIONS, {"nexo/exento.py": GENERIC_LOC_CEILING}):
                with (
                    patch.object(check_architecture, "ROOT", root),
                    patch.object(check_architecture, "PACKAGE_DIR", pkg),
                ):
                    loc_errors, _ = check_loc()

        self.assertTrue(any("supero su cap" in error and "exento.py" in error for error in loc_errors))

    def test_missing_exemption_path_is_an_error_not_info(self) -> None:
        # Mismo criterio que un hotspot inexistente: un renombre no puede
        # desactivar la exencion en silencio.
        with patch.dict(LOC_EXEMPTIONS, {"nexo/no_existe_exento.py": 10}):
            loc_errors, infos = check_loc()

        self.assertTrue(any("no_existe_exento.py" in error for error in loc_errors))
        self.assertFalse(any("no_existe_exento.py" in info for info in infos))

    def test_exemption_below_generic_ceiling_reports_cleanup_info(self) -> None:
        # Cuando un archivo exento baja del techo generico, el gate informa que
        # la entrada del ratchet se puede retirar (reduce deuda, no falla).
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            pkg = root / "nexo"
            pkg.mkdir()
            (pkg / "exento.py").write_text("x = 1\n" * GENERIC_LOC_CEILING, encoding="utf-8")
            with patch.dict(LOC_EXEMPTIONS, {"nexo/exento.py": GENERIC_LOC_CEILING + 500}):
                with (
                    patch.object(check_architecture, "ROOT", root),
                    patch.object(check_architecture, "PACKAGE_DIR", pkg),
                ):
                    _, infos = check_loc()

        self.assertTrue(any("exento.py" in info and "retirar" in info for info in infos))


if __name__ == "__main__":
    unittest.main()
