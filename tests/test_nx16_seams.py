"""NX-16: seams de ontologia doble + inyeccion post-import.

- Exhaustividad ActionKind<->bridge: falla CLARO si se anade un ActionKind sin
  cablearlo en RUNTIME_ACTION_TYPES / el bridge (antes reventaba con un error
  opaco desde turn_action_to_job_action).
- ResponseCycleResult ya vive en un modulo hoja y NO depende de la inyeccion
  post-import: importar response_cycle_flow en un interprete limpio (sin importar
  response_cycle antes) expone la clase real.
"""

from __future__ import annotations

import subprocess
import sys
import unittest
from pathlib import Path

from nexo.action_bridge import JOB_TO_TURN_ACTION_NAMES
from nexo.action_contracts import ACTION_KIND_VALUES, RUNTIME_ACTION_TYPES

ROOT = Path(__file__).resolve().parents[1]


class ActionKindExhaustivenessTests(unittest.TestCase):
    def test_all_action_kinds_are_runtime_action_types(self) -> None:
        missing = ACTION_KIND_VALUES - RUNTIME_ACTION_TYPES
        self.assertEqual(
            missing,
            set(),
            f"ActionKind(s) sin cablear en RUNTIME_ACTION_TYPES: {sorted(missing)}",
        )

    def test_every_action_kind_maps_through_job_bridge(self) -> None:
        for value in ACTION_KIND_VALUES:
            self.assertIn(
                value,
                JOB_TO_TURN_ACTION_NAMES,
                f"ActionKind {value!r} no tiene mapeo job->turn en el bridge",
            )


class ResponseCycleResultImportTests(unittest.TestCase):
    def test_result_class_shared_across_modules(self) -> None:
        import nexo.response_cycle as rc
        import nexo.response_cycle_flow as flow
        import nexo.response_cycle_result as leaf

        self.assertIs(flow.ResponseCycleResult, leaf.ResponseCycleResult)
        self.assertIs(rc.ResponseCycleResult, leaf.ResponseCycleResult)

    def test_flow_import_without_response_cycle_has_real_result(self) -> None:
        # Interprete limpio: importar SOLO response_cycle_flow (sin response_cycle)
        # debe exponer el ResponseCycleResult real, sin depender de la inyeccion.
        code = (
            "import nexo.response_cycle_flow as f\n"
            "assert 'nexo.response_cycle' not in __import__('sys').modules, 'response_cycle no debia importarse'\n"
            "assert f.ResponseCycleResult.__name__ == 'ResponseCycleResult'\n"
            "print('OK')\n"
        )
        result = subprocess.run(
            [sys.executable, "-c", code], cwd=str(ROOT), capture_output=True, text=True, check=False
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("OK", result.stdout)


if __name__ == "__main__":
    unittest.main()
