# Local contract: conversation catalog v2

🌐 [Español](conversation-catalog.md) · **English**

This contract defines the domain and the auxiliary persistence consumed by the
Desktop bridge. It does not replace `action_contracts.py`, `action_bridge.py`,
`JobStatus` or the session memory.

## Construction

```python
scope_store = ConversationScopeStore(data_root)
catalog = ConversationCatalog(
    scope_store,
    title_generator=local_title_generator,  # optional; must declare local_only=True
    cleanup_hooks=(attachment_cleanup,),    # optional; local, idempotent hooks
)
```

`ConversationScopeStore` keeps its v1 API. The layout is still
`<data_root>/conversations/<conversation_id>/`; `scope.json`, `scratch/`,
`runtime/`, history and attachments stay together. The sidebar overlay is saved
atomically in `<data_root>/conversation_catalog.json`. That overlay does not
duplicate the title, project, permissions, effort, model or timestamps: it
derives them from the scope to keep a single source of truth.

## `ConversationScope` v2

Previous fields kept: `conversation_id`, `scratch_directory`, `project_id`,
primary/additional folders, `permission_mode`, acceptance of the automatic
warning, active searches and `interrupted_job_id`.

New fields:

- `title: str`, 1..80 characters; placeholder `Nueva conversacion`.
- `created_at`, `updated_at`: ISO-8601 UTC with microseconds and a `Z` suffix.
- `archived_at: str | None`.
- `reasoning_effort: nexo.contracts.ReasoningEffort`; exact values
  `none|low|medium|high|xhigh`, default `medium`.
- `model_target_id: str`; `auto` or `<provider>:<model>`. The provider must exist
  in `nexo.models.ALLOWED_PROVIDERS` and cannot be `none`. The model accepts
  tags/namespaces without spaces, control characters, URLs or backslashes.
- `schema_version == 2`.

`with_reasoning_effort()` and `with_model_target()` return immutable scopes. Real
transitions update `updated_at` strictly monotonically; a no-op does not change
the timestamp. The v1 constructor's positional arguments keep their order; the v2
fields were added at the end. Accepting the automatic warning requires an exact
`bool` and the domain does not allow building `automatic` without a valid prior
acceptance. The previous public methods remain valid.

When reading v1, the store keeps every existing field and adds the v2 defaults.
Since v1 had no timestamps, `created_at == updated_at` is derived from the UTC
`mtime` of `scope.json` before the replace. The rewrite uses the existing private
atomic mechanism and the second load is idempotent. v0 keeps its previous safe
migration and ends directly in v2. Future versions, an incompatible schema and
invalid effort/model/timestamps fail closed. `schema` and `schema_version`
require exact JSON types (`str` and non-boolean `int`); strings, floats or
booleans are not converted into valid versions.

## `ConversationSummary`

Frozen contract for the bridge and the Desktop renderer:

```text
conversation_id, title, project_id, primary_working_directory,
permission_mode, reasoning_effort, model_target_id,
runtime_status, queued_position,
created_at, updated_at, archived_at
```

`runtime_status` only uses `idle|queued|running|awaiting_approval|failed|interrupted`.
`queued_position` is optional and can only appear with `queued`. `to_dict()`
converts enums and the primary path to JSON.

Recommended projection from the existing runtime:

- `queued` -> `queued`.
- `planning|running|validating|repairing` -> `running`.
- `awaiting_approval|awaiting_user_decision` -> `awaiting_approval`.
- `failed|blocked` -> `failed`.
- `completed|cancelled` or no job -> `idle`.
- a new process normalizes persisted `running|queued` overlays to `interrupted`;
  `awaiting_approval`, `failed`, `interrupted` and `idle` survive.

The bridge computes the queue position and calls `set_runtime_status`; the
catalog does not inspect `AgentRuntime` or create another action taxonomy.

`ConversationCatalogSnapshot(active_conversation_id, conversations)` is the
frozen, coherent snapshot for the sidebar. `snapshot().to_dict()` captures the
active conversation and the summaries under a single acquisition of the `RLock`;
the bridge and the renderer must not combine two reads that could observe
different instants.

## `ConversationCatalog` public API

- `active_conversation_id -> str | None`: restores the persisted active
  conversation; clears nonexistent, archived or being-deleted references.
- `list(include_archived=False) -> tuple[ConversationSummary, ...]`:
  deterministic order by descending `updated_at` with the id as a tie-breaker.
- `get(conversation_id) -> ConversationSummary`.
- `snapshot(include_archived=False) -> ConversationCatalogSnapshot`.
- `create(conversation_id=None, *, first_message=None, title=None,
  activate=False)`: defaults `ask/medium/auto/no project`; activation is
  explicit. `title` and `first_message` are mutually exclusive. The explicit
  title uses exactly the local rename sanitization and never invokes the
  generator; it is computed outside the lock and its persistence takes part in
  the same transaction/rollback as the creation. Without either it keeps
  `Nueva conversacion`. If the scope or overlay commit fails, the new folder is
  reverted.
- `activate(conversation_id)`: rejects archived conversations and changes the
  visible selection; another conversation can keep `running` in the background.
- `rename(conversation_id, title)`: normalizes, bounds and persists the title.
- `ensure_title_from_first_message(conversation_id, first_message)`: idempotent;
  generates outside the lock and only replaces `Nueva conversacion` through
  compare-and-swap, without overwriting a rename or a recreated conversation.
- `archive(conversation_id)`: rejects live work, sets `archived_at`, clears the
  active conversation if applicable and keeps the whole private folder; a retry
  reconciles the overlay if the scope had already been archived.
- `restore(conversation_id)`: clears `archived_at` without implicitly activating
  and reconciles a missing runtime after a partial transaction.
- `set_runtime_status(conversation_id, status, *, queued_position=None)`:
  persists the sidebar overlay and updates `updated_at` monotonically.
- `delete(conversation_id, *, confirmed=False, expected_updated_at=None)`: see
  permanent deletion.
- `retry_pending_deletions(conversation_id=None)`: resumes pending journals and
  returns the finished ids.
- `acknowledge_state_recovery(no_active_work=True)`: after the caller reconciles
  the workers, it removes the fail-closed block created by a corrupt catalog.
  This confirmation and `delete.confirmed` only accept the exact boolean `True`;
  truthy values grant no destructive authority.

Idempotent operations do not reorder the sidebar. They all serialize the
read-modify-write with a `threading.RLock` shared per `data_root` between
instances of the process; they do not use asyncio.

Every public method that receives a `conversation_id` canonicalizes it once with
`validate_conversation_id` before checking the active conversation, runtime or
journals. Aliases with whitespace never create parallel keys. The overlay
requires the five exact keys `schema`, `schema_version`,
`active_conversation_id`, `runtime` and `deletions`; missing, extra or empty
fields or ambiguous JSON types trigger the fail-closed recovery. The marker and
the sidecars are the durable source of integrity, so an
`acknowledge_state_recovery` performed by another instance is observed at the
next refresh.

## Local title

`ConversationTitleService` only invokes an injected generator that declares
`local_only=True`; it never imports `ModelCaller`, providers, HTTP or the
network. If it is missing, fails, returns empty/control text or does not declare
local-only, a deterministic fallback from the first message is used. Both the
generator and the fallback collapse whitespace, cap at 80 characters, redact
secrets and replace sensitive absolute paths, including quoted paths or paths
with spaces, before persisting. They also remove Unicode characters of the `Cc`
and `Cf` categories to prevent invisible/bidi controls in generated or renamed
titles. Ordinary text that does not look like a path is kept. An empty message
keeps the placeholder. The generator never runs under the catalog lock.

## Archiving and permanent deletion

Archiving is reversible and runs no hooks. Permanent deletion is a different
operation:

1. The caller (the bridge) shows the id/title, requires a reinforced
   confirmation and reads the summary again.
2. It passes `confirmed=True` and the just-confirmed `expected_updated_at`. A
   bool alone is not enough; a stale snapshot is rejected.
3. The catalog rejects the active conversation and the
   `running|queued|awaiting_approval` states.
4. It validates the root, the direct child, the file system identity and the
   absence of symlinks/junctions/reparse points (including junctions on Python
   3.10); then it persists a journal without absolute paths.
5. It atomically moves the folder to a hidden, validated direct child of the
   root, `conversations/.<id>.<deletion_id>.deleting`, on the same file system.
   It does not use a replaceable trash subfolder.
6. It runs hooks by `hook_id` and persists each completed one; hooks must be
   local and idempotent and only receive `ConversationDeleteContext`.
7. After the hooks complete, it records the `purging` phase and the file system
   identity of the authoritative quarantine; then it purges and removes the
   journal/overlay.

If the rename, a hook, the persistence or the purge fails, it raises
`ConversationDeletionPendingError` and keeps a retryable state. A quarantined
conversation cannot be listed or activated. Live data is not restored after
partial external effects; `retry_pending_deletions` continues from the hooks
already completed. The catalog never deletes a path provided by a hook. If
`rmtree` partially removes `scope.json` or other children, the `purging` retry no
longer depends on those files: it requires the same direct child, the persisted
identity and the absence of reparse points. A replaced path fails closed; an
already absent quarantine closes the journal idempotently.

The initial delete keeps the store lock from the first validation, through the
persistence of `intent`, up to the `os.replace`; there is no window to update the
scope between the journal and the rename. An `intent` that fails while the source
is still alive is withdrawn and the conversation stays visible for a new
confirmation. Retries also keep the lock from the last validation up to the
rename. The journal phase and the file system are reconciled with a closed
matrix: `intent` accepts the source or a validated post-rename quarantine;
`quarantined` never accepts the source reappearing and `purging` only accepts the
persisted identity or an already absent quarantine. Before hooks/purge, the
identity, the expected scope and the absence of reparse points in the whole tree
are verified. Ambiguous states stay pending and run no deletion.

If the overlay gets corrupted, the catalog keeps a `.corrupt` sidecar, creates an
integrity marker and allows rebuilding the list, but every new delete fails
closed. A journal can only be finished if every record is already in the
`quarantined|purging` phase, the source is absent and its real/canonical
quarantine passes the corresponding validations. A live source in those phases is
a conflict and is never renamed. For the rest, the caller must reconcile the
workers and explicitly call `acknowledge_state_recovery(no_active_work=True)`.

## Typed errors

- `ConversationNotFoundError`: valid id without a live scope.
- `ConversationConflictError`: archived, blocked change of the active
  conversation or deletion already pending.
- `UnsafeConversationDeleteError`: missing/stale confirmation, active
  conversation/live work or an unsafe path/root.
- `ConversationDeletionPendingError`: recoverable pending journal; exposes
  `conversation_id` and `deletion_id`.
- `ValueError`: invalid enum, title, model, timestamp, queue position or hook.
- `TypeError`: non-boolean warning consent.
- `FileExistsError`: exact or case-insensitive collision on creation.

New visible messages are ASCII Spanish and include no private paths.

## Integration seams

Bridge:

1. `create(..., title=title_local, activate=False)` + `activate(id)` once the
   bridge has the local title; alternatively use `first_message`, never both.
2. Create/adopt the existing engine per `conversation_id`; do not adapt the shape
   of the scope.
3. Before the first `chat`, call `ensure_title_from_first_message`; adopt the
   updated scope if the engine keeps a copy.
4. Project events/job states with `set_runtime_status`.
5. Stop the worker before archive/delete; for delete apply the reinforced human
   gate, pass the literal boolean `True` only after validating its token and send
   the fresh `updated_at`. The bridge must not coerce strings/numbers.

The Desktop renderer consumes `ConversationCatalogSnapshot.to_dict()` (or an
isolated summary) and must not re-read files. The attachment subsystem
implements `ConversationCleanupHook` with a stable `hook_id` and an idempotent
`cleanup`; it hands over no deletion paths.

Documented residual risk: the locks and the compare-and-quarantine are
thread-safe within the process, not a cross-process lock. The identity,
pre/post revalidation and the private root reduce TOCTOU, but a hostile local
process with access to the profile stays outside the guarantee.
