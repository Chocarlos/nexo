# MCP stdio client

🌐 [Español](mcp-client.md) · **English**

The `nexo.mcp_client` module provides stdio JSON-RPC transport for user-configured local MCP
servers. The client negotiates protocol version `2025-06-18`, discovers tools with `tools/list`
(including pagination), and bounds message size and request timeouts.

## Configuration

Save configuration in `.mcp.json` in the project directory:

```json
{
  "mcpServers": {
    "workspace-tools": {
      "command": "python",
      "args": ["-u", "tools/mcp_server.py"],
      "disabled": true,
      "timeout_seconds": 10,
      "max_message_bytes": 1048576,
      "env": {
        "SERVICE_TOKEN": "${WORKSPACE_MCP_TOKEN}",
        "API_KEY": {"credentialRef": "mcp.workspace-tools.api-key"}
      }
    }
  }
}
```

Servers are disabled when `disabled` is omitted; starting one requires explicitly setting
`"disabled": false`. Plain-text secrets are not accepted. Environment variables can only be
referenced as `${VARIABLE}`, and saved credentials as `{"credentialRef":"name"}`. Values are
resolved when the process starts and are not stored in the configuration.

For a user configuration file, set `NEXO_MCP_CONFIG` to its path before starting Nexo. Relative
server argument paths resolve from the configuration file's directory. Opening a project or
listing its configuration never starts a server.

## Using the client in Nexo

In Desktop, open **Library > MCP > External servers for Nexo**. Reading the list
starts no processes. Review the command and configuration SHA-256, then choose
**Connect** and type the confirmation. The process runs with your user permissions.
If its configuration changes before connecting, Nexo refuses the request and asks
you to refresh the Library. Credential references resolve at connection time; the
hash identifies configuration and establishes neither authorship nor isolation.

Nexo saves a fingerprint of the descriptor set discovered on first connection.
It includes input and output schemas and the server's annotations. Before
dispatching a tool, Nexo fetches the descriptors again and compares the
fingerprint. If it changes, disconnect and reconnect to obtain the pending
fingerprint. Review the descriptors with `/mcp review-descriptors <server> [page]`
and confirm with `/mcp approve-descriptors
<server> <fingerprint>`. This updates the project's fingerprint. Each call still
requires approval in the Inbox. The fingerprint verifies the descriptor the
server publishes.

**Library > Hooks** shows the status, SHA-256, phase, authorization, and last
result from the project registry. Use `/hooks` to register, approve, or revoke
hooks. A pre-hook with a `block` policy can prevent MCP dispatch.

Once connected, select a tool and enter a JSON object. Arguments are stored in the
conversation. Review the request in the **Inbox**: approval executes the payload
held in memory by its owning conversation exactly once; rejection executes no tool.
The Inbox shows its output and the conversation receives a tool result. A grant
cannot authorize another payload, cross conversations, or survive disconnection.
After restarting, repeat the call: a pending file without its in-memory payload
cannot authorize execution. **Disconnect** closes the process and revokes requests.
Up to 64 simultaneous connections are supported; the Library displays up to 60
tools per server and `/tools` provides the full catalog.

With an enabled server in the file, the host explicitly starts the connection:

```text
/mcp servers
/mcp connect workspace-tools
/tools
/mcp call mcp_workspace_tools_echo_message {"text":"hello"}
/mcp approvals
/mcp approve <approval_id>
/mcp disconnect workspace-tools
```

`/tools` identifies connected tools as external. Use the published registry name: unsupported
characters in the original name are normalized. `/mcp call` requests approval and does not yet
invoke the server. `/mcp approvals` displays the name and redacted arguments; `/mcp approve`
executes the original payload once. `/mcp deny <approval_id>` discards it. `/mcp disconnect`
without a name closes all connections and revokes their pending calls.

Native definitions retain the server's normalized JSON Schema. Advertising a tool does not
authorize execution: its risk remains conservative and a host grant is required. Read-only
modes and active Skill restrictions are also checked before requesting and consuming the grant.

`command` and `args` are passed as separate arguments with `shell=False`; they are never interpreted
as a shell command line. The process receives separate stdin, stdout, and stderr pipes, a filtered
environment, and a process group that is terminated during cleanup. Do not write logs or anything
other than JSON-RPC messages to the server's stdout; use stderr for diagnostics.

The file supports up to 64 servers; each server supports up to 128 arguments, 64 environment
variables, a timeout from 0.1 to 300 seconds, and messages from 1 KiB to 4 MiB. Only basic runtime
variables (such as `PATH` and `SYSTEMROOT`) are inherited; other values must be declared by reference.

## Registry and approvals

`McpClientManager` owns the processes and must be closed when they are no longer needed. The
`McpExternalToolRegistry` layer adds discovered tools to a local `AgentToolRegistry`. If a server
descriptor fails schema validation, no partial registration from that server is retained.

External tools are treated as high risk by default: they require host approval, are never
auto-approved, and are not exposed over HTTP. `execute()` only creates a request in
`McpApprovalBroker`; the remote call happens in `execute_approved()` after the host approves a grant
bound to the exact tool name and arguments. A grant can be used once. Arguments and schemas are
validated before the call, reserved approval fields are rejected, and response text and structured
content are redacted.

The deadline covers writing and waiting for a response. A timeout or invalid JSON-RPC terminates
the process; its grant is never reused or automatically retried. If a call had already started,
check its external effect before requesting another. The registry releases processes on
disconnect, when its owner is released, and on interpreter shutdown.

The engine factory automatically composes the production registry; starting processes still
requires `/mcp connect`. Pending payloads remain in memory, while the broker persists metadata
without raw arguments in `mcp_client_approvals`. After restart, repeat the call to create a new
request; previous operations are never silently replayed.

## Integrator lifecycle

```python
from pathlib import Path

from nexo.mcp_client import McpClientManager
from nexo.mcp_external_registry import McpExternalToolRegistry

manager = McpClientManager.from_file(Path(".mcp.json"))
registry = McpExternalToolRegistry(agent_tool_registry, broker=approval_broker)
try:
    registry.connect_and_register(manager)
    # Use registry as the registry facade for the turn's scope.
finally:
    manager.close()
```

Servers start only when `connect_and_register()` is called. Per-server errors are stored in
`manager.errors`; a disabled server never creates a process.
