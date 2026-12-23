# MCP vs HTTP contract: isolated processes

🌐 [Español](mcp-http-contract.md) · **English**

Status: **decided and in force**. Validated by `tests/test_mcp_http_coexistence.py`.

## Decision

To consume external servers from Nexo, see the [MCP stdio client](mcp-client.en.md).
This page describes Nexo's server and its coexistence with HTTP.

Nexo exposes two surfaces over the same persistent conversation state:

- **HTTP API** (`nexo/http_server.py` + `nexo/app_factory.py`): a local daemon
  that builds **its own** engine/runtime and creates/advances missions (jobs).
- **MCP server** (`nexo/mcp_server.py`, `build_project_adapter`): a stdio process
  that builds **another** independent engine and exposes tools, conversation
  state and progress. It can start without a project, with
  `--working-directory`, or open a project explicitly with `--workspace`.

**Option B** is adopted: **independent instances** with an **explicit
coordination contract** through files, instead of a shared engine/registry. No
shared engine is built: two engines over the same in-memory object would couple
runtimes, locks and jobs, exactly the "divergent states" risk the audit points
out.

## What is shared and what is not

When HTTP/CLI and MCP use the same `--data-root` and `--conversation-id`, they
share that conversation's native folder: scope, job store, events, memory,
configuration, cursors and locks. They do **not** share in-memory state: each
process has its own engine and runtime. One-shot cloud grants are not persisted
and do not cross processes. If the conversation identifiers differ, the isolation
is intentional and MCP approvals are not shared either.

## Cross-process safety primitives (already in place)

Safe coexistence does not depend on a single global mutex, but on per-resource
primitives, all **fail-closed**:

1. **`WorkspaceLockManager`** (`nexo/workspace_locks.py`): cross-process lock per
   target over `workspace_locks.json`, with an OS guard on the `.lock` sidecar
   (`msvcrt.locking` on Windows / `fcntl.flock` on POSIX), *fencing tokens*
   (`lock_token` + `generation`) and *lease*/expiry. If no OS guard is available,
   **mutating** operations raise `WorkspaceLockStateError` (they do not degrade
   silently). `validate_write_access` requires a valid *fence* of the job itself:
   a foreign engine (another `job_id`) is rejected.
2. **`JobStore._claim_guard`** (`nexo/runtime/storage.py`):
   `os.open(O_CREAT|O_EXCL)` on `.runtime_claim.lock` with PID + heartbeat and
   reclaiming of stale locks; it serializes the runtime-lock critical section
   across processes.
3. **Atomic writes** (`nexo/storage.py` `atomic_write_json/_text`): temp file +
   `os.fsync` + `os.replace` + fsync of the parent folder. It guarantees a reader
   never sees a half-written file even if HTTP and MCP write at the same time
   (coherent last-writer-wins, no *torn writes*). Job snapshots are redacted at
   rest.

## Documented limits (honest)

- **The MCP model cannot auto-approve sensitive actions.** A gated tool returns
  `approval_required`; the human host lists, approves or denies the request
  outside the model's channel. The approval is temporary, single-use and bound to
  the exact digest of the tool and its arguments. The client retries through the
  host adapter, never by sending fields reserved by `tools/call`. To use
  `/mcp approve` from the CLI, both processes must point to the same `data-root`
  and `conversation-id` (for example, `cli-default`). The MCP server stays
  disabled by default (`--enable`).
- **No project does not mean no isolation.** The technical cwd is the
  conversation's private scratch; `--working-directory` adds an active folder
  without RAG and `--workspace` is the only way to open it as a project from this
  entry point.
- **HTTP serializes requests.** Single-threaded `HTTPServer` + a global handler
  lock (a deliberate decision; switching to `ThreadingHTTPServer` would require
  per-resource locks).
- **There is no single global workspace mutex.** Coordination is per resource
  (lock per target + claim guard per runtime section). It is sufficient and
  intentional.
- **No coordinated concurrent writes to the same job from two engines at once**:
  the last `save` wins atomically (the file is always valid); the logical
  exclusion of writes over the same *code target* comes from the
  `WorkspaceLockManager`, not the job store.

## Validation

`tests/test_mcp_http_coexistence.py`:
- two independent `JobStore`s over the same `jobs/` see the same state without
  corruption;
- concurrent writes to the same job from two stores leave the file as valid JSON;
- the `WorkspaceLockManager` prevents a second engine from stepping on an already
  locked target (`conflict_pending`) and `validate_write_access` rejects the
  engine without a valid *fence*.

`tests/test_workspace_locks_hardening.py` and `tests/test_job_store.py` cover the
fail-closed behavior of the underlying primitives.
