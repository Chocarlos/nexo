from __future__ import annotations

import json
import os
import sys
import unittest
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from time import monotonic
from unittest.mock import patch

from nexo.mcp_client import (
    McpClient,
    McpClientError,
    McpClientManager,
    McpServerConfig,
    load_mcp_server_configs,
)


class McpClientTests(unittest.TestCase):
    def test_config_disables_servers_by_default_and_rejects_inline_secrets(self) -> None:
        config = McpServerConfig.from_mapping("fixture", {"command": sys.executable})

        self.assertTrue(config.disabled)
        with self.assertRaisesRegex(McpClientError, "solo admite referencias"):
            McpServerConfig.from_mapping("fixture", {"command": "python", "env": {"TOKEN": "secret-value"}})

    def test_config_resolves_environment_and_key_references_without_persisting_values(self) -> None:
        config = McpServerConfig.from_mapping(
            "fixture",
            {
                "command": sys.executable,
                "disabled": False,
                "env": {
                    "MCP_TOKEN": "${F1_TEST_ENV_TOKEN}",
                    "MCP_KEY": {"credentialRef": "mcp.fixture.key"},
                },
            },
        )
        with patch.dict(os.environ, {"F1_TEST_ENV_TOKEN": "env-secret"}, clear=False):
            child_env = config.child_environment(credential_resolver=lambda name: f"stored:{name}")

        self.assertEqual(child_env["MCP_TOKEN"], "env-secret")
        self.assertEqual(child_env["MCP_KEY"], "stored:mcp.fixture.key")
        self.assertNotIn("env-secret", repr(config))

    def test_load_config_limits_servers_and_defaults_disabled(self) -> None:
        with TemporaryDirectory() as tmp:
            config_path = Path(tmp) / ".mcp.json"
            config_path.write_text(
                json.dumps({"mcpServers": {"fixture": {"command": sys.executable}}}),
                encoding="utf-8",
            )

            configs = load_mcp_server_configs(config_path)

        self.assertEqual(tuple(configs), ("fixture",))
        self.assertTrue(configs["fixture"].disabled)

    def test_client_handshake_discovery_call_redaction_and_close(self) -> None:
        fixture = Path(__file__).parent / "fixtures" / "mcp_stdio_server.py"
        config = McpServerConfig.from_mapping(
            "fixture",
            {
                "command": sys.executable,
                "args": ["-u", str(fixture)],
                "disabled": False,
                "timeout_seconds": 3,
            },
        )
        client = McpClient(config)
        process = None

        try:
            tools = client.connect()
            response = client.call_tool(tools[0].name, {"text": "hello"})
            process = client._process
            self.assertIsNotNone(process)
            self.assertEqual(tools[0].name, "echo-message")
            self.assertEqual(response.text.split()[0], "echo:hello")
            self.assertNotIn("sk-testsecret", response.text)
            self.assertEqual(response.structured_content, {"message": "hello", "safe": True})
        finally:
            client.close()

        self.assertIsNotNone(process)
        self.assertIsNotNone(process.poll())

    def test_client_rejects_missing_tools_capability_and_cleans_up_crashed_server(self) -> None:
        fixture = Path(__file__).parent / "fixtures" / "mcp_stdio_server.py"
        for argument, expected_error in (
            ("--no-tools-capability", "no anuncia tools"),
            ("--exit-on-initialize", "cerro stdout"),
        ):
            with self.subTest(argument=argument):
                config = McpServerConfig.from_mapping(
                    "fixture",
                    {
                        "command": sys.executable,
                        "args": ["-u", str(fixture), argument],
                        "disabled": False,
                        "timeout_seconds": 3,
                    },
                )
                client = McpClient(config)
                with self.assertRaisesRegex(McpClientError, expected_error):
                    client.connect()
                process = client._process
                client.close()
                self.assertIsNotNone(process)
                self.assertIsNotNone(process.poll())

    def test_disabled_manager_does_not_spawn_process(self) -> None:
        manager = McpClientManager({"fixture": McpServerConfig.from_mapping("fixture", {"command": sys.executable})})

        self.assertEqual(manager.connect_enabled(), {})
        self.assertEqual(manager.clients, {})

    def test_unread_stdin_is_bounded_by_request_deadline_and_child_is_killed(self) -> None:
        fixture = Path(__file__).parent / "fixtures" / "mcp_stdio_server.py"
        config = McpServerConfig.from_mapping(
            "fixture",
            {
                "command": sys.executable,
                "args": ["-u", str(fixture), "--stall-input"],
                "disabled": False,
                "timeout_seconds": 3,
            },
        )
        client = McpClient(config)
        try:
            client.connect()
            client.config = replace(config, timeout_seconds=0.3)
            started = monotonic()
            with self.assertRaisesRegex(McpClientError, "timeout"):
                client.call_tool("echo-message", {"text": "x" * 192000})
            self.assertLess(monotonic() - started, 2.5)
        finally:
            client.close()
        self.assertIsNotNone(client._process.poll())

    def test_nonfinite_json_response_fails_closed_and_cleans_up_process(self) -> None:
        fixture = Path(__file__).parent / "fixtures" / "mcp_stdio_server.py"
        config = McpServerConfig.from_mapping(
            "fixture",
            {
                "command": sys.executable,
                "args": ["-u", str(fixture), "--nonfinite-response"],
                "disabled": False,
            },
        )
        client = McpClient(config)
        try:
            client.connect()
            with self.assertRaisesRegex(McpClientError, "JSON invalido"):
                client.call_tool("echo-message", {"text": "hello"})
        finally:
            client.close()
        self.assertIsNotNone(client._process.poll())


if __name__ == "__main__":
    unittest.main()
