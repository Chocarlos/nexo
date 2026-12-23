# Nexo Desktop

🌐 [Español](desktop.md) · **English**

Nexo Desktop is Nexo's desktop app: conversations, missions, approvals and
changes in a single window. Inside, it uses the same local engine as the
terminal; nothing leaves your machine unless you authorize it.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="../assets/screenshots/desktop-home-en-dark.webp">
  <img alt="Nexo Desktop home screen" src="../assets/screenshots/desktop-home-en-light.webp">
</picture>

<sub>Screenshots with sample data.</sub>

## Open the Desktop

There is no public installer yet. There are two ways to use it:

**From source (recommended today).** With Nexo installed
([Install Nexo](installation.en.md)), Python 3.10 or later and Node.js 24:

```powershell
cd desktop
npm ci
npm run dev
```

The `desktop` extra (`pip install -e ".[desktop]"`) is only needed to package
the sidecar (`npm run build:sidecar`). The packaged Desktop includes Electron
and the Python sidecar.

**Unsigned Windows installer.** `npm run dist:unsigned` builds an installer in
`desktop/release-unsigned/` with its SHA-256. Before running it, check the hash;
Windows SmartScreen will warn about an unknown publisher. The steps are in
[Desktop distribution](../desktop-release.en.md).

## A quick tour

### Conversations

The sidebar groups your conversations by date and project. Each one keeps its
history, its permission mode and its working folders, and can keep working in the
background while you look at another.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="../assets/screenshots/desktop-conversation-en-dark.webp">
  <img alt="Conversation with a proposed change and its diff" src="../assets/screenshots/desktop-conversation-en-light.webp">
</picture>

Type what you need in the composer. Below the text you choose:

- **Permissions:** *Ask first*, *Accept edits* or *Automatic* (see below).
- **Model and effort:** which model answers and how much analysis depth it uses.
- **Attachments:** the `+` button, drag and drop or paste. Nexo handles them by ID
  and never sends the path of your files to the model.

Type `/` to see the available commands and `@` to mention files.
Selecting a file inserts `@"file path"` into the draft; send the message to use
its redacted preview as context for that turn. You can also type
`@file:src/app.py` or `@file:"src/my file.py"`. Paths must stay inside the active
project. Sensitive sources remain blocked; a mention grants no permissions.
The model receives notices for missing files, unavailable content and budget
truncation. This context is resolved again on each send and is not added to the
conversation's persistent active context.

### Missions and plan

For long objectives, Nexo works in a mission: it plans, runs steps and validates.
The **Plan** panel shows the phases, the progress and the execution tree.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="../assets/screenshots/desktop-mission-en-dark.webp">
  <img alt="Mission in progress with phases, steps and execution tree" src="../assets/screenshots/desktop-mission-en-light.webp">
</picture>

Plan also loads recorded subagent results, this session's processes and patches
observed by the session. You can refresh the data and read or download the
mission's Markdown summary. Empty data and unavailable sources are distinct;
blocked, cancelled and failed rollback states are not presented as success.

The side panels (**Changes**, **Terminal**, **Files**, **Plan** and **Layers**)
open from the top bar.

### Approvals inbox

Everything waiting for your decision, from any conversation, shows up in the
inbox: patches, commands, plans, cloud sends and MCP requests. You can look at the
changes before approving.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="../assets/screenshots/desktop-inbox-en-dark.webp">
  <img alt="Approvals inbox with a pending patch" src="../assets/screenshots/desktop-inbox-en-light.webp">
</picture>

Sensitive actions (for example `git commit`) ask you to type the exact
confirmation text; the app never fills it in for you.

## Permission modes

| Mode | What it does |
|---|---|
| **Ask first** | Asks for approval before editing, running or sending to the cloud. This is the default mode. |
| **Accept edits** | Edits inside your working folders without asking; commands, deletions, overwrites and cloud sends still ask for approval. |
| **Automatic** | Skips ordinary approvals; mandatory isolation, cloud-policy and external MCP-tool controls remain in force. It asks for a reinforced confirmation when turned on. Use it only in fully trusted folders. |

The mode applies per conversation. Details in
[Permissions and safety](permissions-and-safety.en.md).

## Sections of the app

The icon bar on the left gives access to: **Home**, **Approvals inbox**,
**Review and worktrees**, **Code graph**, **Memory and knowledge**, **Library**
(skills, plugins, extras and MCP), **Observability**, **Diagnostics**,
**Settings** and **Account and license**.

In **Settings** you change the language (Spanish or English), the theme (system,
light or dark) and the density, and manage models, credentials, permissions and
updates. Cloud provider keys are stored in **Settings → Models and providers**:
they use DPAPI or an available keyring and are never shown again. Without secure
storage, saving fails unless you opt into the reversible, unencrypted file with
`NEXO_ALLOW_FILE_CREDENTIALS=1`.

## Keyboard shortcuts

| Shortcut | Action |
|---|---|
| `Ctrl N` | New conversation |
| `Ctrl B` | Show or hide the sidebar |
| `Ctrl ,` | Open Settings |
| `Ctrl U` | Attach files |
| `Enter` / `Shift Enter` | Send / new line |
| `Esc` | Reject the open approval |
| `Ctrl Shift D` | Changes panel |
| `` Ctrl ` `` | Terminal panel |
| `Ctrl P` | Files panel |
| `Ctrl Shift L` | Layers panel |

On macOS, `Cmd` replaces `Ctrl`.

## What it does not do yet

The Plan panel displays recorded subagent results and lets you read and download
an available mission report. This does not imply remote-agent support. Opening an
attachment with the operating system stays disabled until there is a safe way to
do it on each platform.

**For developers:** building, testing and packaging the Desktop is explained in
[`desktop/README.en.md`](../../desktop/README.en.md).
