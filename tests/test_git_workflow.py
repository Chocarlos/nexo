"""Tests for the Git/PR workflow (GAP-NEXO-012). Read-only git, gated remote.

Synthetic secret-shaped values only; never real credentials.
"""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from nexo.git_workflow import (
    CloudGitHubProvider,
    FakeGitHubProvider,
    GitApprovalRequired,
    GitReader,
    GitWorkflowDispatcher,
    PullRequestDraft,
    generate_pr_description,
    plan_managed_worktree_add,
    plan_managed_worktree_remove,
    review_comment_drafts,
)

FAKE_TOKEN = "ghp_abc123ABC456def789GHI012jkl345MNO6"


def _runner(responses):
    def run(args):
        return responses.get(tuple(args), "")

    return run


class TestGitReader(unittest.TestCase):
    def _reader(self):
        responses = {
            ("rev-parse", "--abbrev-ref", "HEAD"): "feature/x\n",
            ("status", "--porcelain"): "M  staged.py\n M unstaged.py\n?? new.py\nMM both.py\n",
            ("diff", "--stat"): f" file.py | 2 +-\n token {FAKE_TOKEN}\n",
            ("log", "-5", "--oneline"): "abc123 fix bug\ndef456 add feature\n",
            ("worktree", "list", "--porcelain"): (
                "worktree .\nHEAD abc123\nbranch refs/heads/main\n\n"
                "worktree ../repo-feature\nHEAD def456\nbranch refs/heads/feature/x\n\n"
                "worktree ../repo-detached\nHEAD deadbeef\ndetached\n"
            ),
        }
        return GitReader(".", runner=_runner(responses))

    def test_status_parsing(self) -> None:
        status = self._reader().status()
        self.assertEqual(status.branch, "feature/x")
        self.assertIn("staged.py", status.staged)
        self.assertIn("both.py", status.staged)
        self.assertIn("unstaged.py", status.unstaged)
        self.assertIn("new.py", status.untracked)
        self.assertFalse(status.clean)

    def test_changed_files_dedup(self) -> None:
        files = self._reader().changed_files()
        self.assertEqual(len(files), len(set(files)))

    def test_diff_summary_redacted(self) -> None:
        self.assertNotIn(FAKE_TOKEN, self._reader().diff_summary())

    def test_recent_commits(self) -> None:
        commits = self._reader().recent_commits(5)
        self.assertEqual(len(commits), 2)

    def test_default_runner_rejects_push(self) -> None:
        reader = GitReader(".")  # default subprocess runner
        with self.assertRaises(ValueError):
            reader._default_runner(("push", "origin", "main"))  # NEVER push via GitReader
        with self.assertRaises(ValueError):
            reader._default_runner(("commit", "-m", "x"))

    def test_worktrees_parse_porcelain(self) -> None:
        worktrees = self._reader().worktrees()
        self.assertEqual(len(worktrees), 3)
        self.assertEqual(worktrees[0].branch, "main")
        self.assertTrue(worktrees[0].current)
        self.assertEqual(worktrees[1].branch, "feature/x")
        self.assertTrue(worktrees[2].detached)

    def test_worktrees_payload_is_read_only(self) -> None:
        payload = self._reader().worktrees_payload()
        self.assertEqual(payload["schema"], "nexo.git_worktrees")
        self.assertTrue(payload["read_only"])
        self.assertEqual(payload["summary"]["total"], 3)

    def test_default_runner_allows_only_worktree_list(self) -> None:
        reader = GitReader(".")
        with self.assertRaises(ValueError):
            reader._default_runner(("worktree", "add", "../x"))

    def test_managed_worktree_add_plan_is_scoped_and_strict(self) -> None:
        root = Path(__file__).resolve().parents[1] / ".test_tmp" / "nexo"
        plan = plan_managed_worktree_add(root, "feature/x")

        self.assertEqual(plan.action, "add")
        self.assertEqual(plan.branch, "feature/x")
        self.assertEqual(plan.name, "feature-x")
        self.assertEqual(plan.base_ref, "HEAD")
        self.assertEqual(plan.argv[:5], ("git", "worktree", "add", "-b", "feature/x"))
        self.assertIn("nexo.worktrees", plan.path.replace("\\", "/"))

    def test_managed_worktree_plan_rejects_unsafe_ref(self) -> None:
        root = Path(__file__).resolve().parents[1] / ".test_tmp" / "nexo"
        for ref in ("../escape", "feature/../../outside", "-upload-pack=evil", "feature\\escape", "feature//x"):
            with self.subTest(ref=ref), self.assertRaises(ValueError):
                plan_managed_worktree_add(root, ref)

    def test_managed_worktree_remove_rejects_escaping_symlink(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "repo"
            root.mkdir()
            managed = root.parent / "repo.worktrees"
            managed.mkdir()
            outside = root.parent / "outside"
            outside.mkdir()
            link = managed / "escape"
            try:
                link.symlink_to(outside, target_is_directory=True)
            except OSError as exc:
                self.skipTest(f"symlink de directorio no disponible: {exc}")
            with self.assertRaises(ValueError):
                plan_managed_worktree_remove(root, "escape")

    def test_managed_worktree_remove_rejects_outside_target(self) -> None:
        root = Path(__file__).resolve().parents[1] / ".test_tmp" / "nexo"
        outside = Path(__file__).resolve().parents[1] / ".test_tmp" / "outside"
        with self.assertRaises(ValueError):
            plan_managed_worktree_remove(root, str(outside))


class TestPrArtifacts(unittest.TestCase):
    def test_pr_description(self) -> None:
        body = generate_pr_description(
            branch="feature/x", commits=["abc fix"], changed_files=["a.py"], objective="Arregla X"
        )
        self.assertIn("Arregla X", body)
        self.assertIn("a.py", body)
        self.assertIn("Checklist", body)

    def test_pr_description_redacted(self) -> None:
        body = generate_pr_description(branch="b", commits=[f"abc {FAKE_TOKEN}"], changed_files=[])
        self.assertNotIn(FAKE_TOKEN, body)

    def test_review_drafts_not_sent(self) -> None:
        diff_view = {
            "files": [
                {"path": "a.py", "risk_class": "FILE_WRITE", "sensitive": True},
                {"path": "b.py", "risk_class": "FILE_WRITE", "sensitive": False},
            ]
        }
        drafts = review_comment_drafts(diff_view)
        self.assertEqual(len(drafts), 1)
        self.assertEqual(drafts[0]["file"], "a.py")
        self.assertFalse(drafts[0]["sent"])


class TestRemoteGating(unittest.TestCase):
    def _draft(self):
        return PullRequestDraft(title="PR", body="cuerpo", head="feature/x")

    def test_fake_provider_creates_pr(self) -> None:
        provider = FakeGitHubProvider()
        dispatcher = GitWorkflowDispatcher(provider)
        result = dispatcher.create_pull_request(self._draft(), approved=True)
        self.assertEqual(result["status"], "created")
        self.assertEqual(len(provider.created), 1)

    def test_remote_blocked_without_approval(self) -> None:
        dispatcher = GitWorkflowDispatcher(FakeGitHubProvider())
        with self.assertRaises(GitApprovalRequired):
            dispatcher.create_pull_request(self._draft(), approved=False)

    def test_cloud_disabled_by_default(self) -> None:
        dispatcher = GitWorkflowDispatcher(CloudGitHubProvider())
        result = dispatcher.create_pull_request(self._draft(), approved=True)
        self.assertEqual(result["status"], "blocked")

    def test_no_token_leak_in_audit(self) -> None:
        provider = CloudGitHubProvider(enabled=True, token_resolver=lambda: FAKE_TOKEN)
        dispatcher = GitWorkflowDispatcher(provider)
        result = dispatcher.create_pull_request(self._draft(), approved=True)
        self.assertEqual(result["status"], "blocked")  # not implemented, no push
        self.assertNotIn(FAKE_TOKEN, "\n".join(dispatcher.audit.entries))

    def test_fake_provider_reads_context_item_with_approval(self) -> None:
        dispatcher = GitWorkflowDispatcher(FakeGitHubProvider())
        with self.assertRaises(GitApprovalRequired):
            dispatcher.read_context_item("pulls/1", approved=False)
        item = dispatcher.read_context_item("pulls/1", approved=True, display_name="PR #1")
        self.assertEqual(item.kind, "tool_output")
        self.assertEqual(item.trust_level, "external")
        self.assertIn("fake://github/pulls/1", item.metadata["citations"])

    def test_cloud_provider_creates_draft_pr_with_injected_request(self) -> None:
        calls = []

        def request(method, url, headers, body):
            calls.append((method, url, headers, body))
            return {"number": 7, "html_url": "https://github.example/pr/7", "state": "open", "draft": True}

        provider = CloudGitHubProvider(
            enabled=True,
            token_resolver=lambda: FAKE_TOKEN,
            repository="owner/repo",
            request=request,
            api_base="https://api.github.example",
        )
        dispatcher = GitWorkflowDispatcher(provider)
        result = dispatcher.create_pull_request(self._draft(), approved=True)
        self.assertEqual(result["status"], "created")
        self.assertEqual(result["number"], 7)
        self.assertEqual(calls[0][0], "POST")
        self.assertIn("/repos/owner/repo/pulls", calls[0][1])
        self.assertNotIn(FAKE_TOKEN, "\n".join(dispatcher.audit.entries))

    def test_cloud_provider_redacts_nested_response_values(self) -> None:
        def request(method, url, headers, body):
            return {"number": 8, "nested": {"token": FAKE_TOKEN}, "items": [FAKE_TOKEN]}

        provider = CloudGitHubProvider(
            enabled=True,
            token_resolver=lambda: FAKE_TOKEN,
            repository="owner/repo",
            request=request,
            api_base="https://api.github.example",
        )
        result = GitWorkflowDispatcher(provider).create_pull_request(self._draft(), approved=True)
        self.assertEqual(result["status"], "created")
        self.assertNotIn(FAKE_TOKEN, str(result))

    def test_cloud_provider_reads_context_item_with_injected_request(self) -> None:
        def request(method, url, headers, body):
            self.assertEqual(method, "GET")
            self.assertIsNone(body)
            return {"title": "PR", "token": FAKE_TOKEN}

        provider = CloudGitHubProvider(
            enabled=True,
            token_resolver=lambda: FAKE_TOKEN,
            repository="owner/repo",
            request=request,
            api_base="https://api.github.example",
        )
        item = GitWorkflowDispatcher(provider).read_context_item("pulls/1/comments", approved=True)
        self.assertEqual(item.trust_level, "external")
        self.assertNotIn(FAKE_TOKEN, item.sanitized_preview)
        self.assertIn("https://api.github.example/repos/owner/repo/pulls/1/comments", item.metadata["citations"])


if __name__ == "__main__":  # pragma: no cover
    unittest.main()
