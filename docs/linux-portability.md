# Portabilidad Linux / Ubuntu

🌐 **Español** · [English](linux-portability.en.md)

Windows es la plataforma primaria de desarrollo. La matriz de CI configura
validación en Ubuntu; esa configuración no acredita una ejecución remota
satisfactoria del candidato actual. Este documento describe la matriz, como reproducir en Ubuntu/WSL, las
ramas por plataforma y la deuda conocida (honesta).

## Matriz de CI (`.github/workflows/tests.yml`)

| Job | SO | Python | Que valida |
|---|---|---|---|
| phase1 / phase2 | windows-latest | 3.12 | gates por fase (ruff, mypy, pyright, pytest, etc.) |
| full | windows-latest (3.10, 3.12) **y ubuntu-latest (3.12)** | — | suite completa + coverage + build + diff check |
| ubuntu-security | ubuntu-latest | 3.10 | regresiones de seguridad/paths (shell, patcher, locks, job store) |
| eval-gate | ubuntu-latest | 3.12 | gate del eval harness (approval_bypass/false_completion/secret_leak == 0) |
| packaging | ubuntu-latest | 3.12 | sdist/wheel autoconsistentes + smoke `nexo --help`/`doctor` |
| desktop QA | un runner nativo por target de `desktop/target-matrix.json` (Windows x64/ARM64, macOS ARM64, Linux x64/ARM64; macOS x64 solo manual) | 3.12 + Node 24 | paquete unsigned nativo, sidecar PyInstaller y smoke empaquetado |
| desktop-signed | windows-latest (manual) | 3.12 + Node 24 | release firmado: readiness de firma, build, verificacion Authenticode y smoke de instalador |

El job `full` configura pytest para Ubuntu. Su resultado y la aceptación nativa
deben verificarse sobre el candidato concreto; no afirmamos un pase remoto sin
su evidencia. La deuda conocida de Pyright se describe abajo.

## Reproducir el core en Ubuntu / WSL

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -e ".[dev]" -c constraints-ci.txt
# Suite completa (equivalente al gate oficial):
python scripts/test_phases.py full
# o solo pytest:
python -m pytest -q
```

En WSL: lo mismo dentro de la distro (Ubuntu). El workspace puede vivir en el FS de
Linux (`~/...`) para evitar el coste de `/mnt/c`.

## Ramas por plataforma (donde el codigo difiere por SO)

- **`nexo/workspace_locks.py`**: guarda OS del lock cross-process. `if os.name == "nt":
  import msvcrt` else `import fcntl`. Ambos nombres existen siempre (uno es `None`); si no
  hay ninguno, las operaciones **mutantes fallan cerrado** (`WorkspaceLockStateError`). El
  lock funciona en ambas plataformas; `tests/test_workspace_locks_hardening.py` cubre el
  fail-closed para msvcrt y fcntl.
- **`nexo/credentials.py`**: en Windows usa **DPAPI** (`ctypes.windll.crypt32`, per-user,
  sin dependencias). Fuera de Windows degrada a archivo con permisos restringidos (o
  `keyring` si esta instalado, extra opcional `[keyring]`). El gate `is_available()` esta
  guardado por `sys.platform == "win32"`.
- **`nexo/shell_runner.py` / `nexo/doctor.py`**: detectan ejecutables y rutas con
  ramas por SO (p. ej. `.venv/Scripts` vs `.venv/bin`, `python.exe` vs `python`).
- **`nexo/platform_paths.py` / `platform_volumes.py`**: datos nativos por SO y
  enumeracion de volumenes fijos; red/extraibles permanecen opt-in.
- **`nexo/command_execution.py`**: grupos de procesos POSIX y grupo/taskkill de
  arbol en Windows, sin `asyncio`.

## Deuda conocida (Ubuntu) — honesta

- **Pyright Ubuntu**: `nexo/credentials.py` usa `ctypes.windll.crypt32` /
  `ctypes.windll.kernel32` (DPAPI), validos en Windows pero inexistentes para Pyright en
  Linux. Esos diagnosticos viven en el **baseline gestionado**
  (`scripts/pyright_global_baseline.json`); son codigo Windows-first correcto, marcado solo
  en Linux. No se "arreglan" eliminando funcionalidad; se aceptan como deuda explicita en el
  ratchet. Esto no acredita un pase actual de pytest en Ubuntu.
- **No regenerar el baseline Pyright desde Windows**: perderia las entradas Linux-only
  (windll) y rompera el gate de Ubuntu. El baseline es la union de ambas plataformas.

## Invariantes verificados

`tests/test_portability_invariants.py` asegura que: exactamente un backend de lock OS esta
cableado por plataforma; el lock cross-process funciona en la plataforma actual (Windows o
Linux en CI); y las escrituras atomicas portables (`os.replace`) existen.
