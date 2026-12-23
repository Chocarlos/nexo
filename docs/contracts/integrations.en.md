# Integration contracts

🌐 [Español](integrations.md) · **English**

This page freezes the pre-beta local contract for VS Code, MCP, approvals, web tools and observability. The programmatic source of truth lives in `nexo.integrations_contract`.

## VS Code

- Version: same as `nexo.local_http` (`0.2.0`, see `nexo.http_contracts.HTTP_CONTRACT_VERSION`).
- Transport: local HTTP on `127.0.0.1`.
- The client does not embed Nexo and must not proxy the server to an external network.
- Primary endpoints: `/health`, `/capabilities`, `/diagnostics`, `/missions/<id>/timeline`, `/missions/<id>/report`, `/tools/<tool>/run`, `/workspace/open`, `/dashboard/observability`.
- Compatible changes: new fields and new endpoints.
- Incompatible changes: renaming existing fields, changing approval semantics or relaxing redaction.

## MCP adapter

- Default state: disabled.
- Current transports: in-process and stdio; it does not open a network listener.
- Safe, persistent stdio entry point with no project by default: `python -m nexo.mcp_server`.
- Publishing MCP tools requires an explicit opt-in: `python -m nexo.mcp_server --enable`.
- `--working-directory <path>` adds a folder without RAG; `--workspace <path>` opens it
  explicitly as a project (for example `python -m nexo.mcp_server --workspace . --enable`).
- Tool discovery returns an empty list when it is disabled.
- Stable result statuses: `ok`, `blocked`, `disabled`, `unknown`, `error`.
- Every tool goes through `AgentToolRegistry` and `risk_policy`.
- Write tools require approval; `approved=true` does not skip policy or safety. Over HTTP, `confirm_strict` tools also require a single-use `approval_grant_id` (see `local-http.en.md`).
- Persistable errors and artifacts are redacted before being exposed; authorized
  local reads deliver the exact ephemeral content.
- Stable MCP resources: `nexo://status`, `nexo://tools`, `nexo://conversation`, `nexo://contract`.
- Stable MCP prompts: `nexo_status`, `nexo_safe_tool_use`.

## Editor MCP clients

- OpenCode, Cursor, VS Code and Antigravity are MCP/editor clients, not model providers.
- Programmatic configuration: `nexo.editor_integrations`.
- Programmatic contract: `nexo.integrations_contract.editor_mcp_contract()`.
- OpenCode uses `mcp.nexo.type = "local"` and an array command.
- VS Code uses `.vscode/mcp.json` with `servers.nexo.type = "stdio"`.
- Cursor uses `.cursor/mcp.json` with `mcpServers.nexo`.
- Antigravity uses the same compatible MCP stdio shape unless its local client requires another path.
- Inference providers remain Ollama, llama.cpp, local OpenAI-compatible servers, native Anthropic and approved compatible cloud providers.

## Approvals

Relevant states:

- `awaiting_approval`: the mission/job is waiting for the operator's approval.
- `awaiting_user_decision`: the mission needs an explicit decision, for example on conflicts.
- `blocked`: it cannot continue without a correction or an external decision.
- `running`: it can advance.

Semantics:

- A normal approval confirms the intent for side effects allowed by the policy.
- A strict approval requires the exact token for sensitive actions.
- Sensitive actions such as delete/move, credential writes, workflows or mutating git commands are not auto-approved in the Ask before and Accept edits modes. Automatic mode can bypass those ordinary approvals; mandatory security and policy controls still apply.
- Low-risk actions in autonomous mode can be auto-approved only if the policy allows it: reading, listing, searching, inventory, tests and previews.

## Web tools

- Default: network off per conversation (`/web off`); on top of that, network under policy, normally `ask` or
  `blocked`.
- Per-conversation permission: `/web off|docs|todo`. `docs` = `docs_fetch` + `package_metadata_lookup`; `todo` adds
  `web_fetch` and `web_search`. It is the approval `NetworkPolicy` requires; without it the tool is not
  advertised to the model and answers `network_access_off`.
- The four tools are `READ_ONLY` and internal (`http_exposed=false`): they do not appear over HTTP or MCP.
- `web_search` uses a configured backend (`web_search_backend`: `none`, `searxng` with `web_search_url`, or `brave`
  with the `BRAVE_SEARCH_API_KEY` key); it never opens the query as a URL. Without a backend it says so.
- Content arrives as clean text (HTML without scripts or hidden text), capped at 8000 characters, and wrapped as
  untrusted content (nonce delimiters, possible-injection flags).
- After web content in a turn, `run_command`, `delete_path`, `move_path` and similar do not run in that turn
  (`NEXO_WEB_TAINT_GUARD`).
- `privacy_strict` blocks everything without exceptions.
- `docs_fetch`, `package_metadata` and arbitrary fetches require a `NetworkPolicy` decision and approval when applicable.
- Executed fetches are recorded in `web_audit.jsonl`.
- Responses are redacted before being persisted or exposed.
- Every executed fetch returns `citations`; `docs_fetch` requires a citable URL.
- Real network is off by default; it is enabled with an injected fetcher, with the conversation's `/web` permission
  or, forced for tests, with `NEXO_ENABLE_REAL_WEB_FETCH=1`. The real fetcher only reaches the public Internet.
- Stable result statuses: `ok`, `blocked`, `needs_approval`, `error`.

## Execution isolation

- Source of truth: `ExecutionIsolation.to_dict()`.
- Providers: `none`, `wsl2`, `container`; `vm` is reserved.
- `is_real=true` requires isolated file system and network.
- `can_execute_untrusted=true` requires an available provider + real isolation.
- WSL2 with bubblewrap and native bubblewrap can also isolate execution when the probe
  verifies working namespaces; without that probe WSL2 only reports status and does not
  run `untrusted_repo`.
- Docker/Podman/container, WSL2 with bubblewrap and native bubblewrap wrap commands for
  untrusted execution once their wrapper is ready.
- Docker/Podman do not pull automatically; the image must exist locally.
- A real container runs with `--network none`, ephemeral HOME/TMP/cache and the
  workspace mounted under `/workspace`.
- If `NEXO_RISK_PROFILE=untrusted_repo` and there is no real provider, the repo's
  tests/scripts are not auto-run.

## GitHub connector

- `CloudGitHubProvider` is disabled by default.
- Remote reads require approval and produce a redacted external `ContextItem`.
- Creating a remote PR creates a draft PR through the API and requires approval,
  a token and an `owner/repo` repo.
- The GitHub connector does not run local git. `git push`, `git commit`, `git merge`
  and equivalents remain shell commands governed by `SafeShellRunner`.

## Dashboard, diagnostics and events

- The HTML dashboard is local, escapes HTML and does not run dangerous actions by itself.
- `/dashboard/data` is the JSON ViewModel for the local UI.
- `/dashboard/observability` summarizes locks, conflicts and the web audit.
- `/dashboard/run-tree` exposes the runtime -> missions -> MissionTodo/checkpoints/observations/events tree, read-only and redacted.
- `/plugins` exposes static local discovery of manifests without running plugin code.
- `/worktrees` exposes read-only local discovery of `git worktree list --porcelain`; it does not create, delete or change branches/worktrees.
- `/diagnostics` returns LSP/tests/validation/patches status when the information exists.
- `/events` uses a simple cursor with `since_id`; consumers must tolerate unknown events.

## Jobs and missions

Main stable states:

- `queued`
- `planning`
- `awaiting_approval`
- `running`
- `validating`
- `repairing`
- `blocked`
- `failed`
- `completed`
- `cancelled`

Artifacts exposed over HTTP are sanitized. `pending_patch`, full file contents, raw LLM responses and long traces are not part of the public contract.
