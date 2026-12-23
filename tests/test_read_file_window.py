"""Ventana de lectura de read_file: paginacion, numeracion y Plus AST-aware.

Cubre la extension del extractor (rango de lineas, total, flag de formato no
texto) y la salida de la tool: encabezado, numeracion, pie de truncado, la
expansion automatica hasta cerrar def/class en .py y el pie de simbolos.
"""

from __future__ import annotations

import unittest
from pathlib import Path
from uuid import uuid4

from nexo.file_extraction import FileExtractionRegistry
from nexo.inventory import ProjectInventory
from nexo.patcher import RepoPatcher
from nexo.project_context import ProjectContextManager
from nexo.shell_runner import SafeShellRunner
from nexo.tools import AgentToolRegistry

SAMPLE_PY = """import os
import json

def helper_one(value):
    total = int(value) + 1
    return total

def target_function(items):
    processed = []
    for item in items:
        processed.append(helper_one(item))
    rendered = json.dumps(processed)
    return rendered

CONSTANT = 3
"""

LONG_FUNCTION_PY = "def long_function():\n" + "".join(f"    a{i} = {i}\n" for i in range(25)) + "    return a24\n"


class _RealRegistryTest(unittest.TestCase):
    def setUp(self) -> None:
        workspace_root = Path(__file__).resolve().parents[1]
        self.root = workspace_root / ".test_tmp" / f"readwin-{uuid4().hex}"
        self.root.mkdir(parents=True, exist_ok=True)
        (self.root / ".git").mkdir(parents=True, exist_ok=True)
        self.context = ProjectContextManager(self.root, ".chatbot_data")
        self.inventory = ProjectInventory(
            project_context=self.context,
            index_file=self.context.profile.index_file,
            max_file_chars=2000,
        )
        self.inventory.refresh()
        self.registry = AgentToolRegistry(
            project_context=self.context,
            inventory=self.inventory,
            patcher=RepoPatcher(self.context),
            shell_runner=SafeShellRunner(project_root=self.context.profile.root_path, timeout_seconds=10),
        )

    def _write(self, name: str, content: str) -> Path:
        target = self.root / name
        target.write_text(content, encoding="utf-8")
        return target


class ExtractionRangeTests(_RealRegistryTest):
    def setUp(self) -> None:
        super().setUp()
        self.extractor = FileExtractionRegistry()
        self.text_path = self._write("rango.txt", "uno\ndos\ntres\ncuatro\n")

    def test_rango_devuelve_slice_y_total(self) -> None:
        result = self.extractor.extract(self.text_path, max_chars=2000, start_line=2, end_line=3)

        self.assertEqual(result.text, "dos\ntres")
        self.assertEqual(result.start_line, 2)
        self.assertEqual(result.end_line, 3)
        self.assertEqual(result.total_lines, 4)
        self.assertFalse(result.line_range_unsupported)

    def test_rango_mas_alla_de_eof_clampa_el_final(self) -> None:
        result = self.extractor.extract(self.text_path, max_chars=2000, start_line=3, end_line=99)

        self.assertEqual(result.text, "tres\ncuatro")
        self.assertEqual(result.end_line, 4)
        self.assertEqual(result.total_lines, 4)

    def test_rango_que_empieza_mas_alla_de_eof_queda_vacio(self) -> None:
        result = self.extractor.extract(self.text_path, max_chars=2000, start_line=9, end_line=12)

        self.assertEqual(result.text, "")
        self.assertEqual(result.total_lines, 4)

    def test_rangos_invalidos_se_rechazan(self) -> None:
        cases = [
            {"start_line": 2},
            {"end_line": 3},
            {"start_line": 0, "end_line": 2},
            {"start_line": True, "end_line": 2},
            {"start_line": 5, "end_line": 2},
        ]
        for kwargs in cases:
            with self.subTest(kwargs=kwargs):
                with self.assertRaises(ValueError):
                    self.extractor.extract(self.text_path, max_chars=100, **kwargs)

    def test_formato_no_texto_marca_rango_no_soportado(self) -> None:
        binary = self.root / "blob.dat"
        binary.write_bytes(b"\x00\x01\x02\x03")

        result = self.extractor.extract(binary, max_chars=100, start_line=1, end_line=2)

        self.assertTrue(result.line_range_unsupported)
        self.assertNotEqual(result.extractor, "text")

    def test_truncado_sin_rango_informa_total_de_lineas(self) -> None:
        big = self._write("largo.txt", "aaaa\nbbbb\ncccc\ndddd\neeee\n")

        result = self.extractor.extract(big, max_chars=10)

        self.assertEqual(result.extraction_status, "truncated")
        self.assertEqual(result.total_lines, 5)
        self.assertIsNone(result.start_line)

    def test_sin_rango_mantiene_campos_por_defecto(self) -> None:
        result = self.extractor.extract(self.text_path, max_chars=2000)

        self.assertIsNone(result.start_line)
        self.assertIsNone(result.end_line)
        self.assertIsNone(result.total_lines)
        self.assertFalse(result.line_range_unsupported)


class ReadFileWindowTests(_RealRegistryTest):
    def test_rango_numera_lineas_con_encabezado_y_artifacts(self) -> None:
        self._write("notas.txt", "alpha\nbeta\ngamma\n")

        result = self.registry.execute("read_file", path="notas.txt", start_line=2, end_line=3)

        self.assertEqual(result.status, "ok")
        self.assertIn("[Lineas 2-3 de 3]", result.output)
        self.assertIn("\n    2: beta", result.output)
        self.assertIn("\n    3: gamma", result.output)
        self.assertNotIn("alpha", result.output)
        self.assertEqual(result.artifacts["start_line"], 2)
        self.assertEqual(result.artifacts["end_line"], 3)
        self.assertEqual(result.artifacts["total_lines"], 3)

    def test_py_expande_hasta_cerrar_def_y_resume_simbolos(self) -> None:
        self._write("sample.py", SAMPLE_PY)

        result = self.registry.execute("read_file", path="sample.py", start_line=8, end_line=11)

        self.assertEqual(result.status, "ok")
        self.assertIn("[Lineas 8-13 de 15]", result.output)
        self.assertIn("[Expandido hasta linea 13 para cerrar def target_function]", result.output)
        self.assertIn("   13:     return rendered", result.output)
        footer = "[Simbolos del bloque] llama a: "
        self.assertIn(footer, result.output)
        for symbol in ("append", "helper_one", "dumps"):
            self.assertIn(symbol, result.output.split(footer, 1)[1].split("\n", 1)[0])

    def test_py_no_expande_si_faltan_20_lineas_o_mas(self) -> None:
        self._write("long.py", LONG_FUNCTION_PY)

        result = self.registry.execute("read_file", path="long.py", start_line=2, end_line=6)

        self.assertEqual(result.status, "ok")
        self.assertIn("[Lineas 2-6 de 27]", result.output)
        self.assertNotIn("[Expandido", result.output)

    def test_py_no_expande_si_el_slice_no_cabe_en_el_presupuesto(self) -> None:
        self._write("sample.py", SAMPLE_PY)

        result = self.registry.execute("read_file", path="sample.py", start_line=8, end_line=11, max_chars=40)

        self.assertEqual(result.status, "ok")
        self.assertNotIn("[Expandido", result.output)
        self.assertIn("[Rango recortado por el presupuesto de caracteres; pide un rango mas corto]", result.output)

    def test_py_con_sintaxis_rota_ca_a_rango_plano(self) -> None:
        self._write("broken.py", "def broken(:\n    pass\n")

        result = self.registry.execute("read_file", path="broken.py", start_line=1, end_line=2)

        self.assertEqual(result.status, "ok")
        self.assertIn("[Lineas 1-2 de 2]", result.output)
        self.assertIn("    1: def broken(:", result.output)
        self.assertNotIn("[Simbolos del bloque]", result.output)

    def test_rango_mas_alla_del_final_lo_dice_claro(self) -> None:
        self._write("mini.txt", "alpha\nbeta\ngamma\n")

        result = self.registry.execute("read_file", path="mini.txt", start_line=10, end_line=20)

        self.assertEqual(result.status, "ok")
        self.assertIn("[El archivo tiene 3 lineas; start_line 10 esta mas alla del final]", result.output)

    def test_truncado_sin_rango_sugiere_ventana(self) -> None:
        self._write("largo.txt", "aaaa\nbbbb\ncccc\ndddd\neeee\n")

        result = self.registry.execute("read_file", path="largo.txt", max_chars=10)

        self.assertEqual(result.status, "ok")
        self.assertIn("[Archivo truncado en linea 2 de 5. Usa start_line/end_line para leer el resto]", result.output)

    def test_ventanas_invalidas_fallan_cerrado(self) -> None:
        self._write("sample.py", SAMPLE_PY)
        cases = [
            {"start_line": 3},
            {"end_line": 3},
            {"start_line": 0, "end_line": 2},
            {"start_line": True, "end_line": 2},
            {"start_line": 5, "end_line": 2},
        ]
        for kwargs in cases:
            with self.subTest(kwargs=kwargs):
                result = self.registry.execute("read_file", path="sample.py", **kwargs)
                self.assertEqual(result.status, "failed")
                self.assertIn("start_line", result.blocked_reason)


if __name__ == "__main__":
    unittest.main()
