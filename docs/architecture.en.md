# Nexo architecture

🌐 [Español](architecture.md) · **English**

Technical reference for how Nexo is built inside: surfaces, the turn cycle, the
mission runtime, context retrieval, persistence and a map of the code. You do not
need to read this to use Nexo; start with the
[getting started guide](guide/getting-started.en.md).

## Overview

Nexo is a local-first agentic runtime written in Python (package `nexo/`). Every
user face talks to the same engine and respects the same policies:

```text
 Desktop (Electron) ──NDJSON stdio──┐
 Terminal (TUI Textual) ────────────┤
 Web Console and dashboard ──HTTP───┼──►  Nexo engine     ──►  model providers
 Local HTTP API (loopback) ─────────┤     (turns, missions,     (Ollama, llama.cpp,
 Editors (MCP stdio) ───────────────┘      tools, risk,          OpenAI-compatible,
                                           memory)               Anthropic)
```

- **One permission policy.** `PermissionModePolicy` applies the same
  `ask` / `accept_edits` / `automatic` matrix in chat, runtime, tools, Desktop,
  CLI, HTTP and MCP (see
  [contracts/conversation-filesystem.en.md](contracts/conversation-filesystem.en.md)).
- **Risk before acting.** Every action is classified by risk class and goes
  through approval when required ([security-model.en.md](security-model.en.md)).
- **Evidence.** Tools record redacted evidence; missions only close with
  observations that back the objective.
- **Local by default.** The cloud, GitHub and the real network are opt-in, with
  policy and approval.

## Surfaces

| Surface | Entry point | Contract |
|---|---|---|
| CLI | `nexo` (`nexo/cli.py`) | [guide/commands.en.md](guide/commands.en.md) |
| Unified terminal | `nexo run` / `nexo ui` (`terminal_face*.py`, `tui.py`) | [guide/terminal.en.md](guide/terminal.en.md) |
| Local HTTP API | `nexo run --http-port` (`http_server.py`, `http_routes_*.py`) | [contracts/local-http.en.md](contracts/local-http.en.md) |
| Web Console and dashboard | `GET /console`, `GET /dashboard` (`console_web.py`, `dashboard.py`) | [guide/console.en.md](guide/console.en.md) |
| Desktop | `nexo bridge` sidecar (`nexo/bridge/`) | [contracts/desktop-bridge.en.md](contracts/desktop-bridge.en.md) |
| MCP | `python -m nexo.mcp_server` | [contracts/integrations.en.md](contracts/integrations.en.md) |

MCP and HTTP run in separate processes and share state through files; see
[mcp-http-contract.en.md](mcp-http-contract.en.md).

## The turn cycle

Before calling the model, Nexo:

1. updates the project index incrementally;
2. classifies the intent with a lightweight router;
3. decides whether it can answer without the model or needs to retrieve context;
4. retrieves the most relevant files and chunks;
5. builds a local execution strategy and the expected output;
6. runs a local pre-reflection to validate evidence and risks;
7. assembles a context package with the project summary, key folders and exact
   chunks;
8. if `deep_analysis_enabled` is on and the task needs it, runs a deep analysis
   before the final call;
9. checks the total token budget before calling the model;
10. validates the answer and, if it finds problems, generates a self-revision;
11. runs the safety monitor before enabling a patch or an action.

The `LearningProfile` tunes this flow with persisted data: `module_risk_scores`
(prioritizes modules with a history of revisions, rollbacks or failures),
`regression_flags`, `intent_weight_overrides` and preferences such as
`prefer_dependencies_early`, `prefer_compact_responses`,
`prefer_applicable_diffs` and `prefer_cloud_for_tasks`.

If `show_reasoning` is on for the session, the answer includes a
`<reasoning_phase>` block with the interpretation, files read, strategy and
iterations, without dumping file contents.

### The `reasoning_effort` contract

| Level | When | `max_loop_iterations` |
|---|---|---|
| `none` | rule-based deterministic answer | 0 |
| `low` | short query without retrieval | 1 |
| `medium` | general technical query or code search | 2 |
| `high` | `fix_request`, `stack_trace_o_error`, `analisis_estructural` | 3 |
| `xhigh` | long query or an area with a high risk history | 4 |

`xhigh` keeps the primary dependency BFS depth at 3, like `high`, to avoid context
explosions. What grows is `max_files` and the priority of risky modules; it can
only trigger a bounded expansion up to depth 4 when a deep investigation
justifies it. `/effort high` forces it for the next turn.

### Per-turn agentic layer

Besides the persistent runtime, Nexo runs a bounded agentic *prepass* before the
main answer when the `reasoning_effort` allows it:

1. builds an `AgentGoal` from the interpretation, route, strategy, learning memory
   and retrieval;
2. generates a deterministic plan with `AgentPlanner`;
3. runs one or two low-friction actions with `ActionRegistry`;
4. stores truncated, redacted observations;
5. persists `AgentRuntimeState` in `state.json` and `workflow_trace.jsonl`;
6. hands the observed context to the normal answer cycle.

Write actions only prepare a `PendingPatch`; applying it happens from the mission
with a snapshot, verification and rollback. If the prepass and the
`ResponseCycle` both produce a patch in the same turn, the `ResponseCycle` one
wins and the `persistent_job_bridge` artifact marks `patch_conflict=true`. The
adapter between both worlds is in
[contracts/action-bridge.en.md](contracts/action-bridge.en.md).

### Native per-turn tool loop

When the alias resolves to a provider with native tool support, the turn can
enter a `TurnToolLoop`: every step is a normal model call carrying a frozen
tool manifest, observations arrive redacted and bounded, and the loop ends with
`approval_required` (it never self-approves) when a tool needs human
confirmation.

- **Mode-scoped exposure**: tools declare `allowed_in_modes` using the mission
  vocabulary (`BUILD`/`DEBUG`/...). The seam translates the Spanish
  conversational mode: `programacion` → `BUILD` and `depuracion` → `DEBUG`;
  other modes only announce read-only tools. Announcing is not executing: the
  central permissions (`ask`/`accept_edits`/`automatic`) and the external
  surface backstop still decide whether the tool runs or cuts the turn.
- **Windowed reads**: `read_file` accepts `start_line`/`end_line` (1-based,
  inclusive) and returns numbered lines plus the file's total; when a rangeless
  read is truncated, the footer suggests the window. In `.py` files, if the
  range end falls fewer than 20 lines from the close of the enclosing function
  or class, the range expands automatically to close it and a footer lists the
  symbols called or imported in the block (fresh AST of the file itself, not
  the indexed graph).
- **Rich schemas**: `ToolSpec` hint-maps compile to JSON Schema with
  `float`/`number`, typed lists (`list[string]` → array with `items`) and
  literal unions as `enum`, plus per-parameter descriptions
  (`param_descriptions`) for the critical tools.
- **Live telemetry**: every tool call in the loop emits a `tool_loop` stage
  `ProgressUpdate` that reaches the CLI, the TUI and Desktop's phase pill live
  (`Ejecutando find_references (2/8)...`); the forced final call (exhausted
  iterations) streams its output text. Intermediate steps do not stream to
  avoid phantom fragments.
- **Lean prepass**: when the alias speaks native tools, the assembled context
  becomes lean — user mentions plus a compact index of candidate paths with
  their symbols (`path: symbol:line kind`) — instead of the raw bodies from
  retrieval/pipeline; the input budget is left for the loop's real
  observations.
- **Loop-breaker**: a read repeated with identical arguments is not
  re-executed: the harness answers with a steering note so the model switches
  tools. Effect-bearing tools (tests, writes) always re-execute and a
  successful write invalidates the read memory: the edit → test → fix cycle
  stays intact.

### Subagents with full evidence and the parent's board

Each subagent's tool mini-loop now keeps the whole conversation: the final JSON
report reasons over the complete observations (rebalanced to a collective
16,000-character budget shared across the executed tools) instead of a
truncated summary, and every result batch carries its assistant antecedent.
When a `proposed_patch` fails to materialize because a SEARCH block does not
match, the subagent gets one repair round showing the file's real numbered
lines before its work is discarded. Before dispatch, every subagent receives a
parent evidence board (paths already read per the ledger plus symbol
signatures from the graph, no bodies) so it does not repeat reads from the
first iteration.

### Mission decider with native submission

`JobStepDecider` no longer depends on handwritten JSON alone: when the
provider speaks native tools, the decision arrives through the
`submit_decision` tool with a constrained schema (enum of `status` and
`action_type`), and the downstream validation (status, actions, anti-loop
hardening) is the same for both paths. A native-path failure falls back to the
usual JSON retries; the deterministic fallback remains the last layer.

## Missions and the persistent runtime

Nexo creates an `AgentJob` for every durable objective. A job has a state
(`queued`, `planning`, `awaiting_approval`, `running`, `validating`, `repairing`,
`blocked`, `failed`, `completed`, `cancelled`), priority, an `autonomous` flag, a
serialized plan, a pending patch, working memory, semantic checkpoints,
artifacts, affected paths, traces and a final result.

The runtime:

- picks the next job by FIFO + priority + operational memory;
- plans with `JobPlanner`, runs one step per tick, stores the result in
  `JobWorkingMemory` and asks `JobStepDecider` for the next action;
- stores a `SemanticCheckpoint` after actions, evaluations and resumes;
- retries an invalid JSON output from the model before blocking the job;
- blocks on budget (`llm_token_budget`, 24 000 estimated tokens by default) with
  `llm_token_budget_exceeded`;
- pauses non auto-approvable actions in `awaiting_approval` (`/approve`,
  `/cancel`);
- in `autonomous=True` jobs only auto-approves low-risk actions (`read_file`,
  `list_dir`, `search_repo`, `inspect_inventory`, `run_tests` and the
  `propose_patch` preview);
- validates the closure with `JobObjectiveEvaluator` and `ObjectiveEvaluator` on
  evidence before marking `completed`
  ([validation-profiles.en.md](validation-profiles.en.md));
- records approval, patch, repair, drift, decision and state change events.

`POST /tick` on the HTTP API runs a bounded step: plan, run an action, observe,
decide or evaluate the closure, without infinite loops inside a single tick. In
daemon mode (`--daemon`) the tick runs in the background; runtime mutations are
serialized with an `RLock` (`AgentRuntime._mutation_lock`) when the daemon thread
and the HTTP server thread coexist.

### MissionMode

| Mode | Orientation |
|---|---|
| `EXPLORE` | read, search and explain |
| `PLAN` | strategy, risks, criteria and next steps |
| `BUILD` | safe changes with risk policy, checkpoints and validation |
| `REVIEW` | architecture, quality, debt and risks |
| `DEBUG` | error diagnosis; can propose or apply a fix depending on permissions |
| `AUTONOMOUS` | full mission with context, plan, actions, validation, repair and report |

`EXPLORE`, `PLAN` and `REVIEW` are read-only modes: they block effectful actions
(`mission_mode_read_only`) and require switching to `BUILD`, `DEBUG` or
`AUTONOMOUS` to run them; everything remains subject to permissions and
approvals. Typical sequences: review `EXPLORE → REVIEW`; plan `EXPLORE → PLAN`;
debugging with a patch `EXPLORE → DEBUG → PLAN → BUILD`; autonomous fix the
same, with internal `VALIDATE`, `REPAIR` and `REPORT` phases.

Every job keeps a persisted `MissionTodo`; `/status`, the dashboard, reports and
restored jobs show progress, evidence, risks and links to checkpoints.

### Conflicts between missions

When two missions want to touch the same thing, the default strategy is safe
(`plan_without_write`). `wait` leaves the mission as `waiting_for_lock`;
`cancel_blocked` cancels the blocked mission without touching the lock owners;
`merge_plan` prepares a reconciliation plan with approvals and never applies
changes on its own; `retry_after_release` asks for the lock again only if it is
already free.

### Governed worktrees

`/worktrees create <branch> [base_ref]` prepares `git worktree add -b ...` under
`<repo>.worktrees/`, and `/worktrees remove` prepares the cleanup without
`--force`. Both become a pending `SHELL_GIT_WRITE` action with the strict
`git worktree` confirmation. A mission can run inside a worktree with
`/mission new ... --worktree <name>` or `worktree_name` over HTTP; the runtime
rebuilds the path and blocks external or missing paths. `/mission cleanup <id>`
prepares the removal of a finished mission's worktree.

## Context retrieval

Local indexing stores per file: path, size and date; a relevance score from 0.0
to 1.0; importance (`critical`, `important`, `supporting`, `accessory`); type and
structural category; dependencies; keywords; a short summary; and references to
chunks per function, class or section.

- Code is not stored in `index.json`: it lives in separate files under `chunks/`.
- The inventory respects the project's `.gitignore` (with `pathspec`, or a simple
  fallback if it is missing).
- Embeddings (`sentence-transformers`, `[semantic]` extra) are optional; without
  them the offline `HashEmbeddingBackend` is used.
- The **code graph** is an index derived from `inventory.py` and `chunker.py`: it
  speeds up retrieval, computes impact before a patch and feeds GraphRAG
  (opt-in). It is not a source of truth and does not block startup; if it is
  missing or fails, Nexo falls back to the normal BFS. Benchmark in
  [graphrag-benchmark.en.md](graphrag-benchmark.en.md).
- The graph indexes **Python** (`ast` module) and, with the `[graph-ts]` extra
  (`tree-sitter`), also **TypeScript/JavaScript** (`.ts/.tsx/.js/.jsx`): symbols,
  imports/re-exports (with `tsconfig` aliases), calls and JSX, inheritance and
  tests (`*.test.*`/`*.spec.*`). Without the extra it indexes Python only,
  exactly as before (`NEXO_GRAPH_TS_ENABLED=0` also turns it off). Cross-language
  mirror contracts (e.g. `desktop/src/shared/protocol.ts` cites
  `nexo/bridge/protocol.py` in a comment) are linked with a low-confidence edge,
  so `impact_surface` of a `.py` reaches its TypeScript mirrors; "importer"
  metrics stay within one language.
- **Graph-backed navigation** (no LSP server, no subprocess): the read-only tools
  `goto_definition`, `find_references`, `workspace_symbols` and `document_symbols`
  (and the same `LspManager` methods) answer from the graph, with a per-result
  `confidence`. References come from calls, inheritance and importers (not an
  exhaustive text search); `hover` is still unavailable. `line`/`column` are
  1-based.

## Project instructions

`NEXO.md` is the main source of versionable human rules (`nexo init` creates a
starting point). Load priority:

`NEXO.md > AGENTS.md > CLAUDE.md > CODEX.md > README.md`

Nexo loads the first one it finds, records why and does not duplicate the
secondary ones. `operational_memory.json` (unversioned local learning) and
`system_card.md` (observed agent health) are separate concepts.

## Memory and the Dream cycle

`/compact [focus]` summarizes the history and previous summary with `local_fast`
into four sections: goal, files, decisions and errors. It preserves the four
messages preceding the command, including attachment references. The command and
its note enter the visible transcript without displacing that tail. Summary and
tail persist across sessions. Direct `ConversationMemory.compact()` calls still
clear history unless `keep_recent` is supplied. A failed manual compactor leaves
the existing memory in place.

Initial turn preparation attempts automatic compaction when the prompt exceeds
82% of its input budget and at least eight messages remain. It emits `compact`
progress, retains the latest four messages, and rebuilds the prompt and budgets
before cloud rebaseline. It attempts this once per turn; fallback preparations
never compact. Model or format failures use the previous summary and deterministic
extracts; cancellation propagates. Trimming without an LLM retains file paths,
backtick symbols and errors alongside each 220-character extract: at most 12
anchors and 300 characters per extraction, with secrets redacted. The final
summary remains bounded by `summary_max_chars` (2500 by default).
The next prompt uses that full summary budget, subject to the overall input
budget; it does not preemptively reduce the summary to its last 1200 characters.

Both compactors add redacted registry evidence to the files section, prioritizing
it when fitting the budget: up to 20 paths from the latest 200 successful records
whose source is `turn_tool_loop`, `turn_prepass`, `response_cycle` or
`agent_runtime`, plus paths from the latest ten patch records. Already listed
paths are deduplicated; the budget can truncate details. The ledger is shared by
the profile and has no `conversation_id`: these are recent profile records,
not exclusive attribution to the current conversation.

Nexo reflects every few turns and consolidates memory in an internal cycle called
Dream. Dream is not a command, but `/dream-status` shows its state. It
consolidates patterns from `memory.jsonl`, `reflections.jsonl` and
`workflow_trace.jsonl` into `dream_state.md`; `system_card.md` summarizes the
operational behavior, the rollback/revision rate and fallback usage.

## Persistence and traceability

Per project, under `.nexo_data/<project-id>/`:

| File or folder | Contents |
|---|---|
| `state.json` | history, summary, mode and the turn's last agentic state |
| `index.json`, `chunks/`, `summaries/` | structural index, chunks and hierarchical summaries |
| `memory.jsonl`, `reflections.jsonl` | conversation journal and reflections |
| `dream_state.md`, `system_card.md` | memory consolidation and agent health |
| `artifacts/workflow_trace.jsonl` | `router → retrieve → dream → reflect → call_model` trace and agentic traces |
| `jobs/<job_id>.json`, `missions/<mission_id>.json` | persistent jobs and missions |
| `events.jsonl`, `jobs/events.jsonl` | persistent events |
| `operational_memory.json` | recurring failures, repairs and preferences |
| `reports/` | mission reports (`report.md`, `report.json`, `safe_diff.patch`, `timeline.jsonl`) |
| `activity.log` | activity log |

Conversations, attachments and each conversation's scratch space live in the
native data root (see [configuration.en.md](configuration.en.md#where-nexo-stores-its-data)).

Action outputs, raw model responses and observability views go through local
redaction of keys (`api_key`, `token`, `secret`, `password`, `authorization`) and
long high-entropy tokens before being stored or shown.

## Code map

Summary by subsystem of the `nexo/` package (not exhaustive):

```text
nexo/
  cli.py                      `nexo` CLI and subcommands
  core.py · engine_services.py · engine_creation.py · app_factory.py
                              engine (service container + facade)
  turn_coordinator.py · core_turns.py · turn_*.py
                              turn orchestration
  intent_classifier.py · router.py · strategy.py · pipeline*.py · planner.py
  response_cycle*.py · prompting.py · prompt_profiles.py · prompt_cache.py
                              answer cycle and prompting
  agent_runtime.py · agent_loop.py · agent_actions.py · agent_action_*.py
  action_bridge.py · action_contracts.py · jobs.py · job_*.py · mission_*.py
  objective_evaluator.py · subagents.py
  runtime/                    lifecycle, execution, scheduler, approvals, reports
                              mission and job runtime
  model_caller.py · model_selection.py · model_config_manager.py · model_inventory.py
  llm_providers/              ollama, llama.cpp, OpenAI-compatible, Anthropic
                              models and inference
  inventory.py · retrieval.py · embeddings.py · chunker.py · code_graph.py · graphrag.py
  code_graph_ts.py · graph_navigation.py
                              context retrieval (TS/JS graph and navigation)
  conversation_*.py · filesystem_scope.py · live_file_search.py · file_extraction.py
  attachment_*.py             conversations, working folders and attachments
  permission_policy.py · risk_policy.py · safety_monitor.py · shell_runner.py
  execution_isolation.py · redaction.py · credentials.py · approval_grants.py
                              security and approvals
  commands/ · command_catalog.py · plugin_*.py
                              public commands and plugins
  http_server.py · http_routes_*.py · http_handlers/ · console_web.py · dashboard.py
                              local HTTP API, Console and dashboard
  bridge/                     Desktop NDJSON sidecar
  mcp_server.py · mcp_adapter.py · editor_integrations.py
                              MCP and editors
  terminal_face*.py · terminal/
                              terminal face
  skills/ · extras/           declarative Skills and optional extras
  licensing.py · license_usage.py · updater.py · beta_readiness.py · doctor.py
                              license, updates, product-check and doctor
  learning*.py · operational_memory.py · dream_scheduler.py · meta_reflector.py
                              learning and memory
  validator.py · patcher.py · post_patch.py · patch_*.py
                              validation, patches and rollback
  surgical_edits.py           SEARCH/REPLACE blocks: parser and tolerant matcher; the patcher
                              materializes them to full content before building the PendingPatch
  prompt_cache.py · compaction.py
                              static prompt + cacheable-prefix boundaries, and /compact
  defaults/                   packaged default models.yaml and risk_policy
desktop/                      Electron app (see desktop/README.en.md)
integrations/                 VS Code and editor MCP contracts
extras/                       historical extras material
tests/ · scripts/ · benchmarks/ · pruebas-nexo/
                              suite, gate, benchmarks and test bench
```

Known structural debt and the hotspots that must not grow without justification
are in [contracts/architecture-baseline.en.md](contracts/architecture-baseline.en.md).


Chat turns and subagents also share a [JSON text transport](text-tools.en.md), converted to the same ToolCall contract before registry execution.
