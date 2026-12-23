"""Tests for the MCP host-mediated approval broker (GAP-NEXO-008)."""

from __future__ import annotations

import unittest
from pathlib import Path

from nexo.mcp_adapter import McpAdapter
from nexo.mcp_approval_broker import McpApprovalBroker, payload_digest
from nexo.risk_policy import ProjectRiskPolicy


class TestBroker(unittest.TestCase):
    def test_digest_is_stable_and_args_sensitive(self) -> None:
        self.assertEqual(payload_digest("t", {"a": 1}), payload_digest("t", {"a": 1}))
        self.assertNotEqual(payload_digest("t", {"a": 1}), payload_digest("t", {"a": 2}))

    def test_consume_requires_host_approval(self) -> None:
        broker = McpApprovalBroker()
        req = broker.create("apply_patch", {"path": "a"}, "FILE_WRITE", "confirm")
        self.assertFalse(req.approved)
        # Without approve() the model cannot consume.
        self.assertFalse(broker.consume(req.approval_id, "apply_patch", {"path": "a"}))
        self.assertTrue(broker.approve(req.approval_id))
        self.assertTrue(broker.consume(req.approval_id, "apply_patch", {"path": "a"}))
        # Single-use.
        self.assertFalse(broker.consume(req.approval_id, "apply_patch", {"path": "a"}))

    def test_payload_change_invalidates(self) -> None:
        broker = McpApprovalBroker()
        req = broker.create("apply_patch", {"path": "a"}, "FILE_WRITE", "confirm")
        broker.approve(req.approval_id)
        self.assertFalse(broker.consume(req.approval_id, "apply_patch", {"path": "b"}))

    def test_deny_blocks(self) -> None:
        broker = McpApprovalBroker()
        req = broker.create("apply_patch", {"path": "a"}, "FILE_WRITE", "confirm")
        broker.approve(req.approval_id)
        self.assertTrue(broker.deny(req.approval_id))
        self.assertFalse(broker.consume(req.approval_id, "apply_patch", {"path": "a"}))

    def test_expired_rejected(self) -> None:
        broker = McpApprovalBroker()
        req = broker.create("apply_patch", {"path": "a"}, "FILE_WRITE", "confirm")
        broker.approve(req.approval_id)
        broker.get(req.approval_id).created_at -= 10_000  # force expiry
        self.assertFalse(broker.consume(req.approval_id, "apply_patch", {"path": "a"}))


class _FakeSpec:
    def __init__(self, name, risk_class, requires_approval):
        self.name = name
        self.risk_class = risk_class
        self.requires_approval = requires_approval
        self.http_exposed = True
        self.redaction_policy = "default"


class _FakeResult:
    def __init__(self):
        self.ok = True
        self.status = "completed"
        self.output = "ejecutado"
        self.blocked_reason = ""


class _FakeRegistry:
    def __init__(self):
        self._specs = {
            "read_file": _FakeSpec("read_file", "READ_ONLY", False),
            "apply_patch": _FakeSpec("apply_patch", "FILE_WRITE", True),
        }
        self.calls = []

    def get(self, name):
        return self._specs[name]

    def execute(self, name, **kwargs):
        self.calls.append((name, kwargs))
        return _FakeResult()


class TestAdapterBroker(unittest.TestCase):
    def _adapter(self):
        policy = ProjectRiskPolicy.load(Path(".").resolve())
        return McpAdapter(tool_registry=_FakeRegistry(), risk_policy=policy, enabled=True)

    def test_read_allowed(self) -> None:
        result = self._adapter().call_tool("read_file", args={"path": "x"})
        self.assertEqual(result.status, "ok")

    def test_write_returns_approval_required(self) -> None:
        result = self._adapter().call_tool("apply_patch", args={"path": "a"})
        self.assertEqual(result.status, "approval_required")
        self.assertTrue(result.approval_id)
        self.assertEqual(result.risk_class, "FILE_WRITE")
        # structuredContent carries the broker fields.
        self.assertIn("approval_id", result.to_dict())

    def test_approve_then_execute(self) -> None:
        adapter = self._adapter()
        blocked = adapter.call_tool("apply_patch", args={"path": "a"})
        self.assertEqual(blocked.status, "approval_required")
        self.assertTrue(adapter.broker.approve(blocked.approval_id))  # host approves
        ok = adapter.call_tool("apply_patch", args={"path": "a"}, approval_id=blocked.approval_id)
        self.assertEqual(ok.status, "ok")

    def test_changed_payload_after_approval_reblocks(self) -> None:
        adapter = self._adapter()
        blocked = adapter.call_tool("apply_patch", args={"path": "a"})
        adapter.broker.approve(blocked.approval_id)
        reblocked = adapter.call_tool("apply_patch", args={"path": "DIFFERENT"}, approval_id=blocked.approval_id)
        self.assertEqual(reblocked.status, "approval_required")

    def test_model_cannot_self_approve_via_unapproved_id(self) -> None:
        adapter = self._adapter()
        blocked = adapter.call_tool("apply_patch", args={"path": "a"})
        # Re-call with the id but WITHOUT host approval -> still blocked.
        again = adapter.call_tool("apply_patch", args={"path": "a"}, approval_id=blocked.approval_id)
        self.assertEqual(again.status, "approval_required")

    def test_pending_cap_returns_blocked_with_policy(self) -> None:
        # NX-04: al superar el cap de aprobaciones pendientes, el adapter (rama
        # con risk_policy) captura McpApprovalBrokerError y devuelve `blocked`.
        from nexo.mcp_approval_broker import MAX_PENDING_APPROVALS

        adapter = self._adapter()
        for i in range(MAX_PENDING_APPROVALS):
            adapter.broker.create("apply_patch", {"i": i}, "FILE_WRITE", "confirm")
        result = adapter.call_tool("apply_patch", args={"path": "overflow"})
        self.assertEqual(result.status, "blocked")
        self.assertIn("pendientes", result.reason)

    def test_pending_cap_returns_blocked_without_policy(self) -> None:
        # NX-04: la rama sin risk_policy (elif spec.requires_approval) tambien
        # captura el cap y devuelve `blocked` en vez de propagar la excepcion.
        from nexo.mcp_approval_broker import MAX_PENDING_APPROVALS

        adapter = McpAdapter(tool_registry=_FakeRegistry(), risk_policy=None, enabled=True)
        for i in range(MAX_PENDING_APPROVALS):
            adapter.broker.create("apply_patch", {"i": i}, "FILE_WRITE", "confirm")
        result = adapter.call_tool("apply_patch", args={"path": "overflow"})
        self.assertEqual(result.status, "blocked")
        self.assertIn("pendientes", result.reason)


if __name__ == "__main__":  # pragma: no cover
    unittest.main()
