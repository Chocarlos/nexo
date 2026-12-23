"""Sandbox nativo del sistema operativo (Ola 6.3). Solo biblioteca estandar.

Tres piezas, todas degradan limpio (si algo no esta disponible devuelven ``None``
o ``False`` y el llamador cae al siguiente tier o falla cerrado):

- **bubblewrap (Linux, y dentro de WSL2)**: `bwrap_command` envuelve un argv en
  namespaces de usuario, red, PID e IPC nuevos. Solo se ven los directorios de
  sistema en solo lectura, `/tmp` efimero y la raiz del workspace en lectura-
  escritura (con hooks de git, config y estado de Nexo en solo lectura). El resto
  del disco, incluido el home y las unidades de Windows bajo WSL2, no existe
  dentro. Esto SI aisla filesystem y red.
- **WSL2**: `wsl_command` traduce rutas de Windows (`C:\\x` -> `/mnt/c/x`) y lanza
  bubblewrap dentro de la distro. Sin bubblewrap no hay aislamiento de filesystem
  (las unidades de Windows quedan montadas), asi que ese caso no se considera real.
- **Job Objects (Windows)**: `confine_process` mete un proceso en un Job con
  kill-on-close, tope de procesos activos y de memoria y restricciones de UI.
  Garantiza que no queden hijos huerfanos y acota el consumo, pero NO aisla
  filesystem ni red: no es un tier de aislamiento y por si solo no habilita
  ejecutar codigo no confiable.

macOS (`sandbox-exec`) queda fuera de la Ola 6.
"""

from __future__ import annotations

import os
import re
import sys
from collections.abc import Mapping, Sequence
from pathlib import PurePosixPath, PureWindowsPath
from typing import Any

SANDBOX_HOME = "/tmp/nexo-home"
# Binarios y bibliotecas del sistema visibles (solo lectura) dentro de bubblewrap.
# `--ro-bind-try` omite las que no existen en la distro.
_SYSTEM_DIRS: tuple[str, ...] = ("/usr", "/bin", "/sbin", "/lib", "/lib32", "/lib64", "/etc", "/opt")
_SANDBOX_PATH = "/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin"
_DRIVE_RE = re.compile(r"^([A-Za-z]):[\\/]")


# --------------------------------------------------------------------------- #
# Rutas Windows -> WSL                                                         #
# --------------------------------------------------------------------------- #


def windows_path_to_wsl(path: str | os.PathLike[str]) -> str:
    """`C:\\Users\\x\\repo` -> `/mnt/c/Users/x/repo`. Rutas UNC o relativas fallan."""
    raw = str(path)
    match = _DRIVE_RE.match(raw)
    if match is None:
        raise ValueError(f"No se puede traducir la ruta a WSL2 (solo unidades locales): {raw!r}")
    rest = PureWindowsPath(raw[2:]).as_posix().lstrip("/")
    base = f"/mnt/{match.group(1).lower()}"
    return f"{base}/{rest}" if rest else base


# --------------------------------------------------------------------------- #
# bubblewrap                                                                   #
# --------------------------------------------------------------------------- #


def bwrap_command(
    argv: Sequence[str],
    *,
    cwd: str,
    project_root: str,
    protected: Sequence[str] = (),
    extra_env: Mapping[str, str] | None = None,
    bwrap: str = "bwrap",
) -> list[str]:
    """argv de bubblewrap para ejecutar ``argv`` aislado.

    ``cwd``, ``project_root`` y ``protected`` son rutas POSIX tal como las ve el
    sistema donde corre bubblewrap. La raiz del workspace se monta en la misma ruta
    dentro, de modo que los argumentos absolutos siguen siendo validos.
    """
    wrapped: list[str] = [
        bwrap,
        "--unshare-all",  # usuario, red, PID, IPC, UTS, cgroup
        "--die-with-parent",
        "--new-session",
    ]
    for directory in _SYSTEM_DIRS:
        wrapped.extend(["--ro-bind-try", directory, directory])
    wrapped.extend(["--proc", "/proc", "--dev", "/dev", "--tmpfs", "/tmp"])
    wrapped.extend(["--bind", project_root, project_root])
    for path in protected:
        wrapped.extend(["--ro-bind", path, path])
    wrapped.extend(["--chdir", cwd, "--clearenv"])
    env: dict[str, str] = {
        "PATH": _SANDBOX_PATH,
        "HOME": SANDBOX_HOME,
        "TMPDIR": "/tmp",
        "TEMP": "/tmp",
        "PIP_CACHE_DIR": "/tmp/pip-cache",
        "NPM_CONFIG_CACHE": "/tmp/npm-cache",
        "PYTHONDONTWRITEBYTECODE": "1",
    }
    env.update({str(k).strip(): str(v) for k, v in (extra_env or {}).items() if str(k).strip()})
    for key, value in sorted(env.items()):
        wrapped.extend(["--setenv", key, value])
    return [*wrapped, "--", *_sandbox_interpreter(argv)]


def _sandbox_interpreter(argv: Sequence[str]) -> list[str]:
    """El interprete del host no existe dentro: se usa el `python3` del sistema."""
    items = [str(item) for item in argv]
    if not items:
        return items
    first = items[0].replace("\\", "/").rsplit("/", 1)[-1].lower()
    if first in {"python", "python.exe", "py", "py.exe", "python3"} or items[0] == sys.executable:
        items[0] = "python3"
    return items


def wsl_command(
    wsl: str,
    argv: Sequence[str],
    *,
    cwd: str | os.PathLike[str],
    project_root: str | os.PathLike[str],
    protected: Sequence[str | os.PathLike[str]] = (),
    extra_env: Mapping[str, str] | None = None,
) -> list[str]:
    """argv de `wsl.exe` que ejecuta ``argv`` dentro de bubblewrap en la distro."""
    wsl_root = windows_path_to_wsl(project_root)
    wsl_cwd = windows_path_to_wsl(cwd)
    inner = bwrap_command(
        _translate_path_arguments(argv, project_root),
        cwd=wsl_cwd,
        project_root=wsl_root,
        protected=[windows_path_to_wsl(path) for path in protected],
        extra_env=extra_env,
    )
    return [wsl, "--cd", wsl_cwd, "--exec", *inner]


def _translate_path_arguments(argv: Sequence[str], project_root: str | os.PathLike[str]) -> list[str]:
    """Traduce los argumentos que son rutas absolutas dentro del workspace."""
    root = PureWindowsPath(str(project_root))
    out: list[str] = []
    for index, item in enumerate(str(part) for part in argv):
        if index > 0 and _DRIVE_RE.match(item):
            try:
                PureWindowsPath(item).relative_to(root)
            except ValueError:
                out.append(item)
            else:
                out.append(windows_path_to_wsl(item))
        else:
            out.append(item)
    return out


# --------------------------------------------------------------------------- #
# Sonda                                                                        #
# --------------------------------------------------------------------------- #


def bwrap_probe_command(bwrap: str = "bwrap", *, prefix: Sequence[str] = ()) -> list[str]:
    """Comando que sale con 0 solo si bubblewrap puede crear los namespaces sin privilegios.

    ``prefix`` antepone el lanzador (p. ej. ``["wsl.exe", "--exec"]``).
    """
    return [
        *prefix,
        bwrap,
        "--unshare-all",
        "--ro-bind",
        "/usr",
        "/usr",
        "--ro-bind-try",
        "/lib",
        "/lib",
        "--ro-bind-try",
        "/lib64",
        "/lib64",
        "--ro-bind-try",
        "/bin",
        "/bin",
        "--",
        "/usr/bin/true",
    ]


# --------------------------------------------------------------------------- #
# Job Objects (Windows)                                                        #
# --------------------------------------------------------------------------- #

_JOB_OBJECT_LIMIT_PROCESS_MEMORY = 0x00000100
_JOB_OBJECT_LIMIT_ACTIVE_PROCESS = 0x00000008
_JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE = 0x00002000
_JOB_OBJECT_EXTENDED_LIMIT_INFORMATION = 9
_JOB_OBJECT_BASIC_UI_RESTRICTIONS = 4
# Valores de JOB_OBJECT_UILIMIT_* (winnt.h). Sin UILIMIT_HANDLES (0x01): romperia a las
# pruebas que abren ventanas propias.
_UILIMIT_READCLIPBOARD = 0x02
_UILIMIT_WRITECLIPBOARD = 0x04
_UILIMIT_SYSTEMPARAMETERS = 0x08
_UILIMIT_DISPLAYSETTINGS = 0x10
_UILIMIT_GLOBALATOMS = 0x20
_UILIMIT_DESKTOP = 0x40
_UILIMIT_EXITWINDOWS = 0x80
_JOB_UI_LIMITS = (
    _UILIMIT_READCLIPBOARD
    | _UILIMIT_WRITECLIPBOARD
    | _UILIMIT_SYSTEMPARAMETERS
    | _UILIMIT_DISPLAYSETTINGS
    | _UILIMIT_GLOBALATOMS
    | _UILIMIT_DESKTOP
    | _UILIMIT_EXITWINDOWS
)
_PROCESS_SET_QUOTA = 0x0100
_PROCESS_TERMINATE = 0x0001


class JobObject:
    """Job de Windows con kill-on-close, topes de procesos y memoria y limites de UI."""

    def __init__(self, handle: Any, kernel32: Any) -> None:
        self._handle = handle
        self._kernel32 = kernel32

    def assign(self, pid: int) -> bool:
        process = self._kernel32.OpenProcess(_PROCESS_SET_QUOTA | _PROCESS_TERMINATE, False, int(pid))
        if not process:
            return False
        try:
            return bool(self._kernel32.AssignProcessToJobObject(self._handle, process))
        finally:
            self._kernel32.CloseHandle(process)

    def terminate(self) -> None:
        """Mata el arbol completo del Job."""
        if self._handle:
            self._kernel32.TerminateJobObject(self._handle, 1)

    def close(self) -> None:
        """Cierra el handle: con kill-on-close mata lo que siga vivo."""
        handle, self._handle = self._handle, None
        if handle:
            self._kernel32.CloseHandle(handle)


def create_job_object(*, max_processes: int = 0, memory_bytes: int = 0) -> JobObject | None:
    """Crea un Job configurado, o ``None`` si no es Windows o la API falla."""
    if sys.platform != "win32":
        return None
    try:
        return _create_job_object(max_processes=max_processes, memory_bytes=memory_bytes)
    except (OSError, AttributeError, ValueError):
        return None


def confine_process(pid: int, *, max_processes: int = 0, memory_bytes: int = 0) -> JobObject | None:
    """Mete el proceso ``pid`` en un Job nuevo; ``None`` si no se pudo confinar."""
    job = create_job_object(max_processes=max_processes, memory_bytes=memory_bytes)
    if job is None:
        return None
    if not job.assign(pid):
        job.close()
        return None
    return job


def _create_job_object(*, max_processes: int, memory_bytes: int) -> JobObject | None:  # pragma: no cover - win32
    import ctypes
    from ctypes import wintypes

    class _BasicLimit(ctypes.Structure):
        _fields_ = [
            ("PerProcessUserTimeLimit", ctypes.c_int64),
            ("PerJobUserTimeLimit", ctypes.c_int64),
            ("LimitFlags", wintypes.DWORD),
            ("MinimumWorkingSetSize", ctypes.c_size_t),
            ("MaximumWorkingSetSize", ctypes.c_size_t),
            ("ActiveProcessLimit", wintypes.DWORD),
            ("Affinity", ctypes.c_size_t),
            ("PriorityClass", wintypes.DWORD),
            ("SchedulingClass", wintypes.DWORD),
        ]

    class _IoCounters(ctypes.Structure):
        _fields_ = [(name, ctypes.c_uint64) for name in ("a", "b", "c", "d", "e", "f")]

    class _ExtendedLimit(ctypes.Structure):
        _fields_ = [
            ("BasicLimitInformation", _BasicLimit),
            ("IoInfo", _IoCounters),
            ("ProcessMemoryLimit", ctypes.c_size_t),
            ("JobMemoryLimit", ctypes.c_size_t),
            ("PeakProcessMemoryUsed", ctypes.c_size_t),
            ("PeakJobMemoryUsed", ctypes.c_size_t),
        ]

    class _UiRestrictions(ctypes.Structure):
        _fields_ = [("UIRestrictionsClass", wintypes.DWORD)]

    if sys.platform != "win32":
        return None
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CreateJobObjectW.restype = wintypes.HANDLE
    kernel32.CreateJobObjectW.argtypes = [wintypes.LPVOID, wintypes.LPCWSTR]
    kernel32.SetInformationJobObject.argtypes = [wintypes.HANDLE, ctypes.c_int, wintypes.LPVOID, wintypes.DWORD]
    kernel32.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
    kernel32.OpenProcess.restype = wintypes.HANDLE
    kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    kernel32.TerminateJobObject.argtypes = [wintypes.HANDLE, ctypes.c_uint]
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]

    handle = kernel32.CreateJobObjectW(None, None)
    if not handle:
        return None
    limits = _ExtendedLimit()
    flags = _JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
    if max_processes > 0:
        flags |= _JOB_OBJECT_LIMIT_ACTIVE_PROCESS
        limits.BasicLimitInformation.ActiveProcessLimit = max_processes
    if memory_bytes > 0:
        flags |= _JOB_OBJECT_LIMIT_PROCESS_MEMORY
        limits.ProcessMemoryLimit = memory_bytes
    limits.BasicLimitInformation.LimitFlags = flags
    ok = kernel32.SetInformationJobObject(
        handle, _JOB_OBJECT_EXTENDED_LIMIT_INFORMATION, ctypes.byref(limits), ctypes.sizeof(limits)
    )
    ui = _UiRestrictions(_JOB_UI_LIMITS)
    ok_ui = kernel32.SetInformationJobObject(
        handle, _JOB_OBJECT_BASIC_UI_RESTRICTIONS, ctypes.byref(ui), ctypes.sizeof(ui)
    )
    if not ok or not ok_ui:
        kernel32.CloseHandle(handle)
        return None
    return JobObject(handle, kernel32)


def parse_memory_bytes(value: str) -> int:
    """`2g`/`512m`/`4096k`/`100000` -> bytes (0 si no es valido)."""
    match = re.fullmatch(r"([1-9]\d*)([bkmg]?)", str(value).strip().lower())
    if match is None:
        return 0
    factor = {"": 1, "b": 1, "k": 1024, "m": 1024**2, "g": 1024**3}[match.group(2)]
    return int(match.group(1)) * factor


def posix_path(path: str | os.PathLike[str]) -> str:
    return PurePosixPath(str(path).replace("\\", "/")).as_posix()
