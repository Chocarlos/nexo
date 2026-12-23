# Editor MCP integrations

🌐 [Español](README.md) · **English**

Nexo exposes editor and agent-client compatibility through a local MCP stdio
server. The safe default starts with tools disabled; editor integrations that
need Nexo tools must pass `--enable` explicitly:

```powershell
python -m nexo.mcp_server --workspace . --enable
```

Requirement: the `nexo-agent` package installed in the interpreter the editor
launches (for example, the `python` of the checkout's `.venv`). Server options:

| Option | Effect |
|---|---|
| `--enable` | Publishes the MCP tools (explicit opt-in). |
| `--workspace <path>` | Opens the folder as a project (inventory, RAG and instructions). |
| `--working-directory <path>` | Adds the folder without opening it as a project. Mutually exclusive with `--workspace`. |
| `--data-root <dir>` | Native Nexo data directory. |
| `--conversation-id <id>` | Persistent MCP conversation (default `mcp-default`). |

This is not a model provider. OpenCode, Cursor, VS Code and Antigravity are MCP
clients that can call governed Nexo tools. Model inference still goes through
the configured model providers: Ollama, llama.cpp, local OpenAI-compatible
servers, native Anthropic, or explicitly approved cloud OpenAI-compatible
providers.

Local HTTP clients can also discover this contract from `GET /capabilities`
under the `mcp` and `editor_mcp` fields.

## OpenCode

OpenCode uses a local MCP server entry. Nexo publishes the command as an array
so paths and arguments do not need shell quoting:

```json
{
  "$schema": "https://opencode.ai/config.json",
  "mcp": {
    "nexo": {
      "type": "local",
      "command": ["python", "-m", "nexo.mcp_server", "--workspace", ".", "--enable"],
      "cwd": ".",
      "enabled": true,
      "timeout": 5000
    }
  },
  "tools": {
    "nexo_*": true
  }
}
```

## VS Code

Workspace config (`.vscode/mcp.json`):

```json
{
  "servers": {
    "nexo": {
      "type": "stdio",
      "command": "python",
      "args": ["-m", "nexo.mcp_server", "--workspace", "${workspaceFolder}", "--enable"],
      "cwd": "${workspaceFolder}"
    }
  }
}
```

## Cursor

Config in `.cursor/mcp.json`:

```json
{
  "mcpServers": {
    "nexo": {
      "command": "python",
      "args": ["-m", "nexo.mcp_server", "--workspace", ".", "--enable"],
      "cwd": "."
    }
  }
}
```

## Antigravity

Antigravity is treated as an MCP-compatible client and uses the same stdio
server shape as Cursor unless its local client config requires a different file
location.

## Security contract

- The MCP server uses stdio and does not open a network listener.
- Publishing tools requires the explicit `--enable` opt-in.
- Tool calls route through `AgentToolRegistry` and `risk_policy`.
- Write tools require explicit approval and approval never bypasses policy.
- Results are redacted before being returned through MCP.
