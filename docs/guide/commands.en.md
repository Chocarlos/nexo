# Command reference

🌐 [Español](commands.md) · **English**

You do not need commands to work with Nexo: describing what you want is enough.
Commands are for controlling state, permissions and configuration.

## Terminal commands (`nexo …`)

| Command | What for |
|---|---|
| `nexo run` | Opens Textual with a TTY and `nexo[tui]`; otherwise exits with code 2. With `--daemon` or `--http-port`, always hosts services headlessly. Accepts `--tick-interval N` with `--daemon` |
| `nexo ui` | Forces the full-screen terminal face (`[tui]` extra) |
| `nexo doctor` | Environment and backend diagnostics (`--json`, `--strict`) |
| `nexo demo` | End-to-end demo without a model or network (`--decision approve\|reject`, `--json`, `--out DIR`) |
| `nexo product-check` | Reproducible check of the local product (`--json`, `--strict`, `--out DIR`) |
| `nexo init` | Creates `NEXO.md` in the project if it does not exist |
| `nexo exec "<goal>"` | One non-interactive turn with a stable result (`--workspace`, `--mode`, `--effort`, `--permission`, `--web`, `--timeout`, `--json`) |
| `nexo status` | Readable status of the runtime of the conversation `run` and `ui` use, with its identity (`--json` for JSON) |
| `nexo license [status\|activation\|import\|clear]` | Local license (Free by default) |
| `nexo repos [list\|register <path>]` | Lists or registers active repositories |
| `nexo skills [list\|info\|verify\|enable\|disable\|install\|remove]` | Declarative Skills catalog |
| `nexo extras [list\|install\|verify\|remove\|rollback]` | Optional bundles with verified integrity |
| `nexo update [check\|apply\|rollback]` | Applies local releases with checksum and rollback |
| `nexo project [export\|import]` | Exports and imports versioned portable project bundles (`nexo.project_export/1`) with preview, default exclusions and forced re-authorization |
| `nexo bridge` | Internal Desktop sidecar (not interactive) |
| `nexo beta-check` | Legacy name of `product-check` |

General options: `--setup-model` (model wizard, on its own), `-h`/`--help` and
`-V`/`--version`. If the terminal cannot find `nexo`, use `python -m nexo.cli <command>`
from the repository root.

### Exit codes

- `nexo doctor`: `0` when there are no critical failures (optional warnings, such
  as Ollama being off, do not count); `2` if there is a `FAIL`. With `--strict`, a
  blocking warning returns `1`.
- `nexo product-check`: strict by default; a blocking warning returns `1` and a
  failure `2`. It writes its report to `.test_tmp/product-check/` unless `--out`.
- `nexo exec`: `0` turn completed; `1` failure, block or timeout; `2` your approval is needed
  (tool, patch or action) or the web-taint guard stopped a command; `3` usage or environment
  error (invalid flags, missing workspace, no model). There are no interactive approvals:
  what is pending is returned in the result. With `--json`, stdout is only a `nexo.exec/1` JSON
  (also on usage errors) and progress goes to stderr. The diff comes from a workspace snapshot
  before and after the turn, not from the patch records. `--permission automatic` is equivalent to
  accepting the reinforced warning: use it only in fully trusted folders.
  `egress_policy` reports model privacy, the effective web level, and the configured sandbox mode.
  Network certification requires external measurement.
- `nexo demo`: `0` with both `approve` and `reject` (both are successful
  demonstrations). To assert the branch in CI, use `--json` and read `.decision`.
- `nexo project`: `0` on success; `1` on corrupt bundle, traversal, symlink, invalid SHA-256, size/member limit exceeded or dirty destination (atomically rolling back prior state); `2` on invalid CLI arguments. The interoperable subset covers `NEXO.md`, `.nexo/rules/*.md`, `preferences.json` (always forced to `local_only`/`ask`), `skills_refs.json`, `hooks_refs.json` (always `approved=false`, explicit re-authorization required), and explicit opt-in `--include-memory` / `--include-checkpoints` (redacted); it never exports raw memory, prompts, tool bodies, full databases, credentials, grants, or pending approvals.

### Four verified `nexo exec` examples (`nexo.exec/1`)

1. **Read-only / explanation turn (no workspace edits, exit `0`):**
   ```bash
   nexo exec "resume README.md sin editar archivos" --workspace . --mode explicacion --permission ask --web off --json
   ```
2. **Explicitly approved edit (`accept_edits`, exit `0`):**
   ```bash
   nexo exec "actualiza nota.txt" --workspace . --mode programacion --permission accept_edits --web off --json
   ```
3. **Denied / blocked edit requiring human approval (`ask`, exit `2` with `needs_approval`):**
   ```bash
   nexo exec "edita nota.txt" --workspace . --mode programacion --permission ask --web off --json
   ```
4. **Resuming an existing conversation (`--conversation`, exit `0`):**
   ```bash
   nexo exec "continua con la verificacion" --conversation <conversation_id> --workspace . --permission ask --web off --json
   ```

## Conversation commands (`/…`)

Type them in the terminal, the Desktop or the Console. `/help` shows the full,
current list.

### Control

| Command | What for |
|---|---|
| `/status` | Current state: active mission, pending approvals, runtime and effort |
| `/approve [id] [token]` | Approve a pending sensitive action |
| `/deny` | Reject the pending approval |
| `/cancel` | Cancel the pending mission or action |
| `/effort [none\|low\|medium\|high\|xhigh]` | Depth of the next turn (`--global` or `--project` to change the default) |
| `/permissions [ask\|accept_edits\|automatic]` | See or change the conversation's permission mode |
| `/web [off\|docs\|todo]` | See or change the conversation's network permission (off by default) |
| `/help` | Command catalog |

### Project and files

| Command | What for |
|---|---|
| `/working-directories` | See the conversation's active folders |
| `/add-working-directory <path>` | Add a folder without opening it as a project |
| `/open-as-project <path>` | Open a folder as a project (enables index, RAG and instructions) |
| `/roots` | List the available local volumes |
| `/search-files <query>` | Search files without changing project |
| `/read-file <path>` | Read or extract an authorized file |
| `/cancel-search <id>` | Cancel a running search |
| `/init` | Create `NEXO.md` without overwriting an existing one |

### Missions and git

| Command | What for |
|---|---|
| `/mission new <objective>` | Create a mission (`--model`, `--effort`, `--worktree <name>`) |
| `/mission diff <id>` / `/mission report <id>` | See the proposed diff or the report |
| `/mission fork <id> --worktree <name>` | Repeat a mission in another worktree |
| `/mission subagents <id> [--roles reviewer,architect]` | Delegate to isolated subagents. Defaults to `reviewer`. `/mission help` lists the valid roles. An unknown role rejects the entire request. JSON that remains invalid after the retry is reported as `invalid_json_output`. |
| `/mission subagent-apply <id> <delegation_id> <task_id> [digest] [token]` | Integrates a staged proposal with a receipt accredited through `/mission subagent-review`. When policy requires approval, the command shows a preview and the proposal's SHA-256. Run it again with that digest and the requested token for strict approval. A changed base blocks application. |
| `/mission pr <id>` | Generate a local draft PR (sends nothing) |
| `/mission cleanup <id>` | Prepare the cleanup of a finished mission's worktree |
| `/mission models` | Valid model aliases and effort levels |
| `/worktrees [list\|create\|remove]` | List or prepare managed worktrees |

### Models and credentials

| Command | What for |
|---|---|
| `/model [status\|doctor\|benchmark\|set\|advanced]` | See or configure the model backend |
| `/keys [set\|test\|delete] [name]` | Manage cloud credentials (always masked) |
| `/license [status\|activation\|import\|clear]` | See or import the local license |

### Tools and extensions

| Command | What for |
|---|---|
| `/tool <name> [JSON]` | Run a governed tool (the ones that modify return a preview) |
| `/approve-tool <id> [token]` / `/deny-tool <id>` | Approve or reject that preview |
| `/tools status` | Tool registry status |
| `/skills …` | Discover and verify declarative Skills |
| `/extras …` | Install, inspect and remove optional extras |
| `/plugins` | Discover local plugins without running them |
| `/mcp [approvals\|approve\|deny] [id]` | Approvals for MCP requests |
| `/proc [start\|list\|status\|logs\|stop]` | Long-running local processes (dev servers, watchers) |
| `/compact [focus]` | Compacts the conversation into a structured summary (active goal, files read/modified, decisions and pending errors) using the local model; the visible history is kept, only what the model sees changes. If the model fails nothing is changed |

### Diagnostics

| Command | What for |
|---|---|
| `/doctor [--json]` | Local technical diagnostics |
| `/dream-status` | Memory consolidation status |

## Retired commands

Old commands such as `/open`, `/run`, `/patch`, `/apply`, `/jobs` or `/mode` no
longer run anything: Nexo answers with guidance to ask for it in plain language,
for example *"Ya no necesitas abrir archivos manualmente. Indica que quieres revisar o
corregir, y leere los archivos necesarios."* ("You no longer need to open files
manually. Say what you want to review or fix, and I will read the files
needed.")
