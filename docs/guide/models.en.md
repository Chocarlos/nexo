# Models

🌐 [Español](models.md) · **English**

Nexo does not ship its own model: it uses the one you choose. By default it looks
for a local one with Ollama, and it can also use llama.cpp, OpenAI-compatible
servers or Anthropic. Cloud is always opt-in.

## Which backend to use

| Backend | When |
|---|---|
| **Ollama** | The simplest option and the recommended one to start |
| **llama.cpp** | Limited hardware or fine tuning (`threads`, `batch_size`, `gpu_layers`) |
| **OpenAI-compatible** | Compatible local servers or a cloud provider |
| **Anthropic** | Native cloud provider, with multimodal attachments and send approval |

These adapters are implemented. Available real-provider evidence is limited to
scoped Ollama checks, without establishing the full Nexo workflow. Real acceptance
of llama.cpp and cloud providers is not established; cloud smokes remain pending
Carlos (`pending-Carlos`).

## Level 1: ready to use

1. Install [Ollama](https://ollama.com) and keep it running.
2. Download the models of the default configuration:

   ```powershell
   ollama pull llama3
   ollama pull deepseek-coder-v2:16b
   ```

3. Run `nexo run`. With `nexo doctor` you check that they show up as `OK`.

The default configuration (`models.yaml`) has two Ollama profiles (`local_fast`
with `llama3:latest` and `local_default` with `deepseek-coder-v2:16b`), a disabled
llama.cpp profile and a `cloud_fallback` that stays blocked until you allow it.

## Level 2: choose backend and model

- `nexo --setup-model` (on its own, with no other options) opens an interactive wizard.
- In a conversation:

  ```text
  /model                         model status
  /model set backend local_cpp   switch backend
  /model set mode auto           automatic or manual selection
  /model doctor                  backend diagnostics
  ```

- In the Desktop, you choose the model below the composer and manage providers in
  **Settings → Models and providers**.

With `mode: manual` and no hot switching, Nexo does not jump to another backend if
yours fails: it tells you. With `mode: auto` it can switch based on health, policy
and benchmark, and it records the switch.

## Level 3: advanced configuration

Use a `user_models.yaml` file (ignored by Git) for your preferences without
touching the versioned values:

```yaml
model_selection:
  mode: manual
  default_backend: local_cpp

local_cpp:
  enabled: true
  base_url: http://127.0.0.1:8080
  performance_profile: performance
```

And fine tuning from the conversation:

```text
/model advanced local_cpp temperature 0.1
/model advanced local_cpp max_context_tokens 16384
```

## Cloud models

To use a cloud provider:

1. Define the profile in `models.yaml` or `user_models.yaml` with `api_key_env`
   pointing to the name of your key's variable (for example `OPENAI_API_KEY`).
2. Store the key: as an environment variable or with `/keys set OPENAI_API_KEY`
   (or in the Desktop). Never paste it into a YAML file.
3. Allow the cloud: `NEXO_ALLOW_CLOUD_FALLBACK=1`. By default Nexo asks for
   confirmation before each send, showing the destination, the model and what is
   sent.

`/keys` lists the masked keys, `/keys test <name>` tests the connection and
`/keys delete <name>` deletes it. If the provider rejects a new key (401/403),
Nexo automatically goes back to the previous one.

## Streaming responses

When the surface requests streaming (for example Desktop or TUI), Anthropic,
Ollama, llama.cpp and OpenAI-compatible providers deliver text incrementally.
The endpoint must implement the corresponding protocol: Chat Completions SSE
for OpenAI-compatible providers/llama.cpp, or NDJSON for Ollama.

Native tool calls can also arrive in a stream. Their arguments are assembled
and validated at completion before returning them to the runtime and applying
its execution policy. The text callback does not expose tool arguments or
separate provider reasoning fields.

A connection cut before completion is reported as an error. After emitting
text, Nexo does not restart the response or mix in a fallback provider.
Cancellation is cooperative: the transport checks the signal between reads
and keeps the profile timeout while waiting for data. Transport limits are
8 MB per stream, 1 MB per line and 200,000 lines; up to 16 calls are allowed,
with 20,000 argument characters per call. Exceeding a limit produces an error
without executing a truncated call. Actual usage metrics are kept when the
endpoint reports them; otherwise the local estimate remains in use.

## Reasoning effort

`/effort none|low|medium|high|xhigh` sets how much depth Nexo uses on the next
turn (more effort = more context and more iterations). Add `--global` or
`--project` to change the default.

Alongside the internal budget, when the provider declares a native reasoning
parameter, the effort value is sent to its API:

| Provider | Parameter | Levels |
|---|---|---|
| Anthropic | `output_config.effort` | model-dependent (fail-closed) |
| OpenAI, xAI, DeepSeek, Moonshot, MiniMax, Gemini | `reasoning_effort` | `low`, `medium`, `high` |
| OpenRouter | `reasoning.effort` | `low`, `medium`, `high`, `xhigh` |
| Z.AI (GLM-4.6+) | `thinking.type` | `low`/`none` disable; other levels enable |
| Qwen (hybrid Qwen3) | `enable_thinking` | `low`/`none` disable; other levels enable |
| Ollama | `think` | `low`, `medium`, `high`; `none` disables |

A level not declared by the provider (for example `xhigh` on OpenAI) cancels
the request before contact with an actionable error. `none` is sent only when
explicit disabling is supported. Generic OpenAI-compatible endpoints, LM Studio,
Jan and llama.cpp receive no native reasoning parameter; effort remains an
internal Nexo budget. The table is provider-wide: a particular model can reject
the parameter, in which case the endpoint error is surfaced. The exception is
Ollama: if the model does not support reasoning (for example `qwen2.5`), the
server rejects `think`; Nexo retries that same request without `think` and
remembers the model while Nexo stays open. `none` (`think: false`) is
accepted by every model.

## More information

- Common problems: [Troubleshooting](troubleshooting.en.md).
- Full technical reference: [model-configuration.en.md](../model-configuration.en.md)
  and [anthropic-provider.en.md](../anthropic-provider.en.md).
