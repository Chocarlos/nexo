# Nexo Core Server: VS Code integration contract

🌐 [Español](README.md) · **English**

This is a **stable API contract**, not a shipped extension. A VS Code extension
consumes the Nexo Core Server (local HTTP on `127.0.0.1`); it does not embed Nexo.

## Stability

Shared local HTTP contract: `nexo.local_http` version `0.2.0`. See
[`docs/contracts/local-http.en.md`](../../docs/contracts/local-http.en.md) and
[`docs/contracts/integrations.en.md`](../../docs/contracts/integrations.en.md).

The endpoints below are considered stable for extension use. Changes are additive
only (new fields or endpoints); the semantics of existing fields do not change
without a version bump in `GET /capabilities` → `contract.version`.

## Security notes

- The bind is `127.0.0.1` only; the extension must not expose it externally.
- No secrets are ever returned: `api_key_env` is stripped, `base_url` is redacted
  and all free text passes through redaction.
- Side-effecting tools through `POST /tools/<tool>/run` need approval and still
  pass the effective risk policy: the endpoint is **not** a permission bypass.
  Ordinary write tools require `approved: true`; `confirm_strict` tools
  (destructive or sensitive) also require a single-use per-action grant: the
  first call answers with an `approval_grant_id` and the second call sends it back
  with the same arguments.
- `POST /workspace/open` is deferred while missions or locks are active.

## Endpoints the extension should use

| Endpoint | Method | Purpose |
|---|---|---|
| `/health` | GET | liveness and readiness badge |
| `/capabilities` | GET | feature discovery (tools, models, lsp, web, risk) |
| `/diagnostics` | GET | problems panel (lsp + tests + validation + patches) |
| `/missions/<id>/timeline` | GET | mission activity view |
| `/missions/<id>/report?format=json` | GET | mission report panel |
| `/tools/<tool>/run` | POST | run a governed tool (writes need approval) |
| `/workspace/open` | POST | switch the active workspace (safe or deferred) |
| `/dashboard/observability` | GET | locks, conflicts and web-audit panel |

## Example payloads

`POST /tools/list_dir/run`
```json
{ "args": { "path": "nexo" }, "approved": false }
```

`POST /tools/apply_patch/run` (write: needs approval)
```json
{ "approved": true, "args": { "pending_patch": { "...": "..." } } }
```
Response when not approved:
```json
{ "executed": false, "requires_approval": true, "risk_class": "FILE_WRITE" }
```

`POST /workspace/open`
```json
{ "path": "/abs/path/to/project" }
```
Deferred response (active mission):
```json
{ "opened": false, "deferred": true, "conflict": true,
  "reason": "hay misiones activas o locks; reapertura diferida" }
```

The JSON schemas the extension can rely on are exported by
`nexo.integrations_contract.vscode_contract()` and covered by tests.
