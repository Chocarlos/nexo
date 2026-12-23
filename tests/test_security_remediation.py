"""Regression tests for the adversarial findings of the post-cierre review.

Each test pins a leak/bypass that was found and fixed, so it cannot regress.
Secret-shaped values are synthetic placeholders, never real credentials.
"""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

FAKE = "ghp_abc123ABC456def789GHI012jkl345MNO6"


class TestContextStoreHardening(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        from nexo.context_items import ContextItemStore

        self.dir = Path(self._tmp.name)
        self.store = ContextItemStore(self.dir)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_put_blob_rejects_traversal(self) -> None:
        with self.assertRaises(ValueError):
            self.store.put_blob("../escaped", "x")
        self.assertFalse((self.dir / "context" / "escaped").exists())

    def test_get_blob_rejects_traversal(self) -> None:
        self.assertEqual(self.store.get_blob("blobs/../../etc/passwd"), "")

    def test_append_redacts_all_free_text_fields(self) -> None:
        from nexo.context_items import ContextItem

        item = ContextItem(
            id="ctx_x",
            kind="text",
            origin="system",
            display_name=f"name {FAKE}",
            uri=f"http://h/{FAKE}",
            metadata={"note": f"m {FAKE}"},
            provenance={"src": f"p {FAKE}"},
            sanitized_preview=f"prev {FAKE}",
        )
        self.store.append(item)
        on_disk = (self.dir / "context" / "items.jsonl").read_text(encoding="utf-8")
        self.assertNotIn(FAKE, on_disk)


class TestMcpStructuredRedaction(unittest.TestCase):
    def test_structured_content_is_redacted(self) -> None:
        from nexo.mcp_adapter import McpCallResult
        from nexo.mcp_server import _mcp_tool_result

        result = McpCallResult("t", "blocked", reason=f"motivo {FAKE}", output=f"out {FAKE}")
        payload = _mcp_tool_result(result)
        self.assertNotIn(FAKE, json.dumps(payload["structuredContent"]))
        self.assertNotIn(FAKE, payload["content"][0]["text"])


class TestSubagentWorkspaceScope(unittest.TestCase):
    def _run(self, scope, path):
        from nexo.agent_profiles import default_agent_profile_registry
        from nexo.subagents import SubAgentRunner, SubAgentTask

        reg = default_agent_profile_registry()
        task = SubAgentTask.from_profile(reg.get("debugger"), parent_job_id="j", objective="o", workspace_scope=scope)
        return SubAgentRunner(profile_registry=reg).run(
            task,
            execute_fn=lambda t, c, tl: {
                "proposed_patch": {"changes": [{"path": path}]},
                "tools_used": ["propose_patch"],
            },
        )

    def test_traversal_patch_blocked(self) -> None:
        self.assertEqual(self._run(("src/",), "../outside.py").status, "blocked")

    def test_outside_scope_blocked(self) -> None:
        self.assertEqual(self._run(("src/",), "other/x.py").status, "blocked")

    def test_within_scope_allowed(self) -> None:
        self.assertEqual(self._run(("src/",), "src/a.py").status, "completed")

    def test_traversal_blocked_even_without_scope(self) -> None:
        self.assertEqual(self._run((), "../x.py").status, "blocked")


class TestMentionPunctuation(unittest.TestCase):
    def test_locator_strips_trailing_punctuation(self) -> None:
        from nexo.context_mentions import parse_mentions

        specs = {(s.kind, s.locator) for s in parse_mentions("@file:a.py, y @symbol:foo.").specs}
        self.assertIn(("file", "a.py"), specs)
        self.assertIn(("symbol", "foo"), specs)

    def test_failed_item_redacts_token_locator(self) -> None:
        import tempfile as tf

        from nexo.context_mentions import ContextMentionResolver
        from nexo.project_context import ProjectContextManager

        with tf.TemporaryDirectory() as d:
            root = Path(d).resolve()
            (root / ".git").mkdir()
            ctx = ProjectContextManager(root, ".chatbot_data")
            resolver = ContextMentionResolver(ctx)
            bundle, _ = resolver.resolve(f"@file:{FAKE}")
            item = bundle.items[0]
            self.assertNotIn(FAKE, item.display_name)
            self.assertNotIn(FAKE, json.dumps(item.to_dict()))


if __name__ == "__main__":  # pragma: no cover
    unittest.main()
