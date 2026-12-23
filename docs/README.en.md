# Nexo documentation

🌐 [Español](README.md) · **English**

The documentation has two levels: **guides** for using Nexo, short and step by
step, and a complete **technical reference** for anyone who wants to know it in
depth or contribute.

## User guides

| Guide | What for |
|---|---|
| [Install Nexo](guide/installation.en.md) | Requirements, installation, extras and uninstalling |
| [Getting started](guide/getting-started.en.md) | From zero to your first task in ten minutes |
| [Nexo Desktop](guide/desktop.en.md) | The desktop app: conversations, missions and approvals |
| [Terminal](guide/terminal.en.md) | The terminal face |
| [Web Console and local API](guide/console.en.md) | Operate Nexo from the browser or from scripts |
| [Permissions and safety](guide/permissions-and-safety.en.md) | What it does on its own, what it asks you and how to undo |
| [Models](guide/models.en.md) | Ollama, llama.cpp, OpenAI-compatible, Anthropic and the cloud |
| [Command reference](guide/commands.en.md) | `nexo …` and `/…` commands |
| [Skills and extras](guide/skills-and-extras.en.md) | Extend Nexo without compromising your machine |
| [Editors (MCP)](guide/editors.en.md) | Use Nexo from VS Code, Cursor or OpenCode |
| [Usage license](guide/licensing.en.md) | Free edition and importing licenses |
| [Data and privacy](guide/data-and-privacy.en.md) | What is stored, where, and what leaves your machine |
| [Troubleshooting](guide/troubleshooting.en.md) | Common errors and how to solve them |

## Technical reference

**Product**

- [Project status](project-status.en.md): what is ready, what is missing and the
  latest verification.
- [Architecture](architecture.en.md): surfaces, the turn cycle, missions, context
  retrieval, persistence and a code map.
- [Configuration](configuration.en.md): every environment variable and file.
- [Security model](security-model.en.md): risk classes, test execution and their
  limits.

**Models and agents**

- [Model configuration](model-configuration.en.md) and
  [Anthropic provider](anthropic-provider.en.md)
- [Validation profiles](validation-profiles.en.md)
- [Per-project cloud policy](project-cloud-policy.en.md)
- [GraphRAG benchmark](graphrag-benchmark.en.md)

**Extensions**

- [Skills](skills.en.md), [extras](extras.en.md) and [plugins](plugins.en.md)
- [MCP and HTTP in separate processes](mcp-http-contract.en.md)

**Distribution**

- [Desktop distribution](desktop-release.en.md), [releases and updater](releases.en.md)
  and [update contract](update-contract.en.md)
- [Local diagnostics](diagnostics-telemetry.en.md)
- [Desktop development and packaging](../desktop/README.en.md) and its
  [security review](../desktop/docs/desktop-security.en.md)

**Quality**

- [Testing and CI](testing.en.md), [product-check](beta-readiness.en.md) and
  [Linux portability](linux-portability.en.md)

## Contracts

Contracts pin formats and invariants that the code and the tests respect.

| Contract | Surface |
|---|---|
| [local-http.en.md](contracts/local-http.en.md) | Local HTTP API (`nexo.local_http`) |
| [desktop-bridge.en.md](contracts/desktop-bridge.en.md) | Desktop NDJSON protocol |
| [conversation-filesystem.en.md](contracts/conversation-filesystem.en.md) | Conversations, folders and the permission matrix |
| [conversation-catalog.en.md](contracts/conversation-catalog.en.md) | Conversation catalog |
| [conversation-attachments.en.md](contracts/conversation-attachments.en.md) | Attachments |
| [integrations.en.md](contracts/integrations.en.md) | VS Code, MCP, approvals, web and GitHub |
| [action-bridge.en.md](contracts/action-bridge.en.md) | Turn and runtime actions |
| [license-artifact.en.md](contracts/license-artifact.en.md) | Signed licenses |
| [architecture-baseline.en.md](contracts/architecture-baseline.en.md) | Structural debt and the architecture gate |

Editor integrations: [`integrations/editors`](../integrations/editors/README.en.md)
and [`integrations/vscode`](../integrations/vscode/README.en.md).

## Languages

Every document has its English version next to it (`X.en.md`). Spanish is the
reference version; if you find a difference, the Spanish text prevails.
