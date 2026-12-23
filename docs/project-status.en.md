# Project status

🌐 [Español](project-status.md) · **English**

This is the only page of the public documentation that carries test, coverage and
version figures. Every figure has a date and a commit; the rest of the
documentation points here so it does not go stale.

## In one sentence

Nexo is a **local-first product usable within verified boundaries and in
commercial preparation**, not yet generally available (GA).

## What is ready

- Local engine with risk-governed missions, changes with rollback and auditable
  evidence.
- `nexo` CLI, unified terminal (Textual).
- Local HTTP API (loopback only, with a token), web Console and dashboard.
- Nexo Desktop (Electron) with a Spanish and English interface and local Windows
  validation. CI defines a Windows, macOS and Linux matrix; its configuration
  alone does not establish native acceptance on all three platforms.
- Opt-in MCP server for editors.
- Implemented adapters: Ollama, llama.cpp, OpenAI-compatible and Anthropic.
  Real-provider evidence is limited to scoped Ollama checks; it does not establish
  the full workflow or real acceptance of llama.cpp or cloud providers. Cloud
  smokes remain pending Carlos (`pending-Carlos`).
- Cloud credentials use DPAPI or an available keyring. Without secure storage,
  saving fails unless you opt into the reversible, unencrypted file with
  `NEXO_ALLOW_FILE_CREDENTIALS=1`.
- Declarative Skills, optional extras and governed worktrees.
- Reproducible, offline `nexo demo` and `nexo product-check`.

A public real-acceptance matrix covering platform, architecture, isolation tier,
provider, commit and test type is still missing; partial results do not establish
acceptance of the final candidate across all targets.

## What is missing for a public release

- **Desktop installer:** the unsigned channel (`npm run dist:unsigned`) exists.
  On Windows, the Wave 8 candidate (`a5b5590a`) was verified locally: installation,
  the offline sidecar, uninstallation and an upgrade with rollback (0.0.9 → 0.1.0 →
  0.0.9) that preserves the QA profile's data and license; on Linux x64, the build
  and startup on WSL2 (see “Wave 8 candidate”). This does not establish other
  platforms or final acceptance: Carlos's manual review and publication remain
  pending. Authenticode signing and macOS notarization come after 1.0.
- **Updates:** the local updater verifies checksum, signature and rollback, but
  there is no generally available update channel.
- **Operating system isolation:** available with Docker/Podman and a local image,
  bubblewrap on Linux, or WSL2 with bubblewrap on Windows. WSL2 without working
  namespaces does not count as isolation. Without a usable tier, Nexo reports it
  and applies its approval policy; Job Objects alone do not isolate the filesystem.
- **Opt-in and external pieces:** the cloud, real GitHub, real web search and paid
  licensing remain opt-in or depend on an external layer.
- **Remote subagents:** the seam exists but there is no real transport.

## Latest verification

### Wave 8 candidate on 2026-10-30

Product at `a5b5590a` (the Wave 8 integration branch on top of `pruebas@20455c75`, the latest remote
base). Everything below is local: the Desktop walkthroughs use the **unsigned** package built from that
commit, a fixture model and ephemeral licenses, except for the real-model acceptance noted below. It does
not establish daily-use acceptance or publication; manual accessibility and real-use review remain
pending Carlos.

- **Tests:** The full gate (`scripts/test_phases.py full`) ran on `a5b5590a` (1 h 31 min): compileall, Ruff, mypy, Pyright with baseline, architecture, critical coverage (statements 91.47 % ≥ 90 %, branches 82.99 % ≥ 80 %), sdist/wheel build and `git diff --check` pass. pytest gave 7,591 passed, 8 skipped and 1,862 subtests, with **4 failures** in `tests/integration/test_agent_flow.py`: they depended on there being no local Ollama running, and there was one during that run. They were made hermetic in `3fe9e43b` (all 4 pass with and without a fake Ollama server listing other models); the full gate was not repeated on that commit.
- **Native Desktop on Windows x64** (real ASAR, preload and sidecar): the broad walkthrough
  (30 checks), the visual matrix (6 widths × light/dark × Spanish/English × 10 surfaces,
  240 screenshots, 0 layout issues; axe WCAG A/AA with no serious or critical violations on
  247 surfaces and 115 of 115 questionable contrasts measured ≥ AA), the visible loops,
  isolation and the external MCP client all pass, with no page errors and no sidecar retries. Initial
  bundle: JS 304 324 of 307,200 B gzip and CSS 15 309 of 28,672 B.
- **Startup and first command** (versioned budgets): with the WSL2 distro stopped at the start and the test gate running on the same machine, the interface visible at 1.1 s, the `ready` handshake at 3.5 s, the editable interface at 3.9 s, 624 MB at rest (limit 805 MB) and the first `/status` in 0.5 s (0.2 s the second); the versioned budgets are met. It is a single run per condition: with the distro running and the machine more loaded, `ready` was 7.3 s and the first `/status` 1.2 s. Before this change the engine probed `wsl.exe` when it was created (startup and the first command of every conversation): with the distro stopped, startup took 7–11 s and the first command reached 12 s; now the isolation tier is detected on first use and the sidecar resolves it on a thread (`NEXO_BRIDGE_WARM_ISOLATION=0` turns that off).
- **Acceptance with a real model** (Ollama `qwen2.5:7b`, CPU only, no GPU; on the `214b0e94` package,
  before the change for models without tools, and not repeated on the final code): `/compact` over a seeded
  history produced a summary that keeps the goal, decisions and pending error (120 s); the `architect`
  subagent ran four real tools (408 s); the WSL2 + bubblewrap sandbox passed its direct part (the model
  turn was correctly blocked by the claims guard). The follow-up question after `/compact` exceeded the
  900 s limit: on CPU each model call takes about 4 minutes. There is no real acceptance of the cloud,
  llama.cpp or other providers.
- **Unsigned Windows installer:** `Nexo Desktop-0.1.0-x64.exe`, SHA-256 `a8485442109e541badfcf1076b63dbe5e2b7e7cf63372a55cea81915aa9d956c`, checked against
  `SHA256SUMS.txt`; it installs, exercises the sidecar offline and uninstalls; the real upgrade
  0.0.9 → 0.1.0 preserves the QA profile's data and license byte for byte, a corrupted installer does not
  damage the current installation, the rollback restores the exact previous executable and uninstalling
  leaves the data in place. No Authenticode signature: the hash proves integrity, not the publisher.
- **Linux x64 (WSL2/Ubuntu):** unsigned AppImage (`Nexo Desktop-0.1.0-x86_64.AppImage`, SHA-256 `cb796b39dc4dcf29b4bf7f0eb1275fd6fbba36b5294b42a62d95c312a35dfbdb`) and `.deb` (`Nexo Desktop-0.1.0-amd64.deb`, SHA-256 `cf2879f07566da1fad44322af2f97ef49af3c8c6162e423a5842d221cf0d739a`), built on WSL2 (Ubuntu) from `a5b5590a`, offline and with the dependencies of a `node_modules` with an identical lockfile; the hashes match `SHA256SUMS.txt`. The unpacked tree, the AppImage and the installed `.deb` start, prove the offline sidecar and exit cleanly, and purging the `.deb` leaves nothing in `/opt`. Validated only on WSL2, not on the `ubuntu-latest` runner.
- **Independent audits** (Codex, a reviewer other than the builder): UX over screenshots and code in
  four passes (the fourth, focused on two reservations from the third, is not a new full audit) and two
  claims passes over the documentation and interface text; every P1/P2 finding was fixed. Two P3 findings remain open: the bundled Skill's metadata is not localized to English and
  Account and license shows «No data» rows when there is no license.
- **Limits:** unsigned installers; Linux only on WSL2, not on the `ubuntu-latest` runner; macOS and arm64
  are out of 1.0 scope; the matrix stores screenshots but does not compare pixels against baselines;
  cloud smokes remain pending Carlos (`pending-Carlos`); whoever asks for the isolation tier (Diagnostics, Account, the doctor) while the background probe is still running waits for that same probe, and that probe wakes the WSL2 distro. JSON text transport lets chat turns and subagents request tools when a provider reports no native tools; Ollama also switches after a tools rejection. Set `NEXO_TOOL_TRANSPORT=text` to force it. The manifest is estimated in the budget and profiles set Ollama `num_ctx` unless explicitly overridden. Real DeepSeek acceptance remains pending; see [measured scope](text-tools.en.md). Opening Settings → Isolation within the first ~15 s with a cold WSL2 distro and a loaded machine can show “The setting could not be confirmed” (the view waits for the tier probe and exceeds the renderer's timeout); “Query again” recovers it.

### Distribution reconciliation on 2026-10-25

Preparation base: `pruebas@0c83bea8`, with Wave 4 integrated in `8fcaae37`.
Previously integrated Windows evidence covers MCP approvals, Models, restoration,
Memory, plugins, mission resume/cancel and local updates with rollback. It uses
fixtures and ephemeral licenses; it does not establish real inference or daily-use
acceptance. Earlier figures remain history for their stated commits rather than
an assertion that those product defects remain open in the integrated source.

This preparation retired the private `chatbot` alias (`64443fab`): editors must
invoke `python -m nexo.mcp_server`. The README already includes screenshots marked
as sample data. The distribution guide describes sidecar reproduction and states
that the wheel is not byte-reproducible.

CI is separated into runtime, Desktop, manual release preparation and CodeQL
(`d6d3ba0c`). The license contract installs its extra and rejects skips. **It has
not run remotely**: GitHub Actions remains blocked by billing before its first
step. Focused local checks do not replace native runners, remote CodeQL or branch
protection. Preparing artifacts does not publish them.

### Integrated candidate on 2026-10-23 (historical)

Runtime from `32223ab5`, with integration and distribution deliveries incorporated
locally, including `pruebas` at `bd119595`. The official wrapper built the package; each walkthrough uses a synthetic
profile and project. Model context limits remain in place.

| Check | Result |
|---|---|
| Native Windows x64 walkthrough | 15 checks green, clean shutdown and zero page errors |
| Renderer / handshake / editable UI | 1528 / 6432 / 7120 ms from launch |
| Idle memory | RSS sum: 597245952 bytes; process-tree snapshot, repeated shared pages, no loaded model |
| Visible `/status` | 1703 ms in a new conversation and 349 ms on the next turn |
| Controlled streaming | First visible text in 1226 ms; real adapter, runtime and bridge, no real model inference |
| Windows x64 budgets | All green; zero timeouts and retries |
| Review, Memory, Observability and Library | Real snapshots; disabling a Skill survives refresh and activation is restored from the UI |
| Diagnostics | Real doctor with 25 displayed checks; environment warnings retained |
| Approved save | Cancel preserves bytes and draft; approval writes reviewed text with platform line endings |
| Attachments | Native file drag, extraction, cancellation and persistent correction; adapter receives corrected text and source file remains intact |
| Missions with attachments | Live projection with job, steps and tree; controlled case retains its `blocked` outcome; Stop ends `cancelled` with an idle composer |
| Axe WCAG A/AA | Zero violations on 16 surfaces after finite animations settle; four surfaces retain incomplete `color-contrast` for manual review |
| Regressions with synced lock | 479 passed, 1 skipped, 757 subtests; after narrowing: 128 passed, 1 skipped, 9 subtests covering bridge/jobs/evidence/plugins/packaging; overlapping sets, not added together |
| Distribution and NSIS guard | 91 tests and 17 subtests green; the smoke refuses a pre-existing user installation before executing installers |
| Types, bundle and helpers | Typecheck, Mypy and Ruff green; Pyright 140 legacy diagnostics and zero new; JS 290015 / 307200 and CSS 15569 / 28672 bytes gzip; 5 Node tests green |

ASAR SHA-256:
`d46c95e0883aeecae85a228092595ef7361dc82bc4f2137fc84fa857171b5974`.
Sidecar SHA-256:
`01f1a7d95d62f0d4d4ba4957abd23d233a82e5aa6df9f1d6c57af85396aa6004`.
The Electron executable can retain its hash when only the sidecar changes.

Persisted history of 10000 messages, manual accessibility review, native platform
acceptance and the full official gate remain pending. Real model inference is
deferred with user authorization because this machine has neither Ollama nor
models installed; this is not a passed test. Visual review confirms overlapping
labels in the three-file graph, although actions work; that defect remains open.
The global mission list and Desktop update channel are also pending. Extras,
plugin and MCP operations shown as commands in Library run from the terminal.
These local observations are not a performance percentile or closure of Nexo 1.0.

### Earlier verification on 2026-10-23

Same executable built from `66a3e8ce`, with an expanded runner. A fresh profile
per run, no operating system cache flush, and a controlled loopback model server.
These are local observations, not a performance percentile or cross-platform
acceptance.

| Check | Result |
|---|---|
| Visible renderer / observed handshake / editable UI | 524 / 2740 / 3157 ms from executable launch; hashing and QA preparation excluded |
| Idle memory | App process-tree RSS sum: 606019584 bytes; includes repeated shared pages and is not peak usage or memory with a loaded model |
| Visible `/status` | 948 ms when creating the conversation; 220 ms on the second turn |
| Local fixture streaming | First text visible in 555 ms from send and 205 ms from the first chunk; partial visible before server completion; real Ollama adapter and bridge, no real inference |
| Windows x64 budgets | Versioned limits in `desktop/qa/windows-x64-budgets.json`, all green; zero timeouts and retries |
| Axe WCAG A/AA | No violations on the 6 checked surfaces; Diagnostics retains an incomplete `color-contrast` rule requiring manual review |
| Persisted history of 10000 messages | Not accepted: the store writes 10000 and restores 80; the runner explicitly fails before certifying native virtualization |
| Graph and context in a synthetic project | 8 native checks green: rebuild, selection, real impact, question and file added to a draft without sending; 7 axe surfaces with no serious or critical violations |
| Approved file save | Not accepted: cancel preserves bytes and draft, but approval fails because `write_file` does not accept `confirmation_token`; the UI shows an error and the file is unchanged |
| Documentation and runner | 37 passed, 1 skipped, 740 subtests passed; Node helpers: 3 tests green; focused mypy and Ruff green |
| Focused file and scope probes | 75 Python tests and 54 UI tests green; they do not replace the failed native save walkthrough |

SECURITY and the code of conduct include the private contact chosen by the
project maintainer, with Spanish and English versions. Missions, approved saves
and attachments were pending in that snapshot; their later walkthroughs are
recorded in the integrated candidate above.

### Local candidate on 2026-10-22

Source reconciled in `66a3e8ce`, Windows, Python 3.12.15 and Node 24.19.0.
These are focused checks; they do not represent a full gate or closure of
Nexo 1.0. Results are not added to the historical figures below.

| Check | Result |
|---|---|
| Desktop supervisor, IPC, NDJSON and protocol | 132 tests across 6 files green, including slow binary startup, timeout and restart without terminating the replacement process |
| Desktop types and build | `npm run typecheck` and `npm run build` green |
| Renderer budget | `npm run perf` green: JS 289006 / 307200 bytes gzip; CSS 17215 / 28672 bytes gzip |
| Documentation, public manifest and hygiene | 33 passed, 1 skipped and 723 subtests passed |
| Wheel and sdist metadata | 1 passed and 2 subtests passed; metadata and license files compared with `pyproject.toml` |
| Native Windows x64 walkthrough | QA package built with `build_desktop_dist.py --dir --unsigned-dev`; real window, preload, sidecar, appearance, diagnostics, `/status` and clean shutdown: 5 checks green, no page errors |
| Preliminary timing in that walkthrough | Ready observed in 7.115 s, including runner preparation; no timeouts or retries. Timing from launch was separated in the later verification |
| Full official gate for the candidate | Pending |

The [real package screenshots](desktop-renderer-qa.en.md) come from this
walkthrough. Executable SHA-256:
`39e56b106ed33bebf93b5cfb16ab50b698b703c79d5a4518ae49869155b2c8bc`.
This is an unsigned local QA package, not a published release. This walkthrough
does not establish acceptance of model-backed missions, approvals, graph,
updates, other platforms or performance under load.

### Historical reference from 2026-10-10

Results recorded for `a1f3501` (Windows, Python 3.12). They are not presented as
a successful full gate run or validation of the current candidate:

| Check | Result |
|---|---|
| Official gate `python scripts/test_phases.py full` | 10 of 11 steps; the only red step was the formatting of one test, fixed and verified afterwards (`ruff` green) |
| Python suite with branch coverage | 6049 passed, 7 skipped, 1062 subtests, 0 failed |
| Coverage | 90.81 % of lines and 81.93 % of branches (minimums: 90 % and 80 %) |
| Types | mypy green; Pyright with 140 legacy diagnostics and 0 new |
| Architecture | no new cycles and no hotspot above its ceiling |
| Desktop | Vitest 1191 tests (91 files), typecheck and Playwright + axe E2E (16) green; Electron 44.5.1 |
| Desktop package | `dist:dir:dev` built with Electron fuses and ASAR integrity verified |

Remote CI (`.github/workflows/tests.yml`) is configured to run the full gate on Windows (Python
3.10 and 3.12) and Ubuntu (Python 3.12), security regressions on Ubuntu, the eval
harness gate, packaging and the per-platform Desktop matrix with Node 24. This
description of the configuration does not certify a successful remote run for
the current candidate.

## How to reproduce

```powershell
python scripts/test_phases.py full      # official gate
nexo product-check                      # local product check
nexo demo                               # offline end-to-end flow
```

See [testing.en.md](testing.en.md) for the phases and what each one checks.
