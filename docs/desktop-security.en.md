# Electron Desktop security

🌐 [Español](desktop-security.md) · **English**

Nexo separates the Electron renderer, main process and Python sidecar. This
checklist documents implemented controls and how to verify them. Repository
trust and command execution follow the [workspace security model](security-model.en.md).
The Chromium sandbox does not turn Python sidecar processes into an operating-system sandbox.

## Controls and verification points

| Boundary | Current control | Source and test |
|---|---|---|
| Renderer | `contextIsolation: true`, `sandbox: true`, `nodeIntegration: false`, `webSecurity: true`; no `allowRunningInsecureContent: true` | `desktop/src/main/main.ts`; `securityConfig.test.ts` |
| Preload | `contextBridge` exposes the typed `window.nexo` API, not `ipcRenderer` or Electron. Execution tools go through runtime permissions and approvals | `desktop/src/preload/preload.ts`; `securityConfig.test.ts`, `preload.test.ts` |
| IPC | Only the expected webContents and its mainFrame can request operations. Typed payloads and server validation; pending approvals and identifiers cannot be replaced with a client boolean | `desktop/src/main/ipc.ts`; `ipc.test.ts` |
| Navigation | Global webContents guards restrict navigation and redirects to the allowed document/origin; new windows denied, allowed HTTP(S) links open in the system browser; webviews blocked | `navigationPolicy.ts`, `securityGuards.ts` and their tests |
| Web permissions | Denied by default; only sanitized clipboard writes from the authorized origin. This exception does not allow clipboard reads | `navigationPolicy.ts`, `securityGuards.ts` and their tests |
| CSP | Production retains `default-src 'self'`, `script-src 'self'`, `connect-src 'self'`; no remote scripts or `unsafe-eval`. `style-src 'unsafe-inline'` supports UI styles; images and fonts allow `data:` | `desktop/index.html`; `securityConfig.test.ts` |
| Development origin | Development URL restricted to loopback; the package ignores `NEXO_RENDERER_URL` and loads its local entry | `main.ts`, `devRendererUrl.ts` and their tests |
| Credentials | Main does not force the file-credential fallback. The sidecar retains its secure storage policy and fails closed | `credentialPolicy.test.ts`; `docs/security-model.en.md` |
| Executable | Fuses disable RunAsNode, NODE_OPTIONS and inspect; enable ASAR integrity and OnlyLoadAppFromAsar | `desktop/electron-builder.yml`; also inspect the real executable flags |
| Sidecar | Validated NDJSON protocol, supervised startup, bounded retries and clean shutdown. Packaged smoke requires real catalogs and acknowledged shutdown | `sidecar.ts`, `sidecar.test.ts`; `scripts/smoke_desktop_packaged.py` |

The `EnableCookieEncryption` and `GrantFileProtocolExtraPrivileges` fuses retain
their current values, off and on. They are not presented as strengthened controls.
The application loads its renderer over `file://` with the navigation guards above.
A fuse reader may display new unnamed fuses; do not infer guarantees from those values.

## Reproducible verification

From `desktop/`, with Node 24 and dependencies matching `package-lock.json`:

```powershell
npm audit
npm audit --omit=dev
npm test -- --maxWorkers=2 src/main/securityConfig.test.ts src/main/securityGuards.test.ts src/main/navigationPolicy.test.ts src/main/credentialPolicy.test.ts src/main/sidecar.test.ts src/main/ipc.test.ts
```

Production and all-dependency audits have different scopes. A result with no
advisories is an observation of that lock at the time of the query; it does not
prove the absence of unknown vulnerabilities.

For an unsigned local test, from the repository root with the build environment's
Python first on PATH:

```powershell
python scripts/build_desktop_dist.py --dir --unsigned-dev
python scripts/smoke_desktop_packaged.py --release-dir desktop/release-dev --timeout 120
```

Read the executable fuses from `desktop/`:

```powershell
node node_modules/@electron/fuses/dist/bin.js read --app "release-dev/win-unpacked/Nexo Desktop.exe"
```

Do not substitute a direct `electron-builder` call for the build wrapper when
validating the complete application: the wrapper creates the sidecar and metadata
first. A package without `resources/bin/nexo-bridge.exe` can start Electron and fail
before handshake. The smoke uses a temporary profile and makes no model calls.

To also check NSIS installation and removal for an unsigned Windows release, on
a QA host without an existing Nexo installation:

```powershell
python scripts/build_desktop_dist.py --unsigned-release
python scripts/smoke_desktop_installer.py --release-dir desktop/release-unsigned --unsigned-release --require-installer
```

The second command requires `unsigned-release` metadata. It verifies the installer
SHA-256 before executing it and installed files against the manifest before
startup. It tests offline composition with temporary APPDATA and Nexo data on
Windows, and requires the executable to disappear after uninstall. Without
`--unsigned-release`, signature verification remains mandatory. Local hashes
verify integrity, not publisher identity. This test does not cover upgrading from
an earlier version or visual UI acceptance.

`--unsigned-dev` produces a QA artifact marked as non-distributable, not a final
release. Installer, update/rollback, other architectures and the official
`python scripts/test_phases.py full` gate are verified separately. Signing,
notarization and the publication channel are explicit release decisions and are
not inferred from this smoke passing.
