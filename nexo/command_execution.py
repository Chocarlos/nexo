from __future__ import annotations

import hashlib
import os
import shlex
import subprocess
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from uuid import uuid4

from nexo.cancellation import current_cancel_event
from nexo.execution_capabilities import DENIAL, DENIAL_MESSAGE, current_capabilities
from nexo.execution_isolation import (
    DETECTION_LOCK,
    ExecutionIsolation,
    isolation_required,
    isolation_wanted,
    new_container_name,
    sandbox_host_on_approval,
)
from nexo.filesystem_scope import FilesystemScopeResolver, ResolvedFilesystemPath
from nexo.permission_policy import PermissionAction, PermissionModePolicy
from nexo.redaction import redact_sensitive_text
from nexo.risk_policy import ProjectRiskPolicy
from nexo.sandbox_session import SandboxSessionPool, session_pool
from nexo.shell_runner import _kill_process_tree, scrubbed_subprocess_env


@dataclass(frozen=True)
class CommandExecutionResult:
    command_id: str
    status: str
    command: str
    cwd: str
    output: str = ""
    returncode: int | None = None
    requires_approval: bool = False
    preview: str = ""
    artifacts: dict[str, object] = field(default_factory=dict)

    @property
    def ok(self) -> bool:
        return self.status == "ok"


class RunCommandService:
    def __init__(
        self,
        scope_resolver: FilesystemScopeResolver,
        *,
        max_output_chars: int = 20_000,
        risk_policy: ProjectRiskPolicy | None = None,
        isolation: ExecutionIsolation | None = None,
    ) -> None:
        self.scope_resolver = scope_resolver
        self.max_output_chars = max_output_chars
        # GAP-NEXO-005 (informe #25 1.1/2.1): la confianza del repo no se infiere
        # del modo de permisos de la sesion. El perfil de riesgo se carga de la
        # raiz del proyecto (o se inyecta desde el SafeShellRunner vigente) y un
        # repo untrusted sin aislamiento real nunca ejecuta directo en el host.
        project_root = Path(scope_resolver.project_context.profile.root_path)
        self.risk_policy = risk_policy or ProjectRiskPolicy.load(project_root)
        self._isolation_override = isolation
        self._lock = threading.RLock()
        self._active: dict[str, tuple[subprocess.Popen[str], threading.Event]] = {}
        self._approval_snapshots: dict[str, tuple[tuple[object, ...], float]] = {}

    @property
    def isolation(self) -> ExecutionIsolation:
        # Deteccion perezosa: solo se paga la sonda de provider cuando el perfil
        # del repo es untrusted (unico caso que cambia la decision de ejecucion).
        # Con cerrojo y primer-resultado-gana: la aprobacion y el envoltorio de una misma
        # operacion no pueden leer tiers distintos si dos hilos llegan a la vez.
        found = self._isolation_override
        if found is None:
            with DETECTION_LOCK:
                found = self._isolation_override
                if found is None:
                    found = self._isolation_override = ExecutionIsolation.detect()
        return found

    def _risk_profile(self) -> str:
        return str(getattr(self.risk_policy, "risk_profile", "") or "")

    def _untrusted_without_isolation(self) -> bool:
        """Fail-closed: el repo exige aislamiento (untrusted o modo strict) y no hay tier real."""
        if not isolation_required(self._risk_profile()):
            return False
        return not self.isolation.can_execute_untrusted

    def run_command(
        self,
        command: str | list[str] | tuple[str, ...],
        *,
        cwd: Path | str | None = None,
        approved: bool = False,
        timeout_seconds: float = 120.0,
        cancel_event: threading.Event | None = None,
    ) -> CommandExecutionResult:
        if current_capabilities().read_only:
            return CommandExecutionResult(
                command_id=f"cmd_{uuid4().hex}",
                status="blocked",
                command="",
                cwd="",
                output=DENIAL_MESSAGE,
                artifacts={"reason": DENIAL},
            )
        argv = _command_argv(command)
        if not argv:
            raise ValueError("El comando no puede estar vacio")
        resolved_cwd = self.scope_resolver.resolve(cwd or ".")
        if not resolved_cwd.canonical_path.is_dir():
            raise FileNotFoundError(f"El cwd no existe o no es una carpeta: {resolved_cwd.canonical_path}")
        rendered_command = redact_sensitive_text(subprocess.list2cmdline(argv))
        preview = f"Comando: {rendered_command}\nCwd: {resolved_cwd.canonical_path}"
        scope = self.scope_resolver.conversation_scope
        decision = PermissionModePolicy(scope.permission_mode if scope is not None else "ask").decide(
            PermissionAction.execute("run_command")
        )
        # Informe #25 2.1: la friccion del modo de permisos no compra confianza
        # del repo. Un perfil untrusted_repo sin aislamiento real exige el mismo
        # circuito de preview/aprobacion aunque el modo sea automatico
        # (fail-closed, misma regla que SafeShellRunner).
        untrusted_fail_closed = decision.bypass_internal_sandbox and self._untrusted_without_isolation()
        requires_approval = decision.requires_approval or untrusted_fail_closed
        command_id = f"cmd_{uuid4().hex}"
        approval_invalidated = False
        if requires_approval:
            approved, approval_invalidated = self._authorize_previewed_command(
                argv,
                resolved_cwd,
                approved=approved,
            )
        if requires_approval and not approved:
            reason = decision.reason
            if untrusted_fail_closed:
                reason = (
                    "perfil untrusted_repo sin aislamiento real: la ejecucion requiere "
                    "aprobacion explicita aunque el modo de permisos sea automatico (fail-closed)"
                )
            return CommandExecutionResult(
                command_id=command_id,
                status="needs_approval",
                command=rendered_command,
                cwd=str(resolved_cwd.canonical_path),
                requires_approval=True,
                preview=preview,
                artifacts={
                    "reason": reason,
                    "approval_invalidated": approval_invalidated,
                    "untrusted_fail_closed": untrusted_fail_closed,
                },
            )
        self.scope_resolver.revalidate(resolved_cwd)
        effective_cancel = cancel_event or current_cancel_event() or threading.Event()
        if effective_cancel.is_set():
            return CommandExecutionResult(command_id, "cancelled", rendered_command, str(resolved_cwd.canonical_path))
        run_argv = list(argv)
        run_cwd = resolved_cwd.canonical_path
        container_name = ""
        active_sessions: SandboxSessionPool | None = None
        session_root = Path(self.scope_resolver.project_context.profile.root_path)
        # `requires_approval` llega aqui solo con la aprobacion humana ya concedida.
        host_by_user_choice = requires_approval and sandbox_host_on_approval()
        if isolation_wanted(self._risk_profile()) and not host_by_user_choice:
            # Informe #25 1.1 y Ola 6: con tier real disponible, todo lo que corre
            # donde el modo pide aislamiento (automatico o aprobado por el humano) se
            # envuelve en el aislamiento, igual que hace SafeShellRunner. Aprobar
            # autoriza ejecutar el comando, no darle acceso al host.
            if self.isolation.can_execute_untrusted:
                sessions = session_pool(self.isolation)
                session_argv = (
                    sessions.exec_argv(session_root, argv, cwd=resolved_cwd.canonical_path)
                    if sessions is not None
                    else None
                )
                if session_argv is not None:
                    active_sessions = sessions
                    run_argv = session_argv
                else:
                    container_name = new_container_name()
                    run_argv = self.isolation.wrap_command(
                        argv,
                        cwd=resolved_cwd.canonical_path,
                        project_root=session_root,
                        name=container_name,
                    )
                run_cwd = session_root.resolve()
        popen_kwargs: dict[str, object] = {
            "cwd": str(run_cwd),
            # Esta herramienta solo la usa el agente: nunca hereda credenciales.
            "env": scrubbed_subprocess_env(),
            "stdout": subprocess.PIPE,
            "stderr": subprocess.STDOUT,
            "text": True,
            "encoding": "utf-8",
            "errors": "replace",
            "shell": False,
        }
        if os.name == "posix":
            popen_kwargs["start_new_session"] = True
        elif os.name == "nt":
            popen_kwargs["creationflags"] = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
        proc = subprocess.Popen(run_argv, **popen_kwargs)  # type: ignore[arg-type]
        with self._lock:
            self._active[command_id] = (proc, effective_cancel)
        started = time.monotonic()
        status = "ok"
        output = ""
        try:
            while True:
                if effective_cancel.is_set():
                    status = "cancelled"
                    _kill_process_tree(proc)
                    break
                if timeout_seconds > 0 and time.monotonic() - started >= timeout_seconds:
                    status = "timed_out"
                    _kill_process_tree(proc)
                    break
                try:
                    output, _ = proc.communicate(timeout=0.1)
                    break
                except subprocess.TimeoutExpired:
                    continue
            if proc.poll() is None:
                try:
                    output, _ = proc.communicate(timeout=5)
                except subprocess.TimeoutExpired:
                    _kill_process_tree(proc)
                    output, _ = proc.communicate()
            elif not output:
                output, _ = proc.communicate()
        finally:
            with self._lock:
                self._active.pop(command_id, None)
        returncode = proc.returncode
        if effective_cancel.is_set():
            status = "cancelled"
        if status in {"cancelled", "timed_out"}:
            # Matar el cliente no detiene el contenedor: se descarta la sesion o
            # se retira el contenedor por nombre.
            if active_sessions is not None:
                active_sessions.reset(session_root)
            elif container_name:
                self.isolation.force_remove(container_name)
        if status == "ok" and returncode != 0:
            status = "failed"
        # Informe #25 3.1: la salida de un comando puede contener secretos y
        # alimenta resultados de accion y contexto del modelo. Se redacta
        # SIEMPRE, tambien en modos automaticos; la friccion de UI no decide la
        # redaccion (mismo error conceptual que 2.1, consecuencia distinta).
        safe_output = redact_sensitive_text(output or "", self.max_output_chars)
        return CommandExecutionResult(
            command_id=command_id,
            status=status,
            command=rendered_command,
            cwd=str(resolved_cwd.canonical_path),
            output=safe_output,
            returncode=returncode,
            preview=preview,
            artifacts={"duration_ms": int((time.monotonic() - started) * 1000)},
        )

    def cancel(self, command_id: str) -> bool:
        with self._lock:
            active = self._active.get(command_id)
        if active is None:
            return False
        proc, cancel_event = active
        cancel_event.set()
        if proc.poll() is None:
            _kill_process_tree(proc)
        return True

    def cancel_all(self) -> int:
        with self._lock:
            command_ids = tuple(self._active)
        return sum(1 for command_id in command_ids if self.cancel(command_id))

    def _authorize_previewed_command(
        self,
        argv: list[str],
        resolved_cwd: ResolvedFilesystemPath,
        *,
        approved: bool,
    ) -> tuple[bool, bool]:
        key = hashlib.sha256(repr((tuple(argv), str(resolved_cwd.requested_path))).encode("utf-8")).hexdigest()
        snapshot = (
            str(resolved_cwd.lexical_path),
            str(resolved_cwd.canonical_path),
            resolved_cwd.location.value,
            resolved_cwd.link_kind,
            str(resolved_cwd.link_path) if resolved_cwd.link_path is not None else "",
            resolved_cwd.link_identity,
        )
        now = time.monotonic()
        with self._lock:
            self._approval_snapshots = {
                item_key: value for item_key, value in self._approval_snapshots.items() if now - value[1] <= 600.0
            }
            if len(self._approval_snapshots) > 256:
                self._approval_snapshots = dict(
                    sorted(self._approval_snapshots.items(), key=lambda item: item[1][1])[-256:]
                )
            expected = self._approval_snapshots.get(key)
            if not approved:
                if expected is None:
                    self._approval_snapshots[key] = (snapshot, now)
                return False, False
            if expected is None or expected[0] != snapshot:
                self._approval_snapshots[key] = (snapshot, now)
                return False, True
            self._approval_snapshots.pop(key, None)
            return True, False


def _command_argv(command: str | list[str] | tuple[str, ...]) -> list[str]:
    if isinstance(command, str):
        return shlex.split(command, posix=os.name != "nt")
    return [str(part) for part in command if str(part)]
