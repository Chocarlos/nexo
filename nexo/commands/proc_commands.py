"""Superficie /proc: gestor de procesos de larga vida (NX-05 / GAP-NEXO-013).

Reusa la policy de shell existente (allowlist de SafeShellRunner). Los procesos
solo pueden ser ejecutables permitidos (python/git/ollama/pip/npm/make); un
comando fuera del allowlist es rechazado antes de arrancar.
"""

from __future__ import annotations

import logging
import threading
from pathlib import Path
from typing import TYPE_CHECKING

from nexo.commands.base import CommandContext, CommandResult

LOGGER = logging.getLogger(__name__)

if TYPE_CHECKING:
    from nexo.process_manager import BackgroundProcessManager
    from nexo.shell_runner import SafeShellRunner

_MANAGERS: dict[int, BackgroundProcessManager] = {}
_MANAGERS_LOCK = threading.RLock()


def list_background_processes(shell_runner: object) -> list[dict[str, object]]:
    """Read the existing session manager without creating one or starting a process."""
    with _MANAGERS_LOCK:
        manager = _MANAGERS.get(id(shell_runner))
    if manager is None:
        return []
    logs = getattr(manager, "logs", None)
    return [
        {**row, "log_tail": logs(str(row["proc_id"]), max_chars=2000) or "" if callable(logs) else ""}
        for row in manager.list()
    ]


def background_process_manager(shell_runner: SafeShellRunner, data_dir: Path) -> BackgroundProcessManager:
    """Create only the manager, never a process, for an explicit observer or command."""
    from nexo.process_manager import BackgroundProcessManager

    key = id(shell_runner)
    with _MANAGERS_LOCK:
        manager = _MANAGERS.get(key)
        if manager is None:
            manager = BackgroundProcessManager(shell_runner, Path(data_dir) / "processes")
            _MANAGERS[key] = manager
    return manager


def stop_all_managers() -> int:
    """Detiene los procesos de fondo de TODOS los managers vivos (apagado fail-closed).

    Se invoca desde la ruta de apagado del runtime (nexo.cli) para no dejar dev
    servers/watchers huerfanos tras Ctrl+C/SIGTERM o el cierre del daemon.
    Devuelve el numero total de procesos detenidos. Nunca lanza.
    """
    total = 0
    for manager in list(_MANAGERS.values()):
        try:
            total += manager.stop_all()
        except Exception:  # noqa: BLE001 - el apagado nunca debe romper por un manager
            LOGGER.warning("Fallo al detener procesos de un manager", exc_info=True)
            continue
    _MANAGERS.clear()
    return total


def proc_help() -> str:
    return (
        "Procesos de larga vida (allowlist de shell):\n"
        "- /proc start <comando>   arranca un proceso permitido (dev server, watcher)\n"
        "- /proc list              lista procesos y su estado\n"
        "- /proc status <id>       estado de un proceso\n"
        "- /proc logs <id>         ultimas lineas de su salida\n"
        "- /proc stop <id>         detiene el proceso (kill-tree)\n"
        "Solo ejecutables permitidos: python, py, git, ollama, pip, npm, make."
    )


def _manager_for(context: CommandContext) -> BackgroundProcessManager | None:
    """Un BackgroundProcessManager por (shell_runner, data_dir), memoizado por sesion."""
    shell_runner = getattr(context, "shell_runner", None)
    profile = getattr(getattr(context, "project_context", None), "profile", None)
    data_dir = getattr(profile, "data_dir", None)
    if shell_runner is None or not data_dir:
        return None
    return background_process_manager(shell_runner, Path(data_dir))


def handle_proc_command(user_input: str, context: CommandContext) -> CommandResult:
    parts = user_input.split(maxsplit=2)
    sub = parts[1].lower() if len(parts) > 1 else ""
    arg = parts[2] if len(parts) > 2 else ""

    if sub in {"", "help", "ayuda"}:
        return CommandResult(handled=True, user_message=proc_help())
    manager = _manager_for(context)
    if manager is None:
        return CommandResult(handled=True, user_message="Gestor de procesos no disponible en esta sesion.")

    if sub == "start":
        if not arg.strip():
            return CommandResult(handled=True, user_message="Uso: /proc start <comando permitido>")
        try:
            managed = manager.start(arg.strip())
        except ValueError as exc:
            return CommandResult(handled=True, user_message=f"No se pudo arrancar: {exc}")
        return CommandResult(
            handled=True,
            user_message=(
                f"Proceso {managed.proc_id} arrancado: {managed.command}\n"
                f"Sigue: /proc status {managed.proc_id} | /proc logs {managed.proc_id} | /proc stop {managed.proc_id}"
            ),
            memory_note=f"/proc: arranco {managed.proc_id} ({managed.command}).",
        )
    if sub == "list":
        rows = manager.list()
        if not rows:
            return CommandResult(handled=True, user_message="Sin procesos gestionados.")
        lines = ["Procesos gestionados:"]
        for row in rows:
            lines.append(f"- {row['proc_id']} [{row['status']}] {row['command']}")
        return CommandResult(handled=True, user_message="\n".join(lines))
    if sub == "status":
        info = manager.status(arg.strip())
        if info is None:
            return CommandResult(handled=True, user_message=f"Proceso no encontrado: {arg.strip()}")
        return CommandResult(
            handled=True,
            user_message=(
                f"{info['proc_id']} [{info['status']}] returncode={info['returncode']}\n"
                f"comando: {info['command']}\nlog: {info['log_file']}"
            ),
        )
    if sub == "logs":
        text = manager.logs(arg.strip())
        if text is None:
            return CommandResult(handled=True, user_message=f"Proceso no encontrado: {arg.strip()}")
        return CommandResult(handled=True, user_message=text or "(sin salida todavia)")
    if sub == "stop":
        if manager.stop(arg.strip()):
            return CommandResult(handled=True, user_message=f"Proceso {arg.strip()} detenido.")
        return CommandResult(handled=True, user_message=f"Proceso no encontrado: {arg.strip()}")
    return CommandResult(handled=True, user_message=proc_help())
