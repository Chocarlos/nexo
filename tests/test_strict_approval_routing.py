"""Regresion de la re-auditoria (HIGH-1): un token confirm_strict que es un PATH
(contiene 'status'/'estado') o una palabra de control NO debe desviarse por el
clasificador de intencion antes de aplicarse. ``core_turns.process()`` da
PRIORIDAD a un token estricto exacto via ``_input_matches_strict_pending``.

Antes, ``engine.process("chatbot/.../status_x.py")`` con ese pending confirm_strict
se clasificaba CONTROL_REQUEST (substring 'status') -> corria /status -> el patch
nunca se aplicaba (loop de re-prompt). Estos tests fijan la decision de ruteo.
"""

from __future__ import annotations

import shutil
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from uuid import uuid4

from nexo.config import Settings
from nexo.core import ChatbotEngine


class StrictApprovalRoutingTests(unittest.TestCase):
    def setUp(self) -> None:
        self.root = Path(__file__).resolve().parents[1] / ".test_tmp" / f"strict-{uuid4().hex}"
        self.root.mkdir(parents=True, exist_ok=True)
        (self.root / ".git").mkdir(parents=True, exist_ok=True)
        self.engine = ChatbotEngine._create_for_project(Settings(workspace_path=self.root), self.root)

    def tearDown(self) -> None:
        shutil.rmtree(self.root, ignore_errors=True)

    def test_strict_token_that_is_a_status_path_short_circuits(self) -> None:
        # Token = path que contiene "status": el clasificador lo desviaria a /status.
        self.engine.pending_patch = SimpleNamespace(
            confirmation_policy="confirm_strict",
            confirmation_token="chatbot/commands/status_rendering.py",
        )
        self.assertTrue(self.engine._input_matches_strict_pending("chatbot/commands/status_rendering.py"))
        self.assertFalse(self.engine._input_matches_strict_pending("otra cosa"))

    def test_strict_token_equal_to_control_word_short_circuits(self) -> None:
        # Token = palabra de control ("stop"): el clasificador lo desviaria a /cancel.
        self.engine.pending_action = SimpleNamespace(confirmation_policy="confirm_strict", confirmation_token="stop")
        self.assertTrue(self.engine._input_matches_strict_pending("stop"))

    def test_non_strict_pending_does_not_short_circuit(self) -> None:
        self.engine.pending_patch = SimpleNamespace(confirmation_policy="confirm", confirmation_token="x")
        self.assertFalse(self.engine._input_matches_strict_pending("x"))

    def test_no_pending_does_not_short_circuit(self) -> None:
        self.engine.pending_patch = None
        self.engine.pending_action = None
        self.assertFalse(self.engine._input_matches_strict_pending("cualquier cosa"))

    def test_process_routes_strict_token_via_process_turn(self) -> None:
        # Cubre la rama de short-circuit en process(): un token confirm_strict exacto
        # va a _process_turn con el input CRUDO (sin pasar por el clasificador).
        self.engine.pending_patch = SimpleNamespace(confirmation_policy="confirm_strict", confirmation_token="git push")
        with patch.object(self.engine, "_process_turn", return_value="APLICADO") as pt:
            result = self.engine.process("git push")
        self.assertEqual(result, "APLICADO")
        pt.assert_called_once()
        self.assertEqual(pt.call_args.args[0], "git push")


if __name__ == "__main__":
    unittest.main()
