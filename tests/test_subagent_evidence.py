"""Pizarra de evidencia compartida padre -> subagentes (pjm #0220)."""

from __future__ import annotations

import unittest
from types import SimpleNamespace

from nexo.code_graph_contracts import NodeKind
from nexo.subagent_evidence import BRIEF_MAX_CHARS, build_shared_evidence_brief


def _record(path: str, *, ok: bool = True, chars: int = 0) -> SimpleNamespace:
    return SimpleNamespace(affected_path=path, ok=ok, chars_read=chars)


class _FakeGraph:
    def __init__(self, ready: bool = True) -> None:
        self._ready = ready

    def is_ready(self) -> bool:
        return self._ready

    def nodes_in_path(self, path: str) -> list:
        if path != "nexo/tools.py":
            return []
        return [
            SimpleNamespace(kind=NodeKind.FUNCTION, name="read_file", lineno=985),
            SimpleNode(NodeKind.METHOD, "execute", 400),
            SimpleNamespace(kind=NodeKind.CLASS, name="AgentToolRegistry", lineno=237),
        ]


class SimpleNode(SimpleNamespace):
    def __init__(self, kind, name, lineno) -> None:
        super().__init__(kind=kind, name=name, lineno=lineno)


class SharedEvidenceBriefTests(unittest.TestCase):
    def test_sin_records_no_hay_ficha(self) -> None:
        self.assertEqual(build_shared_evidence_brief([], None), "")

    def test_rutas_leidas_con_chars_y_simbolos_del_grafo(self) -> None:
        records = [
            _record("nexo/tools.py", chars=1200),
            _record("nexo/tools.py", chars=800),  # dup: cuenta una sola vez
            _record("README.md"),
            _record("secreto.env", ok=False),  # fallida: fuera
        ]
        brief = build_shared_evidence_brief(records, _FakeGraph())
        self.assertIn("Ya leido por el padre", brief)
        self.assertIn("nexo/tools.py (1200 chars)", brief)
        self.assertIn("README.md", brief)
        self.assertNotIn("secreto.env", brief)
        self.assertIn("Simbolos:", brief)
        self.assertIn("read_file:985 function", brief)
        self.assertIn("AgentToolRegistry:237 class", brief)

    def test_grafo_no_listo_solo_rutas(self) -> None:
        brief = build_shared_evidence_brief([_record("a.py")], _FakeGraph(ready=False))
        self.assertIn("a.py", brief)
        self.assertNotIn("Simbolos:", brief)

    def test_ficha_acotada_a_600(self) -> None:
        records = [
            _record(
                f"modulo/muy/largo/ruta_{i:02d}/" + "subdirectorio_enorme/" * 4 + f"archivo_{i:02d}.py", chars=12345
            )
            for i in range(20)
        ]
        brief = build_shared_evidence_brief(records, None)
        self.assertLessEqual(len(brief), BRIEF_MAX_CHARS + len("\n[...]"))
        self.assertTrue(brief.endswith("[...]"))

    def test_grafo_que_explota_no_rompe_la_ficha(self) -> None:
        class _Boom:
            def is_ready(self) -> bool:
                return True

            def nodes_in_path(self, path: str) -> list:
                raise RuntimeError("boom")

        brief = build_shared_evidence_brief([_record("a.py")], _Boom())
        self.assertIn("a.py", brief)
        self.assertNotIn("Simbolos:", brief)


if __name__ == "__main__":
    unittest.main()
