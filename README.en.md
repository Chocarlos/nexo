<p align="center">
  <img src="desktop/assets/brand/nexo-mark.svg" width="96" alt="Nexo logo">
</p>

<h1 align="center">Nexo</h1>

<p align="center">
  <strong>Your local-first development agent.</strong><br>
  It understands your repository, plans, proposes safe changes and keeps evidence of everything it does,<br>
  with your model, on your machine and under your rules.
</p>

<p align="center">
  🌐 <a href="README.md">Español</a> · <strong>English</strong>
</p>

<p align="center">
  <img alt="Python 3.10+" src="https://img.shields.io/badge/python-3.10%2B-3776AB">
  <img alt="License MIT OR Apache-2.0" src="https://img.shields.io/badge/license-MIT%20OR%20Apache--2.0-blue">
  <img alt="1.0 targets: Windows x64 · Linux x64" src="https://img.shields.io/badge/1.0%20targets-Windows%20x64%20%C2%B7%20Linux%20x64-lightgrey">
  <img alt="Status: local release candidate" src="https://img.shields.io/badge/status-local%20release%20candidate-orange">
</p>

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/assets/screenshots/desktop-conversation-en-dark.webp">
  <img alt="Nexo Desktop showing a proposed change with its diff" src="docs/assets/screenshots/desktop-conversation-en-light.webp">
</picture>
<p align="center"><sub>Nexo Desktop with sample data.</sub></p>

## What is Nexo?

Nexo is a software development agent that works **on your machine**. You ask for
an outcome in plain language ("fix this error and keep the tests passing") and
Nexo inspects the repository, retrieves the context that matters, plans, runs
the allowed actions and asks for your approval before doing anything sensitive.
Managed patches are applied with a backup and rollback, and every mission ends with a
verifiable report.

## What you can do with Nexo

- 🔎 **Understand a codebase:** architecture, dependencies and the impact of a change.
- 🛠️ **Fix and build:** debug errors, create modules with their tests and apply
  safe patches.
- 🧭 **Run long missions:** plan, execute step by step, validate and repair.
- ✅ **Stay in control:** you approve, reject or undo; nothing sensitive happens
  silently.
- 🧩 **Work where you prefer:** desktop app, terminal, web Console, local API or
  your editor over MCP.
- 🧠 **Remember your project:** per-project memory and instructions in `NEXO.md`.

## Why Nexo

| Local-first | Safe by default | Auditable |
|---|---|---|
| Works with local models (Ollama, llama.cpp). The cloud is optional and always authorized by you. | Three permission modes, strict approvals for sensitive actions and rollback for managed patches. | Every action leaves evidence and every mission a report. No telemetry. |

## Status

> Nexo is usable for development and controlled pilots, but **it is not a
> generally available release yet**: there is no published Desktop installer.
> What is ready, what is missing and the latest verification:
> [project status](docs/project-status.en.md).

The local 1.0 release candidate targets Windows x64 and Linux x64; macOS and
other architectures follow later. Linux builds and WSL2 smokes do not establish
full acceptance of the final candidate.

The [real packaged-app walkthrough](docs/desktop-renderer-qa.en.md) includes Home
and Settings screenshots and explains which flows were checked with the sidecar connected.

Screenshots show sample renderer data. To verify a local package and its hashes,
see the [distribution guide](docs/desktop-release.en.md).

## Quick start

You need Python 3.10 or later. Ollama is optional: without it you can try the
offline demo.

<details open>
<summary><strong>Windows (PowerShell)</strong></summary>

```powershell
git clone https://github.com/Chocarlos/nexo.git; cd nexo
python -m venv .venv; .venv\Scripts\Activate.ps1
pip install -e .
nexo doctor      # check the environment
nexo demo        # full flow, no model or network
nexo run         # start working
```

</details>

<details>
<summary><strong>Linux</strong></summary>

```bash
git clone https://github.com/Chocarlos/nexo.git && cd nexo
python3 -m venv .venv && source .venv/bin/activate
pip install -e .
nexo doctor      # check the environment
nexo demo        # full flow, no model or network
nexo run         # start working
```

</details>

To use a local model, install [Ollama](https://ollama.com) and run
`ollama pull llama3`. Full guide: [Install Nexo](docs/guide/installation.en.md) ·
[Getting started](docs/guide/getting-started.en.md).

## Ways to use Nexo

| Surface | How to start | Guide |
|---|---|---|
| 🖥️ **Desktop** | `cd desktop && npm ci && npm run dev` | [Nexo Desktop](docs/guide/desktop.en.md) |
| ⌨️ **Terminal** | `nexo run` (full screen with the `[tui]` extra) | [Terminal](docs/guide/terminal.en.md) |
| 🌐 **Web Console** | `nexo run --daemon --http-port 7654` → `/console` | [Console and API](docs/guide/console.en.md) |
| 🔌 **Local API** | HTTP on `127.0.0.1` with a token | [Console and API](docs/guide/console.en.md) |
| 🧰 **Editors (MCP)** | `python -m nexo.mcp_server --workspace . --enable` | [Editors](docs/guide/editors.en.md) |

## Essential commands

Ask for things in plain language; these commands give you control:

| Command | What for |
|---|---|
| `/status` | What Nexo is doing and what it needs from you |
| `/approve` · `/deny` | Approve or reject the pending action |
| `/cancel` | Cancel the current mission or action |
| `/permissions` | See or change the permission mode |
| `/effort high` | More depth on the next turn |
| `/model` | See or change the model |
| `/doctor` | System diagnostics |
| `/dream-status` | Memory consolidation status |

All commands: [command reference](docs/guide/commands.en.md).

## Safety in 30 seconds

- **Ask first** (default): reads freely; asks for approval to edit, run commands
  or send anything to the cloud.
- **Accept edits:** edits inside your working folders; everything else still
  asks.
- **Automatic:** skips ordinary approvals; mandatory isolation, cloud-policy and
  external MCP-tool controls remain in force. Requires a reinforced confirmation.

Except in Automatic, deleting files, `git push`, touching credentials or
workflows always asks for approval, and the most sensitive actions require you
to type an exact confirmation text. More in [Permissions and safety](docs/guide/permissions-and-safety.en.md).

## Documentation

| For users | For developers |
|---|---|
| [Install Nexo](docs/guide/installation.en.md) | [Architecture](docs/architecture.en.md) |
| [Getting started](docs/guide/getting-started.en.md) | [Configuration and environment variables](docs/configuration.en.md) |
| [Nexo Desktop](docs/guide/desktop.en.md) | [HTTP API contract](docs/contracts/local-http.en.md) |
| [Models](docs/guide/models.en.md) | [Security model](docs/security-model.en.md) |
| [Data and privacy](docs/guide/data-and-privacy.en.md) | [Testing and CI](docs/testing.en.md) |
| [Troubleshooting](docs/guide/troubleshooting.en.md) | [Architecture baseline (`architecture-baseline.en.md`)](docs/contracts/architecture-baseline.en.md) |
| [All guides →](docs/README.en.md) | [All technical reference →](docs/README.en.md#technical-reference) |

## Contributing

How to set up the environment, run the quality gate and keep the documentation
in both languages is explained in [CONTRIBUTING.en.md](CONTRIBUTING.en.md).

## License

Nexo's source code is distributed under **MIT OR Apache-2.0**, at your option
([LICENSE-MIT](LICENSE-MIT) · [LICENSE-APACHE](LICENSE-APACHE)). The product usage
editions (Free and paid) are explained in
[Usage license](docs/guide/licensing.en.md).
