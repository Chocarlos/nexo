from __future__ import annotations

import io
import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from nexo.mcp_adapter import McpCallResult, McpToolDescriptor
from nexo.mcp_server import (
    McpProtocolServer,
    McpStdioServer,
    _json_schema,
    _mcp_tool_result,
    _mcp_visible_schema,
    build_project_adapter,
    run_stdio_server,
)


class _FakeAdapter:
    def __init__(self, *, enabled: bool = True) -> None:
        self.enabled = enabled
        self.calls: list[tuple[str, dict[str, object], bool]] = []

    def status(self) -> dict[str, object]:
        return {"enabled": self.enabled, "transport": "in-process", "network": False}

    def list_tools(self) -> tuple[McpToolDescriptor, ...]:
        if not self.enabled:
            return ()
        return (
            McpToolDescriptor(
                name="read_file",
                description="Lee archivo",
                input_schema={"path": "string", "max_chars": "int?"},
                risk_class="READ_ONLY",
                requires_approval=False,
            ),
            McpToolDescriptor(
                name="apply_patch",
                description="Aplica patch",
                input_schema={"approved": "bool?", "x": "string?"},
                risk_class="FILE_WRITE",
                requires_approval=True,
            ),
        )

    def call_tool(
        self, name: str, *, args: dict | None = None, approved: bool = False, approval_id: str = ""
    ) -> McpCallResult:
        payload = dict(args or {})
        self.calls.append((name, payload, approved))
        if name == "apply_patch" and not approved:
            return McpCallResult(name, "blocked", "requiere aprobacion")
        return McpCallResult(name, "ok", "ejecutado", "salida")


class McpProtocolServerTests(unittest.TestCase):
    def setUp(self) -> None:
        self.adapter = _FakeAdapter()
        self.server = McpProtocolServer(self.adapter)

    def _request(self, method: str, params: dict[str, object] | None = None, request_id: int = 1):
        return self.server.handle_message(
            {"jsonrpc": "2.0", "id": request_id, "method": method, "params": params or {}}
        )

    def test_initialize_declares_mcp_capabilities(self) -> None:
        response = self._request("initialize", {"protocolVersion": "2025-06-18"})
        result = response["result"]

        self.assertEqual(result["protocolVersion"], "2025-06-18")
        self.assertEqual(result["serverInfo"]["name"], "nexo")
        self.assertEqual(result["serverInfo"]["title"], "Nexo MCP Server")
        self.assertIn("tools", result["capabilities"])
        self.assertIn("resources", result["capabilities"])
        self.assertIn("prompts", result["capabilities"])
        self.assertFalse(result["capabilities"]["resources"]["listChanged"])
        self.assertIn("local-first", result["instructions"])

    def test_initialize_negotiates_to_supported_protocol_version(self) -> None:
        response = self._request("initialize", {"protocolVersion": "2024-11-05"})

        self.assertEqual(response["result"]["protocolVersion"], "2025-06-18")

    def test_tools_list_returns_json_schema(self) -> None:
        response = self._request("tools/list")
        tools = response["result"]["tools"]
        read = next(tool for tool in tools if tool["name"] == "read_file")
        patch = next(tool for tool in tools if tool["name"] == "apply_patch")

        self.assertEqual(read["inputSchema"]["properties"]["path"]["type"], "string")
        self.assertEqual(read["inputSchema"]["properties"]["max_chars"]["type"], "integer")
        self.assertEqual(read["inputSchema"]["required"], ["path"])
        self.assertNotIn("approved", patch["inputSchema"]["properties"])

    def test_tools_call_rejects_model_visible_approved_argument(self) -> None:
        response = self._request("tools/call", {"name": "apply_patch", "arguments": {"approved": True, "x": 1}})

        self.assertEqual(response["error"]["code"], -32602)
        self.assertIn("reservados", response["error"]["message"])
        self.assertEqual(self.adapter.calls, [])

    def test_tools_call_rejects_top_level_approved(self) -> None:
        for params in (
            {"name": "apply_patch", "approved": True, "arguments": {"x": 1}},
            {"name": "apply_patch", "approved": "false", "arguments": {"x": 1}},
        ):
            with self.subTest(params=params):
                response = self._request("tools/call", params)
                self.assertEqual(response["error"]["code"], -32602)
                self.assertIn("reservados", response["error"]["message"])
        self.assertEqual(self.adapter.calls, [])

    def test_tools_call_blocked_maps_to_error_result(self) -> None:
        response = self._request("tools/call", {"name": "apply_patch", "arguments": {}})

        self.assertTrue(response["result"]["isError"])
        self.assertIn("requiere aprobacion", response["result"]["content"][0]["text"])

    def test_tools_call_accepts_null_arguments_as_empty_object(self) -> None:
        response = self._request("tools/call", {"name": "read_file", "arguments": None})

        self.assertFalse(response["result"]["isError"])
        self.assertEqual(self.adapter.calls[-1], ("read_file", {}, False))

    def test_tools_call_rejects_non_object_arguments(self) -> None:
        response = self._request("tools/call", {"name": "read_file", "arguments": ["path"]})

        self.assertEqual(response["error"]["code"], -32602)
        self.assertIn("arguments como objeto", response["error"]["message"])

    def test_tools_call_requires_name(self) -> None:
        response = self._request("tools/call", {"arguments": {}})

        self.assertEqual(response["error"]["code"], -32602)
        self.assertIn("params.name", response["error"]["message"])

    def test_resources_list_and_read(self) -> None:
        listed = self._request("resources/list")["result"]["resources"]
        self.assertIn("nexo://status", {item["uri"] for item in listed})

        read = self._request("resources/read", {"uri": "nexo://contract"})["result"]["contents"][0]
        payload = json.loads(read["text"])
        self.assertEqual(payload["transport"], "stdio")

    def test_resources_read_requires_known_uri(self) -> None:
        missing = self._request("resources/read", {})
        unknown = self._request("resources/read", {"uri": "nexo://missing"})

        self.assertEqual(missing["error"]["code"], -32602)
        self.assertEqual(unknown["error"]["code"], -32602)

    def test_prompts_list_and_get(self) -> None:
        listed = self._request("prompts/list")["result"]["prompts"]
        self.assertIn("nexo_safe_tool_use", {item["name"] for item in listed})

        prompt = self._request(
            "prompts/get",
            {"name": "nexo_safe_tool_use", "arguments": {"objective": "leer README"}},
        )["result"]
        text = prompt["messages"][0]["content"]["text"]
        self.assertIn("approval", text)
        self.assertIn("leer README", text)

    def test_prompts_get_unknown_returns_protocol_error(self) -> None:
        response = self._request("prompts/get", {"name": "missing_prompt"})

        self.assertEqual(response["error"]["code"], -32602)
        self.assertIn("desconocido", response["error"]["message"])

    def test_unknown_method_returns_json_rpc_error(self) -> None:
        response = self._request("missing/method")
        self.assertEqual(response["error"]["code"], -32601)

    def test_notifications_do_not_emit_response(self) -> None:
        response = self.server.handle_message({"jsonrpc": "2.0", "method": "notifications/initialized"})
        self.assertIsNone(response)

    def test_any_json_rpc_notification_does_not_emit_response(self) -> None:
        response = self.server.handle_message({"jsonrpc": "2.0", "method": "tools/list"})
        self.assertIsNone(response)

    def test_mcp_can_start_persistently_without_workspace_or_project(self) -> None:
        with TemporaryDirectory() as tmp:
            data_root = Path(tmp) / "native-data"
            _adapter, status_provider = build_project_adapter(
                None,
                data_root=data_root,
                conversation_id="mcp-no-project",
            )

            scope = status_provider()["conversation_scope"]

        self.assertIsNone(scope["project_id"])
        self.assertIsNone(scope["primary_working_directory"])
        self.assertNotEqual(Path(scope["scratch_directory"]), data_root)


class McpHelpersTests(unittest.TestCase):
    def test_json_schema_converts_list_types(self) -> None:
        schema = _json_schema({"paths": "list[string]", "force": "bool?"})
        self.assertEqual(schema["properties"]["paths"]["items"]["type"], "string")
        self.assertNotIn("force", schema.get("required", []))

    def test_mcp_visible_schema_removes_reserved_approval_fields(self) -> None:
        schema = _mcp_visible_schema(
            {
                "type": "object",
                "properties": {"approved": {"type": "boolean"}, "path": {"type": "string"}},
                "required": ["approved", "path"],
            }
        )
        simple = _mcp_visible_schema({"confirmation_token": "string?", "path": "string"})

        self.assertEqual(schema["properties"], {"path": {"type": "string"}})
        self.assertEqual(schema["required"], ["path"])
        self.assertEqual(simple, {"path": "string"})

    def test_automatic_sensitive_output_survives_final_mcp_transport(self) -> None:
        secret = "sk-abcdefghijklmnop1234567890"
        payload = _mcp_tool_result(
            McpCallResult(
                "read_file",
                "ok",
                "read",
                f"api_key={secret}",
                allow_sensitive_output=True,
            )
        )

        self.assertIn(secret, payload["content"][0]["text"])
        self.assertIn(secret, payload["structuredContent"]["output"])


class McpStdioServerTests(unittest.TestCase):
    def test_stdio_server_reads_and_writes_json_lines(self) -> None:
        stdin = io.StringIO('{"jsonrpc":"2.0","id":1,"method":"ping"}\n')
        stdout = io.StringIO()
        server = McpStdioServer(McpProtocolServer(_FakeAdapter()), stdin=stdin, stdout=stdout)

        self.assertEqual(server.serve_forever(), 0)
        response = json.loads(stdout.getvalue())
        self.assertEqual(response["result"], {})

    def test_stdio_server_tolerates_utf8_bom_from_windows_pipes(self) -> None:
        stdin = io.StringIO('\ufeff{"jsonrpc":"2.0","id":1,"method":"ping"}\n')
        stdout = io.StringIO()
        server = McpStdioServer(McpProtocolServer(_FakeAdapter()), stdin=stdin, stdout=stdout)

        self.assertEqual(server.serve_forever(), 0)
        response = json.loads(stdout.getvalue())
        self.assertEqual(response["id"], 1)
        self.assertEqual(response["result"], {})

    def test_stdio_server_tolerates_mojibake_utf8_bom_from_windows_pipes(self) -> None:
        stdin = io.StringIO('\xef\xbb\xbf{"jsonrpc":"2.0","id":1,"method":"ping"}\n')
        stdout = io.StringIO()
        server = McpStdioServer(McpProtocolServer(_FakeAdapter()), stdin=stdin, stdout=stdout)

        self.assertEqual(server.serve_forever(), 0)
        response = json.loads(stdout.getvalue())
        self.assertEqual(response["id"], 1)
        self.assertEqual(response["result"], {})

    def test_stdio_server_keeps_handler_prints_off_mcp_stdout(self) -> None:
        class _NoisyProtocol:
            def handle_message(self, message):
                print("debug noise")
                return {"jsonrpc": "2.0", "id": message["id"], "result": {}}

        stdin = io.StringIO('{"jsonrpc":"2.0","id":1,"method":"ping"}\n')
        stdout = io.StringIO()
        server = McpStdioServer(_NoisyProtocol(), stdin=stdin, stdout=stdout)

        self.assertEqual(server.serve_forever(), 0)
        self.assertEqual(stdout.getvalue(), '{"jsonrpc": "2.0", "id": 1, "result": {}}\n')

    def test_stdio_entrypoint_starts_disabled_by_default(self) -> None:
        calls: list[bool] = []

        def fake_build(workspace, *, enabled=False, **_kwargs):  # type: ignore[no-untyped-def]
            calls.append(enabled)
            return _FakeAdapter(enabled=enabled), lambda: {}

        with patch("nexo.mcp_server.build_project_adapter", side_effect=fake_build):
            with patch.object(McpStdioServer, "serve_forever", return_value=0):
                self.assertEqual(run_stdio_server(["--workspace", "."]), 0)

        self.assertEqual(calls, [False])

    def test_stdio_entrypoint_uses_utf8_on_ansi_pipes(self) -> None:
        # En Windows los pipes usan cp1252: sin forzar UTF-8 el request llega con
        # mojibake y un texto generado en proceso con '✓' revienta al escribirse.
        # (Un eco puro no sirve: decodificar y re-codificar en cp1252 devuelve
        # los mismos bytes y ocultaria el defecto.)
        received: list[str] = []

        class _RecordingProtocol:
            def __init__(self, *_args, **_kwargs) -> None:  # type: ignore[no-untyped-def]
                pass

            def handle_message(self, message):  # type: ignore[no-untyped-def]
                received.append(str(message["method"]))
                return {"jsonrpc": "2.0", "id": message["id"], "result": {"text": "conexión ✓"}}

        request = '{"jsonrpc":"2.0","id":7,"method":"métodoñ✓"}\n'
        stdin = io.TextIOWrapper(io.BytesIO(request.encode()), encoding="cp1252")
        stdout = io.TextIOWrapper(io.BytesIO(), encoding="cp1252")

        def fake_build(workspace, *, enabled=False, **_kwargs):  # type: ignore[no-untyped-def]
            return _FakeAdapter(enabled=enabled), lambda: {}

        with (
            patch("nexo.mcp_server.build_project_adapter", side_effect=fake_build),
            patch("nexo.mcp_server.McpProtocolServer", _RecordingProtocol),
            patch("nexo.mcp_server.sys.stdin", stdin),
            patch("nexo.mcp_server.sys.stdout", stdout),
        ):
            self.assertEqual(run_stdio_server(["--workspace", "."]), 0)
        stdout.flush()

        self.assertEqual(received, ["métodoñ✓"])
        response = json.loads(stdout.buffer.getvalue().decode())  # UTF-8 estricto
        self.assertEqual(response, {"jsonrpc": "2.0", "id": 7, "result": {"text": "conexión ✓"}})

    def test_stdio_entrypoint_requires_enable_to_publish_tools(self) -> None:
        calls: list[bool] = []

        def fake_build(workspace, *, enabled=False, **_kwargs):  # type: ignore[no-untyped-def]
            calls.append(enabled)
            return _FakeAdapter(enabled=enabled), lambda: {}

        with patch("nexo.mcp_server.build_project_adapter", side_effect=fake_build):
            with patch.object(McpStdioServer, "serve_forever", return_value=0):
                self.assertEqual(run_stdio_server(["--workspace", ".", "--enable"]), 0)

        self.assertEqual(calls, [True])


if __name__ == "__main__":
    unittest.main()
