# Conversations, files and permissions contract

🌐 [Español](conversation-filesystem.md) · **English**

Contract status: `nexo.conversation_scope` v2 (`CONVERSATION_SCOPE_VERSION`; v1
states are still read). The same policy is used in the runtime, tools, Desktop,
CLI, HTTP and MCP; there is no parallel taxonomy.

## ConversationScope and native data

Each conversation persists `project_id`, private scratch, primary folder,
additional folders, `PermissionMode`, acceptance of the Automatic warning, active
searches and the interrupted job. A new conversation starts in `ask`; a reopened
one keeps its mode and folders. Missing folders are kept as `available=false`.

Default locations:

- Windows: `%LOCALAPPDATA%\Nexo` (fallback `%APPDATA%`);
- macOS: `~/Library/Application Support/Nexo`;
- Linux: `$XDG_DATA_HOME/nexo` or `~/.local/share/nexo`.

`NEXO_DATA_HOME` allows an explicit override. The scratch lives under
`conversations/<conversation_id>/scratch` and is never announced or indexed as a
project. Legacy states migrate to `ask`; they only keep an existing project that
was explicitly marked as selected. Technical `nexo-desktop` folders never migrate
as a project.

## No project and working folders

The conversation can operate without a project. `add_working_directory` adds an
active folder without enabling inventory, RAG or instructions. `open_as_project`
is the only transition that enables those capabilities. Reading, listing or
searching an external path does not change the project; if it contains another
project's markers, Nexo offers the explicit command to open it.

## Central PermissionModePolicy matrix

| Operation | `ask` | `accept_edits` | `automatic` |
|---|---|---|---|
| search/list/read | allow | allow | allow |
| create/edit inside active folders | approve | allow | allow |
| move/rename inside | approve | allow unless overwriting | allow |
| delete/overwrite | strict approval | strict approval | allow |
| mutate outside active folders | strict approval | strict approval | allow |
| run commands/scripts | preview and approval | preview and approval | allow |
| send personal/sensitive content to cloud | preview and approval | preview and approval | allow |

Automatic skips approvals and the internal sandbox. The reinforced warning lists
irreversible deletion, system damage, credentials and cloud egress, and is
confirmed once per conversation. It does not bypass OS permissions,
administrative policies, missing credentials or unconfigured resources.

Paths are canonicalized when evaluated and revalidated right before mutating. A
symlink, junction, mount or shortcut whose target leaves an active folder is
classified as external in the safe modes; a change of target invalidates the
approval. Automatic adds no further approval.

## Public tools

`list_roots`, `list_dir`, `search_files`, `read_file`, `read_many_files`,
`write_file`, `apply_file_diff`, `move_path`, `rename_path`, `delete_path`,
`run_command`, `add_working_directory` and `open_as_project` are registered in
`AgentToolRegistry` and backed by ToolEvidence.

`search_files` supports `auto`, `name_path`, `content` and `exhaustive`; it
returns partial results, progress, roots, per-root errors, escalation and a
cursor. Cursors survive pause/restart and are deleted when completed, cancelled
or through the `archive_conversation` hook of the archiving cycle. By default
only fixed local volumes are enumerated. Removable, network and explicit paths
require an express selection.

`read_file` uses `FileExtractionRegistry`: text/code, PDF (optional pypdf),
DOCX/XLSX/PPTX, images with metadata and optional OCR, and an honest
metadata/MIME fallback. A sensitive read never asks for approval. The session
activity can show the exact path; the persistent event only contains category,
result, EventBus timestamp and the redacted path, never the content. Local
content is delivered uncensored to the ephemeral runtime; every persistent sink
applies redaction. In the safe modes, cloud egress needs a bound grant and the
warning states that the approved payload will be sent without redaction; without
a grant there is no egress. Automatic can send it without approval, as its
reinforced warning states.

### Multi-edit and contextual search

In Build and Debug, `multi_edit_file(path, edits, expected_sha256)` accepts up
to 32 hunks of the form `{"search": "...", "replace": "...", "occurrence": 2}`.
Every hunk is located in the same UTF-8 file revision. Omit `occurrence` for a
unique match. When supplied, it counts from 1. An invalid hunk, overlap, stale
revision, or cancellation before replacement leaves the target intact. The
permission mode, workspace lock, and generic hooks apply. In Ask mode, the
approval inbox and `/approve` handle the decision. The tool belongs to Nexo's
native registry. For supported files, agent results include `diagnostics_ms`
and report the first syntax alert when available.

`read_file(anchors=true)` returns `expected_sha256` for eligible UTF-8 text
and adds short anchors beside line numbers. Join the SHA-256 groups shown in
the text header and use the full digest when editing. The anchors help locate
lines. `search_files(context=0..10)` returns that many lines on either side
for up to 16 content matches, with the containing Python symbol when it can
be verified. `anchors=true` adds anchors and the digest to the context.
Reads and searches preserve their previous format when these options are omitted.

### Turn observations and objectives

Long redacted outputs can include an `obs_id`. The native
`read_tool_output` and `grep_tool_output` tools page through observations
using character offsets. Search matches literal text. Each turn keeps up to
4 MiB and clears the content on completion, failure or cancellation. Unknown
or expired references return an explicit status.
`turn_todo` saves the identifier, objective, status and acceptance
condition in a conversation checkpoint, independently of observation
references. Active objectives appear in the tail of the turn context and
survive compaction and restart. Tool results persist in the evidence ledger.

## Cancellation and recovery

The Desktop runs turns and tools in a serialized `threading` worker. Stopping
sets a `threading.Event`, pauses searches, terminates process trees (POSIX
process group; `taskkill /T` on Windows) and saves a checkpoint. The marker is
kept until an executor actually claims the job. When the Desktop reopens, the
bridge prioritizes that job with the same permission; actions with a `completed`
state are not repeated. Approval, a block or a terminal state close the recovery
and stay visible in the activity. The event also propagates through the thread
context down to the model calls; cooperative providers check it before opening
the network and between streaming chunks.

## Versioned surfaces

- Desktop bridge NDJSON `0.7.0`: conversation, restored history, permissions,
  folders, tools, search/cancellation, progress and activity; see
  `desktop-bridge.en.md`.
- CLI: `/permissions`, `/working-directories`, `/add-working-directory`,
  `/open-as-project`, `/roots`, `/search-files`, `/read-file`,
  `/cancel-search` and `/tool`. A direct tool that mutates returns a preview and
  an ID; `/approve-tool <id> [token]` consumes a bound, single-use grant, and
  `/deny-tool <id>` discards it. An `approved` included in the JSON is ignored.
- Loopback HTTP: `GET /conversation`, `POST /conversation/permission`,
  `/conversation/working-directories`, `/conversation/project`,
  `/searches/<id>/cancel` and `/tools/<tool>/run`.
- MCP: the same public tools, out-of-band approval bound to the digest and the
  `nexo://conversation` resource.

## Unsigned QA packages

The CI `desktop QA` job builds natively and smoke-tests the frozen sidecar on
Windows, macOS and Linux. It publishes one `nexo-desktop-qa-<target>` artifact
per target of `desktop/target-matrix.json` (for example
`nexo-desktop-qa-windows-x64`). They are unsigned QA: they imply no
Authenticode, Developer ID, notarization or update channel. The workflow sets
a seven-day retention period. Each download contains the native packages (.exe,
.dmg, or both AppImage and .deb, depending on the target), `release-mode.json`,
and a SHA-256 manifest of the included files. The workflow uses the unpacked
tree for its smoke test.

Honest limitations: OCR requires Pillow/pytesseract and the Tesseract binary;
text PDF requires pypdf; permissions/ACLs and reserved names follow the OS rules;
macOS classifies `/Volumes` entries as removable in this first version; network
locations are only included through an express selection.
