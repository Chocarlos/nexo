# Configuration and environment variables

🌐 [Español](configuration.md) · **English**

Technical reference for everything you can tune without touching code. You need
none of this to get started: the defaults are safe and local-first.

## Configuration files

| File | What it is for | Where it lives |
|---|---|---|
| `models.yaml` | Versioned model profiles with safe defaults | Project root (or `NEXO_MODELS_FILE`) |
| `user_models.yaml` | Per-machine or per-project model preferences (ignored by Git) | Project root and `<data_dir>/config/` |
| `user_config.json` | User preferences, such as the default `reasoning_effort` | `%APPDATA%\Nexo\` on Windows, `~/.config/nexo/` elsewhere (or `NEXO_USER_CONFIG`) |
| `risk_policy.default.yaml` | Default risk policy | Repo root / `nexo/defaults/` package |
| `NEXO.md` | Human-readable project instructions (`nexo init` creates a starting point) | Project root |

Precedence of the model configuration:

`models.yaml` → `user_models.yaml` → environment variables → session changes

The full model guide is in [model-configuration.en.md](model-configuration.en.md).

## Where Nexo stores its data

- **Per project:** `.nexo_data/<project-id>/` inside the project (history, index,
  missions, jobs, reports, traces). If the project already had `.chatbot_data/`,
  Nexo keeps using it and does not create `.nexo_data/` next to it; `nexo doctor`
  explains how to migrate by hand. It can be changed with `NEXO_DATA_DIR`.
- **Native data (conversations, attachments, scratch):** `%LOCALAPPDATA%\Nexo` on
  Windows, `~/Library/Application Support/Nexo` on macOS and `$XDG_DATA_HOME/nexo`
  (or `~/.local/share/nexo`) on Linux. It can be changed with `NEXO_DATA_HOME`.
- **Local license:** `%LOCALAPPDATA%\Nexo\license.json` on Windows or
  `$XDG_CONFIG_HOME/nexo/license.json` elsewhere (or `NEXO_LICENSE_FILE`).

Each file is described in [architecture.en.md](architecture.en.md#persistence-and-traceability).

## Legacy names

Each of `NEXO_WORKSPACE`, `NEXO_DATA_DIR`, `NEXO_MODELS_FILE`,
`NEXO_COMMAND_PLUGINS` and `NEXO_ENABLE_WORKSPACE_PLUGINS` also accepts its former
`CHATBOT_*` name. If both exist, `NEXO_*` wins. Workspace plugins are looked up in
`nexo_plugins/` and, if it does not exist, in `chatbot_plugins/`.

## Project and data

| Variable | Default | Effect |
|---|---|---|
| `NEXO_WORKSPACE` | current folder | Active project at startup |
| `NEXO_DATA_DIR` | the project's `.nexo_data/` | Memory, index and log folder |
| `NEXO_DATA_HOME` | see above | Native data root (conversations, attachments) |
| `NEXO_MODELS_FILE` | `models.yaml` | Path of the model profiles file |
| `NEXO_USER_CONFIG` | see above | Path of `user_config.json` |
| `BOT_NAME` | `Nexo` | Name the assistant uses |
| `SYSTEM_PROMPT` | base prompt | Replaces the base system prompt |

## Models and inference

| Variable | Default | Effect |
|---|---|---|
| `OLLAMA_BASE_URL` | `http://localhost:11434` | Ollama endpoint |
| `OLLAMA_MODEL` | `llama3` | Default Ollama model |
| `OLLAMA_TIMEOUT_SECONDS` | `120` | Inference timeout |
| `NEXO_MODEL_SELECTION_MODE` | from `models.yaml` | `auto` or `manual` |
| `NEXO_DEFAULT_BACKEND` | from `models.yaml` | Default backend (for example `local_cpp`) |
| `NEXO_ALLOW_RUNTIME_SWITCHING` | from `models.yaml` | Allows switching models during a turn |
| `NEXO_FALLBACK_ORDER` | from `models.yaml` | Comma-separated fallback order |
| `NEXO_LOCAL_CPP_BASE_URL` / `NEXO_LOCAL_CPP_MODEL` | — | llama.cpp endpoint and model |

Cloud credentials are read from the variable named by `api_key_env` in each
profile (for example `OPENAI_API_KEY`) or from the secure store (`/keys`). They
are never written to YAML.

## Privacy, cloud and network

| Variable | Default | Effect |
|---|---|---|
| `NEXO_MODEL_PRIVACY_MODE` | `local_first` | Controls cloud egress; `privacy_strict` blocks all of it |
| `NEXO_ALLOW_CLOUD_FALLBACK` | `0` | `1` allows using `cloud_fallback` |
| `NEXO_ASK_BEFORE_CLOUD` | `1` | Asks for confirmation before each cloud send |
| `NEXO_ENABLE_REAL_WEB_FETCH` | `0` | `1` forces real HTTP fetch (meant for tests); in normal use the network is enabled per conversation with `/web`. Always subject to policy, citations and audit |
| `NEXO_WEB_SEARCH_BACKEND` | `none` | `web_search` backend: `none`, `searxng` (with `NEXO_WEB_SEARCH_URL`) or `brave` (`BRAVE_SEARCH_API_KEY` key in the environment or via `/keys set`) |
| `NEXO_WEB_SEARCH_URL` | — | Base URL of your SearXNG instance (`search.formats` must include `json`) |
| `NEXO_WEB_TAINT_GUARD` | `1` | `0` turns the guard off: after web content in a turn, commands, deletions and moves do not run in that turn |
| `NEXO_WEB_MAX_CHARS` | `200000` | Character cap of retrieved web content |
| `NEXO_WEB_TIMEOUT_SECONDS` | `20` | Real web fetch timeout |
| `NEXO_GITHUB_TOKEN` / `GITHUB_TOKEN` | — | Token for the opt-in GitHub connector |
| `NEXO_GITHUB_REPOSITORY` / `GITHUB_REPOSITORY` | — | `owner/repo` repository for the GitHub API |
| `NEXO_PROMPT_LAYOUT` | `tail` | `tail`: static prompt + history + per-turn context and guidance at the end (cacheable prefix). `head`: previous layout, for backends whose chat template rejects late `system` messages; see [model-configuration.en.md](model-configuration.en.md) |
| `NEXO_OLLAMA_KEEP_ALIVE` | `10m` | `keep_alive` sent to Ollama when the profile has no `advanced.keep_alive` (Ollama's own is 5 min); empty or `default` keeps the server value |
| `NEXO_DIAGNOSTICS_ENABLED` | `0` | Opt-in local export of technical diagnostics; see [diagnostics-telemetry.en.md](diagnostics-telemetry.en.md) |

Setting `GITHUB_TOKEN`/`GITHUB_REPOSITORY` does not run git by itself: `git push`,
`commit` and `merge` still go through `SafeShellRunner` and strict confirmation.

## Security, permissions and execution

| Variable | Default | Effect |
|---|---|---|
| `NEXO_RISK_PROFILE` | default policy | Risk profile; use `untrusted_repo` for third-party repos |
| `NEXO_SANDBOX_PROVIDER` | `auto` | `none`, `wsl2`, `bwrap` (Linux), `container`, `docker`, `podman` or `vm` (reserved) |
| `NEXO_SANDBOX_MODE` | `untrusted_only` | `untrusted_only`: isolates repos with the `untrusted_repo` profile; `auto`: uses a real tier when available (without one, trusted repos run on the host); `strict`: requires approval in any repo without a real tier |
| `NEXO_SANDBOX_SESSION` | `oneshot` | `oneshot`: one container per command; `persistent`: reuses a session container per workspace root |
| `NEXO_SANDBOX_HOST_ON_APPROVAL` | `0` | `1` runs explicitly approved commands on the host, without execution isolation |
| `NEXO_SANDBOX_IMAGE` | `python:3.12-slim` | Local container image; Nexo never pulls it |
| `NEXO_BRIDGE_WARM_ISOLATION` | `1` | `0` stops the Desktop sidecar from detecting the isolation tier in the background when it creates each engine (with WSL2 that wakes the distro). The tier is then detected on first use: an untrusted repo, the `auto` and `strict` modes, Diagnostics or the doctor |
| `NEXO_WSL2_NET_ISOLATED` | — | Retired, no effect. WSL2 counts as isolation only when bubblewrap passes the namespace probe |
| `NEXO_APPROVAL_GRANT_TTL_SECONDS` | `3600` | Lifetime of persisted approval grants |
| `NEXO_PATCH_SNAPSHOTS` | `0` | `1` keeps local pre-images that allow restoring a patch after a restart |
| `NEXO_SKILL_TOOL_ENFORCEMENT` | `audit` | `audit` records tools used outside what a Skill declares; `off` disables it |
| `COMMAND_TIMEOUT_SECONDS` | `20` | Shell command timeout |

With `strict` or the `untrusted_repo` profile, an approved hook is blocked if
its verified copy lacks proven network isolation. The hook record reports
`hook_network_isolation_required`.

The full rules are in [security-model.en.md](security-model.en.md).

## Credentials and license

| Variable | Default | Effect |
|---|---|---|
| `NEXO_CREDENTIALS_FILE` | — | Points the credential store to another path (tests and tooling) |
| `NEXO_ALLOW_FILE_CREDENTIALS` | `0` | `1` accepts the file store (**reversible** base64, not encrypted) when there is no DPAPI or keyring |
| `NEXO_DISABLE_KEYRING` | — | `1` does not use the system keyring |
| `NEXO_LICENSE_FILE` | see above | Path of the local license file |
| `NEXO_LICENSE_PUBLIC_KEYS` | — | JSON `{"key_id": "base64url_public_key"}` to verify Ed25519 licenses |
| `NEXO_LICENSE_PUBLIC_KEYS_FILE` | — | Path to a public keys JSON file |
| `NEXO_LICENSE_PUBLIC_KEY` / `NEXO_LICENSE_KEY_ID` | — | Alternative for a single public key |
| `NEXO_LICENSE_ENFORCEMENT` | per packaged key | `1` forces `enforced` and `0` forces `advisory` (limits do not block). Without the variable it is `enforced` when the build includes a license public key |

**Private** license keys have no runtime variable: they live in the issuing
layer, outside the repo and the builds.

## Plugins

| Variable | Default | Effect |
|---|---|---|
| `NEXO_COMMAND_PLUGINS` | — | Extra `module:Class` plugins, comma-separated |
| `NEXO_ENABLE_WORKSPACE_PLUGINS` | `0` | `1` scans the workspace's `nexo_plugins/` |
| `NEXO_PLUGIN_ALLOWLIST` | — | Allowed `sha256` digests (`digest` or `name:digest`) |

See [plugins.en.md](plugins.en.md).

## Context, memory and prompt budget

| Variable | Default | Effect |
|---|---|---|
| `MAX_HISTORY_MESSAGES` | `10` | History messages that go into the prompt |
| `SUMMARY_MAX_CHARS` | `2500` | Size of the conversation summary |
| `MAX_FILE_READ_CHARS` | `6000` | Characters per file read |
| `MAX_COMMAND_OUTPUT_CHARS` | `4000` | Characters of command output |
| `MAX_CONTEXT_TOKENS` | `7000` | Tokens of retrieved context |
| `MAX_TOTAL_PROMPT_TOKENS` | `7800` | Total prompt cap |
| `MAX_CONTEXT_CHUNKS` | `6` | Code chunks per turn |
| `MAX_CONTEXT_CHARS` | `14000` | Context characters per turn |
| `MAX_INDEX_FILE_CHARS` | `18000` | Characters indexed per file |
| `MAX_SCAN_DEPTH` | `8` | Maximum folder scan depth |
| `NEXO_MAX_INDEX_FILES` | `5000` | Cap of indexed files; `0` disables it |
| `MAX_SELF_REVISION_ATTEMPTS` | `2` | Self-revisions of an answer |
| `DEEP_ANALYSIS_TIMEOUT_SECONDS` | `6` | Deep analysis timeout |
| `REFLECTION_INTERVAL_TURNS` | `5` | How often (in turns) Nexo reflects |
| `DREAM_INTERVAL_TURNS` | `10` | How often (in turns) the Dream cycle consolidates memory |
| `DREAM_INTERVAL_SECONDS` | `14400` | Dream cycle interval (4 h) |
| `DREAM_MIN_TURNS_BEFORE_IDLE` | `3` | Minimum turns before consolidating while idle |

## Embeddings

| Variable | Default | Effect |
|---|---|---|
| `EMBEDDINGS_ENABLED` | `1` | `0` disables embeddings |
| `EMBEDDING_MODEL_NAME` | `sentence-transformers/all-MiniLM-L6-v2` | Embeddings model |
| `EMBEDDING_ALLOW_DOWNLOAD` | `0` | `1` allows downloading the model; without a cache or this flag the offline hash backend is used |
| `MAX_EMBEDDING_CHARS` | `2400` | Characters per embedding |

## Code graph

| Variable | Default | Effect |
|---|---|---|
| `NEXO_GRAPH_ENABLED` | `1` | `0` goes back to the flow without a graph |
| `NEXO_GRAPH_BACKEND` | `networkx` | Falls back to `dict` if networkx is missing |
| `NEXO_GRAPH_AUTOBUILD` | `1` | Builds the graph automatically |
| `NEXO_GRAPH_TS_ENABLED` | `1` | Indexes TypeScript/JavaScript when `tree-sitter` is installed (`pip install -e ".[graph-ts]"`); `0` turns it off. Without the extra the graph is Python-only |
| `NEXO_GRAPH_BUILD_TIMEOUT_SECONDS` | `20` | Graph build cap |
| `NEXO_GRAPH_MAX_NODES` | `50000` | Hard node cap |
| `NEXO_GRAPH_IMPACT_RISK_THRESHOLD` | `0.6` | Structural risk threshold |
| `NEXO_GRAPH_IMPACT_CRITICAL_DEPENDENTS` | `10` | Dependents that raise the impact to critical |
| `NEXO_GRAPH_SUBGRAPH_EXPORT_CAP` | `50` | Maximum nodes exported per subgraph |
| `NEXO_GRAPHRAG_ENABLED` | `0` | GraphRAG is opt-in |
| `NEXO_GRAPHRAG_SUMMARIZE_IN_DREAM` | `1` | Graph summaries are only generated in Dream |

The graph is a derived index: if it is disabled, empty or fails, Nexo falls back
to the previous behavior without blocking startup or the turn.

## Attachments (optional)

| Variable | Default | Effect |
|---|---|---|
| `NEXO_ATTACHMENT_LOCAL_SEMANTICS` | off | Local semantic analysis of attachments (vision, OCR, audio) with an Ollama model; it can be slow and evict the chat model |
| `NEXO_TRANSCRIPTION_MODEL_DIR` | — | Local folder of the transcription model |

## HTTP server, updates and output

| Variable | Default | Effect |
|---|---|---|
| `NEXO_HTTP_TOKEN` | ephemeral token | Stable token for the local HTTP API; without it a session token is printed at startup |
| `NEXO_EXPERIMENTAL_UNSIGNED_UPDATES` | `0` | Together with `--allow-unsigned`, allows unsigned update packages from the experimental channel |
| `NEXO_NO_ANSI` / `NO_COLOR` | — | Disable ANSI colors in the CLI |

## Desktop

| Variable | Default | Effect |
|---|---|---|
| `NEXO_PYTHON` | repo `.venv` or `python` | Interpreter the Desktop uses in development to launch the sidecar |
| `NEXO_BRIDGE_MISSION_CONDUCTOR` | `off` in the Desktop sidecar, `on` in the terminal | `on` advances the project's missions in the background; `off` also disables it in the terminal |
| `NEXO_DESKTOP_RELEASE_DEV_DIR` | `desktop/release-dev/` | Output of the QA packages |

The Desktop signing variables (`NEXO_WIN_CERT_*`, `WIN_CSC_*`) are in
[`desktop/README.en.md`](../desktop/README.en.md#signed-windows-release).
