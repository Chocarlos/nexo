# Security model and workspace trust

🌐 [Español](security-model.md) · **English**

This document describes, honestly, which guarantees (and which **not**) command
execution in Nexo offers. It replaces any previous claim that `SANDBOX` implies a
real sandbox.

## 1. Execution risk classes

| Class            | Meaning                                                                     | Default auto-approval |
|------------------|-----------------------------------------------------------------------------|-----------------------|
| `READ_ONLY`      | Side-effect-free reads (git status/log/diff, pip list, ollama list, --version) | yes                |
| `TEST_EXECUTION` | Recognized test profile (`python -m pytest|unittest`) with a sanitized env  | yes (bounded)         |
| `SANDBOX`        | **Legacy label.** NOT OS isolation. Only an allowlist + sanitized env       | yes (compat)          |
| `SHELL_SAFE`     | A project `.py` script (arbitrary code)                                     | no (confirm)          |
| `SHELL_BUILD_TOOL` | pip/npm/make (arbitrary recipes/packages)                                 | no (confirm/confirm_strict) |
| `SHELL_GIT_WRITE`| git add/commit/push/merge/checkout/stash                                    | no (confirm/confirm_strict) |
| `SHELL_UNSAFE`   | Destructive patterns (`rm -rf`, `dd if=`, `chmod -R 777`)                   | no (confirm_strict)   |

> **`SANDBOX` is not a sandbox.** It does not isolate the file system, the
> network, child processes or secrets. It is a compatibility label. The real
> protection is the combination of: (a) the `SafeShellRunner` executable
> allowlist, (b) blocking of shell operators / redirections, (c) path confinement
> to the workspace, and (d) a sanitized environment in automatic runs.

## 2. Test execution by the agent (`run_tests`)

- **The only auto-approved free-form command path:** a recognized test profile,
  that is `python -m pytest|unittest` with flags and target paths **inside the
  project**. It is classified as `TEST_EXECUTION`.
- **Any other command** passed to `run_tests(command=...)` (git, pip, npm, make,
  arbitrary `.py` scripts) **keeps its real risk class** and requires
  confirmation/`ApprovalGrant`. `prepare_test_command` **never** relaxes the
  decision computed by `prepare_command`.
- The internal post-patch suite (`prepare_internal_test_action`) uses the
  project's detected framework, not a model-controlled command. A recognized test
  profile is classified as `TEST_EXECUTION`, like `run_tests`. When the policy
  requires approval (`untrusted_repo`, `strict`, `read_only`), post-patch
  verification **does not run** the tests: it returns `SKIP` with the reason and
  the tests are launched with `run_tests` and its approval. Approving a patch does
  not approve running the repository's code.
- **Re-classification before running:** `SafeShellRunner.execute` re-classifies
  every auto-approved action right before launching the subprocess and **fails
  closed** if the real `argv` is no longer auto-approvable (TOCTOU defense).

## 3. Environment sanitization

Runs **launched by the agent** (origin `agent`: tests, the post-patch suite and
`run_safe_command` commands, whose risk classification stays the strict user one)
**never inherit the full environment** of the parent process:

- A minimal environment is built from an **allowlist** (`PATH`, `TEMP`,
  `SYSTEMROOT`, user/program paths…).
- As defense in depth, keys that look like secrets are removed: `TOKEN`,
  `SECRET`, `KEY`, `PASSWORD`, `PASSWD`, `CREDENTIAL`, `API`, `AUTH`, `PRIVATE`.
- `cwd` is confined to the project root.
- Every subprocess has a mandatory `timeout`.

Commands **typed by the user** (for example `/proc` or console execution) keep
the previous behavior: they inherit the environment unless an explicit `env` is
passed.

The agent's generic tools (`run_command`, `run_tests` and `run_read_only_command`
through `RunCommandService`, and the `tsc`/`pyright` diagnostics) need the user's
development environment (`JAVA_HOME`, `GOPATH`…): they receive the inherited
environment **without** secret-looking keys (same markers as above), not the
minimal environment.

### Known limits (honesty)

- Without a real isolation tier (section 4) there is **no** network or file system
  isolation beyond the `cwd`/path confinement. A malicious test could read project
  files or open the network.
- On Windows, `SafeShellRunner` attempts to launch what the agent runs on the host in
  a **Job Object** (it bounds active processes, 256 by default; memory only if you set
  `NEXO_SANDBOX_MEMORY`); `RunCommandService` currently does not apply it. There is no
  global guarantee against orphan processes or a global process limit. The Job Object
  **does not isolate disk or network**, so by itself it does not allow running an
  untrusted repository.
- On POSIX the process group and its `kill tree` are best-effort.
- Therefore: **running a repository's tests = running arbitrary code from that
  repository**, except inside a real tier.

## 4. Workspace trust model and isolation tiers

- **Trusted repos** (the user's own): auto-running test profiles is acceptable
  under permissive risk profiles.
- **Untrusted repos** (cloned, third-party, with tests of external origin): treat
  them with the **`untrusted_repo`** risk profile (or `read_only`/`strict`), where
  even `TEST_EXECUTION` and build tools require confirmation. Review the
  `README`, comments and Makefile/package.json before allowing build tools or
  automatic tests (*prompt injection* and malicious test vectors).
- **Honest isolation status** (`nexo/execution_isolation.py`):
  `ExecutionIsolation.detect()` reports `kind="none"` / `is_real=False` on a
  standard Windows/POSIX installation: there is NO OS isolation by default.
  `nexo doctor`, Desktop (Settings → Execution) and
  `SafeShellRunner.isolation_status()` expose it. Choosing a mode or a provider never
  enables a tier that does not exist.

### The three tiers

`NEXO_SANDBOX_PROVIDER=auto` (default) picks the strongest available one, in this
order; it can also be pinned (`container`, `docker`, `podman`, `wsl2`, `bwrap`,
`none`; `vm` reserved).

1. **Container (Docker or Podman).** Real if the engine exists **and** the local
   image (`NEXO_SANDBOX_IMAGE`, `python:3.12-slim` by default) already exists: Nexo
   never pulls. It runs with `--network none`, `--cap-drop ALL`,
   `--security-opt no-new-privileges`, `--pids-limit 256`, `--memory 2g`, `--cpus 2`
   (`NEXO_SANDBOX_PIDS_LIMIT`/`MEMORY`/`CPUS`), ephemeral `HOME`/`TMP`/cache and the
   workspace at `/workspace`. `.git/hooks`, `.git/config` and Nexo's data folder are
   mounted read-only when they exist. Every container has a `--name` and is removed
   with `rm -f` after a timeout, a cancellation or `/proc stop`: killing the
   `docker run` client does not stop it. With `NEXO_SANDBOX_SESSION=persistent` one
   container per project or worktree is reused (`exec` per command; discarded after a
   timeout and when the worktree is removed); by default it is one container per
   command.
2. **WSL2 with bubblewrap (Windows).** Real only if the probe confirms the distro has
   `bubblewrap` and can create user namespaces. Nexo translates the paths
   (`C:\x` → `/mnt/c/x`) and runs `wsl.exe --exec bwrap --unshare-all …`: inside, only
   the workspace is visible (the other Windows drives and the home do not exist), with
   a clean environment and no network. **Without bubblewrap, WSL2 shares the Windows
   drives and the network: it is reported but never used for untrusted code**
   (`sudo apt install bubblewrap`).
3. **Native bubblewrap (Linux).** The same profile as WSL2, without `wsl.exe`.

### When to isolate (`NEXO_SANDBOX_MODE`)

- **`untrusted_only` (default):** what the agent launches (tests, `.py` scripts,
  `pip`/`npm`/`make`, the `run_command` tool's commands, `tsc`/`pyright` diagnostics,
  background processes) runs inside the tier **only** in repos with the
  `untrusted_repo` profile. A trusted repo does not change behavior just because Docker
  is installed.
- **`auto`:** runs inside whenever a real tier exists; without one, a trusted repo
  stays on the host.
- **`strict`:** treats **every** repo as untrusted regarding isolation: inside the real
  tier and, without one, the agent runs nothing without approval (fail-closed).

### Running what you approve on your machine (`NEXO_SANDBOX_HOST_ON_APPROVAL`)

Explicit opt-in, off by default (Desktop: Settings → Execution → "Run what I approve on my
machine", with confirmation). When on, what **a human approved by hand** runs on your
machine even if a real tier exists: it loses disk, network and environment isolation, at
your own responsibility. What Nexo runs **without** approval (auto-approved test profiles,
diagnostics, background processes) stays inside the tier. It does not bypass fail-closed:
without a real tier, an untrusted repo still asks for approval.

### Fail-closed

- While there is no real tier, under the `untrusted_repo` profile (or `strict` mode)
  running the repo's tests/scripts is NEVER auto-approved and post-patch verification
  returns `SKIP` instead of running them (defense in depth, on top of the risk policy).
- **Scope (report #25 and Wave 6):** the rule applies to EVERY execution source in the
  runtime: `SafeShellRunner`, `RunCommandService` (including the permission-mode bypass
  and what the human approved), `/proc` background processes and LSP diagnostics; git
  reads are hardened against repo hooks (`core.fsmonitor`, `diff.external`, textconv)
  with no inherited `GIT_*`. `scripts/check_architecture.py` blocks `import subprocess`
  outside the ratchet allowlist. Extras and modules with no production caller remain
  outside that perimeter.

### How it is configured

Desktop: Settings → Execution → Execution isolation (`isolation.get`/`isolation.set` in
the [bridge contract](contracts/desktop-bridge.en.md)). It is saved in
`<data folder>/isolation.json` and applied when the sidecar starts. Mode and session
take effect immediately; provider, image and limits ask for a restart. A `NEXO_SANDBOX_*`
variable already defined in the environment takes precedence over what is saved on
restart. With the CLI or HTTP use the environment variables.
`python scripts/smoke_sandbox.py` checks against your machine's real tier that the
isolation really isolates.

## 5. Conversation permission modes

The `ask` / `accept_edits` / `automatic` matrix (see
[`contracts/conversation-filesystem.en.md`](contracts/conversation-filesystem.en.md))
applies on top of the risk classes:

- `ask` (default) and `accept_edits` keep the approvals on this page.
- `automatic` **skips Nexo's ordinary approvals**; mandatory isolation, cloud-policy
  and external MCP-tool controls remain in force. It is enabled with
  a reinforced warning confirmed once per conversation (irreversible deletion,
  system damage, credentials and cloud sends). It does not bypass operating
  system permissions, administrative policies or missing credentials. Use it only
  in fully trusted folders and repos.

### Network and web content

- **Per-conversation permission** (`/web off|docs|todo`, off by default). Without permission the tool is not
  advertised to the model and, if invoked, answers that the network is off and the turn continues.
  `privacy_strict` always blocks. `NetworkPolicy` still rules (official docs hosts, `official_docs_only`).
- **The four tools are internal**: `risk_class=READ_ONLY`, `http_exposed=false`; neither `/tools/<n>/run` nor
  MCP discovery publishes them. Subagents do not receive them.
- **The real fetcher only reaches the public Internet**: it rejects `localhost`, private networks, link-local
  (cloud metadata), CGNAT and names that resolve to any of them; redirects are only followed within the same
  origin. Non-text types (PDF, images, binaries) are rejected.
- **Untrusted content**: HTML is converted to text (no `script`, `style`, `nav`, `svg`, `iframe` or hidden text:
  `hidden`, `aria-hidden`, `display:none`, `font-size:0`…); the result is wrapped in a block with a per-call
  nonce delimiter; delimiters and role markers are neutralized, invisible characters are removed and
  imperative ES/EN phrases are **flagged** (not deleted). This is risk reduction, not a guarantee.
- **Taint guard** (`NEXO_WEB_TAINT_GUARD`, on by default): after a successful web tool, `run_command`,
  `delete_path`, `move_path`, `rename_path`, `add_working_directory` and `open_as_project` do not run in that
  turn even if the permission mode would allow it; the turn ends with a message saying what was requested.
  **Known limit:** file edits and `run_tests` follow the permission mode; running tests after editing with web
  content in the turn executes repository code.

## 6. What we do NOT claim

- We claim real isolation only when the detected tier is applied to the command
  and isolates filesystem and network: a container, WSL2 with bubblewrap, or native
  bubblewrap with working namespaces. Selecting a provider is insufficient; each
  tier's limits are described above.
- We do not claim that isolation for commands running on the host, including the
  explicit `NEXO_SANDBOX_HOST_ON_APPROVAL` opt-in, or for WSL2 without a validated
  wrapper. Job Objects alone isolate neither files nor network.
- Isolation allows writes to the workspace, except protected paths; it does not
  guarantee preserving project files or undoing arbitrary command effects.
- We do not claim that running tests is safe by default in untrusted repos.
