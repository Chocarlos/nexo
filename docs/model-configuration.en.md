# Model configuration and multi-backend runtime

🌐 [Español](model-configuration.md) · **English**

Nexo is local-first. By default it sends no content to the cloud and keeps Ollama
as the simple default experience, but it supports several inference runtimes
under common contracts.

## Supported backends

- `ollama`
- `llamacpp`
- `openai_compatible`
- `openai_compatible_local`
- `lmstudio`
- `jan`
- `anthropic`

The compatible cloud providers remain:

- `openai`
- `openai_compatible`
- `openai_compatible_cloud`

OpenCode, Cursor, VS Code and Antigravity are not model providers for
`models.yaml`. Those clients connect to Nexo over MCP stdio; inference still uses
one of the providers above. Use `integrations/editors/README.en.md` to configure
MCP clients.

## Files and precedence

Load order:

`models.yaml -> user_models.yaml -> environment variables -> session overrides`

- `models.yaml`: project or package defaults.
- `user_models.yaml`: the user's local preferences; Nexo does not overwrite it
  when updating defaults.
- `.nexo_data/...`: benchmark, traces and learning artifacts.

If `user_models.yaml` is corrupt, Nexo keeps the defaults and reports the error
clearly.

`user_models.yaml` is ignored by Git and is the official per-machine or
per-project override. Version safe values in `models.yaml` and keep in
`user_models.yaml` the concrete local backends, model paths and toggles such as
`local_cpp.enabled: true`. Nexo looks for it at the project root and in
`<data_dir>/config/user_models.yaml`. Example:

```yaml
model_selection:
  mode: manual
  default_backend: local_cpp

local_cpp:
  enabled: true
  base_url: http://127.0.0.1:8080
  performance_profile: performance
```

The loader validates the schema on load: unknown fields, invalid providers or
active profiles without `model`/`model_id` fail early with a configuration error.
If `PyYAML` is not available, a minimal parser reads the flat format (multi-line
and inline lists, quoted strings and simple inline comments); if `models.yaml`
uses unsupported nested structures, startup fails with a clear message to install
PyYAML.

Prompt caching is conservative: only the stable `system` prefix is hashed; the
turn's active context does not go into the hash.

## model_selection

`model_selection` defines the global policy:

```yaml
model_selection:
  mode: auto
  default_backend: local_default
  allow_runtime_switching: true
  fallback_order:
    - local_fast
    - local_default
    - local_cpp
    - cloud_fallback
```

- `mode=auto`: Nexo chooses the backend using the task type, `reasoning_effort`,
  availability and benchmark.
- `mode=manual`: Nexo tries to use the backend chosen by the user.
- `allow_runtime_switching=false`: in strict manual mode there is no silent
  fallback.

## Canonical profiles

`models.yaml` usually declares:

- `local_default`
- `local_fast`
- `local_cpp`
- `cloud_fallback`

Fields supported per profile:

- `provider`
- `model` or `model_id`
- `enabled`
- `base_url`
- `api_key_env`
- `max_context_tokens`
- `reserved_reasoning_tokens`
- `max_output_tokens`
- `prefer_cloud_for_tasks`
- `prompt_profile`
- `supports_prompt_caching`
- `prompt_cache_header`
- `performance_profile`
- `advanced`

## Ollama context and timeout

The client uses the profile's `advanced.num_ctx`, the legacy value under
`advanced.options`, the profile's `max_context_tokens`, or
`NEXO_OLLAMA_NUM_CTX`, in that order. If none is positive, Ollama retains its
own default. When recent `/api/show` metadata advertises a lower limit, Nexo
applies it and logs the adjustment. `OLLAMA_TIMEOUT_SECONDS` governs the
request timeout. The prefix fingerprint includes the model, known template,
options, tool manifest and current permissions. A matching fingerprint
identifies configuration. Proving KV-cache reuse requires a backend measurement.

## llama.cpp

`llama.cpp` uses `base_url` and can rely on OpenAI-compatible servers, for
example:

```yaml
local_cpp:
  provider: llamacpp
  model: qwen2.5-coder-14b-instruct-q5_k_m.gguf
  enabled: true
  base_url: http://127.0.0.1:8080
  performance_profile: balanced
  advanced:
    temperature: 0.15
    top_p: 0.9
    top_k: 40
    repeat_penalty: 1.08
    seed: -1
    threads: auto
    batch_size: auto
    gpu_layers: auto
```

Available profiles:

- `low_resource`
- `balanced`
- `performance`
- `custom`

Nexo translates those profiles into `batch_size`, `gpu_layers`, `threads` and
context budgets without forcing the user to understand each parameter.

## OpenAI-compatible

Cloud fallback or compatible external servers must declare `base_url` and
`api_key_env`.

```yaml
cloud_fallback:
  provider: openai_compatible
  model: gpt-4.1-mini
  enabled: true
  base_url: https://api.openai.com/v1
  api_key_env: OPENAI_API_KEY
```

Do not paste secrets into YAML.

## Cloud providers with native names

Nexo also accepts these provider names directly in `models.yaml` (they travel
internally through the OpenAI-compatible adapter; presets apply when you do
not declare `base_url`/`api_key_env` yourself):

| provider | default base_url | api_key_env |
|---|---|---|
| `deepseek` | `https://api.deepseek.com` | `DEEPSEEK_API_KEY` |
| `moonshot` | `https://api.moonshot.ai/v1` | `MOONSHOT_API_KEY` |
| `xai` | `https://api.x.ai/v1` | `XAI_API_KEY` |
| `qwen` | `https://dashscope.aliyuncs.com/compatible-mode/v1` | `DASHSCOPE_API_KEY` |
| `minimax` | `https://api.minimax.io/v1` | `MINIMAX_API_KEY` |
| `zai` | `https://api.z.ai/api/paas/v4` | `ZAI_API_KEY` |
| `gemini` | `https://generativelanguage.googleapis.com/v1beta/openai` | `GEMINI_API_KEY` |
| `openrouter` | `https://openrouter.ai/api/v1` | `OPENROUTER_API_KEY` |

```yaml
extra_profiles:
  - alias: deepseek_fast
    provider: deepseek
    model: deepseek-chat
```

Notes:

- All of them are cloud providers: they require a credential
  (`require_api_key`) and their egress stays gated by the active cloud policy
  (`allow_cloud_fallback`/`ask_before_cloud` + privacy); without explicit
  approval the egress stays blocked. The credential resolves from the
  environment variable or `/keys` using the env-var name.
- `advanced.json_mode`: `auto` (default) sends `response_format` and degrades
  cleanly to a prompt instruction if the endpoint rejects it; `on` requires
  it; `off` never sends it (instruction only). Some compatible endpoints do
  not support `response_format json_object`.
- The endpoint's `usage` report (real tokens) is used when present; if the
  endpoint does not report it, Nexo approximates locally.
- Verification smoke: `python scripts/smoke_cloud_providers.py [--provider <name>]`
  checks the egress gate, `/models` inventory and a 1-turn chat (against a
  fake loopback without credentials; against the real endpoint when the env
  var exists).

## Inventory and per-conversation selector

`ModelInventoryService` combines configured profiles with local and remote
discovery. The selector exposes `auto` and stable targets with ID
`provider:model`. Each target declares `origin`, `scope`, `ready`, `blocker` and
`capabilities`.

- Ollama uses `GET /api/tags` and `POST /api/show` for inventory and diagnostics.
  While `OllamaProvider` uses the legacy text wire, it does not publish `image`
  even if `/api/show` announces vision.
- llama.cpp uses the configured profiles and its local healthcheck.
- Enabled OpenAI-compatible endpoints query `GET /models`.
- A configured Anthropic target publishes the static native `image`/`pdf`
  capabilities and can be selected without contact if cloud is enabled.
  `GET /v1/models` is only queried with a credential and a contact policy; that
  remote check is authoritative when it includes `capabilities`: it can revoke
  image/PDF for the specific model and only adds declared features such as Files,
  effort or structured outputs.
- The cache is thread-safe, has a TTL and explicit invalidation; a configuration
  reload must call `inventory.invalidate()`.

Primary documentation: [Ollama list models](https://docs.ollama.com/api/tags),
[Ollama show](https://docs.ollama.com/api-reference/show-model-details) and
[Ollama vision](https://docs.ollama.com/capabilities/vision).

`ConversationModelSettingsService` validates, without persisting, these fields of
a `ConversationScope` schema v2:

- `model_target_id`: `auto` or a target present in the inventory.
- `reasoning_effort`: `none`, `low`, `medium`, `high` or `xhigh`.

`begin_turn(scope)` freezes the turn snapshot. `change(...,
turn_in_progress=True)` reports `applies_next_turn=True`; the conversation
catalog persists the result. A manual target is primary. If
`allow_runtime_switching=true`, its plan only contains local fallbacks and each
switch requires a notice/evidence. The plan never adds cloud silently. The runtime
passes no binding for `auto`; for a manual target it passes the resolved
`ModelTargetBinding` to `ModelCaller.call_model`, together with its
`profile_alias`, so the exact selected model reaches the payload.

## Anthropic

Profile example:

```yaml
cloud_fallback:
  provider: anthropic
  model: <model-id-from-v1-models>
  enabled: true
  base_url: https://api.anthropic.com
  api_key_env: ANTHROPIC_API_KEY
```

The `ANTHROPIC_API_KEY` variable takes precedence over the CredentialStore. The
key is not written to YAML, diagnostics, errors or activities. See
[`anthropic-provider.en.md`](anthropic-provider.en.md) for Messages, streaming,
image/PDF, Files, approval and retention.

Configuring a cloud profile does not authorize egress by itself. To keep the
local-first contract, Nexo also evaluates the runtime privacy policy:

- `NEXO_MODEL_PRIVACY_MODE=local_first` keeps the local-first behavior.
- `NEXO_ALLOW_CLOUD_FALLBACK=1` enables the cloud egress capability after an
  explicit operator decision.
- `NEXO_ASK_BEFORE_CLOUD=1` forces human approval before sending context to a
  cloud backend.

## Static prompt and prompt caching

Each turn is built as `[static prompt][history][summary][active context][turn guidance][message]`
(the `tail` layout, the default). The static prompt (base, project, safety and project instructions)
does not change between turns; what does change (mode, guidance by input and effort, skills, retrieved
context and the rolling summary) goes after the history. The `[static + history]` prefix therefore only
grows, its hash (`prompt_prefix_hash`) is stable and backends can reuse it:

- **Local (Ollama, llama.cpp)**: reuse the KV cache of the common prefix. Nexo sends `keep_alive`
  (`NEXO_OLLAMA_KEEP_ALIVE`, `10m` by default; the profile's `advanced.keep_alive` wins) so the model is
  not unloaded between turns.
- **OpenAI-compatible**: automatic prefix caching where offered; with `supports_prompt_caching: true` and
  `prompt_cache_header` the stable hash is also sent.
- **Anthropic**: with `supports_prompt_caching: true` in the profile, two ephemeral `cache_control`
  breakpoints are set (end of the static system and end of the history). The API only accepts `system`
  at the start, so the turn context travels inside the last user message. Caching only applies above the
  model's minimum token count and bills the write: it is opt-in. `cache_read_input_tokens` in the usage
  confirms hits.

If your backend rejects `system` messages after the first one (strict chat templates), set
`NEXO_PROMPT_LAYOUT=head` to go back to the previous layout.

## Useful environment variables

```powershell
$env:NEXO_MODEL_SELECTION_MODE = "manual"
$env:NEXO_DEFAULT_BACKEND = "local_cpp"
$env:NEXO_ALLOW_RUNTIME_SWITCHING = "1"
$env:NEXO_FALLBACK_ORDER = "local_cpp,local_default,cloud_fallback"
$env:NEXO_MODEL_PRIVACY_MODE = "local_first"
$env:NEXO_ALLOW_CLOUD_FALLBACK = "0"
$env:NEXO_ASK_BEFORE_CLOUD = "1"
$env:NEXO_LOCAL_CPP_BASE_URL = "http://127.0.0.1:8080"
$env:NEXO_LOCAL_CPP_MODEL = "qwen2.5-coder-14b-instruct-q5_k_m.gguf"
```

## CLI and local API

From the CLI:

- `/model`
- `/model status`
- `/model doctor`
- `/model set mode auto`
- `/model set mode manual`
- `/model set backend local_cpp`
- `/model set profile balanced`
- `/model advanced local_cpp temperature 0.1`
- `/model benchmark`

From the local API:

- `GET /models`
- `GET /models/status`
- `GET /models/providers`
- `GET /models/selection`
- `POST /models/selection`
- `POST /models/benchmark`
- `POST /models/provider/<alias>/test`

## Safety and fallback

- `mode=manual` and `allow_runtime_switching=false`: no silent fallback.
- `mode=manual` and `allow_runtime_switching=true`: fallback is allowed, but it is
  recorded.
- `mode=auto`: the backend can change according to policy, health and benchmark.
- A configured `cloud_fallback` profile stays blocked if
  `NEXO_ALLOW_CLOUD_FALLBACK` is not enabled. With `NEXO_ASK_BEFORE_CLOUD=1` it
  can be selected without contact; approval is required when the turn runs,
  before any egress.
- Secrets, endpoints with credentials and tokens are redacted in status,
  dashboard, API and traces.
