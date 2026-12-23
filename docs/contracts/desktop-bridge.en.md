# Local contract: `nexo.desktop_bridge` (v0.7.0)

🌐 [Español](desktop-bridge.md) · **English**

## Turn model routing (turn_routing v1)

With `features.turn_routing = 1`, executed chat/approval turns publish
`turn.routing` before `turn.end` with
`conversation_id` and `turn_id`. It collects the selection, approach and calls of
that execution, including failures and cancellation. It does not use the caller's
last mutable result. The collector propagates to the runtime's own workers, is
bounded and is sealed on publication; a late callback does not change the next turn.

`requested_model_id` is the observed ModelTarget (`unknown` if none was recorded),
`effective_model_id` the last model attempt (`none` with no calls), and
`fallback_chain` the aliases actually attempted, in order, up to 64.
`reasons` holds up to 8 redacted reasons; it contains no prompts or payloads.
`effective_mode` is the observed approach, or the configured one if `mode_observed`
is false; `pinned_mode` keeps the fixed response selection, distinct from
MissionMode. `call_count` keeps the total and `truncated` flags the cut.

`cloud_used` indicates a cloud adapter attempt that was not left waiting for its
prior approval. It does not prove remote reception: `cloud_status` distinguishes
`none`, `returned` (the adapter returned a response), `unconfirmed`
(error/cancellation or still running; egress may have occurred) and
`awaiting_approval` (no adapter contact). If there was an uncertain attempt, it
prevails over the turn's confirmed returns. `data_sent` classifies the data
delivered to those adapters as `prompt_text`, `conversation_context` and
`attachments`; with an uncertain state it does not certify that the provider
received it. It does not describe healthchecks or tool sends.

Desktop shows these facts in Layers, distinguishes uncertainty and a merely
configured approach, and discards events from a previous turn or another conversation.

## Attachment extraction correction (attachment_extraction_edit v1)

With `features.attachment_extraction_edit = 1` (announced only if the real
attachments port implements `correct_extraction`), `attachment.extraction.update`
(`{attachment_id, preview, expected_revision}`) saves the user's correction as a
new revision of the conversation's encrypted artifact. `preview` has at most 100000
characters and admits no NUL; `expected_revision` is an integer >= 1 (a boolean is
not valid). The response is `ack` + `attachment.extraction.result`, which gains the
optional `artifact` field (`{phase, depth, extractor, preview, warnings, provenance,
degraded_reason, revision, corrected_at}`) with the full preview and the current
revision: the editor starts from there. The result's `text` field remains the
preview bounded for the model context.

Guarantees: the save is an atomic compare-and-save across processes; if the artifact
changed it answers `error` with `code = extraction_update_conflict` and saves
nothing. Following turns consume the correction and an automatic regeneration does
not overwrite it. The attachment must belong to the conversation (owner), otherwise
`extraction_update_not_found`.

Content: Desktop's main process discards any event whose text contains local paths,
unredacted secrets, `file:`/`data:`/`javascript:` schemes or URLs with credentials
or parameters. So that a saved correction is never left without an answer, the bridge
applies that same rule BEFORE saving and rejects with
`extraction_update_rejected_<reason>` (`type`, `length`, `control`, `secret`,
`scheme`, `path`, `url`). Other codes: `invalid`, `unavailable` (the runtime does not
allow correcting) and `error`. Known limit: a correction carries no generation
guard; if the artifact is regenerated with the same revision, the revision
comparison cannot tell the regeneration apart.

## Library and diagnostics (library_view v1, diagnostics_view v1)

`library.get` answers `library.snapshot` with the `LibraryView` DTO: skills from the real
catalog (digest, status, tools, modes and whether they are enabled in the project), installed
extras and the extras catalog with its integrity, plugins with their status (including
allowlist quarantine) and the MCP state without starting any server: the tools
`nexo.mcp_server --enable` would publish, pending MCP approvals and the client command.
`library.skill.set` (`{skill_id, enabled}`) is the only mutation: the same per-project
enablement as `/skills enable|disable`, validated against the catalog; it answers with the
updated `library.snapshot`. None of this runs plugin or extra code.

`diagnostics.get` answers `diagnostics.snapshot` (`DiagnosticsView`): Nexo and protocol
versions, project root and data folder, license, runner isolation, whether the local API
listens on `127.0.0.1:7654` and the installed version (`updates.check_available=false`:
checking and applying updates belongs to the updater service). `diagnostics.run`
(`{check: "doctor" | "product"}`) runs the doctor with the engine's context or the product
check (which writes its artifacts to the data folder, never into the project); it emits one
`diagnostics.progress` (`DiagnosticsCheck`) per check and ends with `diagnostics.report`
(`DiagnosticsReport`), both correlated by `id`.

## Memory and observability (memory_view v1, observability_view v1)

Both are read-only over the conversation's engine and answer a correlated event
(`{id, conversation_id, ...}`); they accept no fields other than `id` and
`conversation_id`.

`memory.get` answers `memory.snapshot` with the `MemoryView` DTO: `operational` (active
failure and repair patterns and preferences from `OperationalMemory`, with confidence and
observations), `risk` (learned per-module risk from the `LearningProfile`, 0..1, 30 at
most), `dream` (the real Auto Dream scheduler state: whether it is due, last run, turns and
seconds left and reasons) and `index` (inventory files and chunks, indexing date,
truncation and embeddings backend). An inventory that has not been indexed yet is reported
with `available=false`.

`observability.get` answers `observability.snapshot` with the `ObservabilityView` DTO: the
tail of `activity.log` (200 lines at most, newest first), audited egress (the persisted web
tool audit and this engine's provider egress activity; the latter lives in memory and
`provider_egress_scope` declares it as `session`), workspace locks without `lock_token`,
the history of the 50 most recent jobs with model and estimated tokens, and aggregated
`MetricsCollector` metrics with usage per model. All text is redacted and capped.

## Review (review v1)

With `features.review = 1`, `review.get` (`{id, conversation_id}`, no other
fields) answers `review.snapshot` (`{id, conversation_id, review}`) with the
read-only `ReviewSnapshot` DTO: the project's git state (`ReviewGitSummary`:
branch, staged/unstaged/untracked paths up to 50 per group and 10 recent
commits), git worktrees (`ReviewWorktree`, up to 50; the first 20 with a change
count) linked to the job that declares them in `artifacts.worktree` with its
status and the cleanup prepared by the runtime, lock conflicts between missions
(`ReviewConflict`, from `ConflictResolutionManager`) and restore points
(`ReviewRestorePoint`): only the patches this conversation observed, the only ones
`tool.run restore_patch` accepts; restoring still requires runtime approval. Git
reads use the hardened read-only reader. Without a git repository,
`git_available=false` with a `reason` and the rest of the snapshot is still
present. If the working folder is not open as a project yet, `reason` is the stable
code `project_not_open` and git is not read (the engine works in its scratch folder).
All text is redacted and capped. Limit: restore points live in the
session's memory (64 at most) and do not survive a sidecar restart.

`review.worktree.remove` (`{id, conversation_id, target, approval_id?, confirmation_token?}`)
is the only mutation: it deletes a managed worktree (`<repo>.worktrees/`) that git lists,
that is not the current one and whose owning mission (if any) has finished;
`ReviewWorktree.removable` announces that condition. Without `approval_id` it answers
`review.worktree.result` with the `ReviewWorktreeRemoval` DTO in
`status=approval_required`: the recomputed plan, an unguessable single-use grant with a
TTL bound to the conversation and the exact argv, and the `remove <name>` token the person
must type. Only the second request with that grant and token runs `git worktree remove`
without `--force` through `SafeShellRunner` (`removed` or `failed` with `returncode` and
redacted `stderr`: git refuses with unsaved changes). The grant lives in memory: restarting
the sidecar invalidates pending confirmations.

## Per-project cloud policy (project_cloud_policy v1)

With `features.project_cloud_policy = 1`, `cloud.policy.get` queries the policy
and `cloud.policy.set` (`{enabled, consent_version, project_id?}`) saves it in the
same private store consumed by ModelCaller's gate. Both answer
`cloud.policy.changed` (`{id, conversation_id, policy}`); `policy` is the
`ProjectCloudPolicy` DTO. The optional `project_id` fences the expected project;
Desktop always sends it when saving. Changing permissions or other fields is not
supported. `consent_version` must be the current version returned by the query.

The change is accepted only with an idle session and a consistent authoritative
scope. A failure or `busy` is correlated and does not announce saved consent.
Without a policy the global configuration is inherited; a disabled or stale one
blocks. Enabling never relaxes the global configuration, the license or the
per-send approval. The Cloud section of Settings reads the real policy, shows
consent before enabling, allows blocking and waits for confirmation. It discards
responses from another project/conversation and transmits no content to providers
just by querying.

## Execution isolation (isolation_settings v1)

With `features.isolation_settings = 1`, `isolation.get` queries and `isolation.set`
(`{mode?, provider?, image?, memory?, cpus?, pids_limit?, session?, host_on_approval?}`, at least one field)
changes the user's isolation preferences. Both answer `isolation.changed`
(`{id, conversation_id, isolation}`); `isolation` is the `IsolationView` DTO:
`preferences` (what is in force), `status` (the tier this sidecar's runner really uses:
`kind`, `provider`, `real`, `can_execute`, `wrapper_ready`, `reason`, `risk_profile`),
`restart_required` and `env_locked`.

`mode` (`untrusted_only` by default, `auto`, `strict`), `session` (`oneshot`,
`persistent`) and `host_on_approval` (boolean, false by default: what the human approves
by hand runs on their machine instead of in the tier) are read on every execution and apply immediately. `provider`, `image` and
the limits (`memory`, `cpus`, `pids_limit`) are resolved when the tier is detected at
startup: changing them returns `restart_required = true`. Preferences are saved in
`<data_root>/isolation.json` and poured into the sidecar's environment at startup without
overriding any `NEXO_SANDBOX_*` variable already defined from outside (`env_locked`).
An invalid field or value answers a correlated `error` and saves nothing. `status` is
informative: choosing a mode or provider does not enable a tier that does not exist.

## Persistent response approach (response_modes v1)

With `features.response_modes = 1`, `mode.get` queries and `mode.set` changes the
approach of a conversation. `mode.set {control: "pinned", mode}` accepts
`programacion`, `depuracion`, `explicacion` or `revision`, per the original
contract. `{control: "auto"}` releases the pin and recovers the router's selection.
The optional `mode` field with control auto is validated and ignored.

Both requests answer the `mode.changed` event with `id`, `conversation_id`
and `mode`. The `mode` DTO contains `control`, `pinned_mode` (null in auto) and
`effective_mode` (the last observed approach, null before a turn has been
observed). The setting is confirmed only after it is persisted; it survives a
restart. The pinned approach prevails over the one suggested by the router, while
the last observed approach keeps updating. A turn, an approval or a bindings update
in progress returns `busy`, without changing the setting. Reading and writing keep
the request's identity.

This approach tunes the answers and is independent of MissionMode, permissions and
egress. It grants no authority to execute effects. Desktop offers it in Settings,
General, for the active conversation, and only shows changes confirmed by the
backend. Peers without the feature show the unavailable state.

## Turn observations and modes (features v1)

`chat` accepts an optional `mission_mode`: EXPLORE, PLAN, BUILD, REVIEW, DEBUG or
AUTONOMOUS. Its absence keeps the automatic classification. The selection grants
no permissions: the file, command and egress gates stay in force.
`features.mission_mode = 1` is negotiated; a renderer with a bridge without that
feature keeps Automatic and does not send the field. The effective mode arrives
in `turn.details`.
`features.mission_mode_limits = 1` guarantees that EXPLORE, PLAN and REVIEW restrict
the effects of the turn and its derived jobs: they do not mutate files or run
commands, tests or repairs. Structured reads, previews and proposals remain
available. The restriction is kept when jobs are reopened and is not lifted by
approvals or by a more permissive mode of a child. The renderer only announces
that block when the peer negotiates this feature; older peers keep the guidance
texts. Pending plans, patches and commands keep their originating mode. To
execute a read proposal a new turn that selects BUILD, DEBUG or AUTONOMOUS is
needed; confirming the proposal alone grants no authority. These are per-execution
limits, independent of permissions and of manual actions from other requests. They
do not promise operating-system isolation.

`features.turn_details = 1` enables `turn.details`: it includes `turn_id`,
`conversation_id` and a TurnDetails DTO (mode, context used, risk, redacted diff,
applied files, patch_id, real snapshot availability and layers). Fields without
an observation are null or empty lists. Data from the previous turn is never
carried over. `tool.result` is also emitted for each tool evidence of the turn's
worker, with its turn_id and conversation_id, during processing. The shared bus
does not allow attributing events of another conversation. `ToolCallDetails`
types the sanitized arguments and `duration_ms`, measured by the tool registry;
old records without a measurement do not show an invented time. Main keeps only
allowed arguments and confined relative paths. The approval card shows a
low/medium/high `risk_level` and the server's class/reason when they exist. The
ring shows the estimated input over the cycle's context budget; without an
observed numerator or limit it is hidden.

Restoring uses `tool.run` with `name = restore_patch` and `args.patch_id`.
`args.path` selects a file of the snapshot and `args.hunk_index` a hunk of that
file's current diff (zero-based index). Restore content sent by the renderer is
never accepted. The server rebuilds the hunk, keeps the remaining effects and
updates `turn.details` and the record's hashes after each partial restore. The
selections are part of the gate digest. The bridge only accepts snapshots
observed by that conversation. The renderer confirms the operation and presents
the runtime gate (approval_id and operation/turn_id issued by the server); strict
tokens are typed, never invented. Cancelling revokes the gate through `cancel`.
Current hashes and locks are verified before modifying disk: later edits block
the restore. A rejected restore returns a stable code in `blocked_reason`, never a
sentence: per hunk `hunk_redacted`, `hunk_truncated`,
`hunk_fingerprint_mismatch`, `hunk_unavailable` or `hunk_index_invalid`; the
renderer translates it (es/en).

Each `turn.details` layer can carry an optional `code` (`plan`, `instructions`,
`applied`, `used`, `tool_results`) and `count`. The renderer translates by
`code`; `summary` is still mandatory and is the fallback for a sidecar without
`code` or with a `code` the renderer does not know (it is discarded, it does not
invalidate the event). They are additive fields within `turn_details: 1`.

The Desktop keeps up to 64 snapshots in RAM (16 Mi characters) for the session;
it does not enable content persistence. `NEXO_PATCH_SNAPSHOTS=1` keeps the
existing opt-in local persistence. Without an available snapshot no restore is
offered. Snapshots and context content never leave the process as telemetry; the
diff shown is redacted.

A stdio NDJSON sidecar that connects Nexo Desktop with independent engines per
conversation. `nexo/bridge/protocol.py` is the source of truth; the TypeScript
mirror lives in `desktop/src/shared/protocol.ts`. The drift test requires 0.7.0
(`PROTOCOL_VERSION`), with exact sets and shapes; the shared enums
(`mission_modes`, `turn_layer_codes`) come from the generated JSON contract.

## Generated JSON contract

`docs/contracts/desktop-bridge.contract.json` is the machine version of this
contract: identity and version, request/event types, enums, limits, ID patterns
and the shape of each message (exact top-level fields and the signatures the
contract pins). It is generated from Python (`nexo/bridge/protocol.py` +
`nexo/bridge/contract_fields.py`) and is not edited by hand:

- `python -m nexo.bridge.contract_export --write` regenerates it.
- `python -m nexo.bridge.contract_export --check` fails if the committed file
  does not match a fresh render; pytest requires that equality.

`schema_version` versions the file format; `protocol_version` follows
`PROTOCOL_VERSION`.

The protocol 0.7.0 `ready` event separates `capabilities.core` (exact lists of
requests and events) from `capabilities.features` (optional map from domain to
version). The Desktop requires exact equality for `core`, accepts unknown
feature domains and exposes them in the `ready` event shared with the renderer.
The flat legacy shape is only accepted for protocol 0.5.0; in that case the
Desktop normalizes `features` as an empty map. That compatibility with 0.5.0
sidecars is kept while the `core` set stays compatible. The generated JSON
contract records the `capabilities` and `core` fields to detect drift in Python
and Vitest.

The sidecar can enable the mission conductor with
`NEXO_BRIDGE_MISSION_CONDUCTOR=on`. The Desktop sidecar default is `off`; the
terminal (TUI), which hosts the bridge in-process, turns it on by default and the
variable set to `off` turns it off. With `on`, `ready.capabilities.features` announces `missions: 1` when the
project's worker is active. The conductor uses a daemon thread shared per
project, inspects runnable jobs and coalesces wake-ups while it advances through
`AgentRuntime.tick()`. When the project's last conversation closes, shutdown is
requested and waited for at most one second; a tick that is already running may
finish after that limit.

The conductor adds no events or requests; `missions` remains an optional
capability. The visual mission projection is a separate feature, `missions_view = 1`.

## Mission projection (missions_view v1)

In Desktop a mission is a chat turn in AUTONOMOUS mode: `MissionController`
persists an `AgentMission` and delegates to a turn job linked through
`artifacts.mission_id`. During that turn the sidecar emits `mission.snapshot`
(`{conversation_id, mission}`, no `id`) with the `MissionProjection` DTO: the real
goal, status and phase of the `AgentMission`, `job_id`, steps (the job's todos), the
execution tree (the job's run tree, flattened, 200 nodes at most), pending approvals,
modified files, tests, worktree, summary and blocking reason, all redacted and capped.
It is the projection's only writer; it only observes mission saves and events from the
turn's thread, with at most one emission every 250 ms except phase changes and a final
emission with `active=false` before `turn.end`. `approvals_auto` and `cloud_sends` are
`null`: the runtime does not record them per mission and the UI must not invent them.

`mission.get` (`{id, conversation_id}`) answers a correlated `mission.snapshot` with the
live mission of the running turn or, without a turn, the last one recorded in
`<data>/conversations/<id>/missions.json` (it survives a sidecar restart); `mission: null`
when the conversation has no missions. A mission left in a working phase without a live
turn is reported with `status = "interrupted"` (a projection status, not a runtime one).
Stopping an active mission means cancelling its turn (`cancel` with `turn_id`). There is no
pause.

With `mission_catalog = 1` (same handler registry as `missions_view`): `mission.list`
(`{id, conversation_id, offset?, limit?}`, `offset` 0..10000 and `limit` 1..50, default 20)
answers `mission.catalog` with `MissionCatalog`: rows from every conversation, archived ones
included, newest first, with `conversation_id`, `conversation_title`, `archived`,
`mission_id`, `goal`, `status`, `updated_at` and `active`, plus `next_offset` and
`truncated` (more than 10,000 references). Each row is re-read from the mission file under
the data directory; the private index alone grants no read authority, and an unreadable
mission is skipped. `mission.report.get` (`{id, conversation_id, mission_id}`) answers
`mission.report` with `MissionReport` (`filename` `nexo-mission-<mission_id>.md`, redacted
Markdown `content` of at most 48,000 characters and `truncated`) only for missions of that
conversation. It summarises the projection, not the full execution log. Neither request
starts, resumes or cancels missions.

Consumers: `tests/test_bridge_contract_drift.py` compares the TS mirror against
this JSON (version, unions, limits, shapes, signatures and DTOs) without running
Node, and `desktop/src/shared/protocol.test.ts` imports it to compare
`REQUEST_TYPES`, `EVENT_TYPES`, `PROTOCOL_VERSION` and the mirrored limits.

## Invariants

- `turn.outcome` belongs to the optional `turn_outcome: 1` feature, outside the
  exact `core` event set. It summarizes the turn's product result (`ok`,
  `partial`, `needs_input`, `provider_unavailable`, `validation_blocked` or
  `unsafe`) and its `recovery_actions`. The NDJSON parser only delivers the event
  after accepting a `ready` that announces that feature.

- `approval.list` / `approval.get` belong to the optional `approvals: 1`
  feature, outside the exact `core` set; it is only announced if both handlers
  are registered. They answer `approval.list.result` (`items`) and
  `approval.get.result` (`item` or `null`) through the normal channel, with the
  request's `conversation_id`. They are READ-ONLY (they neither approve nor
  resolve): they aggregate persistent jobs in `awaiting_approval`/`pending_patch`,
  tool approvals of the open sessions and pending MCP approvals. Each
  `ApprovalItem` carries a stable `id` (`<source>:<sha256>`), `source`, `kind`,
  a redacted `summary`, `risk`, `created_at` and `project_id`/`session_id`/`job_id`;
  never the payload or secrets. The read runs outside the reader thread. A source
  that fails produces a correlated `error`, never a partial inbox. Pending: cloud
  egress as its own source (today only visible through jobs) and the
  `approval.changed` event, which is not emitted because there is no single
  reliable point of change across jobs, sessions and MCP.

- A single sidecar, no network: one UTF-8 JSON object per line.
- `hello` and `shutdown` are global. Every other request, except the global
  catalog/parallelism operations, carries a validated `conversation_id`.
- Each conversation has its own `BridgeSession`, engine, memory and `EventBus`
  subscription. Every turn event is sealed with its `conversation_id`; changing
  the active conversation does not cancel work.
- There is only one runtime operation per conversation. The global pool allows
  1..8 simultaneous operations (default 2); the excess enters FIFO and publishes
  its position.
- Approvals are bound to `conversation_id`, `turn_id`, job/pending and
  fingerprint. A stale or crossed pending fails before calling the engine.
- `WorkspaceLockManager` and the patcher remain the conflict authority. Engines
  of the same canonical workspace receive the same manager.
- Restoring never re-runs an operation. Every previous `running`/`queued` turns
  into `interrupted` with `recovery=true`.
- Infrastructure errors/logs are redacted. `token` and `message` are visible model
  content and are not rewritten.

## Conversation authority

`ConversationLifecyclePort`/ConversationCatalog is the production authority for
the known conversations and `active_conversation_id`. If the catalog contains A/B
and marks B as active, a stale bridge state does not create `desktop-default`,
does not replace B and builds no engine until the first request for a
conversation. Only a truly empty catalog creates and activates its initial
conversation.

`conversation.create` calls `create(title=..., activate=True)`: the catalog
creates atomically and actively with the ask/medium/auto/no-project defaults. The
bridge persists the same active ID and publishes `conversation.changed` followed
by `conversation.catalog`. A turn of the previous conversation keeps running.

The first accepted text `chat` calls `ensure_title_from_first_message` only once;
attachment-only does not set a title. The operation is local, per conversation
and runs outside the reader. A failure does not invalidate the turn.

Each pool snapshot is reflected with `set_runtime_status(conversation_id,
runtime_status=..., queued_position=...)`. That is why `conversation.list` and a
reconnection show the same `idle|queued|running|awaiting_approval|failed|
interrupted` as the events, including the FIFO renumbering. The returned Summary
is published as `conversation.changed(change=runtime)` to propagate its
`updated_at`. If the port fails, the bridge does not advance its cache: it
publishes a bounded error and retries the same transition without lying in the
catalog.

Archived summaries stay visible in `conversation.catalog`, but they are not
routable for chat/settings/attachments and build no engine. Only valid lifecycle
operations (restore/rename/delete) can reference them. At startup, a summary that
still declares `running|queued` without a durable operation is reconciled to
`interrupted/recovery`, even if it is archived; it is never re-run. An
`awaiting_approval` is kept and, when the engine is lazily opened, the
server-owned binding and preview are rebuilt. If the pending no longer exists, it
converges to `interrupted` instead of inventing a grant.

## Chat

`chat` accepts `text: string` and `attachment_ids: string[]`. The text can be
empty only if there is at least one ID. IDs are opaque, at most 64, without
control characters or path separators. The legacy fields `attachments`, `paths`
and `attachment_paths` are rejected; an absolute path cannot pass for an
`attachment_id` either. The bridge never concatenates paths into the prompt.

The attachment port resolves the IDs inside the `ConversationScope` and produces
structured refs/context in `engine.process(..., attachment_ids=...)`. The bridge
does not render `ContextBundle`, does not mutate `session.active_context` and
does not duplicate text. `conversation.history` keeps opaque `attachment_refs`
and removes any path/URI before the wire.

## Requests

Global:

| `type` | fields | result |
|---|---|---|
| `hello` | - | `ready`, `parallelism.changed`, catalog and recovery |
| `shutdown` | - | `ack` and idempotent shutdown |
| `parallelism.set` | `parallelism` | changes 1..8 without cancelling active work |
| `conversation.list` | - | `ack` + `conversation.catalog` |
| `conversation.create` | `title?` | creates and activates atomically |

Conversational:

| `type` | main fields | effect |
|---|---|---|
| `chat` | `text`, `attachment_ids?` | streaming turn; attachment-only valid |
| `approve` | `turn_id`, `token?`, `job_id?` | approves only the bound pending |
| `reject` | `turn_id`, `job_id?` | rejects only the bound pending; job mandatory when the approval includes it |
| `cancel` | `turn_id?` | cancels only that conversation's operation |
| `status` | - | redacted runtime snapshot |
| `conversation.get` | - | scope and history |
| `conversation.activate` | - | changes the active conversation without cancelling |
| `conversation.rename` | `title` | delegates to the catalog |
| `conversation.archive` | - | delegates to the catalog |
| `conversation.restore` | - | delegates to the catalog |
| `conversation.delete` | `confirmation`, `expected_updated_at` | requires exactly `borrar <conversation_id>`; also deletes the open one or one that is working (see below) |
| `attachment.stage` | `id`, `operation_id`, `items[]` | non-blocking batch staging; `id == operation_id` |
| `attachment.cancel` | `id`, `operation_id` | signals the exact batch; `id == operation_id` |
| `attachment.remove` | `attachment_id` | removes by ID/scoped owner |
| `attachment.thumbnail` | `attachment_id` | protocol-safe base64 thumbnail |
| `attachment.open` | `attachment_id` | opens through the port, without returning a path |
| `attachment.reveal` | `attachment_id` | reveals through the port, without returning a path |
| `attachment.extraction` | `attachment_id` | queries the extraction without paths/URIs |
| `attachment.extraction.update` | `attachment_id`, `preview`, `expected_revision` | feature `attachment_extraction_edit`: corrects the extracted preview with a revision comparison |
| `model.list` | - | `ModelTarget` catalog |
| `model.set` | `model_id` | per-conversation selection |
| `effort.set` | `effort` | `none|low|medium|high|xhigh` |
| `commands.list` | - | `PublicCommandDescriptor` catalog |
| `credentials.list` | - | safe catalog of aliases and masked status |
| `credentials.set` | `credential_name`, `secret` | stores through the `CredentialStore`; the value is not returned and does not enter the chat |
| `credentials.delete` | `credential_name` | deletes only the stored entry (never an environment variable) |
| `permission.set` | `mode`, `warning_accepted?`, `apply?` | existing central policy |
| `working_directory.add` | `path`, approval fields | existing public tool; bound grant mandatory |
| `project.open` | `path`, approval fields | opens a project with a grant and resyncs bus/locks |
| `tool.run` | `name`, `args?`, approval fields | governed tool |
| `search.cancel` | `search_id` | cancels a scoped search |

The renderer assigns an `id` before sending `tool.run`; `runTool` returns that same
identifier. The accepted `ack` links the `id` with the server-owned `operation_id`,
which then identifies the states and the cancellation of that operation.
`tool.result`, `busy` and `error` keep the request id. Graph and Memory queries
correlate by id and conversation, without attributing answers by tool name or taking
the first ack received. A timeout or a disconnection does not prove that a write did
not happen: it triggers no automatic resend and is not announced as saved without a
confirmed result.

`conversation.delete` also deletes the open conversation and one that is working.
The engine, on the reader thread (no new request reaches that conversation in the
meantime), cancels the running or queued turn, discards pending approvals, cancels
attachment copies and waits at most 8 s for everything to stop. Only then does it move
the active conversation to the most recent of the others (or create an empty one if it
was the only one), close the session and call the catalog, which repeats its own
safeguards: it does not delete the active conversation nor one that reports
`running|queued|awaiting_approval`. While work is running `updated_at` moves on its
own, so the client's `expected_updated_at` is only compared against a quiet
conversation; after stopping the work the current one is re-read and that is the value
the catalog receives. If something does not stop in time nothing is deleted, the
session stays open and the `error` carries `code: delete_work_pending` (retry once it
stops). If the catalog rejects the deletion, the active conversation returns to the
original one. Background work from the mission conductor
(`NEXO_BRIDGE_MISSION_CONDUCTOR`, off by default) is cancelled when the session closes,
as with archiving.

### Code graph

The optional feature `code_graph: 1` announces `graph.get`, `graph.rebuild`,
`graph.impact`, `graph.subgraph` and `graph.ask` for the active conversation.
`graph.get`/`graph.rebuild` deliver `graph.snapshot`; rebuilding emits
`graph.progress` (started/completed). Impact and export deliver
`graph.impact.result` and `graph.subgraph.result`; the structural query delivers
`graph.answer`. They keep `id` and `conversation_id`.
The snapshot bounds nodes and edges, flags truncation and keeps the real risk.
Communities use the runtime's detector, with a per-directory fallback; the
path/symbol query does not call a model or enable cloud egress.
The folder explicitly opened as a project bounds the index and the graph, even if it
is a subfolder of another Git repository. It is not widened to the ancestor.
`graph.ask` accepts an optional `selected_id` for questions about the chosen node;
an explicit path or symbol in the question takes priority. It answers with `kind`,
`values`, `nodeIds`, `usesModel: false` and `truncated`, plus `text` as a fallback.
It computes directed paths and the real impact surface; a deleted node is not
presented as zero impact. The renderer localizes the facts in es/en and announces
the cuts. If `NEXO_GRAPHRAG_ENABLED=1` and the project has stored summaries, it may
consult them for architecture context without generating new summaries or calling a
provider. Stale members are discarded; without evidence a path or selection is
requested, without inventing an answer.
The structural intents distinguish direction: `que importa X` (what does X import) or
`dependencias de X` (dependencies of X) answer `kind: dependencies` (what X imports);
`quien depende de X` (who depends on X) answers `impact` (dependents, the impact of
changing it); `tests de X` answers `tests`; `modulo mas conectado` (most connected
module), without a named node, answers `hubs`; `camino de A a B` (path from A to B)
answers `path_found` or `path_missing`. `values` only carries strings or integers under
keys that are identifiers.
Graph ids and paths are kept as they are: only secrets with a recognizable shape
(provider keys, JWTs, `key=value` assignments, connection strings) are redacted; the
generic high-entropy heuristic is not applied to them because it merged long file
names into a single id and the renderer rejects the whole graph on a repeated id. The
snapshot orders nodes by (module first, descending degree, id), so the cut to 2,000
nodes and 8,000 edges keeps the most connected ones; the main process applies those
same limits and does not drop `path` or lists of more than 256 elements.
Nodes include `loc` when the indexed file could be counted. `locCeiling` and
`locCeilingSource` only appear if the project declares a literal `LOC_CEILINGS`
dictionary in `scripts/check_architecture.py`; it is read by AST without running the
script. A dynamic or mutated declaration stays unknown. They are snapshot metadata
(persisted and updated with the graph), not a result of the architecture gate. An
older cache without those fields remains valid.
The inspector queries `graph.impact` per file; its counts belong to the runtime
analysis and may include files absent from the visible snapshot. The report's lists
are bounded to 20 elements and keep the total count.
Export uses `graph.subgraph` (up to 50 nodes), flags `truncated` if it cuts nodes or
edges and only includes edges whose endpoints were exported.
Desktop confirms the download after the correlated result and discards action
responses when the conversation or project changes.
Open file and Use as context call `tool.run/read_file` with the node's relative path
and `workspace_only: true`, without widening the runtime's permissions. The backend
anchors that read to the inventory root and checks its membership before and after
extracting. Only a confirmed read opens the editor; a clipped excerpt is shown as
non-editable and unsaved changes are not replaced. The context is added to the draft
as delimited local content (up to 16000 characters), to be reviewed before sending.
Drafts are kept in memory per conversation/project and are removed when the backend
confirms `conversation.deleted`.
Running tests uses `tool.run/run_tests` with `paths` (1..20 relative files). The
backend validates the origin and builds an argv with the detected runner's template;
it keeps approvals and blocks. A result pending approval or without a returncode is
not announced as PASS. `run_full_test_suite` keeps the full execution and does not
accept this selection.

### Batch staging

`attachment.stage` requires equal `id` and `operation_id`, with 1..128
`[A-Za-z0-9._:-]` characters. Active duplication is rejected and a bounded replay
window is kept for completed IDs. `items` has 1..64 objects of the exact shape
`{ "source_path": <absolute path>, "source": "picker"|"drop"|"clipboard" }`. The
bridge deduplicates by normalized path keeping the first order. Paths only cross
this staging port: they never appear in events, chat, thumbnail, extraction or
errors.

An `operation_id` identifies the whole batch. `attachment.progress` repeats `id`,
`operation_id`, `conversation_id` and a bounded object with a 0-based
`item_index`, `item_count`, the redacted base name, optional bytes and status.
The `attachment.staged` result repeats the same IDs and contains
`attachments: AttachmentRef[]`. The public projection is an allowlist: exactly
`attachment_id`, `conversation_id`, `display_name`, `mime_type`, `size_bytes`,
`sha256`, `source`, `extraction_status` and `created_at`. All of them are
mandatory; ownership must match the parent conversation, the name must already
be a basename, size is a JS safe integer, sha256 is 64 hex and source belongs to
picker/drop/clipboard. The aliases `media_type`, `kind`, `status`,
`thumbnail_available`, arbitrary metadata, paths, URIs and secrets are not
serialized. An invalid/mismatched ref fails closed in staging and is omitted from
the history. `conversation.history` uses exactly the same projection.

The port receives a progress callback and a `threading.Event`. The batch is
atomic: on cancellation/error, the attachment adapter removes every partial file
and ref created before returning/propagating; the bridge does not publish partial
completed refs. Cancellation publishes a correlated `error` with
`code=cancelled` and `runtime.status=interrupted`. Returning successfully from the
port declares the commit: a late cancellation does not hide refs already
persisted. The reader never runs the copy.

The adapter also receives `operation_id` as a keyword and must observe exactly
the same value as the request, progress, result and cancel; it does not generate
an alternative ID.

`attachment.thumbnail.result` only contains `mime_type`, `data_base64` and
optional dimensions; the decoded binary has a hard limit of 256 KiB.
`attachment.opened` and `attachment.revealed` confirm the action without a path.
`attachment.extraction.result` rejects keys/values with paths or `file://`.

### Egress approval

A server-owned job with a `cloud_fallback_approval` or `provider_egress_approval`
artifact produces the same-named `approval.kind` and always binds
`conversation_id`, `turn_id` and `job_id`. The `egress` field is an allowlist,
not a copy of the artifact: only `provider`, `model`, `attempt_id`,
`destination`, `retention`, `delivery` and exactly one canonical collection. For
`provider_egress` it can be `attachments[]` or `manifests[]`, with 1..64 elements.
`cloud_fallback` only requires `attachments[]`, with 0..64 to allow legitimate
text-only egress. Each item must contain `attachment_id`, a redacted basename
`display_name`, `size_bytes`, `media_type`, destination/retention/delivery and a
valid hex `sha256`; `request_id` is optional but validated when present. Semantic
fields with Cc/Cf/bidi, paths, URLs with userinfo/query/fragment,
Bearer/token/api_key/secret or any value that changes under redaction fail
closed. `attempt_id` and request IDs use the operation/request ID validation.
Zero items, both collections, an invalid item or a batch larger than 64 fail
closed: nothing is ever truncated or omitted. `destination` uses a separate
validation: it requires HTTPS and valid DNS, except loopback HTTP exclusively for
QA. It accepts no userinfo, query, fragment, percent-encoding, control
characters, local/drive-relative roots, dot-segments or double slashes. The
pathname can only be empty, `/`, `/vN/...` or `/api/...` with safe segments. In
provider egress artifacts, `conversation_id`, `provider` and `model` are
mandatory top-level fields. The owner must match the engine and every item that
also declares it must match. Provider/model declared in manifests are checked
against the top level; attachments may omit them and inherit them without adding
them to the wire item. Cloud requires top-level `destination`, `retention` and
`delivery`; provider egress can derive them only if every present item is
homogeneous. Any top/item mismatch is rejected. The hex `content_digest` is the
authoritative durable digest. An additional hex `sha256` must match; the exact
`[REDACTED_TOKEN]` sentinel produced by persistence can be ignored, but any other
sentinel/value is rejected. The wire removes content_digest, owner and
provider/model per item, and only emits `sha256` with 64 hex. `path`,
`file_url`, `file://`, secrets and unknown keys never cross the wire.
`approve`/`reject` keep the gate by `job_id`. For jobs the bridge does not call
`engine.process("/approve")`: it delegates to `RuntimeApprovalPort`, which
re-reads the artifact, compares the fingerprint and registers/consumes the grant
on the same durable attempt/snapshot. If the port is not wired, it fails closed.
It never rebuilds from `job.input_query` or persists the command as new input.
The start of `resolve` is the commit point: an earlier cancellation prevents the
call; a later cancellation answers `activity.payload.status=too_late` and the
real result prevails, so `cancelled` is never published after the grant is
applied.

Approved tools follow the same rule. An `approved` sent by the renderer is not a
grant and is rejected; only `approval_id`, `turn_id`, the argument digest and a
strict `confirmation_token` can consume the grant once.

## Events

Global:

- `ready`: contract, version and capabilities.
- `parallelism.changed`: effective limit.
- `conversation.catalog`: summaries and `active_conversation_id`.
- `log`: redacted diagnostics.

Conversational:

- `ack`, `busy`, `error`.
- `conversation.changed`, `conversation.deleted`, `conversation.scope`,
  `conversation.history`.
- `runtime.status`, `queued_position`.
- `turn.start`, `phase`, `draft.reset`, `token`, `message`, `turn.end`.
- `approval` with `conversation_id`, `turn_id`, `job_id?`, kind/policy and
  redacted data. `kind` includes `patch|action|plan|cloud_fallback|provider_egress`.
  A native tool with side effects (`apply_file_diff`, `write_file`, `move_path`,
  `rename_path`, `delete_path`, `run_command`, `add_working_directory`,
  `open_as_project`) blocked by `ask` mode in a `chat` turn registers its call as an
  action of the turn's job (`awaiting_approval`, `kind: action`, with `files` and
  `diff` when a preview is available) and the turn ends with `turn.end.status = awaiting_approval`.
  It is decided with `approve`/`reject` like any job; approving runs that call once
  and only if the attempt identity, scope, permissions, capabilities, Skills and content
  fingerprints still match (otherwise the job ends `blocked` and the call must be
  requested again). The grant is durably consumed before the effect. An ambiguous
  interruption invalidates the attempt: `/resume` cannot reopen it; a persisted outcome
  is reconciled without repeating the effect. Later calls in the batch are discarded,
  with no model continuation after the decision. The result reaches chat and its
  `turn.outcome` reflects the final job state.
- `attachment.progress`, `attachment.staged`, `attachment.removed`,
  `attachment.thumbnail.result`, `attachment.opened`, `attachment.revealed`,
  `attachment.extraction.result`.
- `model.catalog`, `model.changed`, `effort.changed`, `commands.catalog`.
- `credentials.catalog`: aliases, origin, storage and masked hints; it never
  includes a key or a private path.
- `credential.changed`: confirms that an alias was stored or deleted. The value
  of `credentials.set` only exists during that request and does not become chat
  text, renderer state or an event.
- `status`, `permission.warning`, `permission.change`, `tool.result`, `activity`.

The full names are `ready`, `ack`, `busy`, `turn.start`, `phase`,
`draft.reset`, `token`, `approval`, `message`, `turn.end`, `error`, `status`,
`conversation.scope`, `conversation.history`, `conversation.catalog`,
`conversation.changed`, `conversation.deleted`, `runtime.status`,
`queued_position`, `attachment.progress`, `attachment.staged`,
`attachment.removed`, `attachment.thumbnail.result`, `attachment.opened`,
`attachment.revealed`, `attachment.extraction.result`, `model.catalog`,
`model.changed`, `effort.changed`, `commands.catalog`, `credentials.catalog`,
`credential.changed`, `parallelism.changed`,
`permission.warning`, `permission.change`, `tool.result`, `activity` and `log`.

## Persistence, engines and shutdown

`BridgeStatePort` persists the limit, active/FIFO/recovery and a mirror of the
active ID; the catalog prevails for selection/known conversations. On restart,
previous operations become `interrupted` and `run_next` is never called and no
engine is built. The factories use `resume_jobs=False`.

Production hosts reserve each conversation before building its engine, including
the bootstrap, with a nonblocking exclusive OS lease in
`conversation-leases/<id>.lock`. Another host receives an error when opening that
engine; on startup, the host (the TUI or Desktop) creates another conversation if
another instance already owns the initial one; the TUI moves only its own pointer
and Desktop the catalog's active one. The lease has no clock-based expiry and is released when
the engine closes or the process dies. A deferred close retains the reservation
until its worker or conductor actually stops. Catalog/pool recovery skips work
with a live foreign lease; an ownerless crash is still recovered as `interrupted`.
Lifecycle mutations retain the reservation until the operation finishes, including
after closing the engine to delete its scope. The lease file lives outside the
deletable scope and is never replaced or removed while in use.

The legacy CLI flags `--workspace`/`--working-directory` only initialize once the
bootstrap conversation given by `--conversation-id`. Engines created later are
restored exclusively from their `ConversationScope`; a new conversation does not
inherit another one's project/folder.

EOF and `shutdown` seal emissions, signal cancellation, preserve recovery, wait
for cooperative workers, unsubscribe from the `EventBus` and close handles. A
callback captured before the unsubscribe does not emit either, because the
session is marked closed first. Failures of `Thread.start`, binding refreshes,
persistence callbacks or cancellation services are fail-soft and leave no pool
slots, sessions or ghost engines. If a worker ignores cancellation, the timeout
does not close its engine while it runs: the release is deferred until the
worker finishes. The timeout is a single global budget; closing the pool does not
re-enter potentially blocked catalog/state ports. The last persisted
active/FIFO snapshot is interpreted as `interrupted` on the next start.

## Integration ports

- Conversation catalog: `ConversationLifecyclePort` keeps `ConversationSummary`
  and `ConversationScope`, and controls active/defaults/title/runtime/delete.
  Delete receives `confirmed=True` only after the exact gate, with a mandatory
  `expected_updated_at`.
- Attachments: `ConversationAttachmentPort` keeps `AttachmentRef` and
  `ContextBundle`; it is the authority for ownership, copy, rollback,
  open/reveal, thumbnail and extraction. `stage` receives the exact batch,
  callback and Event; it must return only after the atomic commit or clean up and
  propagate the cancellation.
- Composition root/runtime: `RuntimeApprovalPort` resolves job approvals by
  job/fingerprint against the durable snapshot; it is mandatory for cloud/job.
- Models: `ModelSettingsPort` keeps `ModelTarget` and `ReasoningEffort`.
- Command catalog: `PublicCommandCatalogPort` keeps `PublicCommandDescriptor`.

The NDJSON boundary serializes real contracts through `to_dict()`. The bridge
declares no mirror stores, models or taxonomies of other subsystems.

The conversation catalog listing uses `include_archived=True` for the sidebar,
but only non-archived summaries are candidates to be active. After
archive/restore/delete the state is reconciled atomically and persistently:
another available conversation is activated, or a new one is created if all of
them are archived. `set_runtime_status` returns the Summary with a new
`updated_at` and the bridge emits `conversation.changed(change=runtime)` only once
per transition, before the corresponding wire state.

Before each turn/tool, the session callback queries
`scope_for(conversation_id)` again, refreshes `engine.conversation_scope` and the
tool resolver, calls `ModelSettingsPort.sync_engine` for model/effort overrides
and reapplies the shared workspace authority. Persisting settings without
refreshing the live engine does not satisfy the port.

While a conversation runs or waits for approval, `model.list`, `model.set` and
`effort.set` answer `busy` and do not mutate live bindings. If the setting was
already persisted and the later refresh fails, the bridge publishes the
authoritative `*.changed` plus `binding_sync_pending`; the next pre-turn retries,
avoiding presenting an already stored value as a rollback.

A successful archive withdraws/closes the session without touching attachments;
an inactive delete withdraws/closes before asking the catalog for the purge.
`model.list`, `model.set` and `effort.set` first create/sync that conversation's
engine, so the port never queries a global inventory that belongs to another one.

## Registered handlers

`BridgeMultiplexer(request_handlers=...)` accepts a `type -> handler` map
(`nexo/bridge/handlers`) so new methods live in `nexo/bridge/handlers/*.py`
without growing `BridgeSession`. The map is checked only once, right before
falling back to the session: the request has already passed the type,
`conversation_id` and known-conversation validation, and it inherits the deferred
engine creation. The registry fails closed when the multiplexer is built if the
type does not exist in `REQUEST_TYPES`, is global or is already handled by a
branch of its own. A handler that raises produces a redacted `error`
`<type>: <Exception>: <detail>` with `id`. The default registry includes the
production handlers of `approval.list` and `approval.get`; their presence
announces `features.approvals`.

## Paginated product history (`history_view: 1`)

`conversation.history.get` reads a conversation's private transcript separately from the bounded memory used by the model. It accepts `conversation_id`, optional `id`, optional `before`, and `limit` between 1 and 50. `conversation.history.page` returns `messages` with stable `id`, `role`, `content`, and optional structural `attachment_refs`, plus `generation`, `total`, `next_before`, and `reset`. The first page contains the newest messages in chronological order with `reset=true`; older pages use `reset=false`. The opaque `generation:seq` cursor expires when history is cleared; stale or cross-conversation cursors return a correlated error without changing turns or approvals.

The latest 10,000 user/assistant messages live in `transcript.sqlite3` inside the private conversation directory and are captured before model context is trimmed. Each serialized page is at most 512 KiB (up to 50 messages, fewer for larger text). Persisted text is redacted and capped at 8,000 characters with a visible `[contenido truncado]` marker when applicable. Attachment references exclude original paths and attachment contents and are validated against their conversation. Initial migration imports only the validated legacy state snapshot and never replays the exchange journal. Clearing deletes the transcript and changes its generation; old state cannot resurrect it if the process exits before saving context. Deleting a conversation purges its private directory, including SQLite and auxiliary files.

`conversation.get` preserves the core `conversation.history` event for compatibility and adds an initial `conversation.history.page` when a transcript exists. Desktop shows a message counter and requests older pages using “Load older messages” or when scrolling to the top of the virtualized list. A backend without the feature retains core history; the client does not request optional pages from it. Reading history never executes tools, interprets instructions, approves actions, or changes terminal mission states.

Assistant messages can include `turn_trace` with the turn ID, status, times in milliseconds, the last 16 phases, and the last 12 tool results. Each result retains its name, status, target, and a redacted excerpt. When `outcome` and `recovery_actions` are stored, Desktop uses them to show the turn's recovery actions. An optional `patch_id` links to its review entry. The TUI and Desktop display the stored trace when a conversation reopens. Older messages remain available with their text and attachments.

## Human maintenance (`diagnostics_actions: 1`)

`diagnostics.action` responds with `diagnostics.action.result`, correlated by `id` and
`conversation_id`, without changing core 0.7. Operations are `license.import`, `license.clear`,
`update.list`, `update.check`, `update.apply`, and `update.rollback`. The import `license` document
is private input (64 KiB maximum), never echoed into results, renderer persistence, or errors.
`LicenseService` enforces signatures and installation binding.

Mutations use two requests: an `approval_required` result issues a random expiring grant and a
written confirmation token. The second request requires the exact `approval_id` and
`confirmation_token`. A grant binds conversation, scope, turn sequence, operation, arguments and
previous state. It is single-use; cancelling never redeems it or mutates files. Changed scope,
turn, previous license, or package invalidates approval. The backend must be idle and holds locks
across validation and effect. Process restart invalidates pending grants. License removal requires
`CONFIRM-CLEAR-LICENSE`.

The updater is **offline and runtime-only**, not Electron self-update. `update.list` discovers up
to 30 valid `<package_id>.zip` + `<package_id>.json` pairs in `<data_dir>/updates`.
`update.check` uses `ReleaseUpdater` for hash, version, compatibility and declared signature checks,
without network discovery. Its `signature_status` explicitly reports unsigned files. The renderer
cannot supply paths: package IDs are simple names, and links/reparse points are rejected.

Applying or rolling back requires launcher configuration `NEXO_MANAGED_RUNTIME_ROOT` pointing at
an **inactive separate installation**. It must contain `.nexo-runtime-installation.json` with
`{"schema":"nexo.managed_runtime","product":"nexo-agent","version":"X.Y.Z"}`. Loaded code,
the current executable, project/user data, and linked paths are protected. A `.nexo-runtime-active`
marker blocks mutations; the launcher must maintain it while running that installation. Signed
ZIPs must carry the new marker in `payload/`. An immutable snapshot is copied and reverified before
`ReleaseUpdater.apply`; Desktop never enables unsigned application. The existing durable index
supports rollback after service restart. `version` names the update to undo, never a path.

Without a managed target, source and Electron packages report `managed_runtime_not_configured`,
allow local verification, and reject apply/rollback as `unavailable`. This does **not certify a
public download channel or Desktop updates**; those require separate distribution/launcher work.

## Library package management (`library_actions: 1`)

`library.action.prepare` and `library.action.commit` answer `library.action.result` (`LibraryActionResult`),
correlated by `id` and `conversation_id`. `action` accepts `install_extra`, `install_skill`, `remove_extra`
and `remove_skill`; the target is always that conversation's open project and the engine must be idle.
To install, the renderer sends no paths: it asks the main process for the native ZIP dialog, which sends
`prepare` with `archive_path`. The backend copies the ZIP into a temporary snapshot (1 GiB maximum, 20,000
entries, no duplicate paths or links), reads only `manifest.json` and returns the preview: id, name,
version, SHA-256, size, files, declared tools and trust level (the hash does not establish authorship). To
remove, `item_id` is given; only project Skills and installed extras can be removed.

The preview carries `status = "approval_required"`, a single-use expiring `approval_id` (5 minutes) and the
exact `confirmation_token` (`<action> <item_id>`). `commit` requires that pair and `approved`;
`approved=false` consumes the approval and answers `cancelled` without changes. The approval is bound to
the session, conversation, project, action, id, version and digest; the reviewed snapshot is installed,
not the current file, and a removal is refused if the package changed. Installation reuses
`SkillInstaller` and `ExtraManager` under the workspace mutation lock and rolls the target back if
registration fails. Errors expose only the exception class: package metadata is untrusted. No package code
is downloaded, imported or executed.


## MissionExtras: Plan readers (`mission_extras: 1`)

Conversation requests `mission.subagents.get`, `proc.list` and `patch.list` are
read-only. All accept `id` and `conversation_id`; only `mission.subagents.get`
also accepts an optional `mission_id`, which must belong to that conversation's
index or live mission. Without this filter it returns the latest recorded
results among the runtime's 100 most recent jobs. Unrecorded internal subagent
progress is not inferred.

The correlated response is `mission.extras.snapshot` with `extras`: `kind`
(`subagents`, `processes` or `patches`), boolean `available`, `reason` (code or
null), boolean `truncated`, `job_id` (string or null), and up to 24 `rows`.
`available: true` with empty rows means empty; false means an unavailable source.

- Subagents: `task_id`, `role`, `state`, `summary`, `proposed_patch`.
  States: pending/running/completed/blocked/failed/cancelled/unknown. Only the
  existence of a staged proposal is exposed, never its contents or authority.
- Processes: `id`, `command`, `state`, `exit_code` (integer or null).
  States: running/exited/failed/cancelled/unknown. Only the current conversation's
  shell_runner manager is read, without creating one. History is ephemeral.
  Optional `log_tail` contains up to 2000 redacted characters of recent output.
- Patches: only ids observed by the current session, not the global store:
  `patch_id`, `applied_at`, `file_count`, `validation`
  (passed/failed/pending/unknown), `rollback_status`
  (none/rolled_back/rollback_failed/unknown). No paths, hashes or diffs.

Strings are redacted and absolute personal paths removed; ids <=128, roles <=80,
summary/command <=600 characters. Electron drops undeclared fields. Core 0.7 and
`ANNOUNCED_FEATURES` stay unchanged; the extension is advertised only when all
three handlers are registered. There are no new actions, consents, grants,
process start/stop operations.

Plan reports reuse `mission.report.get`/`mission.report` from `mission_catalog: 1`.
They display and download the actual bounded Markdown projection summary,
without inventing report files. Plan loads on mount, supports refresh and polls
the three snapshots every 5 seconds without overlapping requests; switching
conversations or closing the panel aborts waits and removes listeners. Reports
are not requested on every poll.

### Process output (`process_output: 1`)

`proc.subscribe` and `proc.unsubscribe` accept `id`, `conversation_id` and
`stream_id` (1..64 ASCII alphanumeric characters, hyphen or underscore).
Correlated `proc.stream.status` replies carry `stream_id` and `active`. There is
one subscription per conversation: a new one replaces the previous one; stale
unsubscribe requests cannot cancel a newer stream. Both handlers must be
registered to advertise the feature. Subscribing observes the manager without
starting a process.

`proc.output` carries `conversation_id`, `stream_id`, `proc_id`, increasing
`sequence`, `lines`, `dropped`, `state`, and integer or null `exit_code`.
Output is coalesced in 150 ms windows: up to 24 processes, 32 lines and 4096
characters per process/window, each line at most 1000 characters. Latest output
is retained; `dropped` counts omitted or trimmed lines. There is no replay:
`proc.list` provides a redacted tail for processes already running.

Plan retains at most 24 processes and 80 lines/8000 characters per process,
shows output loss and actual terminal states, correlates conversation and
stream, and rejects repeated sequences. It resubscribes on scope change and
unsubscribes on unmount, conversation switch or disconnection. A failed stream
falls back to a clearly labelled snapshot. Session close removes the observer
and stops the worker when no consumers remain.

## Model management (`model_management: 1`)

`model.action` accepts `operation` (`status`, `connection`, `download`, `benchmark`, `fallback`) and returns `model.action.result`, correlated by `id` and conversation. Listing never contacts providers. Connection checks respect cloud policy; benchmarks send a fixed local prompt and skip remote profiles. Downloads use only the loopback Ollama API, without shell or redirects. Downloads, fallback changes and cloud connection checks require a single-use grant with a five-minute TTL and the `models` token, bound to the operation, configuration and conversation. Fallback order reuses ModelConfigManager and persists without enabling cloud.

The existing `permission.warning` event with `mode: ask` reports `permission_degraded`: the bridge first emits `permission.change` to ask. The dialog only acknowledges the warning; it never re-enables Automatic.

## Update channel (`release_channel: 1`)

`release.channel` accepts `operation` (`check`, `prepare_download`, `download`) and returns `release.channel.result`, correlated by `id` and conversation. It is a notice plus a verified download, never a self-install: it does not launch the installer, touch the license or data, poll, or use the network at startup. Every network step is an explicit user action and there is no default repository: the user types `repository` (`owner/repo`).

- `check` (`repository`, `target`, `current_version`, optional `package_format` `deb`, Linux only): queries `releases/latest` and the same release's `SHA256SUMS.txt`. Returns `current` (nothing new), `available` with `candidate` (`repository`, `version`, `release_url`, `asset_name`, `size`, `sha256`, `target`) or `failed` with `reason`. A new check replaces the previous candidate, even when it fails. The main process sets `target` and `current_version` (platform, architecture and `app.getVersion()`); the renderer does not send them.
- `prepare_download` (`output_dir`): only the main process emits it, after a native folder dialog; the renderer never sends paths. It checks that the folder is absolute, local, existing, link-free, writable, free of a previous installer and large enough. Returns `approval_required` with `destination`, `approval_id`, `confirmation_token` (`download <version>`) and `expires_at`.
- `download` (`approval_id`, `confirmation_token`, `approved`): redeems the grant (single use, five-minute TTL, bound to conversation, repository, the exact offer and folder) and downloads the candidate the host retains; the renderer never supplies a URL, name or path. Returns `downloaded` with `download` (`path`, `sha256`, `size`), `cancelled` when `approved` is false, or `failed`.

The host keeps the offer in memory (30 minutes, one per conversation). The download validates the GitHub channel URL without following redirects out of it, bounds `Content-Length` and the total (1 GiB, 30 minutes), requires the `SHA256SUMS.txt` SHA-256 (and GitHub's API digest when exposed), writes a temporary file in the folder and publishes it atomically without overwriting. A SHA-256 from the same channel proves byte integrity, not publisher identity: there is no signature or publisher verification. Failures are closed: `reason` is a stable code (`invalid_repository`, `unsupported_target`, `unsupported_format`, `invalid_version`, `repository_not_found`, `rate_limited`, `server_error`, `http_rejected`, `network_unreachable`, `no_stable_release`, `asset_missing`, `checksum_missing`, `checksum_mismatch`, `download_limit`, `release_rejected`, `no_candidate`, `approval_invalid`, `invalid_destination`, `destination_link`, `destination_unwritable`, `destination_exists`, `insufficient_space`, `busy`, `failed`), never network text or paths. Operations run on their own thread without occupying the conversation queue and never overlap per conversation (`busy`). This version emits no progress and cannot cancel a running download.

## Memory actions (`memory_actions: 1`)

`memory.action` (`status`, `dream`, `forget`) returns `memory.action.result`. Listing does not mutate state; Dream forces the existing local cycle and forgetting removes only the pattern whose full digest was confirmed. Both require a single-use grant with a five-minute TTL and a typed `dream`/`forget` token. Changing a pattern invalidates its selection; indices and paths never authorize deletion. A binding reservation prevents overlap with turns. This does not enable egress, remote delegation or vision models.

Review checkpoints are indexed in private storage per conversation and workspace. Restart revalidates them against PatchRecordStore; restoration requires a new grant. Persistent pre-images remain opt-in (`NEXO_PATCH_SNAPSHOTS=1`); without them a checkpoint keeps its history with restoration disabled.

Model dispatch is stored in `provider_egress.jsonl` (rotated and redacted), including calls without a turn observer. It stores the provider/model, endpoint origin (scheme, host and port), purpose, categories, single-use grant expiry when applicable, and outcome. It excludes prompts, paths, attachments, and credentials. If the grant expires while the attempt is being recorded, the journal records the block before data reaches the adapter. `provider_egress_scope: persistent` distinguishes this history from the in-memory attachment port. Failure to open the journal blocks cloud dispatch.

## Resume missions (`mission_controls: 1`)

`mission.resume` accepts `mission_id` and returns `mission.resume.result` with its job and state. Only a mission registered to the conversation is accepted; the server resolves its job. It reuses `resume_job`, which rejects terminal states and pending approvals. A conductor scoped to that job continues its steps through existing risk, permission, budget, lock and license gates; it does not enable the global conductor or execute other jobs. Closing the session requests cooperative cancellation of a live continuation. The catalog and `mission.get` project the resumed job.

The user command `/resume <job_id>` makes the job ready for the next runtime tick. It does not replace `/approve` or resolve a pending human decision.

## Local plugins (`plugin_management: 1`)

Library reuses `library.action.prepare`/`library.action.commit` with `install_plugin`, `remove_plugin`, `enable_plugin`, `disable_plugin`. Only the native dialog supplies the ZIP; it contains one Python module with a literal MANIFEST and optional README/LICENSE. Limits are 2 MiB compressed and 512 KiB expanded. Preview and installation never import code. Managed storage is private and distinct from `nexo_plugins/`; installing leaves the plugin disabled.

Enabling and disabling require the existing single-use grant, TTL and typed token bound to the validated source SHA-256. At startup, PluginLoader rechecks manifest, quarantine, allowlist and consent digest before import. Changed code does not inherit consent. Python runs with the user's permissions: there is no plugin isolation or granular permission enforcement; the UI states this before confirmation. Enable, disable and removal changes require restarting to affect code already loaded. There is no remote registry or marketplace.

## Approval center (`approval_controls: 1`)

Inbox reads `approval.list` and revalidates each selection with `approval.get`. `approval.action` / `approval.action.result` with `operation: open` presents the exact job in its conversation without changing it or granting permission; approve/reject keeps the original turn_id, job_id, fingerprint and token. Continuation executes only the selected job. The queue shows source, project, date and server-assessed risk; unassessed risk is labelled explicitly.

For requests from the existing MCP broker, `open` returns `approval_required`: tool, risk class, payload hash and TTL. Private args never enter the queue. `approve`/`reject` requires grant_id and a typed token bound to that snapshot and conversation/project instances. The grant expires after five minutes, is consumed once and never extends the broker's original TTL. Dismissing confirmation grants nothing. This controls Nexo's broker; external MCP server configuration belongs to its separate delivery.

`mission.cancel` → `mission.cancel.result` (`mission_controls: 1`): cancels only the job linked to the conversation's mission. Returns `cancelled`, or `cancel_requested` while the executor acknowledges STOP. Terminal states cannot be reopened.

### Full package review in Library

`LibraryActionResult.review` includes `source` (`local_zip` or `installed`),
`origin`, `destination`, `files` at the destination, `archive_files`,
`state_files`, and `permissions`. Permissions include every declaration for
a skill (`tools`, `tool_scopes`, `allowed_modes`, `scope`, `requires`, and
`resources`) or the Python execution permission for a plugin. The result
supports up to 512 tools with 128 characters each, 20,000 file entries, and a
256 KiB plan. The server rejects plans that exceed these limits in full.

The server serializes an immutable plan and binds the grant to its revision and
the fingerprint of the destination and registry. The client returns only
`approval_id`, the typed `confirmation_token`, and `approved`. Changes to the
destination, undeclared files, or the registry invalidate the commit and consume
the grant. Installation uses the verified copy captured during preparation.
Clients enable confirmation only after receiving `review`. Existing request
and event types and the top-level JSON contract stay compatible.

### Interrupted checkpoint decision

The TUI bridge offers the active conversation's checkpoint after acquiring
its lease. The offer uses `runtime.status` with `status: interrupted`,
`recovery: true`, and an `operation_id` starting with
`recovery:checkpoint:choose:` (Resume or Discard) or
`recovery:checkpoint:discard:` (Discard only). The UI distinguishes these
prefixes from other recovery signals. The `recovery` kind of `activity`
includes the job ID in `payload.job_id`.

`recovery.decide` takes `id`, `conversation_id`, the exact offer
`operation_id`, and a `decision` of `resume` or `discard`. ACK accepts the
operation. Its outcome arrives through `runtime.status`, `conversation.scope`,
or `error`. A settled recovery `activity` carries the job status or `discarded`
in `payload.status`. Changing a path identified by the job or changing the
scope's permissions or directories invalidates the previous offer. To cancel it, use `cancel` with the operation ID in `turn_id`.
Older checkpoints without a verifiable fingerprint and orphaned checkpoints
can be discarded. The bridge records the discard on disk before clearing the
marker. The Desktop sidecar retains its existing startup behavior.
