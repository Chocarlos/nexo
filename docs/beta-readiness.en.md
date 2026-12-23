# Product-check: product readiness checklist

🌐 [Español](beta-readiness.md) · **English**

This checklist defines Nexo's local-first product gate. The UI/TUI can evolve
separately; here the runtime, contracts, security, opt-in connectors, packaging,
Desktop release policy and the offline end-to-end smoke are validated. Passing
this gate does not declare commercial GA or a distributable Desktop release: a
real certificate, a per-platform validated installer and the updater are closed
outside this checklist.

> Compatibility: the file keeps the historical name `beta-readiness.md`. The
> recommended product command is `nexo product-check`; `nexo beta-check` remains
> as a legacy alias for existing scripts.

## Prerequisites

- Python 3.10+.
- The repo on a clean branch or with reviewed changes.
- `pip install -e ".[dev]"` or an equivalent environment.
- Ollama, Docker/Podman, WSL2 and a GitHub token are optional: their live smokes
  must skip cleanly if they are missing.
- No secrets in the repo; cloud/GitHub keys only through environment variables or
  the secure store.

## Mandatory gate

```powershell
python scripts/test_phases.py full
```

`test_phases.py full` is the CI-equivalent gate: syntax, Ruff, mypy, Pyright
baseline, architecture gate, pytest with coverage, critical coverage, package
build and `git diff --check`.

## Official product gate

```powershell
python -m nexo.cli product-check
python -m nexo.cli product-check --json
```

It covers:

- `doctor`.
- The `nexo.local_http` HTTP contract.
- Sandbox status (`none`, `wsl2`, `container`, future `vm`) and fail-closed
  `untrusted_repo` when there is no real isolation.
- Local-only configuration (`NEXO_ALLOW_CLOUD_FALLBACK=0`,
  `NEXO_ASK_BEFORE_CLOUD=1`).
- MCP disabled/enabled smoke.
- Redaction smoke.
- Web/docs fetch with `official_docs_only`, approval, citations and
  `web_audit.jsonl`.
- Fake GitHub + cloud disabled by default.
- Desktop: signing/release policy, frozen sidecar and Authenticode on Windows when
  a distributable release exists. From a wheel/pipx without the `desktop/`
  sources, it only reports the Desktop as not verifiable; the strict closure
  requires a Desktop build/smoke from a checkout. It does not certify that a
  commercial certificate, a published signed installer or a closed updater
  already exist.
- Packaging: entry point `nexo = "nexo.cli:main"` (with the legacy `main:main`
  compatibility) and availability of a local build.

Default artifacts:

- `.test_tmp/product-check/product-check.json`
- `.test_tmp/product-check/product-check.md`

JSON contract:

- `product-check --json` and `beta-check --json` expose `exit_code` and
  `strict_exit_code`.
- `product-check` uses strict semantics by default: `exit_code` matches the
  process code and `strict_exit_code` when there are blocking warnings.
- `beta-check` keeps soft semantics for compatibility: without `--strict`, a
  blocking `WARN` stays in the JSON as `strict_exit_code=1` but the process may
  exit `0`; with `--strict`, `exit_code` matches `strict_exit_code`.
- `beta-check` keeps its name, artifacts and compatibility contract
  (`nexo.beta_check`, `beta-check.json`, `beta-check.md`).

## End-to-end demo

```powershell
python -m nexo.cli demo --decision approve
python -m nexo.cli demo --decision reject
```

Criteria:

- Creates an isolated local fixture under `.test_tmp/nexo-demo/`.
- Creates a persistent mission/job.
- Attaches context as a `ContextItem`.
- Proposes a safe diff with `PendingPatch`/`diff_view`.
- With `approve`, applies the patch only to the fixture.
- With `reject`, does not modify the fixture.
- Generates `demo-report.json` and `demo-report.md`.
- In JSON it declares `exit_code=0` and `exit_code_semantics`; `decision=reject`
  also exits 0 because it is a valid demonstration branch, not a failure.

## Loopback HTTP smoke

```powershell
nexo run --daemon --http-port 7654
```

In another terminal:

```powershell
$headers = @{ "X-Nexo-Token" = "<token impreso al arrancar o NEXO_HTTP_TOKEN>" }
Invoke-RestMethod http://127.0.0.1:7654/health -Headers $headers
Invoke-RestMethod http://127.0.0.1:7654/capabilities -Headers $headers
Invoke-RestMethod http://127.0.0.1:7654/models -Headers $headers
Invoke-RestMethod http://127.0.0.1:7654/diagnostics -Headers $headers
```

Criteria:

- Server only on `127.0.0.1`.
- Token required except for the allowed local HTML route.
- `/health` and `/capabilities` expose the contract/version.
- `/models` exposes the egress policy.
- Responses contain no secrets or full patches.

## Optional live sandbox

Variables:

- `NEXO_SANDBOX_PROVIDER=auto|none|wsl2|container|docker|podman`
- `NEXO_SANDBOX_IMAGE=python:3.12-slim`
- `NEXO_WSL2_NET_ISOLATED=1` only if your local policy really isolates the WSL2
  network.

Criteria:

- If Docker/Podman has no local image, Nexo does not pull automatically and
  reports an honest warning.
- WSL2 is reported as a detected status/capability, but it does not run untrusted
  code until it has its own mounts/env/network wrapper.
- With a real container, agent-origin test commands are wrapped with
  `--network none`, ephemeral HOME/TMP/cache and the workspace mounted at
  `/workspace`.
- Without a real provider, `untrusted_repo` does not auto-run repo code.

## Opt-in connectors

GitHub:

- `CloudGitHubProvider` disabled by default.
- Requires `NEXO_GITHUB_TOKEN`/`GITHUB_TOKEN`, an `owner/repo` repo and approval.
- Reads GitHub resources as a redacted external `ContextItem`.
- Creates a draft PR through the API after approval.
- Does not run `git push`, `git commit` or `git merge`; those actions still go
  through `SafeShellRunner` and `confirm_strict`.

Web/docs:

- Without the conversation's `/web` permission (off by default), `NEXO_ENABLE_REAL_WEB_FETCH=1` or an injected
  fetcher, there is no real network.
- `docs_fetch` uses `official_docs_only` by default.
- Every approved fetch persists a redacted audit and citations.

## Must-fix before a consumable release

- Any failure of the full gate attributable to code.
- HTTP listening outside loopback.
- Full patches or secrets exposed through HTTP/dashboard/reporting/audit.
- Cloud, GitHub or web egress possible without configuration and an explicit
  decision.
- MCP enabled by default without an operator decision.
- `untrusted_repo` running tests/scripts without real isolation or approval.
- A distributable Desktop through a channel that does not honestly declare its
  signing status: the unsigned channel (`npm run dist:unsigned`, see
  [desktop-release.en.md](desktop-release.en.md)) requires published SHA-256 hashes
  and the documented SmartScreen warning; the signed channel requires valid
  Authenticode. In both cases a per-platform installer smoke and a
  decided/tested updater are needed.
