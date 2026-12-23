# Troubleshooting

🌐 [Español](troubleshooting.md) · **English**

The first step is almost always:

```powershell
nexo doctor
```

`doctor` checks Python, the environment, permissions, Ollama, models, the
license, Skills and the configuration, and says what is missing and how to fix
it. With `--json` it produces tool-readable output.

## Installation

**The terminal cannot find `nexo`.**
The command lives in the virtual environment: activate it
(`.venv\Scripts\Activate.ps1` on Windows, `source .venv/bin/activate` on
Linux/macOS). Alternatively, run `python -m nexo.cli <command>` from the repository
root.

**`nexo ui` does not show the full screen.**
The Textual extra is missing (`pip install -e ".[tui]"`) or you are not in a real
interactive terminal. Without them `nexo ui` shows a read-only panel view, on
purpose.

**`nexo product-check` ends with code 1.**
It is strict by default: a blocking warning returns 1. Read the report in
`.test_tmp/product-check/`. From an installed wheel a warning about the Desktop is
normal, because the wheel does not include its sources.

## Models

**Ollama does not respond.**
Check that it is running (`ollama list`) and that `OLLAMA_BASE_URL` points to it
(`http://localhost:11434` by default). Nexo starts without Ollama anyway; it just
cannot answer with a local model.

**"Model not verified" in `doctor`.**
Download the model your profile uses (`ollama pull llama3`,
`ollama pull deepseek-coder-v2:16b`) or change the model in `user_models.yaml`.

**I chose llama.cpp (`/model set backend local_cpp`) and it does not respond.**

1. Check `/model doctor` or `GET /models/providers`.
2. Check that `base_url` points to the right server and that the profile is
   enabled (`local_cpp.enabled: true` in `user_models.yaml`).
3. Test the connection:

   ```powershell
   python scripts/smoke_llamacpp.py --endpoint http://127.0.0.1:8080
   ```

   If it does not respond, it prints `SMOKE_SKIPPED`.

**In manual mode it does not switch to another backend when mine fails.**
That is expected with `mode: manual` and `allow_runtime_switching: false`. You
will see:
`llama.cpp no respondio y el modo manual esta activo. No cambie de backend automaticamente.`

**The cloud fallback shows as disabled.** Check:

- the profile's `base_url` and `api_key_env`, and that the key exists
  (environment variable or `/keys`);
- `NEXO_MODEL_PRIVACY_MODE` (`local_first` by default);
- `NEXO_ALLOW_CLOUD_FALLBACK=1`, which authorizes sending to the cloud;
- `NEXO_ASK_BEFORE_CLOUD`, which asks you to approve each send (on by default;
  `=0` turns it off).

Nexo never shows the full key in logs or in the API.

**`user_models.yaml` is broken.**
Nexo keeps `models.yaml` and reports it in `/doctor`. Fix the YAML or delete the
file to go back to the defaults.

**Ollama or llama.cpp?**
Ollama is the simplest path. llama.cpp is worth it if you want to tune `threads`,
`batch_size` or `gpu_layers`, have limited hardware or want an OpenAI-compatible
server without Ollama. To measure your machine:

```powershell
python scripts/benchmark_backends.py
```

The result is saved in `.nexo_data/<project-id>/benchmarks/model_backends.json`. To verify the offline security/integrity gate or run the controlled A/B harness comparison:

```powershell
python scripts/check_eval_gate.py
python benchmarks/eval_ab_campaign.py --offline-simulated --repeats 3 --output-dir artifacts/ab
```

Against live local or I4-authorized cloud endpoints, use `python benchmarks/eval_ab_campaign.py --live-strict --repeats 3`.

## Local API and Console

**"Could not open the port".**
Another process (or another Nexo instance) is using it. Change the port
(`--http-port 7655`) or close the previous instance.

**The API answers 401.**
The token is missing or is not this session's: it changes on every start. Use the
one the terminal printed or pin one with `NEXO_HTTP_TOKEN`.

**The API answers 503.**
The runtime is busy with another operation; retry after a few seconds
(`Retry-After: 2`).

## Desktop

**The Desktop does not start the engine.**
It needs a Python with Nexo installed. By default it uses the repository's
`.venv`; for another interpreter set `NEXO_PYTHON`.

**Windows warns about an "unknown publisher" when installing.**
That is expected with the unsigned installer. First check its SHA-256 against the
published one and follow the steps in
[Desktop distribution](../desktop-release.en.md). Do not disable system security
policies to install it.

## Old data

**My project has `.chatbot_data/` instead of `.nexo_data/`.**
It comes from an older version. Nexo keeps using it without creating another one;
`nexo doctor` explains how to rename it by hand if you want.

## Still not working?

Open an issue with the output of `nexo doctor --json` (review it first: Nexo
redacts secrets, but check there is nothing you do not want to share).
