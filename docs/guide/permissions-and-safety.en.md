# Permissions and safety

🌐 [Español](permissions-and-safety.md) · **English**

Nexo works on your files and can run commands, so everything it does goes through
the same policy, whether you use the terminal, the Desktop, the Console, the API
or an editor. This guide explains what it does on its own, what it asks you and
how to undo changes.

## The three permission modes

Each conversation has its own mode. It always starts in **Ask first**.

| Operation | Ask first (`ask`) | Accept edits (`accept_edits`) | Automatic (`automatic`) |
|---|---|---|---|
| Search, list and read | yes | yes | yes |
| Create or edit inside your working folders | asks for approval | yes | yes |
| Move or rename inside | asks for approval | yes, unless it overwrites | yes |
| Delete or overwrite | strict approval | strict approval | yes |
| Change anything outside your working folders | strict approval | strict approval | yes |
| Run commands or scripts | preview + approval | preview + approval | yes |
| Send sensitive content to the cloud | preview + approval | preview + approval | yes |

Change it with `/permissions ask|accept_edits|automatic` or from the Desktop
selector.

> **Automatic skips ordinary approvals.** Mandatory isolation, cloud-policy and
> external MCP-tool controls remain in force. When you turn it on you will see a
> reinforced warning (irreversible deletion, system damage,
> credentials and cloud sends) that is confirmed once per conversation. It does
> not bypass operating system permissions. Use it only in folders you fully trust.

## Approvals

When Nexo needs your permission, the action stays pending and Nexo tells you:

- `/approve` approves, `/deny` rejects and `/cancel` discards the mission or action.
- **Strict approval:** for sensitive actions you have to type an exact text, for
  example `git push`. It is never filled in automatically.
- Except in the Automatic mode, these always ask for approval, even in an
  autonomous mission: touching `.env`, credentials, CI workflows or executable
  scripts; deleting, moving or renaming files; installing dependencies or using
  the network; and git commands that change the repository (`add`, `commit`,
  `stash`, `checkout`, `push`, `merge`). Other git subcommands that rewrite
  history, such as `rebase` or `reset`, are not allowed.
- What Nexo can do without asking in an autonomous mission is limited to reading,
  listing, searching, querying the inventory, running the project's tests and
  preparing change previews.

## Commands and their risk level

| Class | Examples | Default |
|---|---|---|
| Read only | `git status`, `git log`, `pip list` | automatic |
| Recognized tests | `python -m pytest` inside the project | automatic, with a sanitized environment |
| Git write | `git add` | confirmation |
| Critical git write | `git commit`, `git push`, `git merge`, `git stash`, `git checkout` | strict confirmation |
| Build tools | `pip install`, `npm install`, `make` | confirmation |
| Destructive | `rm -rf`, `chmod -R 777` | strict confirmation |

Creating sensitive files (`.env*`, `.github/workflows/*`, `*.ps1`, `*.bat`,
`*.cmd`) always escalates to strict confirmation.

## Third-party repositories

**Running a repository's tests means running its code.** For repos that are not
yours, use the `untrusted_repo` profile:

```powershell
$env:NEXO_RISK_PROFILE = "untrusted_repo"
```

Isolation can use a Docker or Podman container with the configured local image
(`python:3.12-slim` by default; Nexo never downloads it on its own), WSL2 with
bubblewrap on Windows, or native bubblewrap on Linux. Without a real tier,
`untrusted_repo` requires approval; with one, some recognized tests may be
auto-approved. `nexo product-check` tells you which isolation is available.

## Undoing changes

- **Last change:** managed patches keep a prior copy and attempt rollback after
  application or validation failures. Policy may skip tests, and rollback can fail.
  Restoration after restart requires available snapshots. Arbitrary command effects
  are not undone.
- **Restore a patch after a restart (opt-in):** with `NEXO_PATCH_SNAPSHOTS=1`,
  Nexo keeps an exact copy of each file before changing it, only on your machine.
  The `restore_patch` tool (with approval and hash verification) reverts that
  patch. Snapshots live in
  `.nexo_data/<project-id>/patch_records/snapshots/`; to clean them, delete that
  folder (not the whole project folder).
- **Git is still your safety net:** work on a branch or in a managed worktree
  (`/worktrees create`).

## Network (web tools)

- The network is **off** in every conversation. Turn it on with `/web docs` (official documentation and
  PyPI/npm package registries) or `/web todo` (also arbitrary pages and search). `/web off` turns it off
  again and `/web` with no argument shows the state.
- It is a conversation permission, not a per-call approval: with the network off the model does not even
  see the web tools. `privacy_strict` always blocks them, even with `/web todo`.
- What comes back from the web is **untrusted content**: it is cleaned (no scripts or hidden text),
  delimited as data and phrases that look like instructions are flagged. In addition, **in the same turn
  that web content enters, Nexo does not run commands, deletions or moves**: the turn stops and tells you
  what was requested; if you want it, ask for it in a new message. Edits and tests follow your permission mode.
- Every executed query is recorded in `web_audit.jsonl` with its citations.

## Cloud and credentials

- Everything is local by default. The cloud is only used if you configure and
  allow it (`NEXO_ALLOW_CLOUD_FALLBACK=1`), and Nexo asks for confirmation before
  each send, showing what is sent and to whom. Automatic mode can bypass that ordinary
  approval; mandatory security and cloud-policy controls still apply.
- API keys use DPAPI on Windows or an available keyring on Linux/macOS with the
  `[keyring]` extra. Without secure storage, saving fails unless you opt into the
  reversible, unencrypted file with `NEXO_ALLOW_FILE_CREDENTIALS=1`. They are always
  shown masked. Manage them with `/keys` or in the Desktop.

More in [Data and privacy](data-and-privacy.en.md).

**For developers:** the full model, with its known limits, is in
[security-model.en.md](../security-model.en.md) and the exact matrix in
[contracts/conversation-filesystem.en.md](../contracts/conversation-filesystem.en.md).
