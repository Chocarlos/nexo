"""Sesiones de sandbox persistentes (Ola 6.2).

`docker run --rm` por comando paga el arranque del contenedor cada vez. Una
sesion mantiene un contenedor de larga vida por workspace (la raiz de la mision
o del worktree) y cada comando entra con `docker exec`, con el mismo
endurecimiento, los mismos montajes y los mismos limites que el `run` de un solo
uso.

Garantias:

- Si la sesion no puede arrancar, `exec_argv` devuelve ``None`` y el llamador cae
  al `run --rm` de un solo uso: una sesion rota nunca manda un comando al host.
- Tras un timeout o una cancelacion se descarta la sesion entera (`reset`): matar
  el cliente `exec` no mata el proceso que corre dentro del contenedor.
- El contenedor lleva un `sleep` acotado y `--rm`: si Nexo muere sin cerrarlo, se
  retira solo. `close`, `close_all` y un hook `atexit` lo retiran antes.
- Threading, no asyncio: un `RLock` por sesion y otro por pool.

Se activa con ``NEXO_SANDBOX_SESSION=persistent``; por defecto cada comando usa
su propio contenedor (``oneshot``).
"""

from __future__ import annotations

import atexit
import subprocess
import threading
import time
import weakref
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Any

from nexo.execution_isolation import (
    DEFAULT_SESSION_MODE,
    SANDBOX_SESSION_ENV,
    SESSION_MODES,
    ExecutionIsolation,
    new_container_name,
    sandbox_session_mode,
)

__all__ = [
    "DEFAULT_SESSION_MODE",
    "SANDBOX_SESSION_ENV",
    "SESSION_MODES",
    "SandboxSession",
    "SandboxSessionPool",
    "close_all_sandbox_sessions",
    "sandbox_session_mode",
    "session_pool",
]

# Segundos que se confia en una comprobacion de vida antes de repetirla.
_LIVENESS_TTL = 30.0
_START_TIMEOUT = 60
_PROBE_TIMEOUT = 10

RunFn = Callable[..., Any]


class SandboxSession:
    """Un contenedor de larga vida para una raiz de workspace."""

    def __init__(
        self,
        isolation: ExecutionIsolation,
        project_root: Path,
        *,
        run: RunFn = subprocess.run,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.isolation = isolation
        self.project_root = Path(project_root).resolve()
        self.name = new_container_name()
        self._run = run
        self._clock = clock
        self._lock = threading.RLock()
        self._verified_at: float | None = None

    def ensure_running(self) -> bool:
        """True si hay un contenedor vivo; lo arranca si hace falta."""
        with self._lock:
            now = self._clock()
            if self._verified_at is not None and now - self._verified_at < _LIVENESS_TTL:
                return True
            if self._is_running():
                self._verified_at = now
                return True
            self._verified_at = None
            if not self._start():
                return False
            self._verified_at = self._clock()
            return True

    def exec_argv(
        self,
        argv: Sequence[str],
        *,
        cwd: Path,
        extra_env: Mapping[str, str] | None = None,
    ) -> list[str]:
        return self.isolation.exec_command(
            argv,
            cwd=cwd,
            project_root=self.project_root,
            name=self.name,
            extra_env=extra_env,
        )

    def reset(self) -> None:
        """Retira el contenedor (y con el, los procesos que dejo); el siguiente uso crea otro."""
        with self._lock:
            self.isolation.force_remove(self.name)
            self._verified_at = None
            self.name = new_container_name()

    def _start(self) -> bool:
        try:
            completed = self._run(
                self.isolation.session_start_command(self.project_root, self.name),
                capture_output=True,
                text=True,
                timeout=_START_TIMEOUT,
                check=False,
            )
        except (OSError, subprocess.SubprocessError):
            return False
        if completed.returncode != 0:
            return False
        if self._is_running():
            return True
        self.isolation.force_remove(self.name)
        return False

    def _is_running(self) -> bool:
        try:
            completed = self._run(
                [
                    self.isolation.executable or self.isolation.provider,
                    "inspect",
                    "-f",
                    "{{.State.Running}}",
                    self.name,
                ],
                capture_output=True,
                text=True,
                timeout=_PROBE_TIMEOUT,
                check=False,
            )
        except (OSError, subprocess.SubprocessError):
            return False
        return completed.returncode == 0 and str(completed.stdout or "").strip() == "true"


_LIVE_POOLS: weakref.WeakSet[SandboxSessionPool] = weakref.WeakSet()


class SandboxSessionPool:
    """Sesiones por raiz de workspace (mision o worktree)."""

    def __init__(self, isolation: ExecutionIsolation, *, run: RunFn = subprocess.run) -> None:
        self.isolation = isolation
        self._run = run
        self._sessions: dict[str, SandboxSession] = {}
        self._lock = threading.RLock()
        _LIVE_POOLS.add(self)

    def exec_argv(
        self,
        project_root: Path,
        argv: Sequence[str],
        *,
        cwd: Path,
        extra_env: Mapping[str, str] | None = None,
    ) -> list[str] | None:
        """argv para ejecutar dentro de la sesion de ``project_root``, o ``None``
        si la sesion no esta disponible (el llamador usa el contenedor de un solo uso)."""
        session = self._session_for(project_root)
        if not session.ensure_running():
            return None
        return session.exec_argv(argv, cwd=cwd, extra_env=extra_env)

    def reset(self, project_root: Path) -> None:
        with self._lock:
            session = self._sessions.get(self._key(project_root))
        if session is not None:
            session.reset()

    def close_root(self, project_root: Path) -> bool:
        """Cierra la sesion de una raiz (p. ej. antes de retirar su worktree)."""
        with self._lock:
            session = self._sessions.pop(self._key(project_root), None)
        if session is None:
            return False
        session.reset()
        return True

    def close_all(self) -> int:
        with self._lock:
            sessions = list(self._sessions.values())
            self._sessions.clear()
        for session in sessions:
            session.reset()
        return len(sessions)

    def _session_for(self, project_root: Path) -> SandboxSession:
        key = self._key(project_root)
        with self._lock:
            session = self._sessions.get(key)
            if session is None:
                session = SandboxSession(self.isolation, Path(project_root), run=self._run)
                self._sessions[key] = session
            return session

    @staticmethod
    def _key(project_root: Path) -> str:
        return str(Path(project_root).resolve())


_SHARED_POOLS: dict[ExecutionIsolation, SandboxSessionPool] = {}
_SHARED_POOLS_LOCK = threading.Lock()


def session_pool(isolation: ExecutionIsolation) -> SandboxSessionPool | None:
    """Pool compartido de ``isolation``, o ``None`` si no aplican sesiones.

    El runner y `RunCommandService` comparten pool para que una raiz tenga un
    unico contenedor de sesion, no uno por cada via de ejecucion.
    """
    if sandbox_session_mode() != "persistent" or isolation.kind != "container" or not isolation.can_execute_untrusted:
        return None
    with _SHARED_POOLS_LOCK:
        pool = _SHARED_POOLS.get(isolation)
        if pool is None:
            pool = _SHARED_POOLS[isolation] = SandboxSessionPool(isolation)
        return pool


def close_all_sandbox_sessions() -> int:
    """Cierra las sesiones de todos los pools vivos (apagado y tests)."""
    return sum(pool.close_all() for pool in list(_LIVE_POOLS))


atexit.register(close_all_sandbox_sessions)
