"""P1-B: accion run_lsp_check -> diagnosticos LSP/Pyright estructurados en decisiones."""

from __future__ import annotations

import unittest
from unittest.mock import MagicMock

from nexo.action_contracts import normalize_action_kind
from nexo.agent_actions import ActionExecutor, AgentAction
from nexo.lsp.models import LspDiagnostic, LspQueryResult


def _diag(path: str, line: int, severity: str, code: str) -> LspDiagnostic:
    return LspDiagnostic(
        path=path,
        line=line,
        column=4,
        severity=severity,
        code=code,
        message=f"{severity} en {path}:{line}",
        source="pyright",
    )


class _FakeLspManager:
    def __init__(self, result_map: dict[str, LspQueryResult]) -> None:
        self.result_map = result_map
        self.queried: list[str] = []

    def get_diagnostics(self, path: str) -> LspQueryResult:
        self.queried.append(path)
        return self.result_map.get(
            path,
            LspQueryResult(available=False, kind="diagnostics", payload=(), fallback_reason="sin entrada"),
        )


class RunLspCheckActionTests(unittest.TestCase):
    def _executor(self, lsp_manager=None) -> ActionExecutor:
        return ActionExecutor(project_context=MagicMock(), lsp_manager=lsp_manager)

    def test_action_kind_registered_and_aliased(self) -> None:
        self.assertEqual(normalize_action_kind("run_lsp_check"), "run_lsp_check")
        self.assertEqual(normalize_action_kind("type_check"), "run_lsp_check")
        self.assertEqual(normalize_action_kind("check_types"), "run_lsp_check")

    def test_returns_structured_diagnostics(self) -> None:
        diag = _diag("chatbot/x.py", 10, "error", "reportGeneralTypeIssues")
        lsp = _FakeLspManager({"chatbot/x.py": LspQueryResult(available=True, kind="diagnostics", payload=(diag,))})
        executor = self._executor(lsp)
        result = executor.execute(AgentAction(action_type="run_lsp_check", args={"path": "chatbot/x.py"}))

        self.assertEqual(result.action.status, "completed")
        payload = result.action.result
        self.assertTrue(payload["lsp_available"])
        self.assertEqual(payload["error_count"], 1)
        self.assertEqual(len(payload["diagnostics"]), 1)
        entry = payload["diagnostics"][0]
        # Forma estructurada: file/line/column/severity/code/message.
        self.assertEqual(entry["path"], "chatbot/x.py")
        self.assertEqual(entry["line"], 10)
        self.assertEqual(entry["column"], 4)
        self.assertEqual(entry["severity"], "error")
        self.assertEqual(entry["code"], "reportGeneralTypeIssues")
        self.assertIn("error", entry["message"])

    def test_multiple_paths_aggregate_counts(self) -> None:
        lsp = _FakeLspManager(
            {
                "a.py": LspQueryResult(
                    available=True,
                    kind="diagnostics",
                    payload=(_diag("a.py", 1, "error", "E1"), _diag("a.py", 2, "warning", "W1")),
                ),
                "b.py": LspQueryResult(available=True, kind="diagnostics", payload=(_diag("b.py", 3, "error", "E2"),)),
            }
        )
        executor = self._executor(lsp)
        result = executor.execute(AgentAction(action_type="run_lsp_check", args={"paths": ["a.py", "b.py"]}))

        payload = result.action.result
        self.assertEqual(payload["error_count"], 2)
        self.assertEqual(payload["warning_count"], 1)
        self.assertEqual(len(payload["diagnostics"]), 3)
        self.assertEqual(payload["checked_paths"], ["a.py", "b.py"])

    def test_honest_skip_when_lsp_unavailable(self) -> None:
        lsp = _FakeLspManager(
            {
                "x.py": LspQueryResult(
                    available=False, kind="diagnostics", payload=(), fallback_reason="pyright no instalado"
                )
            }
        )
        executor = self._executor(lsp)
        result = executor.execute(AgentAction(action_type="run_lsp_check", args={"path": "x.py"}))

        # No rompe: completa con skip honesto y motivo verificable.
        self.assertEqual(result.action.status, "completed")
        self.assertFalse(result.action.result["lsp_available"])
        self.assertEqual(result.action.result["diagnostics"], [])
        self.assertIn("pyright no instalado", result.action.result["fallback_reason"])

    def test_no_lsp_manager_is_honest_skip(self) -> None:
        executor = self._executor(None)
        result = executor.execute(AgentAction(action_type="run_lsp_check", args={"path": "x.py"}))
        self.assertEqual(result.action.status, "completed")
        self.assertFalse(result.action.result["lsp_available"])
        self.assertIn("lsp_manager no configurado", result.action.result["fallback_reason"])

    def test_no_target_paths_skips(self) -> None:
        executor = self._executor(_FakeLspManager({}))
        result = executor.execute(AgentAction(action_type="run_lsp_check", args={}))
        self.assertEqual(result.action.status, "completed")
        self.assertFalse(result.action.result["lsp_available"])
        self.assertIn("sin archivos objetivo", result.action.result["fallback_reason"])

    def test_does_not_authorize_success_claim(self) -> None:
        # run_lsp_check es analisis: no usa la clave reservada 'outcome', asi nunca
        # autoriza por si mismo un claim de tests en verde.
        lsp = _FakeLspManager({"x.py": LspQueryResult(available=True, kind="diagnostics", payload=())})
        executor = self._executor(lsp)
        result = executor.execute(AgentAction(action_type="run_lsp_check", args={"path": "x.py"}))
        self.assertNotIn("outcome", result.action.result)


if __name__ == "__main__":
    unittest.main()
