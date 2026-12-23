"""Ola 6: aceptacion contra el tier de aislamiento REAL de la maquina.

Con Docker/Podman (y su imagen local), WSL2 con bubblewrap o bubblewrap en Linux,
ejecuta la bateria de escapes de ``scripts/smoke_sandbox.py`` dentro del tier. Sin tier
real no hay nada que aceptar y la prueba se omite: los dobles de los otros tests no
sustituyen esta comprobacion.
"""

from __future__ import annotations

import json
import unittest

from nexo.execution_isolation import ExecutionIsolation
from scripts import smoke_sandbox


class RealTierIsolationTests(unittest.TestCase):
    def test_the_detected_real_tier_blocks_every_escape_attempt(self) -> None:
        isolation = ExecutionIsolation.detect()
        if not isolation.can_execute_untrusted:
            self.skipTest(f"sin tier de aislamiento real en esta maquina: {isolation.reason}")

        failed = [
            item.name
            for item in smoke_sandbox.run_smoke(
                lambda command, workspace: isolation.wrap_command(command, cwd=workspace, project_root=workspace)
            )
            if not item.passed
        ]

        self.assertEqual(failed, [], f"el tier {isolation.kind}/{isolation.provider} no aisla: {json.dumps(failed)}")


if __name__ == "__main__":  # pragma: no cover
    unittest.main()
