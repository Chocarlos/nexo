# Desktop releases and updater

🌐 [Español](releases.md) · **English**

The distribution flow uses GitHub Releases as the artifact source. Each native
build generates `artifact-manifest.json` inside the release folder with version,
platform, architecture and a SHA-256 per file. The sidecar is built on the native
runner of each combination in `desktop/target-matrix.json`, and the packaged smoke
requires offline startup, the IPC handshake, conversation composition and a clean
shutdown.

The matrix covers Windows x64/ARM64, macOS x64/ARM64 and Linux x64/ARM64. The
runner labels are kept explicit so a cross build is not confused with a native
test.

Each target declares `ci` in `desktop/target-matrix.json`, and the `desktop` workflow
(`.github/workflows/desktop.yml`) takes its matrix from there
(`scripts/check_desktop_matrix.py --github-matrix`); packaging and release
preparation live in `.github/workflows/release.yml` and `tests.yml` validates the
runtime: `"ci": "push"` targets run on
every push/PR; macOS x64 is `"ci": "manual"` and uses the standard Intel
runner `macos-15-intel` with `workflow_dispatch` and `phase=desktop-macos-x64`. The target remains part of the QA matrix; 1.0 support is limited to Windows x64 and Linux x64.

The local updater does not discover the network on its own: it receives a ZIP and
an external manifest, and validates version, product, channel, platform,
architecture, SHA-256 and safe paths.

- `stable`: manual application and a signed manifest required.
- `experimental`: can be unsigned only with `--allow-unsigned` and
  `NEXO_EXPERIMENTAL_UNSIGNED_UPDATES=1` at the same time.
- `rollback`: restores the available transactional backup.

The manifest signature is prepared with the existing Ed25519 verifier; while no
release public key is configured, a stable release is rejected (fail-closed).

Extras are also reversible: `nexo extras rollback <id>` transactionally removes
the verified bundle and its record; restoring a version requires a new explicit
installation with its checksum.
