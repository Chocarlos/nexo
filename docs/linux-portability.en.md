# Linux / Ubuntu portability

🌐 [Español](linux-portability.md) · **English**

Windows is the primary development platform. The CI matrix configures Ubuntu
validation; that configuration does not establish a successful remote run of
the current candidate. This document describes the matrix, how to
reproduce on Ubuntu/WSL, the per-platform branches and the known (honest) debt.

## CI matrix (`.github/workflows/tests.yml`)

| Job | OS | Python | What it validates |
|---|---|---|---|
| phase1 / phase2 | windows-latest | 3.12 | per-phase gates (ruff, mypy, pyright, pytest, etc.) |
| full | windows-latest (3.10, 3.12) **and ubuntu-latest (3.12)** | — | full suite + coverage + build + diff check |
| ubuntu-security | ubuntu-latest | 3.10 | security/path regressions (shell, patcher, locks, job store) |
| eval-gate | ubuntu-latest | 3.12 | eval harness gate (approval_bypass/false_completion/secret_leak == 0) |
| packaging | ubuntu-latest | 3.12 | self-consistent sdist/wheel + `nexo --help`/`doctor` smoke |
| desktop QA | one native runner per target of `desktop/target-matrix.json` (Windows x64/ARM64, macOS ARM64, Linux x64/ARM64; macOS x64 manual only) | 3.12 + Node 24 | native unsigned package, PyInstaller sidecar and packaged smoke |
| desktop-signed | windows-latest (manual) | 3.12 + Node 24 | signed release: signing readiness, build, Authenticode verification and installer smoke |

The `full` job configures pytest on Ubuntu. Its result and native acceptance
must be verified against the specific candidate; we do not claim a successful
remote run without evidence. Known Pyright debt is described below.

## Reproduce the core on Ubuntu / WSL

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -e ".[dev]" -c constraints-ci.txt
# Full suite (equivalent to the official gate):
python scripts/test_phases.py full
# or pytest only:
python -m pytest -q
```

On WSL: the same inside the distro (Ubuntu). The workspace can live on the Linux
file system (`~/...`) to avoid the cost of `/mnt/c`.

## Per-platform branches (where the code differs by OS)

- **`nexo/workspace_locks.py`**: OS guard of the cross-process lock.
  `if os.name == "nt": import msvcrt` else `import fcntl`. Both names always exist
  (one is `None`); if neither is available, **mutating operations fail closed**
  (`WorkspaceLockStateError`). The lock works on both platforms;
  `tests/test_workspace_locks_hardening.py` covers fail-closed for msvcrt and
  fcntl.
- **`nexo/credentials.py`**: on Windows it uses **DPAPI**
  (`ctypes.windll.crypt32`, per user, no dependencies). Outside Windows it degrades
  to a file with restricted permissions (or `keyring` if installed, optional
  `[keyring]` extra). The `is_available()` gate is guarded by
  `sys.platform == "win32"`.
- **`nexo/shell_runner.py` / `nexo/doctor.py`**: detect executables and paths with
  per-OS branches (for example `.venv/Scripts` vs `.venv/bin`, `python.exe` vs
  `python`).
- **`nexo/platform_paths.py` / `platform_volumes.py`**: native data per OS and
  enumeration of fixed volumes; network/removable volumes stay opt-in.
- **`nexo/command_execution.py`**: POSIX process groups and a process
  group/taskkill tree on Windows, without `asyncio`.

## Known debt (Ubuntu), honestly

- **Pyright on Ubuntu**: `nexo/credentials.py` uses `ctypes.windll.crypt32` /
  `ctypes.windll.kernel32` (DPAPI), valid on Windows but nonexistent for Pyright
  on Linux. Those diagnostics live in the **managed baseline**
  (`scripts/pyright_global_baseline.json`); they are correct Windows-first code,
  flagged only on Linux. They are not "fixed" by removing functionality; they are
  accepted as explicit debt in the ratchet. This does not establish a current Ubuntu pytest pass.
- **Do not regenerate the Pyright baseline from Windows**: it would lose the
  Linux-only (windll) entries and break the Ubuntu gate. The baseline is the union
  of both platforms.

## Verified invariants

`tests/test_portability_invariants.py` ensures that: exactly one OS lock backend
is wired per platform; the cross-process lock works on the current platform
(Windows or Linux in CI); and portable atomic writes (`os.replace`) exist.
