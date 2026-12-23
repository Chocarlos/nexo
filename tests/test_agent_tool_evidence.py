from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from nexo.agent_actions import ActionExecutor, AgentAction
from nexo.inventory import ProjectInventory
from nexo.patcher import RepoPatcher
from nexo.project_context import ProjectContextManager
from nexo.shell_runner import SafeShellRunner
from nexo.tool_evidence import ToolEvidenceLedger
from nexo.tools import AgentToolRegistry


def _registry(root: Path, ledger: ToolEvidenceLedger) -> AgentToolRegistry:
    context = ProjectContextManager(root, ".chatbot_data")
    inventory = ProjectInventory(project_context=context, index_file=context.profile.index_file, max_file_chars=2000)
    inventory.refresh()
    return AgentToolRegistry(
        project_context=context,
        inventory=inventory,
        patcher=RepoPatcher(context),
        shell_runner=SafeShellRunner(project_root=context.profile.root_path, timeout_seconds=10),
        tool_evidence_ledger=ledger,
    )


class AgentToolEvidenceTests(unittest.TestCase):
    def test_agent_tool_registry_records_successful_read(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / ".git").mkdir()
            (root / "README.md").write_text("hello", encoding="utf-8")
            ledger = ToolEvidenceLedger.for_data_dir(root / ".chatbot_data" / "project")
            registry = _registry(root, ledger)

            result = registry.execute("read_file", path="README.md", _source="turn_prepass", _job_id="job_1")

            self.assertTrue(result.ok)
            self.assertIn("tool_evidence_id", result.artifacts)
            recent = ledger.recent(job_id="job_1")
            self.assertEqual(recent[-1].tool_name, "read_file")
            self.assertEqual(recent[-1].affected_path, "README.md")

    def test_agent_tool_registry_records_external_read_without_project_change(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "workspace"
            root.mkdir()
            (root / ".git").mkdir()
            (Path(tmp) / "outside.txt").write_text("secret", encoding="utf-8")
            ledger = ToolEvidenceLedger.for_data_dir(root / ".chatbot_data" / "project")
            registry = _registry(root, ledger)

            result = registry.execute("read_file", path="../outside.txt", _source="turn_prepass")

            self.assertTrue(result.ok)
            self.assertEqual(result.artifacts["scope"], "external")
            self.assertEqual(registry.project_context.profile.root_path, root.resolve())
            recent = ledger.recent()
            self.assertTrue(recent[-1].ok)
            self.assertEqual(recent[-1].tool_name, "read_file")

    def test_action_executor_records_job_scoped_tool_evidence(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / ".git").mkdir()
            (root / "sample.py").write_text("value = 1\n", encoding="utf-8")
            context = ProjectContextManager(root, ".chatbot_data")
            ledger = ToolEvidenceLedger.for_data_dir(context.profile.data_dir)
            executor = ActionExecutor(project_context=context, tool_evidence_ledger=ledger)

            result = executor.execute(
                AgentAction(action_type="read_file", args={"path": "sample.py"}),
                job_id="job_42",
            )

            self.assertTrue(result.completed)
            self.assertEqual(result.action.result["tool_evidence_id"], ledger.recent(job_id="job_42")[-1].evidence_id)


if __name__ == "__main__":
    unittest.main()
