# Nexo Desktop security

🌐 [Español](desktop-security.md) · **English**

Review of the code in this checkout against the [official Electron security guide](https://www.electronjs.org/docs/latest/tutorial/security/), together with [ASAR Integrity](https://www.electronjs.org/docs/latest/tutorial/asar-integrity) and [Electron Fuses](https://www.electronjs.org/docs/latest/tutorial/fuses). `file:line` references are relative to `desktop/`.

## Verified checklist

| Recommendation | Status and evidence | Test that pins it |
|---|---|---|
| Load trusted content; no remote content in the privileged window | **Complies.** The app only loads the packaged local renderer or a loopback dev server: `src/main/main.ts:20-30,156-160`; `src/main/devRendererUrl.ts:11-39`. The guard blocks other documents: `src/main/navigationPolicy.ts:122-128`. | `src/main/devRendererUrl.test.ts`; `src/main/navigationPolicy.test.ts`; `src/main/securityGuards.test.ts` |
| `nodeIntegration` disabled | **Complies:** `src/main/main.ts:151-154`. | `src/main/securityConfig.test.ts` |
| `contextIsolation` enabled | **Complies:** `src/main/main.ts:151-154`. | `src/main/securityConfig.test.ts` |
| Renderer sandbox enabled | **Complies:** `src/main/main.ts:151-154`. | `src/main/securityConfig.test.ts` |
| `webSecurity` is not disabled | **Complies**, set to `true`: `src/main/main.ts:151-154`. Neither `allowRunningInsecureContent` nor experimental Blink features are configured. | `src/main/securityConfig.test.ts` |
| Restrictive CSP | **Complies in production:** `index.html:5-16` limits scripts and connections to self; it allows inline styles and data for images/fonts. Vite relaxes the CSP only in development: `vite.config.ts` (transformIndexHtml). | `src/main/securityConfig.test.ts` |
| Navigation and new windows limited | **Complies:** `src/main/securityGuards.ts:26-42` protects every `webContents`; `src/main/navigationPolicy.ts:122-133` only allows the app document and blocks windows. Only HTTP(S) URLs open externally: `src/main/navigationPolicy.ts:114-119`. | `src/main/securityGuards.test.ts`; `src/main/navigationPolicy.test.ts` |
| `shell.openExternal` only with a sanitized URL | **Complies:** it only receives the HTTP(S) result of `externalBrowserUrl`: `src/main/securityGuards.ts:16-22,27-29,31-37`; policy in `src/main/navigationPolicy.ts:114-119`. | `src/main/securityGuards.test.ts`; `src/main/navigationPolicy.test.ts` |
| Permission requests and checks | **Complies:** both handlers are installed on the default session after `whenReady`: `src/main/main.ts:349-352`; restrictive policy in `src/main/securityGuards.ts:48-55` and `src/main/navigationPolicy.ts:138-156`. Only the sanitized clipboard of the app's own document is granted. | `src/main/securityGuards.test.ts` |
| `<webview>` disabled | **Complies:** `will-attach-webview` always cancels: `src/main/securityGuards.ts:39-42`. `allowpopups` is not used and webview options are not processed. | `src/main/securityGuards.test.ts` |
| Protocol and `file://` | **Controlled exception:** the packaged renderer uses local `file://`, not remote content; it validates the exact path: `src/main/navigationPolicy.ts:77-111`. electron-builder keeps `grantFileProtocolExtraPrivileges` for this use: `electron-builder.yml:34-39`. Migrating to a custom protocol is pending. | `src/main/navigationPolicy.test.ts` |
| IPC validates origin, frame and payload | **Complies:** listeners and handlers go through `trusted`, requiring the expected `webContents` and its main frame: `src/main/ipc.ts:145-169`; handlers validate the payload with typed helpers/limits (e.g. `src/main/ipc.ts:172-180,445-480`). Preload exposes concrete methods, never `ipcRenderer`: `src/preload/preload.ts:13-119`. | `src/main/ipc.test.ts`; `src/preload/preload.test.ts` |
| Electron fuses | **Complies in electron-builder packages:** disables Node CLI/environment/inspect, requires ASAR and its integrity: `electron-builder.yml:41-47`. | `src/main/securityConfig.test.ts` pins the configuration; real release-dev inspection on 2026-10-10: see the section below. |
| ASAR integrity | **Configured:** `asar: true` and `enableEmbeddedAsarIntegrityValidation: true`: `electron-builder.yml:31,41-47`. | `src/main/securityConfig.test.ts` pins the configuration; embedded hash and ASAR files verified: see the section below. |
| Updates | **Not implemented.** No updater, `electron-updater` dependency, `autoUpdater` or `checkForUpdates` was found in the code or the manifest. Packages must be updated through a trusted release process. | Absence verified with a search in `desktop/`; there is no update flow to test. |
| Current Electron and dependency versions | The manifest declares Electron `^44.5.1`; the lock pins the installed version. Packaged dependencies: `npm audit --omit=dev` must stay without high/critical findings. The full audit includes development tools and is reported below. | `npm audit --omit=dev`; `npm audit` |

## Artifact actually inspected (2026-10-10)

npm.cmd --prefix desktop run dist:dir:dev: exit 0, 273.45 s. Electron 44.5.1,
electron-builder 26.17.0, Node 24.19.0; package release-dev/win-unpacked. The
executable file was inspected without running it (Smart App Control).

@electron/fuses 1.8.0 read --app confirms RunAsNode, NodeOptions and
NodeCliInspect disabled; EmbeddedAsarIntegrityValidation and OnlyLoadAppFromAsar
enabled. CookieEncryption stays disabled and GrantFileProtocolExtraPrivileges
enabled because of the local file:// renderer. The old reader labels an extra
fuse as undefined; its name is not inferred and nothing is changed because of
that output.

The PE resource INTEGRITY/ELECTRONASAR contains the SHA256 for
resources\app.asar. It matches the hash of its header:
c1e2640b923b0601b79fd37de58203d33107561825ac5c8385b0031a2c5ef356.
The SHA256 hashes of its **6652 files** match; **0 sourcemaps** in the ASAR.
This inspection proves integrity/configuration, not the publisher's signature or
the functional startup of an executable blocked by the Windows policy.

## Dependency audit result

npm audit --omit=dev: exit 0, **0 vulnerabilities**.
Full npm audit: exit 1, **8 moderate / 0 high / 0 critical**.

The previous state of 13 advisories was fixed with audit fix without --force and
a justified update of Vitest to 4.1.11 (Vite 6 is kept). The vulnerable
shell-quote/source-map-js/tinypool and @vitest/mocker disappear. Vitest 4
requires Node >=20, and CI/local use Node 24; the Node types are declared
explicitly. Typecheck: exit 0; full Vitest: 91 files/1191 tests; build: exit 0.

The eight current moderate advisories are a development chain:
sprintf-js → roarr → global-agent → @electron/get → app-builder-lib,
affecting electron-builder/dmg-builder/electron-builder-squirrel-windows.
Advisory GHSA-hp3w-g68c-fv3c is a DoS through unbounded format precision. The
audit proposes electron-builder 26.5.0 as a change outside the current range;
--force is not applied and the already validated builder is not downgraded. The
chain is used to download/package during development, not as a production
dependency of the app (audit omit=dev clean). The advisories stay visible to be
reviewed when a compatible update exists, without claiming a clean full audit.

The modified manifests are needed for the security fix and dist:unsigned. The
unsigned channel, hashes and warnings are in docs/desktop-release.en.md.
