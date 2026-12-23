# Local HTTP contract

🌐 [Español](local-http.md) · **English**

Contract: `nexo.local_http`
Version: `0.2.0`
Bind: `127.0.0.1` only.

This contract describes Nexo's local API for internal clients, the dashboard and future integrations. The source of truth for the version is `nexo.http_contracts.HTTP_CONTRACT_VERSION` (`0.2.0` today): new fields can be added additively, but changing the meaning of a stable field requires a version bump.

## Principles

- The HTTP server does not listen on external interfaces. `host=""` is rejected
  fail-closed because in `HTTPServer` it is equivalent to a wildcard bind.
- Every data and mutation route requires a token, including an embedded
  `start_server` without an explicit token. Use `Authorization: Bearer <token>`
  or `X-Nexo-Token: <token>`; the token comes from `NEXO_HTTP_TOKEN` or from the
  ephemeral value printed at startup.
- Beta/pilot exception: `GET /console` and the data-less bootstrap of
  `GET /dashboard` can be served without a header, only from loopback, as local
  HTML. That HTML does not embed the bearer; the page asks for the token printed
  by the CLI and keeps it only in page memory to call the real endpoints with
  `Authorization: Bearer <token>`. Data/mutation routes, including
  `/dashboard/data`, stay token-gated. New clients must tolerate even stricter
  flows (one-time token, local pairing or manual token) without changing the
  semantics of the data endpoints.
- No endpoint may expose secrets, full patches or sensitive content without
  redaction.
- Write endpoints do not skip approvals or the risk policy.
- Errors are returned as JSON with the minimal shape `{ "error": "message" }`.
- `GET /health` and `GET /capabilities` expose the contract name and version.

## Stable endpoints

The source of truth in code is `nexo.http_contracts.HTTP_STABLE_ENDPOINTS`.

| Method | Path | Domain |
|---|---|---|
| GET | `/health` | health |
| GET | `/capabilities` | health |
| GET | `/workspace` | workspace |
| GET | `/diagnostics` | diagnostics |
| GET | `/models` | models |
| GET | `/models/status` | models |
| GET | `/models/providers` | models |
| GET | `/models/selection` | models |
| GET | `/security/policy` | security |
| GET | `/license/status` | license |
| GET | `/license/activation` | license |
| GET | `/plugins` | plugins |
| GET | `/skills` | skills |
| GET | `/extras` | extras |
| GET | `/worktrees` | git |
| POST | `/worktrees` | git |
| GET | `/dashboard` | observability |
| GET | `/console` | observability |
| GET | `/dashboard/data` | observability |
| GET | `/dashboard/observability` | observability |
| GET | `/dashboard/run-tree` | observability |
| GET | `/graph-status` | graph |
| GET | `/graph/impact` | graph |
| GET | `/graph/subgraph` | graph |
| GET | `/jobs` | runtime |
| GET | `/missions` | runtime |
| GET | `/approvals` | approvals |
| GET | `/events` | events |
| GET | `/conflicts` | conflicts |
| GET | `/missions/<id>/timeline` | runtime |
| GET | `/missions/<id>/report` | runtime |
| POST | `/jobs` | runtime |
| POST | `/missions` | runtime |
| POST | `/workspace/open` | workspace |
| POST | `/models/switch` | models |
| POST | `/models/selection` | models |
| POST | `/models/benchmark` | models |
| POST | `/models/provider/<alias>/test` | models |
| POST | `/security/policy/check` | security |
| POST | `/license/import` | license |
| POST | `/license/clear` | license |
| POST | `/tools/<tool>/run` | tools |
| POST | `/approvals/<id>/approve` | approvals |
| POST | `/approvals/<id>/reject` | approvals |
| POST | `/missions/<id>/cancel` | runtime |
| POST | `/missions/<id>/resume` | runtime |
| POST | `/missions/<id>/decision` | runtime |
| POST | `/conflicts/<id>/resolve` | conflicts |
| GET | `/context/capabilities` | context |
| GET | `/context/items` | context |
| POST | `/context/items` | context |
| POST | `/context/items/<id>/delete` | context |
| GET | `/conversation` | conversation |
| POST | `/conversation/permission` | conversation |
| POST | `/conversation/working-directories` | conversation |
| POST | `/conversation/project` | conversation |
| POST | `/searches/<id>/cancel` | tools |

## Internal and auxiliary endpoints

The source of truth in code is `nexo.http_contracts.HTTP_INTERNAL_ENDPOINTS`.
They stay token-gated and must not be removed without a migration, but they are
not the primary surface for new clients.

| Method | Path | Domain |
|---|---|---|
| GET | `/status` | runtime |
| GET | `/metrics` | observability |
| GET | `/dream/status` | observability |
| GET | `/dream-status` | observability |
| GET | `/web/audit` | tools |
| GET | `/web-audit` | tools |
| GET | `/conflicts/<id>` | conflicts |
| GET | `/missions/<id>` | runtime |
| GET | `/missions/<id>/events` | runtime |
| GET | `/missions/<id>/artifacts` | runtime |
| GET | `/missions/<id>/validation` | runtime |
| GET | `/missions/<id>/conflicts` | runtime |
| GET | `/missions/<id>/diff` | runtime |
| GET | `/missions/<id>/checkpoints` | runtime |
| GET | `/missions/<id>/checkpoints/<chk>/preview` | runtime |
| GET | `/reports/<job>/<file>` | observability |
| POST | `/tick` | runtime |

`/jobs/<id>/...` is an alias of `/missions/<id>/...`. `GET /tick` runs no mutations and answers 405. `POST /tick` runs the tick outside the HTTP thread: it answers 200 + snapshot if it finishes in ~2 s or 202 + `{"status": "tick_en_curso", "runtime": <status>}` if it is still running (concurrent ticks are merged). Any route whose handler needs the runtime lock while another thread holds it answers 503 with `Retry-After: 2` and `{"error": "runtime ocupado: ..."}` instead of blocking the API. Exception: `POST /missions/<id>/cancel` does not answer 503; if it does not get the lock within the bounded wait it records a cancellation request and answers 202 `{"job_id": "...", "status": "cancelling"}` (without mutating the job store from the HTTP thread). If the job is the active one, the cooperative cancellation of the LLM step is triggered; the tick thread applies the request (conflicts, locks, events) when the step finishes or aborts, or at the start of the next `run_next` if the job was queued. Known limit: without the tick daemon (`nexo run` without `--daemon`), if the lock was held by another operation (for example an engine turn) and the job was not the active one, the request stays pending until the next `POST /tick` or `run_next`; meanwhile `/missions/<id>` keeps showing the previous state. Repeating `POST /missions/<id>/cancel` with the lock free applies it synchronously (200). It is not applied when the outermost lock is released because that would run the cancellation finalization (conflicts, locks, worktree cleanup, events) as a side effect of any `@synchronized` method, in the thread of an unrelated turn. With the lock free it stays synchronous: 200 + cancelled job. A terminal or nonexistent job keeps 400/404 in both cases; clients must treat 202 as "cancellation accepted" and query `/missions/<id>`.

## Protected shapes

`/health`:

```json
{
  "status": "ok",
  "runtime_ready": true,
  "workspace_open": true,
  "version": "0.2.0",
  "contract": {"name": "nexo.local_http", "version": "0.2.0"},
  "timestamp": "2026-06-16T23:57:20Z"
}
```

`/capabilities`:

```json
{
  "contract": {
    "name": "nexo.local_http",
    "version": "0.2.0",
    "stable_endpoints": []
  },
  "model_routing_policy": {},
  "web_tools": {},
  "mcp": {
    "transports": ["in-process", "stdio"],
    "stdio_entrypoint": {"command": "python", "args": ["-m", "nexo.mcp_server"]},
    "tools_opt_in_args": ["--enable"]
  },
  "editor_mcp": {
    "transport": "stdio",
    "server_name": "nexo",
    "provider_boundary": {
      "opencode_is_model_provider": false,
      "cursor_is_model_provider": false
    },
    "editors": []
  }
}
```

`/models`:

```json
{
  "models": {},
  "selection": {},
  "egress_policy": {
    "local_only_now": true,
    "cloud_fallback_allowed": false,
    "cloud_requires_approval": false
  }
}
```

Each profile under `models` distinguishes:

- `configuration_ready`: the profile is enabled and has the minimum fields.
- `runtime_ready`: historical compatibility; in `/models` it represents
  configuration readiness, not a live call to the provider.
- `runtime_health_checked`: `false` in `/models`; use `/models/providers` for the
  provider's live health.
- `runtime_health_error`: redacted error when a payload with live health includes
  it.

`/models/status`:

```json
{
  "selection": {
    "mode": "manual",
    "default_backend": "local_cpp",
    "allow_runtime_switching": true
  },
  "active": {
    "alias": "local_cpp",
    "provider": "llamacpp",
    "model": "qwen.gguf"
  },
  "providers": []
}
```

`/license/status`:

```json
{
  "edition": "free",
  "effective_edition": "free",
  "status": "free",
  "source": "default_free",
  "license_type": "free",
  "local_first": true,
  "degraded_to_free": false,
  "enforcement": {"mode": "enforced", "env": "NEXO_LICENSE_ENFORCEMENT"},
  "verification": {},
  "entitlements": {
    "edition": "free",
    "features": {
      "cli": true,
      "local_http": true,
      "local_app_basic": true,
      "local_app_full": false,
      "commercial_use": false
    },
    "limits": {
      "max_active_repositories": 1,
      "max_parallel_missions": 1
    }
  },
  "messages": []
}
```

`/license/activation`:

```json
{
  "schema": "nexo.activation_request",
  "version": "1.0",
  "license_schema": "nexo.license",
  "license_version": "1.0",
  "installation_id_sha256": "64-char-hex",
  "binding_field": "installation_id_sha256"
}
```

`POST /license/import` receives `{ "license": "<signed license json>" }` or
`{ "license": { ... } }`. The license is verified locally with Ed25519 with the
packaged public keys (this candidate includes the official `prod-2026-10-26` and starts in
`enforced`; `NEXO_LICENSE_ENFORCEMENT=0` enables `advisory`) or the ones configured through the environment; it makes no network calls,
does not talk to checkout/billing and unlocks nothing if the signature does not
validate. Without a valid license, Nexo runs in Free. The runtime must only
receive public keys; private signing keys belong to the commercial/offline layer
and must not live in `nexo/`, runtime environment variables, distributed builds
or the repo.

`POST /license/clear` receives `{ "confirmation_token": "CONFIRM-CLEAR-LICENSE" }`
and only deletes the local license file. The token prevents an accidental cleanup
from a local UI.

`/graph-status`:

```json
{
  "graph_contract_name": "nexo.graph",
  "graph_contract_version": "0.1.0",
  "available": true,
  "ready": true,
  "backend": "DictGraphBackend",
  "node_count": 120,
  "edge_count": 240,
  "edges_by_kind": {"imports": 90},
  "truncated": false,
  "build_aborted": false,
  "building": false,
  "fallback": "BFS/risk_policy/retrieval_default"
}
```

`/graph/impact?paths=nexo/patcher.py` returns a bounded `impact` object with
paths, dependent ids, tests, risk level and recommendation. The graph surface uses
the `nexo.graph` contract version `0.1.0` and must not include source file
content. `nexo.graph` follows the same versioning policy as `nexo.local_http`: a
semantic version, additive new fields and a version bump when the meaning of a
stable field changes.

`/graph/subgraph?root=nexo/patcher.py&max_nodes=20` returns bounded `nodes` and
`edges` metadata. `max_nodes` is capped by the graph export cap.

`/dashboard/run-tree` returns a local hierarchical runtime tree: runtime ->
missions -> MissionTodo/checkpoints/observations/events. It is derived from
persisted jobs, working memory and execution traces, is read-only and redacts
sensitive fields before exposing them. `/dashboard/data` includes the same shape
under `run_tree` for UI clients.

`/plugins` returns the static catalog of local plugins. It reads the literal
`MANIFEST` data of `nexo_plugins/*.py` and the `NEXO_COMMAND_PLUGINS` specs
without importing the modules. Each entry exposes status (`discovered_disabled`,
`load_enabled`, `invalid`, `quarantined_by_allowlist`), commands, digest and
trust boundary metadata.

`GET /skills` returns the static catalog of Nexo's declarative Skills. It reads
`manifest.json` and `SKILL.md` without importing or running external code. Each
entry exposes the Skill id/version, declared tools, allowed modes, digest, source
and trust boundary. Tool execution stays governed by the tool registry, the risk
policy, approvals, redaction and the evidence ledger.

`GET /extras` returns the local integrity state of the optional bundles. Neither
discovery nor installation imports or runs their contents; any adapter use stays
behind the existing allowlist, approvals and evidence contracts.

`GET /worktrees` returns a local, read-only snapshot of
`git worktree list --porcelain`. The payload uses the `nexo.git_worktrees`
schema, includes `worktrees[]` entries with a redacted `path`, `head`, `branch`,
`detached`, `bare` and `current`, plus a compact `summary`. It does not create,
remove, check out or mutate worktrees.

`POST /worktrees` prepares or executes governed mutations of managed worktrees
with a **two-step per-action grant**. Step 1: the client sends the action
(`{"action":"create","branch":"feature/x","name":"feature-x","base_ref":"HEAD"}` or
`{"action":"remove","target":"feature-x"}`) without a grant; the server recomputes
the plan (under `<repo>.worktrees/`, never `--force`) and answers `428` with the
`nexo.git_worktree_mutation` schema, `approval_method:"per_action_grant"`, an
unguessable single-use `approval_grant_id`, `grant_expires_at` and the redacted
plan. Step 2: the client sends the same action again plus `approval_grant_id`; the
server redeems the grant against the exact recomputed plan (it fails if it was
already consumed, expired or belongs to another action) and only then executes
through `SafeShellRunner`, returning redacted stdout/stderr and the exit code.

**Security model of the HTTP strict gate (per-action grant).**
`POST /worktrees` and `POST /tools/<name>/run` no longer accept a shared constant
`confirmation_token`. Each destructive `confirm_strict` action requires a grant
that is **unguessable** (`secrets.token_urlsafe`), **single-use** (consumed on
redemption), **TTL-bound** (~5 min) and **bound to the exact digest of the
action** (kind + argv / tool + args): a grant issued for `remove feature-x` cannot
run `remove feature-y` or be replayed. The grant store is per server and in memory
(a restart invalidates pending confirmations, which fails closed). It is
intentionally asymmetric with the CLI two-step flow (`/worktrees remove` and
`/mission cleanup` return a pending action a person confirms). The full trust
boundary is: loopback bind (`127.0.0.1`) + per-session Bearer/`X-Nexo-Token`
authentication enforced before dispatch (unauthenticated -> `401`) + the
per-action grant. The web Console performs both steps transparently and uses the
typed `git worktree` text only as client-side human-presence friction (it is
never sent as the approval).

`POST /jobs` and `POST /missions` accept optional `worktree_name` or
`worktree: {"name": "..."}`. The value is validated as a managed worktree name,
persisted as `artifacts.worktree.name` and later resolved under
`<repo>.worktrees/` by the runtime executor. Missing or unmanaged roots fail
closed during execution. When a worktree-backed job closes as `completed`,
`failed` or `cancelled`, the runtime attaches `artifacts.worktree_cleanup` as a
redacted pending-confirmation view model (`SHELL_GIT_WRITE`, `confirm_strict`,
token `git worktree`, no `--force`). `/dashboard/data` includes the redacted
`worktree`, `worktree_cleanup` and `checkpoints` fields per mission; `/dashboard`
and `/console` show them. `/console` can create a worktree with `POST /worktrees`
before submitting a mission and run the cleanup through the same governed
endpoint with the two-step grant flow.

`/jobs`, `/missions` and mission detail responses must not expose the raw
`pending_patch` (it is replaced by `{"redacted": true}`). Execution traces are
truncated in list responses. `/dashboard/data` includes `code_graph` with the same
sanitized shape as `/graph-status`.

## Limits

- POST body: 64 KB maximum. A larger body is rejected with `400`.
- `/context/capabilities.max_text_chars` stays below the body limit so JSON
  clients do not announce impossible uploads.
- Text fields such as `kind`, `objective` and `query` are truncated to 2048
  characters.
- Report downloads are limited to known report files inside the mission report
  folder.
- `base_url` fields are redacted before being exposed.
- Rate limit: 200 requests per second, counted before authentication.

## Error responses

- Invalid JSON: `400 {"error": "JSON invalido"}`.
- `Host` header that is not localhost/loopback (DNS rebinding defense):
  `400 {"error": "Host debe ser localhost/loopback"}`.
- Missing or wrong token: `401`.
- Nonexistent job, mission or conflict: `404 {"error": "... no encontrado"}`.
- Unsupported route: `404 {"error": "not_found"}`.
- Unsupported method (`HEAD`, `PUT`, `PATCH`, `DELETE`, `OPTIONS`, `GET /tick`): `405`.
- POST without `Content-Type: application/json`: `415`.
- Per-action grant required (`POST /worktrees`, strict tools): `428`.
- Too many requests: `429 {"error": "rate limit"}`.
- Runtime busy in another thread: `503` with `Retry-After: 2`.
- Risk or approval denial: the response stays JSON and states whether approval is
  needed when applicable.

## Compatibility

Clients must detect capabilities through `/capabilities` and tolerate additive
fields. They must not depend on private artifacts, raw traces or unlisted report
file names.
