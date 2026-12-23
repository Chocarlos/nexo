"""Tests for the /context/* HTTP routes and mission attach (GAP-NEXO-003 3a).

Drives the dispatchers directly with a fake handler/registry over a real
temporary ProjectContextManager (no live server needed).
"""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from nexo.http_contracts import MAX_BODY_BYTES
from nexo.http_routes_context import (
    dispatch_context_get,
    dispatch_context_post,
    resolve_mission_context,
)
from nexo.project_context import ProjectContextManager

FAKE_TOKEN = "ghp_abc123ABC456def789GHI012jkl345MNO6"


class _FakeRegistry:
    def __init__(self, ctx, inventory=None):
        self.project_context = ctx
        self.inventory = inventory


class _FakeHandler:
    def __init__(self, registry, body=None):
        self.tool_registry = registry
        self._body = body or {}
        self.status = None
        self.payload = None

    def _read_body(self):
        return self._body

    def _json(self, code, payload):
        self.status = code
        self.payload = payload


class _Parsed:
    def __init__(self, path, query=""):
        self.path = path
        self.query = query


class ContextHttpBaseTest(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name).resolve()
        (self.root / ".git").mkdir()
        self.ctx = ProjectContextManager(self.root, ".chatbot_data")
        self.registry = _FakeRegistry(self.ctx)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def _write(self, rel: str, content: str) -> None:
        target = self.ctx.root_path / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")

    def _post(self, body):
        handler = _FakeHandler(self.registry, body=body)
        dispatch_context_post(handler, _Parsed("/context/items"))
        return handler

    def _get_items(self):
        handler = _FakeHandler(self.registry)
        dispatch_context_get(handler, _Parsed("/context/items"))
        return handler


class TestCapabilities(ContextHttpBaseTest):
    def test_capabilities(self) -> None:
        handler = _FakeHandler(self.registry)
        handled = dispatch_context_get(handler, _Parsed("/context/capabilities"))
        self.assertTrue(handled)
        self.assertEqual(handler.status, 200)
        self.assertIn("text", handler.payload["supported_kinds"])
        self.assertFalse(handler.payload["uploads"]["supported"])
        self.assertLess(handler.payload["max_text_chars"], MAX_BODY_BYTES)

    def test_no_workspace_returns_409(self) -> None:
        handler = _FakeHandler(_FakeRegistry(None))
        dispatch_context_get(handler, _Parsed("/context/items"))
        self.assertEqual(handler.status, 409)


class TestCreateAndList(ContextHttpBaseTest):
    def test_create_text_item(self) -> None:
        handler = self._post({"kind": "text", "text": "hola contexto"})
        self.assertEqual(handler.status, 201)
        self.assertEqual(handler.payload["kind"], "text")
        self.assertEqual(handler.payload["provenance"]["project_id"], self.ctx.profile.project_id)
        items = self._get_items()
        self.assertEqual(len(items.payload["items"]), 1)

    def test_create_file_item(self) -> None:
        self._write("a.py", "x = 1\n")
        handler = self._post({"kind": "file", "locator": "a.py"})
        self.assertEqual(handler.status, 201)
        self.assertEqual(handler.payload["path"], "a.py")

    def test_invalid_kind_400(self) -> None:
        handler = self._post({"kind": "weird"})
        self.assertEqual(handler.status, 400)

    def test_file_traversal_422(self) -> None:
        handler = self._post({"kind": "file", "locator": "../outside.txt"})
        self.assertEqual(handler.status, 422)

    def test_file_missing_422(self) -> None:
        handler = self._post({"kind": "file", "locator": "nope.py"})
        self.assertEqual(handler.status, 422)

    def test_sensitive_env_blocked_no_content(self) -> None:
        self._write(".env", f"SECRET={FAKE_TOKEN}\n")
        handler = self._post({"kind": "file", "locator": ".env"})
        self.assertEqual(handler.status, 201)
        self.assertEqual(handler.payload["redaction_status"], "blocked")
        self.assertEqual(handler.payload["sanitized_preview"], "")
        self.assertNotIn(FAKE_TOKEN, json.dumps(handler.payload))


class TestDelete(ContextHttpBaseTest):
    def test_delete_roundtrip(self) -> None:
        created = self._post({"kind": "text", "text": "borrame"})
        item_id = created.payload["id"]
        handler = _FakeHandler(self.registry)
        dispatch_context_post(handler, _Parsed(f"/context/items/{item_id}/delete"))
        self.assertEqual(handler.status, 200)
        self.assertTrue(handler.payload["deleted"])
        # second delete -> 404
        handler2 = _FakeHandler(self.registry)
        dispatch_context_post(handler2, _Parsed(f"/context/items/{item_id}/delete"))
        self.assertEqual(handler2.status, 404)


class TestMissionAttach(ContextHttpBaseTest):
    def test_attach_by_ids(self) -> None:
        created = self._post({"kind": "text", "text": "contexto a adjuntar"})
        item_id = created.payload["id"]
        handler = _FakeHandler(self.registry)
        result = resolve_mission_context(handler, {"context_item_ids": [item_id]})
        self.assertIn(item_id, result["context_item_ids"])
        self.assertIn("contexto a adjuntar", result["context_preview"])

    def test_attach_by_mentions_persists(self) -> None:
        self._write("a.py", "def f():\n    return 1\n")
        handler = _FakeHandler(self.registry)
        result = resolve_mission_context(handler, {"mentions": "revisa @file:a.py"})
        self.assertEqual(len(result["context_item_ids"]), 1)
        # the mention-resolved item is now persisted/listable
        items = self._get_items()
        self.assertEqual(len(items.payload["items"]), 1)

    def test_attach_applies_token_budget(self) -> None:
        # NEXO-AUDIT-019: el presupuesto declarado del bundle se aplica al crear la
        # mision; los items que exceden el limite quedan fuera del set activo pero
        # persistidos/listables (no se borran).
        small = self._post({"kind": "text", "text": "ancla"}).payload["id"]
        big_kept = self._post({"kind": "text", "text": "x" * 20_000}).payload["id"]  # ~5000 tokens
        overflow = self._post({"kind": "text", "text": "y" * 12_000}).payload["id"]  # ~3000 tokens -> excede
        handler = _FakeHandler(self.registry)
        result = resolve_mission_context(handler, {"context_item_ids": [small, big_kept, overflow]})
        self.assertIn(small, result["context_item_ids"])
        self.assertIn(big_kept, result["context_item_ids"])
        self.assertNotIn(overflow, result["context_item_ids"])
        self.assertIn(overflow, result["context_items_over_budget"])
        self.assertLessEqual(result["context_token_estimate"], 7_000)
        items = self._get_items()
        self.assertEqual(len(items.payload["items"]), 3)

    def test_no_context_returns_empty(self) -> None:
        handler = _FakeHandler(self.registry)
        self.assertEqual(resolve_mission_context(handler, {"objective": "nada"}), {})


if __name__ == "__main__":  # pragma: no cover
    unittest.main()
