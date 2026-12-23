# Nexo in the terminal

🌐 [Español](terminal.md) · **English**

The terminal is the most direct way to work with Nexo: conversation and status
panels on the same screen, without leaving your console.

## Start

```powershell
nexo run      # terminal face (needs a TTY and nexo[tui])
nexo ui       # terminal face (needs a TTY and nexo[tui])
```

The full-screen face uses [Textual](https://textual.textualize.io) and comes as an
extra:

```powershell
pip install -e ".[tui]"
```

Without the extra, without a real interactive terminal or inside CI, Nexo does
not block: `nexo run` and `nexo ui` explain what to install and exit with code 2;
for one turn with no interface use `nexo exec`.

When the conversation has a pending checkpoint, Nexo opens **Trabajo interrumpido**
(Interrupted work). Choose **Reanudar** (Resume), **Descartar** (Discard), or
**Mas tarde** (Later). Focus starts on Later. If Nexo cannot verify the checkpoint's
scope, permissions, or files, discard is the only available decision. After
choosing Later, reopen the TUI to decide.

## The terminal face

The header shows project, conversation, model, effort, provider and pending items.
Navigation offers **1 Home, 2 Chat, 3 Inbox, 4 Review, 5 Missions, 6 Library,
7 Memory, 8 Activity and 9 Settings**. Runtime labels are currently Spanish.
Chat has a multiline composer. Settings groups models, credentials, cloud,
isolation, execution, appearance, release channel and license.
The terminal opens on **Home** with recent conversations. The first message
sent from Home creates a conversation. Messages sent from Chat go to the open
conversation.

All nine sections connect to the bridge. Models, Diagnostics, Graph,
Attachments, Permissions and Conversations also have auxiliary screens.
Submitting from another section opens Chat so the reply is visible.

The 34-column context panel shows mission stage and completed steps, pending
approvals and processes. It loads on connection and follows bridge events,
without periodic polling.
At 120 columns and wider it appears alongside the content. From 84 to 119
columns Ctrl+B opens an overlay. Below 84 it opens a drawer.
The approval dock stays above the prompt at every width.

Useful details:

- **Progressive startup.** The screen appears while the engine and catalog
  load. The composer keeps your draft until you can send it.
- **Live answers.** The draft renders Markdown as tokens arrive; the final
  message replaces it when the turn ends. Press Enter or click to expand
  steps and tool results. Markdown links are displayed as text.
- **Composer.** It grows to six lines. Pasting multiple lines does not send
  them. Up and Down recall history from the first or last line. Type `/`
  for the conversation's command catalog, or `@` and relative paths for
  suggestions from the primary directory. Tab inserts a suggestion without
  running it. Closing the list or changing the query cancels the suggestions.
- **Chips.** Below the editor, see model, effort, mode, permissions, network,
  attachments and context when usage is available. The attachment count reflects
  the batch for the next message. Use Tab and arrow keys to select a chip,
  Enter to open its control and Esc to return to the editor.
- **It never blocks.** You can type during a turn (at most one message waits in
  the queue) and stop it whenever you want. If a turn takes longer than 180 s,
  the interface tells you; it never starts a second turn in parallel: stop the
  first one to continue.
- **Only real activity.** Missions and jobs reflect live processes or pending
  approvals; never a ghost job.

### Review (4)

The Review section queries the same bridge snapshot as the Desktop app
(`review.get`): working-tree changes grouped (staged, modified, untracked),
restore points observed by the conversation, and the project's worktrees with
their owning mission.

- **Changes.** One file per row with its group; the detail shows branch and
  groups. The contract ships no per-file diff: the available diffs are the
  restore points', rendered inertly (no interpreted markup) with line numbers
  and `+N −M` counts.
- **Restore points.** Each point shows its identifier, date, restorability and
  diff. **Restoring does not live in this view**: use the governed restore flow
  (`restore_patch`) with its approval.
- **Worktrees.** Branch, change state, mission and cleanup. Deleting a worktree
  is destructive: `d` asks the runtime for a plan and opens a strict
  confirmation where you must **type exactly** the displayed token
  (`remove <name>`). Uncommitted changes and unmerged branches are lost. When a
  worktree has known changes or its state is unknown, the action is not offered
  and the reason is shown. The outcome is reported exactly as the runtime
  returned it, failures included.

The view refreshes when turns end, when the runtime state changes and after a
deletion. If Git is unavailable or the project is not open yet, the reason is
shown inside the group itself.

### Attachments

Open the panel with the **adjuntos N** chip, **Adjuntar archivo** in the
Ctrl+K palette, or **/attach**. Complete a path relative to the primary
directory, or enter an absolute path within the conversation's directories.
**/attach <path>** starts the copy directly. Pasting or dropping a path into
the composer fills the panel so you can confirm it with Enter. Ordinary text
stays in the draft.

The next chat message includes the batch. The count clears when the bridge
accepts the message. **Quitar** asks for confirmation and **Cancelar lote**
stops a pending copy. **Texto** shows the extraction and lets you edit it
when the artifact has a revision. The TUI displays metadata and extracted
text. Opening or revealing files through the system and thumbnails are
exempt from terminal parity.

The bridge rejects sources outside the authorized directories, sensitive
files, and Nexo encrypted containers. The TUI shows the error and lets you
correct the path or retry.

### Activity (8)

Activity reads the same observability snapshot as Desktop (`observability.get`):
project activity log, runs, network egress, workspace locks and metrics. Text is
redacted by the runtime and rendered inertly.

- **Log.** Recent lines with timestamp, level and full message detail. Runtime
  truncation is shown explicitly.
- **Runs.** Job state, objective, model and estimated tokens; detail includes IDs
  and dates. **Network egress** retains the persistence scope reported by the bridge.
- **Locks.** Target, mode, state and expiry, without lock tokens.
- **Metrics.** Mission outcomes, security blocks, tokens and model usage with text bars.

Turn and runtime events refresh the view; `r` refreshes manually. There is no
periodic observability poll. Empty, loading and failed states remain explicit.

### Diagnostics (F5 or Ctrl+K)

Open Diagnostics with `F5` from Activity or its command palette entry. It uses
`diagnostics.get`, `diagnostics.run` and `diagnostics.action`.

- **Environment.** Runtime/protocol version, project folders, effective isolation,
  local API, license and installed version from the runtime. `r` retries the query.
- **Report.** `d` runs doctor and `p` runs the product check. Checks appear as they
  arrive; the final report retains failures and artifact paths. `c` stops waiting:
  the runtime check may continue and its late result is ignored.
- **Maintenance.** Import or clear a license, list and verify offline runtime
  update packages, apply a signed package or roll back to an available version.
  A masked field accepts license documents. Mutations require reading the
  consequence and **typing the exact token** returned by the bridge. Confirmation
  names the selected package/version. Unavailable installations and invalid
  signatures disable apply. Closing or changing conversation invalidates the UI flow.

`F4` opens Activity and `F5` opens Diagnostics from any main section.

### Models and credentials (`F2`)

The **Models** screen (`F2`, the header model button, the `Ctrl+K` command
palette or the link inside Settings) talks to `model.list`, `model.set` and
`model.action` **per conversation** (no global default exists in the UI).

- **Catalog and providers.** Groups real targets by provider (`ollama`,
  `llamacpp`, `openai_compatible`, `anthropic`) showing scope (`local` or
  `cloud`), capabilities and real blockers when not ready.
- **Profile management (`model.action`).** Status inspection, local benchmark,
  connection check, local Ollama downloads and `fallback_order` updates.
  Operations that change state or hit the network require typed confirmation
  with the strict token (`models`).
- **Credentials (`credentials.*`).** Both Models and Settings list only
  credential names, availability, storage backend (`dpapi`, keyring or
  environment) and linked profiles. Setting or updating a secret opens an
  isolated masked input dialog (`password=True`) that wipes the field on submit
  or cancel and never touches chat, composer history, bridge events, logs or
  SVG screenshots. Environment credentials cannot be deleted from the TUI;
  stored credentials require explicit confirmation (`credentials.delete`).

`/keys set NAME` opens the masked dialog. A value pasted beside the command is
discarded with guidance to Settings → Credentials; it is never sent or queued.

### Settings (9)

Replaces the legacy Settings placeholder with eight panes:

- **Models and Credentials.** Per-conversation model summary, shortcut to
  Models (`F2`), and masked credential management.
- **Cloud and network (`cloud.policy.get/set`).** Shows whether the project
  inherits the global policy, requires reconsent, or what data may leave the
  machine. The bridge prepares each change for the project. Type `permitir nube`
  or `revocar nube` as requested. The plan expires and can be used once.
- **Isolation (`isolation.get/set`).** Sandbox mode (`untrusted_only`, `auto`,
  `strict`), session lifetime (`oneshot`, `persistent`), provider,
  host-on-approval toggle and resource limits. Polls boundedly while tier
  status is `detecting`, disables fields locked by environment variables
  (`env_locked`) and flags when changes require a runtime restart. The bridge
  presents the proposed changes and asks for `confirmar aislamiento`. If
  preferences change while the plan is open, the bridge requires a new plan.
- **Execution (`parallelism.set`).** Bridge-validated concurrency selector
  (`1`–`8`) paired with reasoning effort (`Ctrl+E`).
- **Appearance.** Local live toggle between dark, light and system themes
  without sending bridge requests (`NEXO_THEME` still sets startup theme).
- **Release channel (`release.channel`).** Explicit GitHub Releases checks
  (`owner/repo`) and SHA-256 verified downloads gated by typed confirmation
  (`download <version>`). Nexo never runs installers automatically and never
  polls the network at startup; cancelling a prepared download releases the
  server-side grant.
- **Account and license.** Read-only license status via `diagnostics.get`,
  with a shortcut to Doctor (`F5`) and a non-executable reference to `nexo license`.

### Global command palette (`Ctrl+K`)

Search the nine sections, auxiliary screens, registered actions and buttons of
the current screen. Type a name, select with the arrow keys and press Enter.
Create or select a conversation, change its model, effort or response mode,
open Inbox, cancel a mission or run diagnostics. Actions keep their confirmation
flows and revalidate the current context.

Available conversation commands include their usage and description. Choosing
one prepares the composer without sending it and preserves an existing draft.
Model, effort, credentials and conversation commands open their dedicated controls.

### Project threads

Use `/thread list` to see the project's threads, model, reasoning effort and
status. `/thread spawn --title "Reviewer" --effort high Read app.py` starts an
assignment in a secondary conversation and keeps the current conversation in
focus. Use `--model` to choose an available local model.

Use `/thread send <id> --run Read the changes` to follow up in the background and
`/thread inbox` to read replies. If the thread needs approval, open that
conversation and review its Inbox.

### Keys

| Key | Action |
|---|---|
| `Enter` | Completes a partial suggestion or sends the message |
| `Ctrl+J` / `Alt+Enter` | Inserts a new line without sending |
| `Tab` | Accepts a suggestion, or moves focus when there is none |
| `F1` | Help |
| `Ctrl+O` | Conversations |
| `F2` | Models; inside the picker, rename the selected conversation |
| `Ctrl+E` | Change effort for the open conversation |
| `F3` | Inbox |
| `1`–`9` | Change section while focus is outside text fields |
| `↑↓` `Tab` `r` `d` | In Review: move rows, cycle group (Changes/Restore/Worktrees), refresh and delete the selected worktree (typed confirmation) |
| `Tab` `r` `F5` | In Activity: cycle rail/list/detail, refresh and open Diagnostics |
| `d` `p` `c` | In Diagnostics: doctor, product check and stop waiting |
| `Ctrl+B` | Show or hide the context panel |
| `F4` | Activity |
| `F5` | Diagnostics |
| `Ctrl+K` | Global palette of screens, actions and commands |
| `Esc` | Closes windows and the palette; with a turn running, two presses in a row stop it (never quits the app) |
| `Ctrl+C` | Copies selected text. Otherwise stops the chat turn. With background work, explains the controls and keeps the TUI open; with no work, quits |
| `Ctrl+Q` | Explicitly quits; closing the TUI also closes its executors |

You can also stop the turn by typing `/cancel` (or `/stop`, `/detener`).

### Missions and processes

Open **5 Misiones** from navigation or the palette. The paginated catalog shows
the goal, state and age of the latest update. Enter selects a mission;
**Abrir chat** opens its conversation. **Actualizar** queries the bridge again
and **Mas** loads another page. **Nueva** focuses the composer so you can enter
`/mission new <goal>`.

The detail shows stage and completed steps when the bridge has that mission's
structured projection. A step budget is not a progress percentage. Historical
missions retain **Informe** and their selected subagents; reports render as inert
Markdown with no browser navigation. Open the owning conversation before reading
details for a mission from another chat.

**Reanudar** (`r`) requests runtime continuation. **Cancelar…** (`c`) requires
confirmation and preserves changes already applied. Unknown states disable
actions. Double Escape and Ctrl+C control the chat turn and do not cancel
background missions. Use **Cancelar fondo…** in the context card (Ctrl+B at narrow
widths); it confirms before sending `/cancel`. Runtime jobs without a mission
projection do not get invented catalog rows; `/cancel` remains their explicit control.

The **Procesos** panel shares the screen. Select a process with Enter to follow
its output, use **Cerrar log** to unsubscribe, and **Fijar/Seguir** to toggle automatic
scrolling. Logs and escape sequences are inert. Memory retains at most 500 lines
of 1,000 characters, and reports lines dropped by the bridge. Leaving the screen,
changing conversation, process termination and TUI shutdown remove subscriptions.
The current contract offers neither mission pause nor a process stop button in this panel.

### Conversations

Open the picker with Ctrl+O or `/sessions`. Search by title and switch between
Active and Archived. Use `/new` or the picker's New button to create a conversation.
Archiving keeps its history and allows you to restore it. Deleting removes its
history, attachments, and work data. Type the displayed confirmation to archive,
restore, or delete.

Wait for the running turn and any queued message to finish before switching
conversations. If another instance has the selected conversation open, the
picker shows the reason and lets you choose another conversation or create one.

When reopening a conversation, Chat renders saved messages as Markdown. Select
**Load earlier** to see more pages. Steps and tool results appear during the
live turn. The response mode and effort chips are saved per conversation. Press
Ctrl+E to cycle through effort levels.

Every control goes through the bridge path: approve and reject (`/approve`,
`/deny`), change reasoning effort (`/effort`), or manage per-conversation models
from **Models** (`F2`) and credentials without sending secrets through chat.
Strict confirmation actions still require you to type the exact text.

### Without Textual or an interactive terminal

`nexo run` and `nexo ui` require interactive stdin and stdout and the `[tui]`
extra (`pip install "nexo[tui]"`). If either is missing, they print the
replacement to stderr and exit with code 2 without constructing the engine. For
one turn with no interface use `nexo exec "<objective>"`. With `--daemon` or
`--http-port`, `nexo run` always hosts services without interactive input, even
with a TTY; open `nexo ui` in another terminal to chat.

## Inbox and permissions

Press **F3** or **3** outside the composer, type **/inbox**, or select **Abrir Bandeja** in Ctrl+K.
The Inbox lists the pending requests visible to the bridge, oldest first.
Use ↑↓ to select a request, **d** for the numbered diff, and **a** or **r** to
open confirmation. When the bridge requires a strict token, type it exactly as
shown. The row stays visible until the bridge confirms. Requests initiated by
another surface and unknown approval types explain why the Inbox cannot act
on them.

Open **Permisos** from the composer chip or the command palette. Select a mode,
read its consequences, and choose **Confirmar cambio**. The chip shows the
applied mode. In Ctrl+K, **Anadir carpeta** adds a working folder to the
conversation and **Abrir como proyecto** changes the active project. Enter an
absolute local directory and confirm the request returned by the bridge.

**Ejecutar herramienta** can list working folders, read a file, or run tests
for a single file. Confirm approval requests in the same dialog. **Parches de
la conversacion** lists the patches observed by the bridge. Review owns restore.

## Next step

- [Command reference](commands.en.md)
- [Permissions and safety](permissions-and-safety.en.md)

## Demo mode

To compare the shell using sample data in an interactive terminal:

```powershell
$env:NEXO_TUI_DEMO = "1"
nexo ui
Remove-Item Env:NEXO_TUI_DEMO
```

The header identifies DEMO. Conversation, mission, approval and process data
are synthetic. Available actions respond within the demonstration.
Select the theme with `NEXO_THEME=dark` or `NEXO_THEME=light`.

## Library and Memory

Press **6** for Library and **7** for Memory while focus is outside the composer.
Use the category rail, ↑↓ to select, Tab to move between the rail, list and
detail, and Enter to focus the scrollable detail.

Library shows project skills, plugins, MCP, extras and commands. **Skill** or
Space asks for confirmation before enabling or disabling a skill. **ZIP...**
prepares a local package installation; **Retirar** prepares removal. Managed
plugins also support preparing enable/disable changes. Installing a plugin
does not activate its code; activation changes require a restart. There is no
update action: remove the package and prepare a new installation to change
versions.

The complete scrollable plan shows origin, destination, package files, state
files and every declared permission. **Revisado; continuar** opens an empty
confirmation field: type the displayed token yourself. Escape cancels without
changes. Confirmation commits the exact prepared plan; a change to its target
or registry invalidates the approval and requires preparing again. Installs
use the verified ZIP snapshot. Names, manifests and commands remain inert
text, with no links opened or content executed.

Memory separates Failures, Repairs, Preferences, Risk, Dream and Index, and
distinguishes an empty source from an unavailable one. **Olvidar** removes only
the selected, confirmed pattern; concurrent changes cause rejection. **Dream**
also requires review and a typed token. Pinning is not supported by the current
contract. The bridge bounds operational lists to 30 failures and 30 repairs;
index truncation is shown when available.

## Non-interactive CLI and automation

In addition to the interactive TUI, you can target a specific startup state with
`nexo ui` or drive the same bridge services from scripts with human-readable text by
default and versioned JSON (`--json`):

- `nexo ui [--continue | --new | --conversation <id> | --demo]`: flags are mutually
  exclusive. `--continue` reopens the active or most recently updated conversation
  (exits `2` if none exists); `--demo` sets `NEXO_TUI_DEMO=1`. Retired flags such as
  `--resume`, `--session`, or `--classic` exit `2` and print their replacement.
- `nexo sessions <list|show|new|rename|archive|restore|delete> [--data-root DIR] [--json]`
  (`nexo.sessions/1`): manages conversations through the shared catalog and bridge.
  `delete` requires typed confirmation in a TTY (`borrar <id>`) or explicit
  `--yes` / `--confirm "borrar <id>"` without an interactive terminal (exits `2`
  if missing).
- `nexo approvals <list|show|approve|reject> [id] [--conversation ID] [--token-stdin] [--data-root DIR] [--json]`
  (`nexo.approvals/1`): lists pending approvals, inspects unified diffs (`show`), and
  submits human decisions. Strict tokens (or `aprobar` for non-strict approvals) are
  **never** accepted on the command line (`argv`); provide them via the TTY prompt or
  `--token-stdin`. Without a TTY or `--token-stdin`, `approve` fails closed (exits
  `2`) and never approves by default. Standard input supplies an explicit
  decision. Success requires a confirmed bridge result for the same operation.
- `nexo missions <list|show|report|resume|cancel> [mission_id] [--conversation ID] [--offset N] [--limit N] [--yes | --confirm "cancelar <id>"] [--data-root DIR] [--json]`
  (`nexo.missions/1`): lists paginated missions, inspects details and subagents, reads
  bounded Markdown reports, resumes runs, or cancels with explicit confirmation.
- `nexo exec --conversation <id> "<objective>" [--json]` (`nexo.exec/1`): runs one
  non-interactive turn in an existing conversation using the existing `nexo.exec/1`
  JSON contract.
- `nexo status [--json]`: reads the persisted `RuntimeSnapshot` for the terminal
  conversation (`cli-default`) or current project directly from storage without
  building the engine, refreshing the repository inventory, or mutating/reconciling
  jobs. When closing `nexo ui` with an in-flight turn after confirmation, the client
  sends `shutdown` to the bridge and persists a resumable checkpoint before exiting.

**Lease protection and exit codes:** conversations actively hosted by another surface
(Desktop or another TUI) are reported (`hosted_elsewhere: true`) and **never stolen**:
`sessions`, `approvals`, and `missions` exit `4` (`reason: "lease_busy"`), while
`exec --conversation` exits `3` (`EXIT_USAGE`, `reason: "lease_busy"`) to preserve
compatibility with `nexo.exec/1` consumers; `exec` does not introduce exit code `4`. Errors from these commands
are written to `stderr` using the same output mode (`--json` when passed). Exit
codes: `0` success, `1` operational failure or not found/not actionable, `2` usage
error, retired flag, missing confirmation, or forbidden/invalid token (in `exec`, `2`
is `needs_approval` and `3` is usage error), `4` lease held elsewhere.

## Code graph

Open the screen with **Ctrl+K → "Grafo de código"**. The view is textual: it
never draws the whole graph, paginates the index 50 rows at a time and reports
bridge-side truncation. The rail switches Nodos (nodes), Relaciones
(relations), Impacto (impact) and Preguntar (ask); **Volver a Ajustes** closes
the screen and selects Settings. Runtime labels are currently Spanish.

- **Nodos** (`graph.get`): paginated listing with Ctrl+P/Ctrl+N or the
  Previous/Next buttons; the detail pane shows type, lines, risk, coverage,
  community and description as inert text.
- **Relaciones** (`graph.subgraph`): Enter on a node loads its neighbors
  (subgraph bounded by the bridge); the root is marked with ▸ and the detail
  lists edges with their kind.
- **Impacto** (`graph.impact`): the **i** key queries the selected node's
  impact, grouped into changed files, direct dependents, transitive risk and
  affected tests, with the recommendation and truncation notice.
- **Preguntar** (`graph.ask`): type a question and press Enter; the answer is
  structural (no model), rendered as inert Markdown, and cancellable with
  Escape or **Cancelar espera**. A selected node focuses the question.
- **Reconstruir...** (`graph.rebuild`): asks for confirmation because it
  re-reads the project inventory and may take a while. Progress is shown per
  phase (re-read, build, index) and **Cancelar espera** discards the late
  result; the bridge may keep working in the background. A busy conversation
  is rejected with the reason.

Without a configured graph the view fails closed: it explains the reason (for
example `graph_not_configured`) and offers no index-dependent actions.
