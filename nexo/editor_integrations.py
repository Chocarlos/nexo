from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class EditorMcpConfig:
    editor: str
    config_path: str
    transport: str
    payload: dict[str, object]

    def to_dict(self) -> dict[str, object]:
        return {
            "editor": self.editor,
            "config_path": self.config_path,
            "transport": self.transport,
            "payload": self.payload,
        }


def nexo_mcp_args(workspace: str | Path = ".") -> list[str]:
    return ["-m", "nexo.mcp_server", "--workspace", str(workspace)]


def opencode_mcp_config(
    workspace: str | Path = ".",
    *,
    server_name: str = "nexo",
    python_command: str = "python",
) -> EditorMcpConfig:
    return EditorMcpConfig(
        editor="opencode",
        config_path="opencode.json",
        transport="stdio",
        payload={
            "$schema": "https://opencode.ai/config.json",
            "mcp": {
                server_name: {
                    "type": "local",
                    "command": [python_command, *nexo_mcp_args(workspace)],
                    "cwd": str(workspace),
                    "enabled": True,
                    "timeout": 5000,
                }
            },
            "tools": {f"{server_name}_*": True},
        },
    )


def vscode_mcp_config(
    workspace: str | Path = "${workspaceFolder}",
    *,
    server_name: str = "nexo",
    python_command: str = "python",
) -> EditorMcpConfig:
    return EditorMcpConfig(
        editor="vscode",
        config_path=".vscode/mcp.json",
        transport="stdio",
        payload={
            "servers": {
                server_name: {
                    "type": "stdio",
                    "command": python_command,
                    "args": nexo_mcp_args(workspace),
                    "cwd": str(workspace),
                }
            }
        },
    )


def cursor_mcp_config(
    workspace: str | Path = ".",
    *,
    server_name: str = "nexo",
    python_command: str = "python",
) -> EditorMcpConfig:
    return EditorMcpConfig(
        editor="cursor",
        config_path=".cursor/mcp.json",
        transport="stdio",
        payload={
            "mcpServers": {
                server_name: {
                    "command": python_command,
                    "args": nexo_mcp_args(workspace),
                    "cwd": str(workspace),
                }
            }
        },
    )


def antigravity_mcp_config(
    workspace: str | Path = ".",
    *,
    server_name: str = "nexo",
    python_command: str = "python",
) -> EditorMcpConfig:
    config = cursor_mcp_config(workspace, server_name=server_name, python_command=python_command)
    return EditorMcpConfig(
        editor="antigravity",
        config_path="mcp.json",
        transport=config.transport,
        payload=config.payload,
    )


def all_editor_mcp_configs(
    workspace: str | Path = ".",
    *,
    server_name: str = "nexo",
    python_command: str = "python",
) -> tuple[EditorMcpConfig, ...]:
    return (
        opencode_mcp_config(workspace, server_name=server_name, python_command=python_command),
        vscode_mcp_config(workspace, server_name=server_name, python_command=python_command),
        cursor_mcp_config(workspace, server_name=server_name, python_command=python_command),
        antigravity_mcp_config(workspace, server_name=server_name, python_command=python_command),
    )
