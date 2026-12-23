# Nexo Desktop: development and packaging

🌐 [Español](README.md) · **English**

Nexo's Electron application. This page is the technical reference to **develop,
test and package** the Desktop. If you only want to use the app, read the user
guide: [`docs/guide/desktop.en.md`](../docs/guide/desktop.en.md).

The runtime is still Python and local-first: Electron talks to a single sidecar
over NDJSON 0.7 on `stdio`, without opening a server or giving the renderer
general access to the file system.

> **Status.** The CI matrix configures builds, tests and packaging for Windows,
> macOS and Linux; execution must be verified per target. The `dist:*:dev` packages are unsigned QA artifacts. The unsigned
> release channel (`dist:unsigned`) and the signed one (`dist`) are described in
> [`docs/desktop-release.en.md`](../docs/desktop-release.en.md); there is no
> published installer or generally available updater yet.

## Capabilities

- Persistent conversation catalog: create, activate, search, rename, archive,
  restore and delete with confirmation and ownership checks.
- State isolated by `conversation_id`: a background conversation does not
  contaminate the visible chat.
- Token streaming, queue and runtime status, cancellation and recovery after
  reconnecting the sidecar.
- File picker, drag and drop and clipboard for attachments; the renderer receives
  IDs and metadata, never local paths.
- Attachment-only messages, history with references and bounded thumbnails.
- Model selection, `reasoning_effort` and conversation parallelism.
- Local and cloud approvals with server-decided identity, a visible manifest and a
  strict token when required; approvals inbox.
- Spanish and English interface (follows the system language or the one chosen in
  Settings), light/dark theme, command palette and keyboard navigation.

Opening or revealing an attachment with the operating system stays disabled until
there is a safe, identity-bound primitive on each platform. Staging, reading,
thumbnails and sending work exclusively by ID.

## Requirements

- Node.js 24 and npm, matching CI. `--target=node20` is the main process build
  target; it does not define the development toolchain version.
- Python 3.10 or later.
- A full Nexo checkout: the Desktop needs the Python package and
  `desktop/sidecar/nexo_bridge_entry.py`.
- To actually chat, at least one configured model backend (Ollama is the
  simplest). Neither the build nor the smokes enable cloud.
- To package the sidecar: the `desktop` Python extra with the versions pinned in
  `constraints-sidecar.txt`.

## Development

From the repository root:

```powershell
python -m venv .venv
.venv\Scripts\Activate.ps1
python -m pip install -e ".[desktop]"
cd desktop
npm ci
npm run dev
```

On macOS/Linux activate the environment with `source .venv/bin/activate`; the npm
commands are the same.

`npm run dev` starts Vite and Electron. Electron builds main/preload and launches
`python -m nexo.cli bridge` as the sidecar. The interpreter is chosen like this:
the `NEXO_PYTHON` variable if set; otherwise the Python of the repository's
`.venv`; otherwise the `python` on `PATH`. To use another folder as a project,
select it from the app: the sidecar restarts with the new scope.

`npm run dev:renderer` serves only the renderer at
`http://localhost:5173/mock.html` with sample data and no sidecar.
`window.__demo` walks through states (`approval()`, `streaming()`, `error()`,
`reconnecting()`, `down()`, `ready()`).

### Providers and credentials

The **Settings → Models and providers** section stores the value of an alias used
by `api_key_env` in `models.yaml` (for example `OPENAI_API_KEY`) without sending
it to the chat or showing it again. The value is delegated to the backend's
`CredentialStore`: per-user DPAPI on Windows or the system keyring when
available. An environment variable with the same name still takes precedence.
URLs, models and profiles remain defined in `models.yaml`.

## Verification

During development:

```powershell
cd desktop
npm run typecheck
npm test
npm run build
```

End-to-end tests of the renderer over the mock (Playwright + axe audit):

```powershell
npm run e2e
```

Performance budgets of the initial bundle (see
[`src/renderer/perf/README.en.md`](src/renderer/perf/README.en.md)):

```powershell
npm run build:renderer
npm run perf
```

## Unsigned QA package

```powershell
cd desktop
npm run dist:dev
npm run smoke:packaged
```

By default the artifacts are written to `desktop/release-dev/`. On Windows:

- `release-dev/Nexo Desktop-<version>-x64.exe`: unsigned NSIS installer.
- `release-dev/win-unpacked/Nexo Desktop.exe`: portable QA application.
- `release-dev/win-unpacked/resources/bin/nexo-bridge.exe`: frozen sidecar.

To produce only the unpacked folder or write outside the checkout:

```powershell
npm run dist:dir:dev
npm run dist:dir:dev -- --output-dir C:\tmp\nexo-desktop-release-dev
```

You can also set `NEXO_DESKTOP_RELEASE_DEV_DIR`. These artifacts are not signed,
may show operating system warnings and are not published.

`smoke:packaged` uses an isolated profile and a local-only policy: it starts the
packaged app and requires the sidecar handshake, the conversation catalog,
commands and a clean shutdown. That smoke does not create a window. The
[native renderer walkthrough](../docs/desktop-renderer-qa.en.md) also checks the
preload, interface and an offline response from the packaged sidecar.

### Reproducible sidecar

To build the sidecar with the packager pin:

```powershell
python -m pip install -c constraints-sidecar.txt -e ".[desktop]"
npm run build:sidecar
```

The build pins `SOURCE_DATE_EPOCH` and `PYTHONHASHSEED=0` and leaves
`nexo-bridge.exe.manifest.json` next to the binary with its SHA-256 and the
Python and PyInstaller versions. The PyInstaller xref allows checking the
imports: the `nexo` modules outside the bundle do not appear in the bridge path,
so not every submodule is included dynamically. The build normalizes the xref
paths to `<user>` and verifies that the profile path remains neither in the xref
nor in the executable.

## Releases

| Channel | Command | Output | Use |
|---|---|---|---|
| Unsigned QA | `npm run dist:dev` | `desktop/release-dev/` | Internal testing; not distributed |
| Unsigned release | `npm run dist:unsigned` | `desktop/release-unsigned/` | Channel approved for 1.0, with published SHA-256 hashes |
| Signed release | `npm run dist` | `desktop/release/` | Requires valid Authenticode; fails closed |

The unsigned channel and how to check the SHA-256 before installing are in
[`docs/desktop-release.en.md`](../docs/desktop-release.en.md).

### Signed Windows release

```powershell
python -m pip install -e ".[desktop]"
cd desktop
npm ci
npm run signing:readiness
npm run dist
npm run verify:signatures
npm run smoke:installer:required
```

`npm run dist` freezes and signs the sidecar, builds renderer/main, runs
electron-builder 26 and copies the result to `desktop/release/`. It fails if the
Authenticode signature is not valid for the installer, the app, the sidecar or the
bundled native binaries. To check an already built signed release:

```powershell
npm run smoke:packaged -- --release-dir release
npm run verify:signatures
```

Supported identities:

```powershell
# OV/EV certificate installed in CurrentUser\My
$env:NEXO_WIN_CERT_SHA1 = "<SHA1 thumbprint without spaces>"

# CI alternative: local or base64 PFX
$env:WIN_CSC_LINK = "C:\secure\nexo-codesign.pfx"
$env:WIN_CSC_KEY_PASSWORD = "<password>"
```

Optionally: `NEXO_WIN_CERT_SUBJECT_NAME`, `NEXO_WIN_CERT_AUTO_SELECT=1` and
`NEXO_SIGNTOOL_EXE` (`CSC_LINK` and `SIGNTOOL_EXE` are also accepted). Also set
`NEXO_WIN_EXPECTED_CERT_SHA1` or `NEXO_WIN_EXPECTED_PUBLISHER` to verify the
expected identity. Never version the PFX or print passwords in logs.

The matrix configures QA artifacts for macOS and Linux; they need their own
native smokes. Signing and notarization remain deferred until after 1.0.

## Architecture

```text
Electron main  -- spawn -->  python -m nexo.cli bridge
      |                      local-first Python sidecar
      | NDJSON 0.7 over stdio
      v
preload (contextBridge: window.nexo)
      v
React/TypeScript renderer (state per conversation_id, es/en i18n)
```

- **main** validates the sender, IDs and handshake; supervises the sidecar,
  reconnects with backoff and keeps paths out of the renderer.
- **preload** runs with `contextIsolation: true`, `nodeIntegration: false` and
  `sandbox: true`; it exposes concrete methods, never `ipcRenderer`.
- **renderer** consumes allowlisted DTOs and keeps the state separated per
  conversation.
- **sidecar** is the authority for ownership, catalog, attachments, models,
  approvals, runtime and persistence.

Canonical contracts:

- [`docs/contracts/desktop-bridge.en.md`](../docs/contracts/desktop-bridge.en.md)
  and its export [`desktop-bridge.contract.json`](../docs/contracts/desktop-bridge.contract.json)
- [`docs/contracts/conversation-catalog.en.md`](../docs/contracts/conversation-catalog.en.md)
- [`docs/contracts/conversation-attachments.en.md`](../docs/contracts/conversation-attachments.en.md)
- [`docs/desktop-security.en.md`](docs/desktop-security.en.md): review against the
  Electron security guide, fuses and ASAR integrity.

The TypeScript mirror of the protocol is in `src/shared/protocol.ts`.

## Security invariants

1. The renderer receives no paths, secrets, `ipcRenderer` or general Node access.
2. Every mutation carries a server-decided identity; main does not infer the
   active conversation.
3. `confirm_strict` requires the person to type the exact token; it is never
   auto-filled.
4. The sidecar's stderr goes to the app log, not to the chat content.
5. The Desktop does not enable cloud or HTTP by default. Every cloud send requires
   a policy, a manifest and a durable approval when applicable.
6. Attachment cancellation and progress are correlated with the authoritative
   operation ID, even before or after the ACK.
7. Late events of a deleted conversation cannot recreate it.
8. The `idle`, `queued`, `running`, `awaiting_approval`, `failed` and
   `interrupted` states are projected without mixing them with the visible
   turn's state.

## Scripts

| Command | Purpose |
|---|---|
| `npm run dev` | Vite + Electron with a local sidecar |
| `npm run dev:renderer` | Renderer only (includes `mock.html` with sample data) |
| `npm run dev:electron` | Builds main/preload and opens Electron |
| `npm run typecheck` | TypeScript contracts of renderer, main and E2E |
| `npm test` / `npm run test:watch` | Vitest suite |
| `npm run e2e` | Renderer E2E with Playwright and axe |
| `npm run build` | Build of renderer, main and preload |
| `npm run build:renderer` / `npm run build:main` | Each part of the build separately |
| `npm run build:sidecar` | Freezes the Python sidecar with PyInstaller |
| `npm run perf` | Performance budgets of the initial bundle |
| `npm run brand:generate` | Regenerates PNG/ICO/ICNS from `assets/brand/nexo-mark.svg` |
| `npm run dist:dev` / `npm run dist:dir:dev` | Unsigned installer or folder for QA |
| `npm run dist:unsigned` | Unsigned release with manifest and SHA-256 |
| `npm run dist` / `npm run dist:dir` | Signed release; fails without a valid identity |
| `npm run signing:readiness` | Windows signing preflight |
| `npm run verify:signatures` / `npm run verify:signatures:dir` | Verifies the release's Authenticode |
| `npm run smoke:packaged` | Smoke of the packaged executable |
| `npm run smoke:installer` / `npm run smoke:installer:required` | Installs, runs and uninstalls the release |

### Documentation screenshots

The screenshots in `docs/assets/screenshots/` come from the mock with sample
data. To regenerate them when the interface changes:

```powershell
cd desktop
npm ci
node scripts/capture-doc-screenshots.mjs
```

It generates WebP files per scene, language (es/en) and theme (light/dark). If
the Chromium bundled with Playwright is not installed, point
`NEXO_CAPTURE_CHROMIUM` at an existing one.
