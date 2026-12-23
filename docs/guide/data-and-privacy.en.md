# Data and privacy

🌐 [Español](data-and-privacy.md) · **English**

Nexo is local-first: your code, your conversations and your attachments stay on
your machine unless you authorize otherwise.

## What leaves your machine

**By default, nothing.**

- **No telemetry.** Nexo does not send usage data. There is an opt-in technical
  diagnostics log (`NEXO_DIAGNOSTICS_ENABLED=1`) that is only written locally and
  never stores prompts, answers, file contents, paths or secrets.
- **Local models.** With Ollama or llama.cpp, inference happens on your machine.
- **Cloud only with permission.** Using a cloud provider requires configuring it,
  allowing it (`NEXO_ALLOW_CLOUD_FALLBACK=1`) and, by default, approving each
  send. The approval shows the destination, provider, model, retention and the
  list of attachments before sending anything. You can block the cloud per
  project, and `NEXO_MODEL_PRIVACY_MODE=privacy_strict` always blocks it.
- **Real network off.** Web search and GitHub are opt-in; every approved query is
  audited with its citations.

## Attachments

- Nexo handles each attachment through an opaque identifier: it never sends the
  path of your files to the model or shows it in the interface.
- Attaching a file does **not** authorize uploading it to the cloud: that still
  asks for approval.
- Local semantic analysis of images, audio or scanned PDFs is optional
  (`NEXO_ATTACHMENT_LOCAL_SEMANTICS`) and uses a local model.

## What is stored and where

| What | Where |
|---|---|
| A project's history, index, missions, reports and traces | `.nexo_data/` inside the project |
| Conversations, attachments and scratch space | Nexo's data folder: `%LOCALAPPDATA%\Nexo` (Windows), `~/Library/Application Support/Nexo` (macOS), `~/.local/share/nexo` (Linux) |
| License | `%LOCALAPPDATA%\Nexo\license.json` or `~/.config/nexo/license.json` |
| Preferences | `user_config.json` in `%APPDATA%\Nexo\` or `~/.config/nexo/` |
| API keys | System store (DPAPI on Windows, keyring on Linux/macOS) |

Before storing or showing logs, traces and reports, Nexo redacts keys, tokens and
passwords. API keys always appear masked.

That redaction does not guarantee redaction of outbound content: a cloud approval
may authorize sensitive data without internal redaction; Automatic mode can also
allow this, subject to cloud policy.

Opt-in snapshots (`NEXO_PATCH_SNAPSHOTS=1`) keep exact pre-images without redaction
or encryption, so they may contain secrets; see where to
[delete them](permissions-and-safety.en.md#undoing-changes).

If a system has no secure store (neither DPAPI nor keyring), Nexo does **not** save
the key to a file unless you accept it with `NEXO_ALLOW_FILE_CREDENTIALS=1`; that
file is reversible, not encrypted, and Nexo says so.

## Deleting your data

- **A project:** delete its `.nexo_data/` folder.
- **Conversations and attachments:** delete them from the Desktop or delete Nexo's
  data folder.
- **An API key:** `/keys delete <name>`.
- **The license:** `nexo license clear CONFIRM-CLEAR-LICENSE`.

Nexo does not move or delete data on its own. If an older project has
`.chatbot_data/`, Nexo keeps using it; `nexo doctor` explains how to rename it to
`.nexo_data/` if you want.

**For developers:** [diagnostics-telemetry.en.md](../diagnostics-telemetry.en.md),
[project-cloud-policy.en.md](../project-cloud-policy.en.md) and
[contracts/conversation-attachments.en.md](../contracts/conversation-attachments.en.md).
