# Nexo Desktop distribution

🌐 [Español](desktop-release.md) · **English**

`npm run dist:unsigned` builds an **unsigned** Windows NSIS installer in
`desktop/release-unsigned/`. It is the unsigned release channel approved for 1.0.
`dist` requires Authenticode signing; `dist:*:dev` builds local QA and is not
distributed. The modes are mutually exclusive and are identified in
`release-mode.json`.

The package contains the sidecar and its reproducible manifest. The release
includes `artifact-manifest.json` with a SHA-256 per file and `SHA256SUMS.txt`;
publish both together with the installer. This command does not publish anything
by itself.

Before running the installer, compare its SHA-256 with the one published by the
trusted Nexo channel:

```powershell
Get-FileHash -Algorithm SHA256 -LiteralPath '.\Nexo Desktop-0.1.0-x64.exe'
```

Windows SmartScreen may show an unknown publisher warning. After verifying the
origin and the hash, use **More info → Run anyway**. Smart App Control may block
unsigned binaries completely; that case offers no such exception. Do not disable
a security policy to install.

A checksum proves the bytes match the reference, not the publisher's identity.
Signed distribution will remain a separate channel. macOS/Linux remain
portability artifacts with native validation pending.


## Repeat the sidecar build

Compare reproducibility within one platform, architecture, Python version and
dependency environment. Byte equality across operating systems or Python and
PyInstaller versions is not promised. Use Python 3.12 in a separate build venv;
keep `pip freeze --all`, commit IDs and manifests with the QA log. PyInstaller is
pinned in `constraints-sidecar.txt`.

```powershell
python -m venv .venv-build
.venv-build/Scripts/python -m pip install -c constraints-ci.txt -c constraints-sidecar.txt -e ".[desktop,license]"
.venv-build/Scripts/python scripts/build_desktop_sidecar.py
Get-FileHash desktop/resources/bin/win/nexo-bridge.exe -Algorithm SHA256
```

On Linux/macOS use `.venv-build/bin/python` and `bin/linux/nexo-bridge` or
`bin/mac/nexo-bridge`. The script forces `SOURCE_DATE_EPOCH=1704067200`,
`PYTHONHASHSEED=0`, clean analysis and the pinned PyInstaller version. It also
checks that the binary and sanitized import graph do not expose the user path.

Save the binary and its `.manifest.json` outside the build output. Repeat after
a documentation-only commit: both `sha256` and `pyz_sha256` should match. When
bundled code or data changes, compare two builds of the new commit instead of
expecting the previous hash. Keep both revisions and their diff: different
commits with identical frozen source only establish stability against unrelated
changes, not code equivalence.

The wheel and sdist **are not certified as byte-reproducible**: archives and
metadata retain timestamps. The manifest records observed bytes; it does not
make the wheel or Electron installer reproducible.


## Notice and download channel

The channel is opt-in and never executes an installer. Publishing a release is
a separate human action. Choosing `owner/repo` means trusting that repository;
no channel is discovered automatically and no credentials are sent by the client.

```powershell
python -m nexo.updater check-release --repository OWNER/REPO --target windows-x64 --current-version 0.1.0
python -m nexo.updater download-release --repository OWNER/REPO --target windows-x64 --current-version 0.1.0 --output-dir DOWNLOADS
```

A check only retrieves the latest stable release metadata and `SHA256SUMS.txt`.
A separate explicit download verifies SHA-256 and size before publishing the local
file, without overwriting existing files. JSON states are `available`, `current`,
`downloaded` or `failed`. Offline failure is explicit; it never means the installed
version was confirmed current.

Releases must publish installers named `Nexo Desktop-VERSION-ARCH.exe`, `.dmg`,
`.AppImage` or `.deb`, as appropriate, and one `SHA256SUMS.txt` using GNU checksum
lines. Targets: windows/macos/linux, x64/arm64. Linux defaults to AppImage; use
`--format deb` for deb. Only HTTPS GitHub and allowed asset hosts are accepted;
metadata is limited to 1MiB, installers to 1GiB, with a bounded download deadline.
Checksums and metadata from one channel do not establish publisher identity or
replace signing. Desktop exposes it under Diagnostics → “Update channel”
(contract `release_channel: 1`): the user types `owner/repo` (there is no default
repository), checks, sees the version, file, size and SHA-256, picks the folder in
a native dialog and approves the download in writing; Desktop sets the target and
installed version itself and never runs the installer. The local `nexo update`
updater and rollback remain a separate workflow.

On Linux x64, electron-builder expands ARCH to `x86_64` for AppImage and
`amd64` for deb; arm64 remains `arm64`. The channel uses these native names.
