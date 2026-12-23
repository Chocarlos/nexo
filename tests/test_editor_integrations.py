from __future__ import annotations

from nexo.editor_integrations import (
    all_editor_mcp_configs,
    cursor_mcp_config,
    nexo_mcp_args,
    opencode_mcp_config,
    vscode_mcp_config,
)


def test_nexo_mcp_args_point_to_stdio_server() -> None:
    assert nexo_mcp_args("C:/repo") == [
        "-m",
        "nexo.mcp_server",
        "--workspace",
        "C:/repo",
    ]


def test_opencode_config_uses_local_mcp_command_array() -> None:
    config = opencode_mcp_config("C:/repo", python_command="py")

    server = config.payload["mcp"]["nexo"]
    assert config.editor == "opencode"
    assert config.transport == "stdio"
    assert server["type"] == "local"
    assert server["command"] == ["py", "-m", "nexo.mcp_server", "--workspace", "C:/repo"]
    assert server["cwd"] == "C:/repo"
    assert config.payload["tools"] == {"nexo_*": True}


def test_vscode_config_uses_servers_stdio_shape() -> None:
    config = vscode_mcp_config("${workspaceFolder}")

    server = config.payload["servers"]["nexo"]
    assert config.config_path == ".vscode/mcp.json"
    assert server["type"] == "stdio"
    assert server["command"] == "python"
    assert server["args"] == ["-m", "nexo.mcp_server", "--workspace", "${workspaceFolder}"]


def test_cursor_config_uses_mcp_servers_shape() -> None:
    config = cursor_mcp_config(".")

    server = config.payload["mcpServers"]["nexo"]
    assert config.editor == "cursor"
    assert config.config_path == ".cursor/mcp.json"
    assert server["command"] == "python"
    assert server["args"] == ["-m", "nexo.mcp_server", "--workspace", "."]


def test_all_editor_mcp_configs_cover_supported_clients() -> None:
    configs = all_editor_mcp_configs(".")

    assert {config.editor for config in configs} == {"opencode", "vscode", "cursor", "antigravity"}
    assert all(config.transport == "stdio" for config in configs)
    assert all("nexo.mcp_server" in str(config.payload) for config in configs)
