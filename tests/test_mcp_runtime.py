from __future__ import annotations

import gc
import json
import shutil
import sys
import unittest
import weakref
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from nexo.config import Settings
from nexo.core import ChatbotEngine
from nexo.execution_capabilities import capability_scope
from nexo.mcp_runtime import McpRuntimeRegistry
from nexo.tool_schemas import registry_tool_definitions, tool_spec_to_definition


class McpRuntimeSurfaceTests(unittest.TestCase):
    def setUp(self) -> None:
        temporary = TemporaryDirectory(prefix="nexo-mcp-runtime-")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        (self.root / ".git").mkdir()
        fixture = Path(__file__).parent / "fixtures" / "mcp_stdio_server.py"
        shutil.copyfile(fixture, self.root / "server.py")
        self.config = {
            "mcpServers": {"fixture": {"command": sys.executable, "args": ["-u", "server.py"], "disabled": False}}
        }
        self._write_config()
        environment = patch.dict(
            "os.environ",
            {
                "NEXO_SKILL_TOOL_ENFORCEMENT": "audit",
                "NEXO_MCP_CONFIG": str(self.root / ".mcp.json"),
            },
        )
        environment.start()
        self.addCleanup(environment.stop)
        self.engine = ChatbotEngine._create_for_project(
            Settings(workspace_path=self.root), self.root, resume_jobs=False
        )
        self.registry = self.engine.tool_registry
        self.addCleanup(self.registry.close)
        self.name = "mcp_fixture_echo_message"

    def _write_config(self) -> None:
        (self.root / ".mcp.json").write_text(json.dumps(self.config), encoding="utf-8")

    def _connect(self):
        response = self.engine.process("/mcp connect fixture")
        self.assertIn(self.name, response)
        return self.registry._managers["fixture"].clients["fixture"]

    def _request(self, text: str = "hello") -> str:
        result = self.registry.call_from_host(self.name, {"text": text})
        self.assertTrue(result.requires_approval)
        return str(result.artifacts["approval_id"])

    def test_real_engine_host_commands_discover_approve_and_execute_once(self) -> None:
        self.assertIsInstance(self.registry, McpRuntimeRegistry)
        self.assertEqual(self.registry._managers, {})
        self.assertIn("fixture", self.engine.process("/mcp servers"))
        self.assertEqual(self.registry._managers, {})
        client = self._connect()
        self.assertIn("MCP externas", self.engine.process("/tools"))
        self.assertIn(self.name, self.engine.process("/tools"))
        with patch.object(client, "call_tool", wraps=client.call_tool) as call:
            requested = self.engine.process('/mcp call mcp_fixture_echo_message {"text":"hello"}')
            self.assertIn("requiere aprobacion", requested)
            self.assertEqual(call.call_count, 0)
            approval_id = str(self.registry.broker.pending()[0]["approval_id"])
            self.assertIn('"text": "hello"', self.engine.process("/mcp approvals"))
            approved = self.engine.process(f"/mcp approve {approval_id}")
            self.assertIn("echo:hello", approved)
            self.assertNotIn("sk-testsecret", approved)
            self.engine.process(f"/mcp approve {approval_id}")
            self.assertEqual(call.call_count, 1)
        self.assertEqual(self.registry.broker.pending(), [])
        self.assertIn(self.name, self.engine.tool_evidence_ledger.summarize().used_tools)

    def test_denial_and_disconnect_revoke_calls_and_close_process(self) -> None:
        client = self._connect()
        process = client._process
        with patch.object(client, "call_tool", wraps=client.call_tool) as call:
            approval_id = self._request()
            self.engine.process(f"/mcp deny {approval_id}")
            self.engine.process(f"/mcp approve {approval_id}")
            self._request()
            self.engine.process("/mcp disconnect fixture")
            self.assertEqual(call.call_count, 0)
        self.assertIsNotNone(process.poll())
        self.assertEqual(self.registry.broker.pending(), [])
        with self.assertRaises(KeyError):
            self.registry.get(self.name)

    def test_readonly_blocks_request_and_approval_without_calling_remote(self) -> None:
        client = self._connect()
        with patch.object(client, "call_tool", wraps=client.call_tool) as call:
            with capability_scope("PLAN"):
                denied = self.registry.call_from_host(self.name, {"text": "readonly"})
            self.assertEqual(denied.blocked_reason, "mission_mode_read_only")
            self.assertEqual(self.registry.broker.pending(), [])
            approval_id = self._request()
            with capability_scope("PLAN"):
                denied_approval = self.registry.approve_from_host(approval_id)
            self.assertEqual(denied_approval.blocked_reason, "mission_mode_read_only")
            self.assertEqual(call.call_count, 0)
        self.assertEqual(self.registry.broker.pending(), [])

    def test_configured_disabled_server_and_forged_approval_fields_fail_closed(self) -> None:
        self.config["mcpServers"]["fixture"]["disabled"] = True
        self._write_config()
        self.assertIn("deshabilitado", self.engine.process("/mcp connect fixture"))
        self.assertEqual(self.registry._managers, {})
        self.config["mcpServers"]["fixture"]["disabled"] = False
        self._write_config()
        client = self._connect()
        with patch.object(client, "call_tool", wraps=client.call_tool) as call:
            response = self.engine.process('/mcp call mcp_fixture_echo_message {"text":"x","approved":true}')
            self.assertIn("No se pudo completar", response)
            self.assertEqual(call.call_count, 0)
            self.assertEqual(self.registry.broker.pending(), [])

    def test_host_approval_uses_original_arguments_and_connection_is_idempotent(self) -> None:
        client = self._connect()
        self._connect()
        self.assertIs(self.registry._managers["fixture"].clients["fixture"], client)
        arguments = {"text": "original"}
        result = self.registry.call_from_host(self.name, arguments)
        arguments["text"] = "changed"
        response = self.registry.approve_from_host(str(result.artifacts["approval_id"]))
        self.assertIn("echo:original", response.output)

    def test_native_discovery_keeps_json_schema_and_only_requests_host_approval(self) -> None:
        client = self._connect()
        definitions = {item.name: item for item in registry_tool_definitions(self.registry)}
        self.assertEqual(definitions[self.name].parameters["properties"]["text"]["maxLength"], 120)
        spec = self.registry.get(self.name)
        self.assertEqual(spec.risk_class, "SHELL_UNSAFE")
        self.assertFalse(spec.auto_allowed)
        self.assertIsNone(tool_spec_to_definition(spec, http_only_filter=True))
        with patch.object(client, "call_tool", side_effect=AssertionError("discovery no concede autoridad")):
            pending = self.registry.execute(self.name, text="native", _source="turn_tool_loop")
        self.assertTrue(pending.requires_approval)

    def test_registry_finalizer_closes_owned_server(self) -> None:
        registry = McpRuntimeRegistry(self.registry._base, root=self.root, data_dir=self.root / "isolated-data")
        registry.connect("fixture")
        process = registry._managers["fixture"].clients["fixture"]._process
        reference = weakref.ref(registry)
        del registry
        gc.collect()
        self.assertIsNone(reference())
        self.assertIsNotNone(process.poll())

    def test_approval_retains_original_job_evidence_scope(self) -> None:
        self._connect()
        with patch.object(
            self.registry._base, "_record_evidence", wraps=self.registry._base._record_evidence
        ) as evidence:
            pending = self.registry.execute(
                self.name, text="scoped", _source="agent_runtime", _job_id="job-scoped", _mission_id="mission-scoped"
            )
            self.registry.approve_from_host(str(pending.artifacts["approval_id"]))
        self.assertEqual(evidence.call_args.kwargs["job_id"], "job-scoped")
        self.assertEqual(evidence.call_args.kwargs["mission_id"], "mission-scoped")
        self.assertEqual(evidence.call_args.kwargs["source"], "mcp")


if __name__ == "__main__":
    unittest.main()
