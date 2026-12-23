"""Stable, testable contracts for external integrations (VS Code, MCP).

These are real contracts the codebase guarantees, not stubs: the schema
shape here is asserted by tests so an integration can depend on it.
"""

from __future__ import annotations

from nexo.editor_integrations import all_editor_mcp_configs, nexo_mcp_args
from nexo.http_contracts import HTTP_CONTRACT_NAME, HTTP_CONTRACT_VERSION

VSCODE_STABLE_ENDPOINTS: tuple[dict[str, str], ...] = (
    {"method": "GET", "path": "/health", "purpose": "liveness"},
    {"method": "GET", "path": "/capabilities", "purpose": "feature discovery"},
    {"method": "GET", "path": "/diagnostics", "purpose": "problems panel"},
    {"method": "GET", "path": "/missions/<id>/timeline", "purpose": "mission timeline"},
    {"method": "GET", "path": "/missions/<id>/report", "purpose": "mission report"},
    {"method": "POST", "path": "/tools/<tool>/run", "purpose": "governed tool run"},
    {"method": "POST", "path": "/workspace/open", "purpose": "switch workspace"},
    {"method": "GET", "path": "/dashboard/observability", "purpose": "locks/conflicts"},
)


def vscode_contract() -> dict[str, object]:
    return {
        "version": HTTP_CONTRACT_VERSION,
        "transport": "http",
        "bind": "127.0.0.1",
        "http_contract": HTTP_CONTRACT_NAME,
        "stable_endpoints": [dict(e) for e in VSCODE_STABLE_ENDPOINTS],
        "security": {
            "secrets_redacted": True,
            "tools_run_requires_approval_for_writes": True,
            "tools_run_is_not_a_bypass": True,
            "workspace_open_defers_on_active_work": True,
            "local_only": True,
        },
        "example_payloads": {
            "tools_run_read": {"args": {"path": "nexo"}, "approved": False},
            "tools_run_write": {"approved": True, "args": {}},
            "workspace_open": {"path": "/abs/path"},
        },
    }


def mcp_contract() -> dict[str, object]:
    return {
        "version": HTTP_CONTRACT_VERSION,
        "enabled_by_default": False,
        "transport": "in-process",
        "transports": ["in-process", "stdio"],
        "stdio_entrypoint": {
            "command": "python",
            "args": ["-m", "nexo.mcp_server"],
        },
        "conversation_args": ["--conversation-id", "--data-root", "--working-directory", "--workspace"],
        "opens_network_listener": False,
        "routes_through": "AgentToolRegistry + risk_policy",
        "write_tools_require_approval": True,
        "server": {
            "name": "nexo",
            "protocol": "jsonrpc-2.0",
            "mcp_protocol_version": "2025-06-18",
        },
        "resources": ["nexo://status", "nexo://tools", "nexo://conversation", "nexo://contract"],
        "prompts": ["nexo_status", "nexo_safe_tool_use"],
        "result_statuses": ["ok", "blocked", "approval_required", "disabled", "unknown", "error"],
    }


def editor_mcp_contract() -> dict[str, object]:
    configs = all_editor_mcp_configs(".")
    return {
        "version": HTTP_CONTRACT_VERSION,
        "transport": "stdio",
        "server_name": "nexo",
        "entrypoint": {
            "command": "python",
            "args": nexo_mcp_args("."),
        },
        "provider_boundary": {
            "opencode_is_model_provider": False,
            "cursor_is_model_provider": False,
            "model_providers_remain": [
                "ollama",
                "llamacpp",
                "openai_compatible_local",
                "lmstudio",
                "jan",
                "openai",
                "openai_compatible",
                "openai_compatible_cloud",
            ],
        },
        "editors": [config.to_dict() for config in configs],
        "security": {
            "local_first": True,
            "opens_network_listener": False,
            "write_tools_require_approval": True,
            "routes_through_risk_policy": True,
        },
    }
