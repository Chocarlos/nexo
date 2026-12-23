"""NX-06: contrato de la politica de lectura tras deduplicar el clamp.

Fija dos cosas para que un futuro "dedup" no cambie comportamiento:
1. `clamp_read_chars` es la fuente unica pero el cap SIGUE siendo parametrizable
   (contexto 200k vs tools/agent 6k); unificarlo cambiaria el presupuesto.
2. La divergencia de `read_many_files` por superficie es INTENCIONAL: la tool
   devuelve `blocked` (estado terminal de primera clase, codigo `too_many_paths`)
   y la agent-action lanza -> `failed`. Converger romperia el contrato del loop.
"""

from __future__ import annotations

import shutil
import unittest
from pathlib import Path
from unittest.mock import MagicMock
from uuid import uuid4

from nexo.agent_actions import ActionExecutor, AgentAction
from nexo.project_context import (
    DEFAULT_CONTEXT_READ_CHARS,
    MAX_CONTEXT_READ_CHARS,
    READ_MANY_PER_FILE_CHARS,
    ProjectContextManager,
    clamp_read_chars,
)
from nexo.tools import AgentToolRegistry


class ClampReadCharsTests(unittest.TestCase):
    def test_distinct_caps_are_preserved(self) -> None:
        # El cap de contexto (200k) y el de tools/agent (6k) NO se unifican.
        self.assertEqual(clamp_read_chars(500_000, default=6000, maximum=MAX_CONTEXT_READ_CHARS), 200_000)
        self.assertEqual(clamp_read_chars(500_000, default=6000, maximum=6000), 6000)

    def test_none_uses_default(self) -> None:
        self.assertEqual(
            clamp_read_chars(None, default=DEFAULT_CONTEXT_READ_CHARS, maximum=MAX_CONTEXT_READ_CHARS),
            DEFAULT_CONTEXT_READ_CHARS,
        )

    def test_invalid_uses_default(self) -> None:
        self.assertEqual(clamp_read_chars("nope", default=6000, maximum=200_000), 6000)
        self.assertEqual(clamp_read_chars(object(), default=6000, maximum=200_000), 6000)

    def test_floor_is_one(self) -> None:
        self.assertEqual(clamp_read_chars(0, default=6000, maximum=200_000), 1)
        self.assertEqual(clamp_read_chars(-5, default=6000, maximum=200_000), 1)

    def test_per_file_constant_is_single_source(self) -> None:
        self.assertEqual(READ_MANY_PER_FILE_CHARS, 2500)


class ReadManyPolicyDivergenceTests(unittest.TestCase):
    def setUp(self) -> None:
        self.root = Path(__file__).resolve().parents[1] / ".test_tmp" / f"readpol-{uuid4().hex}"
        (self.root / ".git").mkdir(parents=True, exist_ok=True)
        for name in ("a.py", "b.py"):
            (self.root / name).write_text("x = 1\n", encoding="utf-8")

    def tearDown(self) -> None:
        shutil.rmtree(self.root, ignore_errors=True)

    def _tools(self) -> AgentToolRegistry:
        ctx = MagicMock()
        ctx.profile.root_path = self.root
        return AgentToolRegistry(
            project_context=ctx, inventory=MagicMock(), patcher=MagicMock(), shell_runner=MagicMock()
        )

    def _executor(self) -> ActionExecutor:
        return ActionExecutor(project_context=ProjectContextManager(self.root, ".chatbot_data"))

    def test_tools_too_many_paths_is_blocked(self) -> None:
        result = self._tools().read_many_files([f"f{i}.py" for i in range(21)])
        self.assertEqual(result.status, "blocked")
        self.assertEqual(result.blocked_reason, "too_many_paths")

    def test_tools_empty_paths_is_ok_empty(self) -> None:
        # Pin de la asimetria: tools con lista vacia da ok vacio (no failed).
        result = self._tools().read_many_files([])
        self.assertEqual(result.status, "ok")
        self.assertEqual(result.output, "")

    def test_agent_action_too_many_paths_is_failed(self) -> None:
        action = AgentAction(action_type="read_many_files", args={"paths": [f"f{i}.py" for i in range(21)]})
        result = self._executor().execute(action)
        self.assertEqual(result.action.status, "failed")
        self.assertIn("maximo 20", result.blocked_reason)

    def test_agent_action_empty_paths_is_failed(self) -> None:
        action = AgentAction(action_type="read_many_files", args={"paths": []})
        result = self._executor().execute(action)
        self.assertEqual(result.action.status, "failed")


if __name__ == "__main__":
    unittest.main()
