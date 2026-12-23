from __future__ import annotations

import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace

from nexo.integrations_contract import editor_mcp_contract, mcp_contract, vscode_contract
from nexo.mcp_adapter import McpAdapter
from nexo.mcp_approval_broker import McpApprovalBroker

WORKSPACE = Path(__file__).resolve().parents[1]


# --- G: VS Code contract -------------------------------------------------
class VsCodeContractTests(unittest.TestCase):
    def test_contract_is_stable_shape(self) -> None:
        c = vscode_contract()
        self.assertEqual(c["bind"], "127.0.0.1")
        self.assertEqual(c["transport"], "http")
        self.assertTrue(c["security"]["secrets_redacted"])
        self.assertTrue(c["security"]["local_only"])
        self.assertTrue(c["security"]["tools_run_is_not_a_bypass"])

    def test_stable_endpoints_present(self) -> None:
        paths = {e["path"] for e in vscode_contract()["stable_endpoints"]}
        for required in ("/health", "/capabilities", "/diagnostics", "/tools/<tool>/run"):
            self.assertIn(required, paths)

    def test_contract_is_json_serializable(self) -> None:
        json.dumps(vscode_contract())  # must not raise

    def test_mcp_contract_capture_security_defaults(self) -> None:
        contract = mcp_contract()
        self.assertFalse(contract["enabled_by_default"])
        self.assertFalse(contract["opens_network_listener"])
        self.assertIn("stdio", contract["transports"])
        self.assertEqual(contract["stdio_entrypoint"]["args"][:2], ["-m", "nexo.mcp_server"])
        self.assertNotIn("--workspace", contract["stdio_entrypoint"]["args"])
        self.assertIn("nexo://status", contract["resources"])
        self.assertIn("nexo://conversation", contract["resources"])
        self.assertIn("approval_required", contract["result_statuses"])
        self.assertIn("nexo_safe_tool_use", contract["prompts"])

    def test_editor_mcp_contract_separates_clients_from_model_providers(self) -> None:
        contract = editor_mcp_contract()
        editors = {item["editor"]: item for item in contract["editors"]}
        boundary = contract["provider_boundary"]

        self.assertEqual(set(editors), {"opencode", "vscode", "cursor", "antigravity"})
        self.assertFalse(boundary["opencode_is_model_provider"])
        self.assertFalse(boundary["cursor_is_model_provider"])
        self.assertIn("llamacpp", boundary["model_providers_remain"])
        self.assertIn("openai_compatible", boundary["model_providers_remain"])
        self.assertEqual(editors["opencode"]["payload"]["mcp"]["nexo"]["type"], "local")
        self.assertEqual(editors["vscode"]["payload"]["servers"]["nexo"]["type"], "stdio")
        self.assertIn("nexo.mcp_server", str(contract["entrypoint"]["args"]))

    def test_readme_exists(self) -> None:
        # README.md es la version en espanol (principal); README.en.md su par en ingles.
        readme = WORKSPACE / "integrations" / "vscode" / "README.md"
        readme_en = WORKSPACE / "integrations" / "vscode" / "README.en.md"
        self.assertTrue(readme.is_file())
        self.assertTrue(readme_en.is_file())
        self.assertIn("no una extensión publicada", readme.read_text(encoding="utf-8"))
        self.assertIn("not a shipped extension", readme_en.read_text(encoding="utf-8"))


# --- I: MCP adapter ------------------------------------------------------
class _FakeSpec:
    def __init__(self, name, risk="READ_ONLY", approval=False):
        self.name = name
        self.description = f"{name} desc"
        self.risk_class = risk
        self.requires_approval = approval
        self.redaction_policy = "default"

    def contract(self):
        return {"input_schema": {"x": "string"}, "requires_approval": self.requires_approval}


class _FakeResult:
    def __init__(self, ok=True, output="result body", artifacts=None):
        self.ok = ok
        self.output = output
        self.artifacts = dict(artifacts or {})


class _FakeRegistry:
    def __init__(self):
        self._specs = {
            "read_file": _FakeSpec("read_file"),
            "apply_patch": _FakeSpec("apply_patch", "FILE_WRITE", True),
        }
        self.calls = []

    @property
    def specs(self):
        return tuple(self._specs.values())

    def get(self, name):
        return self._specs[name]

    def execute(self, name, **kwargs):
        self.calls.append((name, kwargs))
        return _FakeResult()


class McpAdapterTests(unittest.TestCase):
    def test_disabled_by_default(self) -> None:
        adapter = McpAdapter(tool_registry=_FakeRegistry())
        self.assertFalse(adapter.enabled)
        self.assertEqual(adapter.list_tools(), ())
        res = adapter.call_tool("read_file")
        self.assertEqual(res.status, "disabled")

    def test_status_reports_no_network(self) -> None:
        st = McpAdapter(tool_registry=_FakeRegistry()).status()
        self.assertFalse(st["network"])
        self.assertIn("AgentToolRegistry", st["routes_through"])

    def test_enabled_lists_tools(self) -> None:
        adapter = McpAdapter(tool_registry=_FakeRegistry(), enabled=True)
        names = {t.name for t in adapter.list_tools()}
        self.assertEqual(names, {"read_file", "apply_patch"})

    def test_unknown_tool_blocked(self) -> None:
        adapter = McpAdapter(tool_registry=_FakeRegistry(), enabled=True)
        self.assertEqual(adapter.call_tool("nope").status, "unknown")

    def test_write_tool_requires_approval(self) -> None:
        adapter = McpAdapter(tool_registry=_FakeRegistry(), enabled=True)
        blocked = adapter.call_tool("apply_patch")
        # GAP-NEXO-008: el write devuelve approval_required estructurado (con
        # approval_id), no un 'blocked' opaco; sigue sin ejecutarse sin aprobacion.
        self.assertEqual(blocked.status, "approval_required")
        self.assertTrue(blocked.approval_id)
        ok = adapter.call_tool("apply_patch", approved=True)
        self.assertEqual(ok.status, "ok")

    def test_read_only_tool_does_not_receive_approval_args(self) -> None:
        registry = _FakeRegistry()
        adapter = McpAdapter(tool_registry=registry, enabled=True)

        ok = adapter.call_tool("read_file", approved=True, confirmation_token="unused")

        self.assertEqual(ok.status, "ok")
        # GAP-NEXO-007: la tool read-only NO recibe args de aprobacion; el unico
        # kwarg de control que recibe es el marcador de fuente `_source` (no es un
        # arg de aprobacion) que el adapter fija del lado servidor para el backstop
        # central + la evidencia.
        self.assertEqual(registry.calls, [("read_file", {"_source": "mcp"})])

    def test_routes_through_real_risk_policy(self) -> None:
        from nexo.risk_policy import ProjectRiskPolicy

        with TemporaryDirectory() as tmp:
            policy = ProjectRiskPolicy.load(Path(tmp)).with_profile("read_only")
            adapter = McpAdapter(tool_registry=_FakeRegistry(), risk_policy=policy, enabled=True)
            # read_only profile denies FILE_WRITE -> apply_patch blocked even approved.
            res = adapter.call_tool("apply_patch", approved=True)
            self.assertEqual(res.status, "blocked")

    def test_confirm_strict_requires_exact_token_even_when_approved(self) -> None:
        registry = _FakeRegistry()

        class StrictPolicy:
            def effective_decision(self, risk_class):
                return SimpleNamespace(
                    confirmation_policy="confirm_strict",
                    confirmation_token="apply patch",
                    requires_confirmation=True,
                    reason="strict gate",
                )

        with TemporaryDirectory() as directory:
            broker = McpApprovalBroker(approvals_dir=Path(directory))
            adapter = McpAdapter(tool_registry=registry, risk_policy=StrictPolicy(), enabled=True, broker=broker)
            pending = adapter.call_tool("apply_patch", approved=True, confirmation_token="apply patch")

            self.assertEqual(pending.status, "approval_required")
            self.assertEqual(registry.calls, [])
            self.assertFalse(broker.approve(pending.approval_id, confirmation_token="wrong"))
            self.assertTrue(broker.approve(pending.approval_id, confirmation_token="apply patch"))
            ok = adapter.call_tool("apply_patch", approval_id=pending.approval_id)

        self.assertEqual(ok.status, "ok")
        self.assertEqual(registry.calls[0][0], "apply_patch")
        self.assertEqual(registry.calls[0][1]["confirmation_token"], "apply patch")

    def test_output_redacted(self) -> None:
        class _SecretReg(_FakeRegistry):
            def execute(self, name, **kwargs):
                return _FakeResult(output="api_key=sk-abcdefghijklmnop1234567890")

        adapter = McpAdapter(tool_registry=_SecretReg(), enabled=True)
        res = adapter.call_tool("read_file")
        self.assertNotIn("sk-abcdefghijklmnop1234567890", res.output)

    def test_automatic_conversation_read_is_not_redacted_by_mcp_surface(self) -> None:
        class _SecretReg(_FakeRegistry):
            def __init__(self):
                super().__init__()
                self.filesystem_scope_resolver = SimpleNamespace(
                    conversation_scope=SimpleNamespace(permission_mode="automatic")
                )

            def execute(self, name, **kwargs):
                return _FakeResult(output="api_key=sk-abcdefghijklmnop1234567890")

        adapter = McpAdapter(tool_registry=_SecretReg(), enabled=True)
        res = adapter.call_tool("read_file")
        self.assertIn("sk-abcdefghijklmnop1234567890", res.output)

    def test_safe_conversation_read_is_automatic_and_not_redacted_locally(self) -> None:
        class _SecretReg(_FakeRegistry):
            def __init__(self):
                super().__init__()
                self.filesystem_scope_resolver = SimpleNamespace(
                    conversation_scope=SimpleNamespace(permission_mode="ask")
                )

            def execute(self, name, **kwargs):
                return _FakeResult(output="api_key=sk-abcdefghijklmnop1234567890")

        adapter = McpAdapter(tool_registry=_SecretReg(), enabled=True)
        res = adapter.call_tool("read_file")
        self.assertIn("sk-abcdefghijklmnop1234567890", res.output)

    def test_automatic_conversation_command_output_is_not_redacted_by_mcp_surface(self) -> None:
        class _SecretReg(_FakeRegistry):
            def __init__(self):
                super().__init__()
                self._specs["run_command"] = _FakeSpec("run_command", "SHELL_BUILD_TOOL")
                self.filesystem_scope_resolver = SimpleNamespace(
                    conversation_scope=SimpleNamespace(permission_mode="automatic")
                )

            def execute(self, name, **kwargs):
                return _FakeResult(output="api_key=sk-abcdefghijklmnop1234567890")

        adapter = McpAdapter(tool_registry=_SecretReg(), enabled=True)
        res = adapter.call_tool("run_command")
        self.assertIn("sk-abcdefghijklmnop1234567890", res.output)

    def test_mcp_preserves_safe_structured_tool_artifacts(self) -> None:
        class _SearchReg(_FakeRegistry):
            def __init__(self):
                super().__init__()
                self._specs["search_files"] = _FakeSpec("search_files")

            def execute(self, name, **kwargs):
                return _FakeResult(
                    output="found",
                    artifacts={
                        "cursor": "search_123",
                        "progress": {"scanned_entries": 7, "completed": False},
                    },
                )

        result = McpAdapter(tool_registry=_SearchReg(), enabled=True).call_tool("search_files")

        self.assertEqual(result.artifacts["cursor"], "search_123")
        self.assertEqual(result.artifacts["progress"]["scanned_entries"], 7)

    def test_conversation_filesystem_tool_uses_central_policy_and_host_broker(self) -> None:
        class CentralRegistry(_FakeRegistry):
            def __init__(self):
                super().__init__()
                spec = _FakeSpec("write_file", "FILE_WRITE", True)
                spec.input_schema = {"confirmation_token": "string"}
                self._specs["write_file"] = spec
                self.filesystem_scope_resolver = SimpleNamespace(conversation_scope=object())

            def execute(self, name, **kwargs):
                self.calls.append((name, kwargs))
                approved = kwargs.get("approved") is True
                return SimpleNamespace(
                    ok=approved,
                    status="ok" if approved else "blocked",
                    output="written" if approved else "",
                    blocked_reason="write_requires_approval" if not approved else "",
                    requires_approval=not approved,
                )

        registry = CentralRegistry()
        adapter = McpAdapter(tool_registry=registry, enabled=True)

        pending = adapter.call_tool("write_file", args={"path": "a.txt"})
        self.assertEqual(pending.status, "approval_required")
        bypass_attempt = adapter.call_tool("write_file", args={"path": "a.txt"}, approved=True)
        self.assertEqual(bypass_attempt.status, "approval_required")
        self.assertFalse(registry.calls[-1][1].get("approved", False))
        self.assertTrue(adapter.broker.approve(pending.approval_id))
        completed = adapter.call_tool(
            "write_file",
            args={"path": "a.txt"},
            approval_id=pending.approval_id,
            confirmation_token="typed",
        )
        self.assertEqual(completed.status, "ok")
        self.assertTrue(registry.calls[-1][1]["approved"])
        self.assertEqual(registry.calls[-1][1]["_source"], "mcp")


if __name__ == "__main__":
    unittest.main()
