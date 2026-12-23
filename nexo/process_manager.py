"""Gestor minimo de procesos de larga vida (NX-05 / GAP-NEXO-013).

Nexo ejecutaba shell solo de forma sincrona (con timeout + kill-tree). Faltaba
poder arrancar un proceso permitido (dev server, watcher), consultar su estado y
sus logs, y detenerlo. Este gestor cubre ese MVP gobernado:

- **Seguridad reutilizada, no reinventada**: cada comando pasa por
  ``SafeShellRunner.prepare_command`` (mismo allowlist y bloqueo de operadores de
  shell que el runner sincrono). Un comando fuera del allowlist NUNCA arranca.
- **Threading, no asyncio** (invariante de Nexo): un hilo lector por proceso
  drena stdout+stderr, los REDACTA (NX-11) y los vuelca a un log en disco bajo el
  data_dir del proyecto.
- **Cleanup seguro**: ``stop`` mata el arbol de procesos (reutiliza el helper del
  shell runner, con ``start_new_session`` en POSIX para el kill por grupo),
  espera su terminacion, y hay un tope de procesos vivos. La tabla se reap-ea
  (entradas muertas) conservando un historico acotado para status/logs.
- **Apagado fail-closed**: ``stop_all`` detiene todos los procesos vivos; el
  runtime lo invoca al cerrar para no dejar hijos huerfanos.

No es un supervisor (sin reinicios, sin health-checks): es la base gobernada
para arrancar/observar/parar, expuesta por el comando ``/proc``.
"""

from __future__ import annotations

import logging
import os
import subprocess
import threading
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from nexo.execution_isolation import isolation_required, isolation_wanted, new_container_name
from nexo.process_output import ProcessOutput
from nexo.redaction import redact_sensitive_text
from nexo.shell_runner import SafeShellRunner, _kill_process_tree

MAX_LIVE_PROCESSES = 8
# Entradas muertas que se conservan tras el reap para que status/logs recientes
# sigan consultables sin que la tabla crezca sin cota en sesiones largas.
MAX_DEAD_RETAINED = 16
_MAX_LOG_TAIL_CHARS = 4000
# Espera maxima (s) a que un proceso confirme su muerte tras el kill-tree.
_STOP_WAIT_SECONDS = 5.0
LOGGER = logging.getLogger(__name__)


@dataclass
class ManagedProcess:
    proc_id: str
    command: str
    log_file: Path
    popen: subprocess.Popen
    reader: threading.Thread | None = None
    _final_returncode: int | None = field(default=None)
    cancel_requested: bool = False
    container_name: str = ""

    def is_running(self) -> bool:
        return self.popen.poll() is None

    def returncode(self) -> int | None:
        return self.popen.poll()

    def status(self) -> str:
        rc = self.returncode()
        if rc is None:
            return "running"
        if self.cancel_requested:
            return "cancelled"
        return "exited" if rc == 0 else "failed"


class BackgroundProcessManager:
    """Arranca/observa/detiene procesos permitidos de larga vida (thread-safe)."""

    def __init__(
        self,
        shell_runner: SafeShellRunner,
        logs_dir: Path,
        *,
        popen_factory: Callable[..., subprocess.Popen] | None = None,
    ) -> None:
        self._shell_runner = shell_runner
        self._logs_dir = Path(logs_dir)
        self._popen_factory = popen_factory or subprocess.Popen
        self._processes: dict[str, ManagedProcess] = {}
        self._lock = threading.RLock()
        self._counter = 0
        self.output = ProcessOutput()

    def start(self, command: str) -> ManagedProcess:
        # Valida contra el MISMO allowlist que el runner sincrono (fail-closed).
        action = self._shell_runner.prepare_command(command)
        # Informe #25 1.3: consulta del perfil de riesgo (GAP-NEXO-005). Un
        # proceso de larga vida es exactamente la persistencia que un repo
        # malicioso quiere: con perfil untrusted_repo sin aislamiento real no se
        # arranca nada (fail-closed), igual que la ejecucion automatica de tests.
        risk_profile = str(getattr(self._shell_runner.risk_policy, "risk_profile", "") or "")
        # El tier solo se sondea si el modo o el perfil piden aislamiento (isolation_required implica
        # isolation_wanted): sondearlo puede arrancar WSL2 y un repo de confianza con el modo por defecto no lo usa.
        wants_isolation = isolation_wanted(risk_profile)
        can_isolate = wants_isolation and self._shell_runner.isolation.can_execute_untrusted
        if isolation_required(risk_profile) and not can_isolate:
            raise ValueError(
                "Repo que exige aislamiento (untrusted_repo o modo strict) sin aislamiento real: "
                "no se arrancan procesos de fondo (fail-closed)."
            )
        run_argv = list(action.argv)
        container_name = ""
        if wants_isolation and can_isolate:
            # Con provider real disponible, el proceso se envuelve en el
            # contenedor (sin red), igual que la ejecucion automatica del runner.
            container_name = new_container_name()
            run_argv = self._shell_runner.isolation.wrap_command(
                action.argv,
                cwd=self._shell_runner.project_root,
                project_root=self._shell_runner.project_root,
                name=container_name,
            )
        with self._lock:
            self._reap_locked()
            live = [p for p in self._processes.values() if p.is_running()]
            if len(live) >= MAX_LIVE_PROCESSES:
                raise ValueError(
                    f"limite de procesos vivos alcanzado ({MAX_LIVE_PROCESSES}); deten alguno con /proc stop <id>"
                )
            self._counter += 1
            proc_id = f"proc_{self._counter}"
            self._logs_dir.mkdir(parents=True, exist_ok=True)
            log_file = self._logs_dir / f"{proc_id}.log"
            cwd = str(self._shell_runner.project_root)
            handle = log_file.open("w", encoding="utf-8")
            popen_kwargs: dict[str, Any] = {
                "cwd": cwd,
                "stdout": subprocess.PIPE,
                "stderr": subprocess.STDOUT,
                "text": True,
                "encoding": "utf-8",
                "errors": "replace",
            }
            if os.name == "posix":
                # Sesion nueva -> grupo de proceso propio para el kill-tree por grupo.
                popen_kwargs["start_new_session"] = True
            try:
                popen = self._popen_factory(run_argv, **popen_kwargs)
            except BaseException:
                handle.close()
                raise
            # NX-11: el comando puede llevar un secreto en un argumento; se guarda
            # redactado para que status/list/eco/memory_note nunca lo filtren.
            managed = ManagedProcess(
                proc_id=proc_id,
                command=redact_sensitive_text(action.command_text),
                log_file=log_file,
                popen=popen,
                container_name=container_name,
            )

            def _pump_and_close() -> None:
                # NX-11: drena el PIPE (evita bloqueo del hijo por buffer lleno) y
                # REDACTA cada linea antes de persistirla en disco.
                try:
                    stream = popen.stdout
                    if stream is not None:
                        for line in stream:
                            try:
                                safe_line = redact_sensitive_text(line)
                                handle.write(safe_line)
                                handle.flush()
                                self.output.append(proc_id, safe_line)
                            except (OSError, ValueError):
                                break
                finally:
                    # Cierra el PIPE explicitamente (no basta con llegar a EOF):
                    # de lo contrario el objeto de archivo del pipe fuga hasta el
                    # GC (ResourceWarning + fd leak en sesiones largas).
                    try:
                        if popen.stdout is not None:
                            popen.stdout.close()
                    except OSError:
                        pass
                    try:
                        popen.wait()
                        self.output.finish(proc_id, managed.status(), managed.returncode())
                    finally:
                        try:
                            handle.close()
                        except OSError:
                            pass

            reader = threading.Thread(target=_pump_and_close, name=f"nexo-proc-{proc_id}", daemon=True)
            reader.start()
            managed.reader = reader
            self._processes[proc_id] = managed
            return managed

    def status(self, proc_id: str) -> dict[str, object] | None:
        with self._lock:
            self._reap_locked()
            managed = self._processes.get(proc_id)
            if managed is None:
                return None
            return {
                "proc_id": managed.proc_id,
                "command": managed.command,
                "status": managed.status(),
                "returncode": managed.returncode(),
                "log_file": str(managed.log_file),
            }

    def list(self) -> list[dict[str, object]]:
        with self._lock:
            self._reap_locked()
            return [
                {
                    "proc_id": p.proc_id,
                    "command": p.command,
                    "status": p.status(),
                    "returncode": p.returncode(),
                }
                for p in self._processes.values()
            ]

    def logs(self, proc_id: str, *, max_chars: int = _MAX_LOG_TAIL_CHARS) -> str | None:
        with self._lock:
            managed = self._processes.get(proc_id)
            if managed is None:
                return None
            log_file = managed.log_file
        try:
            if max_chars:
                with log_file.open("rb") as handle:
                    handle.seek(max(0, log_file.stat().st_size - max_chars * 4))
                    text = handle.read(max_chars * 4).decode("utf-8", errors="replace")
            else:
                text = log_file.read_text(encoding="utf-8", errors="replace")
        except OSError:
            return ""
        tail = text[-max_chars:] if max_chars and len(text) > max_chars else text
        # Defensa en profundidad: el log ya se redacta por linea al escribir; se
        # vuelve a redactar al leer (idempotente sobre placeholders).
        return redact_sensitive_text(tail)

    def stop(self, proc_id: str, *, wait: bool = True) -> bool:
        with self._lock:
            managed = self._processes.get(proc_id)
            if managed is None:
                return False
            managed.cancel_requested = True
            popen = managed.popen
            reader = managed.reader
            container_name = managed.container_name
        if popen.poll() is None:
            _kill_process_tree(popen)
            # En Windows taskkill puede devolver antes de que el objeto Popen
            # observe el nuevo estado; el fallback mantiene el contrato de
            # parada para implementaciones compatibles y dobles de prueba.
            if popen.poll() is None:
                try:
                    popen.kill()
                except Exception:
                    LOGGER.warning("No se pudo matar el proceso durante cleanup", exc_info=True)
                    pass
        if container_name:
            # Matar el cliente no detiene el contenedor de larga vida.
            self._shell_runner.isolation.force_remove(container_name)
        if wait:
            try:
                popen.wait(timeout=_STOP_WAIT_SECONDS)
            except subprocess.TimeoutExpired:
                pass
            if reader is not None:
                reader.join(timeout=_STOP_WAIT_SECONDS)
        return True

    def stop_all(self) -> int:
        """Detiene todos los procesos vivos (apagado fail-closed). Devuelve el nº detenido."""
        with self._lock:
            live_ids = [proc_id for proc_id, p in self._processes.items() if p.is_running()]
        stopped = sum(1 for proc_id in live_ids if self.stop(proc_id))
        self.output.close()
        with self._lock:
            self._reap_locked()
        return stopped

    def _reap_locked(self) -> None:
        """Poda entradas muertas (proceso terminado y hilo lector cerrado).

        NO toca procesos vivos ni el OS-reaping (el hilo lector ya hace wait()).
        Conserva las ultimas MAX_DEAD_RETAINED muertas para que status/logs
        recientes sigan consultables; drop en orden de insercion (mas antiguas).
        """
        reapable = [
            proc_id
            for proc_id, p in self._processes.items()
            if not p.is_running() and (p.reader is None or not p.reader.is_alive())
        ]
        excess = len(reapable) - MAX_DEAD_RETAINED
        for proc_id in reapable[: max(0, excess)]:
            self._processes.pop(proc_id, None)
