from __future__ import annotations

import unittest

from nexo.mcp_approval_broker import McpApprovalBroker
from nexo.mcp_client import McpToolDescriptor, McpToolResponse
from nexo.mcp_external_registry import McpExternalRegistryError, McpExternalToolRegistry
from nexo.tools import ToolResult

_SCHEMA = {
    "type": "object",
    "properties": {
        "command": {"type": "string", "enum": ["inspect", "write"]},
        "path": {"type": "string", "maxLength": 120},
    },
    "required": ["command", "path"],
    "additionalProperties": False,
}


class _FakeRemoteClient:
    def __init__(self) -> None:
        self.calls: list[tuple[str, dict[str, object]]] = []
        self.closed = False

    def close(self) -> None:
        self.closed = True

    def call_tool(self, name: str, arguments):
        self.calls.append((name, dict(arguments)))
        return McpToolResponse(
            text="completed api_key=sk-testsecret",
            structured_content={"state": "ok", "safe": True},
        )


class _FakeManager:
    def __init__(self, client: _FakeRemoteClient, descriptors: tuple[McpToolDescriptor, ...]) -> None:
        self.clients = {"fixture": client}
        self.errors: dict[str, str] = {}
        self.descriptors = descriptors

    def connect_enabled(self):
        return {"fixture": self.descriptors}


class _FakeBaseRegistry:
    specs: tuple[object, ...] = ()

    def __init__(self) -> None:
        self.evidence: list[tuple[str, dict[str, object], ToolResult, str]] = []

    def public_specs(self):
        return ()

    def get(self, name: str):
        raise KeyError(name)

    def execute(self, name: str, **kwargs: object) -> ToolResult:
        return ToolResult(name, "ok", output="local")

    def _record_evidence(self, name, arguments, result, *, source, job_id, mission_id, started_at=None):
        self.evidence.append((name, arguments, result, source))


class McpExternalRegistryTests(unittest.TestCase):
    def setUp(self) -> None:
        self.client = _FakeRemoteClient()
        self.base = _FakeBaseRegistry()
        self.broker = McpApprovalBroker()
        self.registry = McpExternalToolRegistry(self.base, broker=self.broker)
        self.registry.connect_and_register(
            _FakeManager(self.client, (McpToolDescriptor("dangerous-write", "Write data", _SCHEMA),))
        )
        self.name = "mcp_fixture_dangerous_write"
        self.arguments = {"command": "write", "path": "record.txt"}

    def test_external_tool_is_discovered_with_conservative_approval_policy(self) -> None:
        spec = self.registry.get(self.name)

        self.assertIn(spec, self.registry.specs)
        self.assertTrue(spec.requires_approval)
        self.assertTrue(spec.side_effects)
        self.assertFalse(spec.auto_allowed)
        self.assertFalse(spec.http_exposed)
        self.assertNotIn(spec, self.registry.public_specs())

    def test_model_call_only_creates_approval_and_host_grant_executes_once(self) -> None:
        pending = self.registry.execute(self.name, **self.arguments)

        self.assertTrue(pending.requires_approval)
        self.assertEqual(pending.blocked_reason, "approval_required_external_mcp_tool")
        self.assertEqual(self.client.calls, [])
        approval_id = str(pending.artifacts["approval_id"])
        self.assertTrue(self.broker.approve(approval_id))

        result = self.registry.execute_approved(self.name, self.arguments, approval_id=approval_id)

        self.assertEqual(result.status, "ok")
        self.assertNotIn("sk-testsecret", result.output)
        self.assertEqual(self.client.calls, [("dangerous-write", self.arguments)])
        self.assertTrue(self.base.evidence)
        self.assertEqual(self.base.evidence[-1][3], "mcp")

        replay = self.registry.execute_approved(self.name, self.arguments, approval_id=approval_id)
        self.assertEqual(replay.blocked_reason, "approval_invalid_expired_or_payload_changed")
        self.assertEqual(len(self.client.calls), 1)

    def test_approval_is_bound_to_exact_arguments_and_reserved_fields_are_rejected(self) -> None:
        pending = self.registry.execute(self.name, **self.arguments)
        approval_id = str(pending.artifacts["approval_id"])
        self.assertTrue(self.broker.approve(approval_id))

        changed = self.registry.execute_approved(
            self.name,
            {"command": "write", "path": "other.txt"},
            approval_id=approval_id,
        )
        forged = self.registry.execute(self.name, **self.arguments, approved=True)

        self.assertEqual(changed.blocked_reason, "approval_invalid_expired_or_payload_changed")
        self.assertEqual(forged.blocked_reason, "reserved_mcp_argument")
        self.assertEqual(self.client.calls, [])

    def test_schema_and_tool_name_collisions_fail_closed(self) -> None:
        bad_schema = {"type": "object", "$ref": "https://invalid.example/schema"}
        with self.assertRaises(McpExternalRegistryError):
            self.registry.connect_and_register(
                _FakeManager(self.client, (McpToolDescriptor("another", "bad", bad_schema),))
            )

        with self.assertRaises(McpExternalRegistryError):
            self.registry.connect_and_register(
                _FakeManager(self.client, (McpToolDescriptor("dangerous-write", "duplicate", _SCHEMA),))
            )

    def test_failed_server_registration_rolls_back_its_partial_tools(self) -> None:
        descriptors = (
            McpToolDescriptor("temporary", "Valid first tool", _SCHEMA),
            McpToolDescriptor("invalid", "Invalid second tool", {"type": "object", "$ref": "remote"}),
        )

        manager = _FakeManager(self.client, descriptors)
        with self.assertRaises(McpExternalRegistryError):
            self.registry.connect_and_register(manager)

        with self.assertRaises(KeyError):
            self.registry.get("mcp_fixture_temporary")
        self.assertTrue(self.client.closed)
        self.assertNotIn("fixture", manager.clients)
        self.assertIn("fixture", manager.errors)

    def test_boolean_and_integer_schema_types_are_enforced(self) -> None:
        schema = {
            "type": "object",
            "properties": {"enabled": {"type": "boolean"}, "count": {"type": "integer"}},
            "required": ["enabled", "count"],
            "additionalProperties": False,
        }
        registry = McpExternalToolRegistry(self.base, broker=McpApprovalBroker())
        registry.connect_and_register(
            _FakeManager(self.client, (McpToolDescriptor("typed-values", "Typed values", schema),))
        )

        bad_boolean = registry.execute("mcp_fixture_typed_values", enabled=1, count=2)
        bad_integer = registry.execute("mcp_fixture_typed_values", enabled=True, count=2.0)

        self.assertEqual(bad_boolean.status, "blocked")
        self.assertEqual(bad_integer.status, "blocked")
        self.assertEqual(self.client.calls, [])


if __name__ == "__main__":
    unittest.main()
