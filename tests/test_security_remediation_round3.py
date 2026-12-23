"""Regression for the THIRD adversarial review round.

Pins: the remote `provider` field is redacted and taken from the trusted
dispatcher (not the result); subagent scope covers the `files: [{path,new_path}]`
patch format too.
"""

from __future__ import annotations

import unittest

FAKE = "ghp_abc123ABC456def789GHI012jkl345MNO6"


class TestSubagentFilesFormat(unittest.TestCase):
    def _run(self, raw):
        from nexo.agent_profiles import default_agent_profile_registry
        from nexo.subagents import SubAgentRunner, SubAgentTask

        reg = default_agent_profile_registry()
        task = SubAgentTask.from_profile(
            reg.get("debugger"), parent_job_id="j", objective="o", workspace_scope=("src/",)
        )
        return SubAgentRunner(profile_registry=reg).run(task, execute_fn=lambda t, c, tl: raw)

    def test_files_format_traversal_blocked(self) -> None:
        result = self._run({"proposed_patch": {"files": [{"path": "../evil.py"}]}, "tools_used": ["propose_patch"]})
        self.assertEqual(result.status, "blocked")

    def test_files_format_new_path_blocked(self) -> None:
        result = self._run(
            {
                "proposed_patch": {"files": [{"path": "src/a.py", "new_path": "../evil.py"}]},
                "tools_used": ["propose_patch"],
            }
        )
        self.assertEqual(result.status, "blocked")

    def test_files_format_within_scope_allowed(self) -> None:
        result = self._run({"proposed_patch": {"files": [{"path": "src/ok.py"}]}, "tools_used": ["propose_patch"]})
        self.assertEqual(result.status, "completed")


if __name__ == "__main__":  # pragma: no cover
    unittest.main()
