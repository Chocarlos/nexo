"""Regression for the SECOND adversarial review round (GAP remediation).

Pins: metadata-key + path redaction; remote exception/artifact_refs redaction;
subagent new_path/alt-format scope enforcement + findings/summary redaction;
diff view exposes a redacted safe_diff_patch; git allowlist blocks mutating
subcommands and drafts/PR results are redacted.
"""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

FAKE = "ghp_abc123ABC456def789GHI012jkl345MNO6"


class TestContextStoreRound2(unittest.TestCase):
    def test_metadata_key_and_path_redacted(self) -> None:
        from nexo.context_items import ContextItem, ContextItemStore

        with tempfile.TemporaryDirectory() as d:
            store = ContextItemStore(Path(d))
            store.append(
                ContextItem(
                    id="ctx_a",
                    kind="text",
                    origin="system",
                    display_name="x",
                    path=f"src/{FAKE}.py",
                    metadata={FAKE: "v"},
                    sanitized_preview="ok",
                )
            )
            disk = (Path(d) / "context" / "items.jsonl").read_text(encoding="utf-8")
            self.assertNotIn(FAKE, disk)


class TestSubagentRound2(unittest.TestCase):
    def _run(self, raw):
        from nexo.agent_profiles import default_agent_profile_registry
        from nexo.subagents import SubAgentRunner, SubAgentTask

        reg = default_agent_profile_registry()
        task = SubAgentTask.from_profile(
            reg.get("debugger"), parent_job_id="j", objective="o", workspace_scope=("src/",)
        )
        return SubAgentRunner(profile_registry=reg).run(task, execute_fn=lambda t, c, tl: raw)

    def test_new_path_traversal_blocked(self) -> None:
        result = self._run(
            {
                "proposed_patch": {"changes": [{"path": "src/ok.py", "new_path": "../evil.py"}]},
                "tools_used": ["propose_patch"],
            }
        )
        self.assertEqual(result.status, "blocked")

    def test_alt_patch_format_blocked(self) -> None:
        result = self._run({"proposed_patch": {"file": "../evil.py"}, "tools_used": ["propose_patch"]})
        self.assertEqual(result.status, "blocked")

    def test_findings_and_summary_redacted(self) -> None:
        result = self._run(
            {
                "proposed_patch": {"changes": [{"path": "src/ok.py"}]},
                "findings": [f"f {FAKE}"],
                "summary": f"s {FAKE}",
                "tools_used": ["propose_patch"],
            }
        )
        self.assertEqual(result.status, "completed")
        self.assertNotIn(FAKE, "".join(result.findings) + result.summary)


class TestDiffSafePatch(unittest.TestCase):
    def test_safe_diff_patch_visible_and_redacted(self) -> None:
        from nexo.diff_view import build_diff_view
        from nexo.jobs import AgentJob

        job = AgentJob.create(
            kind="t", objective="o", input_query="q", artifacts={"safe_diff_patch": f"--- a\n+token {FAKE}\n"}
        )
        view = build_diff_view(job)
        self.assertIn("safe_diff_patch", view)
        self.assertNotIn(FAKE, view["safe_diff_patch"])


class TestGitRound2(unittest.TestCase):
    def test_branch_subcommand_blocked(self) -> None:
        from nexo.git_workflow import GitReader

        reader = GitReader(".")
        for mutating in (("branch", "nueva"), ("remote", "add", "o", "u"), ("diff", "--output", "f")):
            with self.assertRaises(ValueError):
                reader._default_runner(mutating)

    def test_review_drafts_redacted(self) -> None:
        from nexo.git_workflow import review_comment_drafts

        drafts = review_comment_drafts(
            {"files": [{"path": f"{FAKE}.py", "sensitive": True, "risk_class": "FILE_WRITE"}]}
        )
        self.assertNotIn(FAKE, json.dumps(drafts))

    def test_pr_result_redacted(self) -> None:
        from nexo.git_workflow import FakeGitHubProvider, GitWorkflowDispatcher, PullRequestDraft

        dispatcher = GitWorkflowDispatcher(FakeGitHubProvider())
        record = dispatcher.create_pull_request(
            PullRequestDraft(title=f"PR {FAKE}", body=f"body {FAKE}", head="x"), approved=True
        )
        self.assertNotIn(FAKE, json.dumps(record))


if __name__ == "__main__":  # pragma: no cover
    unittest.main()
