from __future__ import annotations

import logging
import os
import subprocess
import sys
import tempfile
import threading
import time
from dataclasses import dataclass, field, replace
from pathlib import Path, PurePosixPath, PureWindowsPath
from typing import Any
from uuid import uuid4

from nexo import os_sandbox, shell_runner_helpers
from nexo.egress_policy import EgressGrant, authorize_component_egress, is_privacy_strict
from nexo.execution_isolation import (
    DETECTION_LOCK,
    SANDBOX_MEMORY_ENV,
    ExecutionIsolation,
    isolation_required,
    isolation_wanted,
    new_container_name,
    sandbox_host_on_approval,
    sandbox_limits,
)
from nexo.git_workflow import is_managed_worktree_path, validate_worktree_ref
from nexo.risk_policy import (
    GIT_READ_SUBCOMMANDS,
    GIT_STRICT_SUBCOMMANDS,
    GIT_WORKTREE_READ_SUBCOMMANDS,
    GIT_WORKTREE_WRITE_SUBCOMMANDS,
    GIT_WRITE_SUBCOMMANDS,
    NPM_READ_SUBCOMMANDS,
    PIP_READ_SUBCOMMANDS,
    ProjectRiskPolicy,
    RiskClass,
    RiskDecision,
)
from nexo.sandbox_session import SandboxSessionPool, session_pool

LOGGER = logging.getLogger(__name__)

FORBIDDEN_SEGMENTS = ("&&", "||", "&", ";", "|", ">", ">>", "<", "^", "%", "`", "$(", "${")
FORBIDDEN_COMMAND_WORDS = {
    "cmd",
    "cmd.exe",
    "curl",
    "curl.exe",
    "wget",
    "wget.exe",
    "invoke-webrequest",
    "invoke-restmethod",
    "invoke-expression",
    "iex",
    "iwr",
    "irm",
    "powershell",
    "powershell.exe",
    "pwsh",
    "pwsh.exe",
    "start-process",
    "remove-item",
    "rm",
    "del",
    "rmdir",
    "rd",
    "format-volume",
}
ALLOWED_EXECUTABLES = {"python", "py", "git", "ollama", "pip", "pip3", "npm", "make"}

# Perfiles de test que el runner puede AUTO-EJECUTAR sin confirmacion (clase
# TEST_EXECUTION): solo `python -m pytest|unittest`. Un comando de test libre
# (git/pip/npm/make/script arbitrario) NUNCA se auto-aprueba: conserva la clase
# de riesgo real calculada por prepare_command.
SAFE_TEST_MODULES: frozenset[str] = frozenset({"pytest", "unittest"})

# Marcadores de variables de entorno que NUNCA deben heredarse en ejecuciones
# automaticas (agent-origin): claves de API, tokens y secretos. Defensa en
# profundidad sobre el allowlist de _minimal_subprocess_env.
_SECRET_ENV_MARKERS: tuple[str, ...] = (
    "TOKEN",
    "SECRET",
    "KEY",
    "PASSWORD",
    "PASSWD",
    "CREDENTIAL",
    "API",
    "AUTH",
    "PRIVATE",
)

# Clases de riesgo que, ejecutadas por el agente, corren dentro del provider
# cuando el modo lo pide. READ_ONLY y git quedan en el host: git se endurece
# aparte y el contenedor no lo incluye.
_ISOLATED_RISK_CLASSES: frozenset[str] = frozenset(
    {RiskClass.TEST_EXECUTION.value, RiskClass.SHELL_BUILD_TOOL.value, RiskClass.SHELL_SAFE.value}
)

READ_ONLY_GIT_SUBCOMMANDS = GIT_READ_SUBCOMMANDS
READ_ONLY_OLLAMA_SUBCOMMANDS = frozenset({"list", "ps", "show"})

# Flags que MUTAN aunque el subcomando git esté clasificado READ_ONLY (auto-aprobado).
# La clasificación de riesgo mira solo argv[1]; estos flags se inspeccionan aparte:
#   - `git diff --output=RUTA` / `-o RUTA` escribe ficheros arbitrarios (incluso fuera
#     del repo) -> escape de sandbox auto-aprobado (bloqueo duro).
#   - `git branch -d/-D/-m/-M/-c/-C` borra/renombra ramas (destructivo) -> confirm_strict.
_GIT_BRANCH_MUTATING_FLAGS = frozenset(
    {"-d", "-D", "--delete", "-m", "-M", "--move", "-c", "-C", "--copy", "--edit-description"}
)

PIP_ALLOWED_SUBCOMMANDS: frozenset[str] = frozenset(
    {"install", "uninstall", "list", "show", "freeze", "check", "download"}
)
NPM_ALLOWED_SUBCOMMANDS: frozenset[str] = frozenset(
    {"install", "ci", "run", "test", "build", "list", "ls", "outdated", "start", "stop"}
)

# make honra overrides de variables en linea de comando (VAR=valor). Algunas son
# especiales y pueden redirigir la shell de las recetas o inyectar makefiles
# externos, evadiendo el mismo control que bloquea -f/-C. Se rechazan siempre.
MAKE_FORBIDDEN_VARIABLE_OVERRIDES: frozenset[str] = frozenset(
    {"shell", "makeshell", "makefiles", "makeflags", "gnumakeflags", "makefile"}
)


@dataclass(frozen=True)
class PendingAction:
    description: str
    argv: list[str]
    cwd: str
    requires_confirmation: bool = True
    origin: str = "user"
    risk_class: str = ""
    confirmation_policy: str = ""
    confirmation_token: str = ""
    log_output: bool = True
    env: dict[str, str] = field(default_factory=dict)
    origin_mode: str = ""

    def __post_init__(self) -> None:
        from nexo.execution_capabilities import current_capabilities

        cap = current_capabilities()
        if cap.read_only:
            object.__setattr__(self, "origin_mode", cap.mode or "PLAN")

    @property
    def command_text(self) -> str:
        return " ".join(self.argv)


def as_agent_origin(pending: PendingAction) -> PendingAction:
    """Atribuye al agente una accion preparada con la clasificacion de usuario.

    `prepare_command` clasifica con origen `user`, que es la lectura estricta
    (git/pip/npm/make/scripts conservan su clase real). Cambiar solo el origen no
    relaja nada; activa lo propio de lo que lanza el agente: entorno sin secretos
    y aislamiento. No pasar origin="agent" a classify_shell: lo rebajaria todo a
    SANDBOX auto-aprobado.
    """
    return replace(pending, origin="agent")


@dataclass(frozen=True)
class ShellExecutionResult:
    command_text: str
    stdout: str
    stderr: str
    returncode: int

    def render(self, max_chars: int) -> str:
        stdout = self.stdout.strip()
        stderr = self.stderr.strip()
        pieces = [
            f"Comando: {self.command_text}",
            f"Codigo de salida: {self.returncode}",
        ]
        if stdout:
            pieces.append(f"Salida:\n{stdout[:max_chars]}")
        if stderr:
            pieces.append(f"Errores:\n{stderr[:max_chars]}")
        return "\n\n".join(pieces)


class SafeShellRunner:
    def __init__(
        self,
        project_root: Path,
        timeout_seconds: int,
        *,
        isolation: ExecutionIsolation | None = None,
        risk_profile: str = "",
    ) -> None:
        self.project_root = project_root
        self.timeout_seconds = timeout_seconds
        # GAP-NEXO-005: el perfil de riesgo (p.ej. `untrusted_repo` via
        # NEXO_RISK_PROFILE o per-job) DEBE cargarse aqui; antes el runner cargaba
        # una politica profile-blind y el endurecimiento de untrusted_repo nunca
        # alcanzaba la ejecucion de tests/scripts/package-managers.
        self.risk_policy = ProjectRiskPolicy.load(project_root, risk_profile=risk_profile)
        # Estado honesto de aislamiento (GAP-NEXO-005): por defecto kind="none"
        # (no aisla FS/red/procesos a nivel SO). Un provider real lo sobreescribe.
        # Se detecta al primer uso (ver `isolation`), no al construir el runner.
        self._isolation: ExecutionIsolation | None = isolation
        self._isolation_resolving = False

    @property
    def isolation(self) -> ExecutionIsolation:
        """Tier de aislamiento, detectado la primera vez que alguien lo necesita.

        Sondear el tier puede arrancar WSL2 (`wsl.exe --exec`, hasta 25 s con la distro parada) y un repo
        de confianza con el modo por defecto nunca lo usa: detectarlo al crear cada motor bloqueaba el
        arranque del sidecar y el primer comando de cada conversacion nueva.
        """
        found = self._isolation
        if found is None:
            with DETECTION_LOCK:
                found = self._isolation
                if found is None:
                    detected = ExecutionIsolation.detect()
                    # Un setter puede haber inyectado un tier mientras se sondeaba: gana lo inyectado.
                    found = self._isolation if self._isolation is not None else detected
                    self._isolation = found
        return found

    @isolation.setter
    def isolation(self, value: ExecutionIsolation) -> None:
        self._isolation = value

    @property
    def isolation_if_known(self) -> ExecutionIsolation | None:
        """Tier ya inyectado o detectado; None si nadie lo ha necesitado (no fuerza la deteccion).

        Los servicios que heredan el aislamiento del runner reciben None y lo detectan al primer uso.
        """
        return self._isolation

    def resolve_isolation_in_background(self) -> None:
        """Detecta el tier en un hilo, sin bloquear a quien llama (el sidecar lo pide al crear cada motor).

        Con la deteccion perezosa nada espera al sondeo de WSL2 al arrancar ni en el primer comando, pero la
        primera vez que alguien lo necesite (Diagnostico, Cuenta, el doctor) se pagaria entero en el
        despachador del puente. Resolverlo aparte deja ese estado listo; quien lo pide antes de que termine
        espera a ese mismo sondeo en lugar de lanzar otro (DETECTION_LOCK). Es idempotente.
        """
        if self._isolation is not None or self._isolation_resolving:
            return
        self._isolation_resolving = True
        threading.Thread(target=self._resolve_isolation_quietly, name="nexo-isolation-probe", daemon=True).start()

    def _resolve_isolation_quietly(self) -> None:
        try:
            _ = self.isolation
        except Exception:  # noqa: BLE001 - best effort: el primer uso real vuelve a detectar
            LOGGER.debug("Fallo el sondeo de aislamiento en segundo plano", exc_info=True)

    def _risk_profile(self) -> str:
        return str(getattr(self.risk_policy, "risk_profile", "") or "")

    def _untrusted_without_isolation(self) -> bool:
        """Fail-closed: el repo exige aislamiento (untrusted o modo strict) y no hay tier real."""
        return isolation_required(self._risk_profile()) and not self.isolation.can_execute_untrusted

    def untrusted_without_real_isolation(self) -> bool:
        """Contrato publico del fail-closed (informe #25 2.1): True cuando el repo
        exige aislamiento (untrusted_repo o modo strict) y no hay tier real."""
        return self._untrusted_without_isolation()

    def isolation_status(self) -> dict[str, object]:
        """Estado honesto de aislamiento + perfil de confianza activo (para /doctor)."""
        status = dict(self.isolation.to_dict())
        status["risk_profile"] = getattr(self.risk_policy, "risk_profile", "") or "default"
        status["untrusted_without_real_isolation"] = self._untrusted_without_isolation()
        return status

    def prepare_command(self, command_text: str) -> PendingAction:
        raw = command_text.strip()
        if not raw:
            raise ValueError("Debes indicar un comando.")
        if any(segment in raw for segment in FORBIDDEN_SEGMENTS):
            raise ValueError("No se permiten operadores de shell, tuberias ni redirecciones.")
        self._reject_forbidden_command_words(raw)

        argv = _split_command(raw)
        if not argv:
            raise ValueError("No se pudo interpretar el comando.")

        executable = argv[0].lower()
        if executable != argv[0] or executable not in ALLOWED_EXECUTABLES:
            raise ValueError("Solo se permiten ejecutables: python, py, git, ollama, pip, pip3, npm, make.")
        if executable in {"python", "py"}:
            return self._prepare_python(argv)
        if executable == "git":
            return self._prepare_git(argv, raw)
        if executable == "ollama":
            return self._prepare_ollama(argv, raw)
        if executable in {"pip", "pip3"}:
            return self._prepare_pip(argv, raw)
        if executable == "npm":
            return self._prepare_npm(argv, raw)
        if executable == "make":
            return self._prepare_make(argv, raw)
        raise ValueError("Solo se permiten comandos seguros de python, git, ollama, pip, npm o make.")

    def execute(self, action: PendingAction, *, strict_approval_ref: str = "") -> ShellExecutionResult:
        from nexo.execution_capabilities import require_effects

        require_effects(origin_mode=action.origin_mode)
        # Borde del runner (defensa en profundidad, P3): una accion confirm_strict
        # de origen HTTP no se ejecuta por confiar en que el handler valido el
        # gate; debe llegar con la referencia de un grant per-accion YA redimido
        # (`strict_approval_ref`). Sin ella se bloquea aunque el argv sea valido.
        # Los flujos `user` (confirmacion en REPL) y `agent` (ApprovalGrant en el
        # runtime) tienen su propio gate aguas arriba y no pasan por aqui.
        self._assert_http_strict_approved(action, strict_approval_ref)
        cwd = self._validate_pending_action(action)
        self._release_sandbox_for_removed_worktree(action)
        # Defensa en profundidad: una accion presentada como auto-aprobada
        # (sin confirmacion) debe SEGUIR clasificando como auto-aprobable justo
        # antes de ejecutar. Cierra cualquier TOCTOU/relajacion previa.
        self._assert_auto_approval_still_valid(action)
        self._assert_subprocess_egress_allowed(action)
        env = self._resolve_subprocess_env(action)
        stdout, stderr, returncode = self._run_capture(action.argv, cwd, env, action=action)
        return ShellExecutionResult(
            command_text=" ".join(action.argv),
            stdout=stdout,
            stderr=stderr,
            returncode=returncode,
        )

    def _assert_subprocess_egress_allowed(self, action: PendingAction) -> None:
        if action is not None and self._should_use_isolation(action):
            iso = self.isolation_if_known
            if iso is not None and iso.can_execute_untrusted and iso.net_isolated:
                return
        argv = list(getattr(action, "argv", ()) or ())
        head = argv[0].lower() if argv else ""
        sub = argv[1].lower() if len(argv) > 1 else ""
        net_git = head == "git" and sub in {"fetch", "pull", "clone", "push", "ls-remote", "submodule"}
        net_pkg = head in {"pip", "pip3", "npm"} and sub in {"install", "download", "update", "publish", "ci"}
        if not (net_git or net_pkg or getattr(action, "risk_class", "") == "network_egress"):
            return
        grant = getattr(action, "egress_grant", None) or (
            None
            if is_privacy_strict()
            else EgressGrant(
                component="subprocesses",
                destination=head or "subprocess",
                purpose=action.description or "subprocess",
                data_categories=("tool_outputs",),
                expires_at=time.time() + 60.0,
            )
        )
        allowed, reason = authorize_component_egress(
            grant,
            privacy_strict=is_privacy_strict(),
            category="tool_outputs",
            channel="subprocesses",
            destination=head or "subprocess",
        )
        if not allowed:
            raise ValueError(f"Subproceso bloqueado por politica de egreso ({reason}).")

    def _release_sandbox_for_removed_worktree(self, action: PendingAction) -> None:
        """Retira la sesion de sandbox de un worktree antes de borrar su carpeta."""
        argv = action.argv
        if len(argv) == 4 and argv[:3] == ["git", "worktree", "remove"]:
            sessions = session_pool(self.isolation)
            if sessions is not None:
                sessions.close_root(Path(argv[3]))

    def _run_capture(
        self,
        argv: list[str],
        cwd: Path,
        env: dict[str, str] | None,
        *,
        action: PendingAction | None = None,
    ) -> tuple[str, str, int]:
        """Ejecuta el subproceso con timeout y, best-effort, mata el ARBOL de
        procesos al expirar (no solo el hijo directo). En POSIX se aisla en una
        sesion/grupo propio; en Windows se usa taskkill /T. Preserva el contrato:
        en timeout re-lanza subprocess.TimeoutExpired.
        """
        # dict[str, Any] (no dict[str, object]): con `object` el unpack `**popen_kwargs`
        # no casa con ningun overload de subprocess.Popen en mypy estricto (Linux/CI),
        # lo que antes exigia un `# type: ignore[call-overload]` que en Windows quedaba
        # como `unused-ignore`. Con Any el unpack es aceptado en TODAS las plataformas
        # sin ignore -> mypy verde cross-platform.
        run_argv = list(argv)
        run_cwd = cwd
        container_id_file: Path | None = None
        container_engine = ""
        active_sessions: SandboxSessionPool | None = None
        if action is not None and self._should_use_isolation(action):
            run_cwd = self.project_root.resolve()
            sessions = session_pool(self.isolation)
            session_argv = (
                sessions.exec_argv(self.project_root, argv, cwd=cwd, extra_env=action.env)
                if sessions is not None
                else None
            )
            if session_argv is not None:
                active_sessions = sessions
                run_argv = session_argv
            else:
                # Sin sesion (modo oneshot o sesion que no arranca): contenedor de un solo uso.
                if self.isolation.kind == "container":
                    container_id_file = Path(tempfile.gettempdir()) / f"nexo-container-{uuid4().hex}.cid"
                    container_engine = self.isolation.executable or self.isolation.provider
                run_argv = self.isolation.wrap_command(
                    argv,
                    cwd=cwd,
                    project_root=self.project_root,
                    extra_env=action.env,
                    cidfile=container_id_file,
                    name=new_container_name(),
                )
        popen_kwargs: dict[str, Any] = {
            "cwd": str(run_cwd),
            "env": env,
            "stdout": subprocess.PIPE,
            "stderr": subprocess.PIPE,
            "text": True,
            "encoding": "utf-8",
            "errors": "replace",
        }
        if os.name == "posix":
            # Nueva sesion -> grupo de proceso propio para poder matar el arbol.
            popen_kwargs["start_new_session"] = True
        proc = subprocess.Popen(run_argv, **popen_kwargs)
        # Job Object (solo Windows, solo lo que lanza el agente y corre en el host):
        # sin huerfanos y con tope de procesos. No aisla filesystem ni red.
        job = _confine_in_job(proc, action) if run_argv == argv else None
        try:
            stdout, stderr = proc.communicate(timeout=self.timeout_seconds)
        except subprocess.TimeoutExpired:
            if job is not None:
                job.terminate()
            if active_sessions is not None:
                # Matar el cliente `exec` no mata lo que corre dentro: se descarta la sesion.
                active_sessions.reset(self.project_root)
            if container_id_file is not None and container_engine:
                _kill_container(container_engine, container_id_file)
            _kill_process_tree(proc)
            try:
                proc.communicate(timeout=5)
            except Exception:
                LOGGER.debug("Fallo al esperar el proceso despues de detenerlo", exc_info=True)
                pass
            if container_id_file is not None:
                container_id_file.unlink(missing_ok=True)
            raise
        finally:
            if job is not None:
                job.close()
            if container_id_file is not None:
                container_id_file.unlink(missing_ok=True)
        return stdout, stderr, proc.returncode

    def _isolates_agent_runs(self) -> bool:
        """True si lo que lanza el agente debe correr dentro del provider real.

        Depende del modo (`NEXO_SANDBOX_MODE`): por defecto `untrusted_only`,
        solo un repo con perfil `untrusted_repo` se aisla; `auto` y `strict` aislan
        siempre que el tier sea real.
        """
        # El modo y el perfil primero: un repo de confianza con el modo por defecto no necesita sondear el tier.
        return isolation_wanted(self._risk_profile()) and self.isolation.can_execute_untrusted

    def _should_use_isolation(self, action: PendingAction) -> bool:
        if action.origin != "agent":
            return False
        if action.risk_class not in _ISOLATED_RISK_CLASSES:
            return False
        if self._runs_on_host_by_user_choice(action):
            return False
        return self._isolates_agent_runs()

    @staticmethod
    def _runs_on_host_by_user_choice(action: PendingAction) -> bool:
        """El usuario eligio ejecutar en su equipo lo que aprueba a mano (opt-in explicito).

        `requires_confirmation` solo llega a `execute` tras una aprobacion humana: lo
        auto-aprobado nunca lo cumple y sigue dentro del tier.
        """
        if not (action.requires_confirmation and sandbox_host_on_approval()):
            return False
        LOGGER.warning(
            "Ejecucion en el equipo por eleccion del usuario (NEXO_SANDBOX_HOST_ON_APPROVAL): %s", action.command_text
        )
        return True

    def _resolve_subprocess_env(self, action: PendingAction) -> dict[str, str] | None:
        # Las ejecuciones automaticas (agent-origin) NUNCA heredan el entorno
        # completo del proceso padre: los secretos (API keys, tokens) no deben
        # llegar al codigo del repositorio ni a sus tests. Siempre entorno
        # minimo saneado por allowlist. Los comandos confirmados por el usuario
        # conservan el comportamiento previo (heredan salvo env explicito).
        if action.origin == "agent":
            return _minimal_subprocess_env(action.env or {})
        if action.env:
            return _minimal_subprocess_env(action.env)
        return None

    @staticmethod
    def _assert_http_strict_approved(action: PendingAction, strict_approval_ref: str) -> None:
        if (
            str(action.confirmation_policy) == "confirm_strict"
            and str(action.origin) == "http"
            and not str(strict_approval_ref or "").strip()
        ):
            raise ValueError(
                "Accion confirm_strict de origen HTTP sin grant per-accion redimido: "
                "ejecucion bloqueada en el borde del runner (fail-closed)."
            )

    def _assert_auto_approval_still_valid(self, action: PendingAction) -> None:
        """Re-clasifica una accion auto-aprobada antes de ejecutarla (fail-closed).

        Si una accion llega con requires_confirmation=False pero su argv real
        clasificaria como riesgoso (git write, build tool, shell arbitrario...),
        se bloquea. Las observaciones estaticas y los perfiles de test
        reconocidos son auto-aprobables por diseno y se exceptuan.
        """
        if action.requires_confirmation:
            return
        if _is_static_observation_action(action, self.project_root):
            return
        if _is_recognized_test_profile(action.argv):
            if self._untrusted_without_isolation():
                raise ValueError(
                    "Perfil untrusted_repo sin aislamiento real: ejecucion automatica de tests bloqueada (fail-closed)."
                )
            return
        decision = self.risk_policy.classify_shell(
            raw_command=" ".join(action.argv),
            argv=list(action.argv),
            cwd=str(action.cwd or self.project_root),
            origin="user",
        )
        if decision.confirmation_policy != "auto_approve":
            raise ValueError(
                "Accion auto-aprobada reclasificada como riesgosa antes de ejecutar "
                f"({decision.risk_class.value}/{decision.confirmation_policy}): "
                "ejecucion bloqueada (fail-closed)."
            )

    def _validate_pending_action(self, action: PendingAction) -> Path:
        if not isinstance(action.argv, list) or not action.argv:
            raise ValueError("Accion pendiente invalida: argv vacio.")
        if not all(isinstance(item, str) and item for item in action.argv):
            raise ValueError("Accion pendiente invalida: argv debe contener strings no vacios.")
        cwd = _resolve_project_cwd(action.cwd, self.project_root)
        if _is_static_observation_action(action, self.project_root):
            return cwd

        executable = _normalized_executable(action.argv[0])
        is_current_python = _is_current_python_executable(action.argv[0])
        if _is_path_like_executable(action.argv[0]) and not is_current_python:
            raise ValueError("Accion pendiente invalida: ejecutable por ruta no permitido.")
        if (
            not is_current_python
            and executable not in ALLOWED_EXECUTABLES
            and executable not in {"python.exe", "py.exe"}
        ):
            raise ValueError("Accion pendiente invalida: ejecutable no permitido.")
        if is_current_python or executable in {"python", "python.exe", "py", "py.exe"}:
            self._validate_prepared_python(action, cwd)
        elif executable == "git":
            self._validate_prepared_git(action.argv)
        elif executable == "ollama":
            self._validate_prepared_ollama(action.argv)
        elif executable in {"pip", "pip3"}:
            self._validate_prepared_pip(action.argv)
        elif executable == "npm":
            self._validate_prepared_npm(action.argv)
        elif executable == "make":
            self._validate_prepared_make(action.argv)
        else:
            raise ValueError("Accion pendiente invalida: ejecutable no permitido.")
        return cwd

    def _validate_prepared_python(self, action: PendingAction, cwd: Path) -> None:
        argv = action.argv
        if len(argv) == 2 and argv[1] == "--version":
            return
        if action.origin == "agent" and len(argv) >= 3 and argv[1] == "-m" and argv[2] in {"pytest", "unittest"}:
            if cwd != self.project_root.resolve():
                raise ValueError("Accion pendiente invalida: cwd de tests fuera de la raiz del proyecto.")
            self._validate_python_path_arguments(argv[3:])
            return
        if len(argv) < 2:
            raise ValueError("Accion pendiente invalida: python requiere script del proyecto.")
        script = _resolve_project_path_argument(argv[1], self.project_root)
        if script.suffix.lower() != ".py" or not script.is_file():
            raise ValueError("Accion pendiente invalida: python solo puede ejecutar scripts .py del proyecto.")
        if cwd != script.parent.resolve():
            raise ValueError("Accion pendiente invalida: cwd no coincide con el directorio del script.")
        self._validate_python_path_arguments(argv[2:])

    def _validate_prepared_git(self, argv: list[str]) -> None:
        if len(argv) < 2:
            raise ValueError("Accion pendiente invalida: git requiere subcomando.")
        sub = argv[1].lower()
        if sub == "diff" and any(_is_no_index_flag(token) for token in argv[2:]):
            raise ValueError(
                "git diff --no-index no esta permitido: podria leer rutas fuera del workspace (bloqueo fail-closed)."
            )
        if sub == "worktree":
            self._validate_prepared_git_worktree(argv)
            return
        if sub not in GIT_READ_SUBCOMMANDS and sub not in GIT_WRITE_SUBCOMMANDS:
            raise ValueError("Accion pendiente invalida: subcomando git no permitido.")

    def _validate_prepared_git_worktree(self, argv: list[str]) -> None:
        if len(argv) < 3:
            raise ValueError("Accion pendiente invalida: git worktree requiere operacion.")
        op = argv[2].lower()
        if op == "list":
            if len(argv) not in {3, 4} or (len(argv) == 4 and argv[3] != "--porcelain"):
                raise ValueError("Accion pendiente invalida: git worktree list solo acepta --porcelain.")
            return
        if op == "add":
            if len(argv) != 7 or argv[3] != "-b":
                raise ValueError("Accion pendiente invalida: git worktree add debe usar la forma gestionada.")
            validate_worktree_ref(argv[4], field="branch")
            if not is_managed_worktree_path(self.project_root, argv[5]):
                raise ValueError("Accion pendiente invalida: worktree fuera del directorio gestionado.")
            validate_worktree_ref(argv[6], field="base_ref")
            return
        if op == "remove":
            if len(argv) != 4:
                raise ValueError("Accion pendiente invalida: git worktree remove no acepta flags.")
            if not is_managed_worktree_path(self.project_root, argv[3]):
                raise ValueError("Accion pendiente invalida: worktree fuera del directorio gestionado.")
            return
        raise ValueError("Accion pendiente invalida: operacion git worktree no permitida.")

    @staticmethod
    def _validate_prepared_ollama(argv: list[str]) -> None:
        if len(argv) < 2 or argv[1] not in READ_ONLY_OLLAMA_SUBCOMMANDS:
            raise ValueError("Accion pendiente invalida: subcomando ollama no permitido.")

    @staticmethod
    def _validate_prepared_pip(argv: list[str]) -> None:
        if len(argv) < 2 or argv[1].lower() not in PIP_ALLOWED_SUBCOMMANDS or _argv_contains_network_source(argv):
            raise ValueError("Accion pendiente invalida: comando pip no permitido.")

    @staticmethod
    def _validate_prepared_npm(argv: list[str]) -> None:
        if len(argv) < 2 or argv[1].lower() not in NPM_ALLOWED_SUBCOMMANDS or _argv_contains_network_source(argv):
            raise ValueError("Accion pendiente invalida: comando npm no permitido.")

    def _validate_prepared_make(self, argv: list[str]) -> None:
        self._prepare_make(argv, " ".join(argv))

    def prepare_internal_test_action(self, *, paths: list[str] | None = None) -> PendingAction | None:
        selected: list[str] = []
        if paths is not None:
            if not isinstance(paths, list) or not 1 <= len(paths) <= 20:
                raise ValueError("paths debe contener de 1 a 20 archivos de tests")
            root = self.project_root.resolve()
            for raw in paths:
                if not isinstance(raw, str) or not raw or len(raw) > 2000 or raw.startswith("-"):
                    raise ValueError("Ruta de test invalida")
                path = PurePosixPath(raw.replace("\\", "/"))
                if path.is_absolute() or PureWindowsPath(raw).drive or ".." in path.parts:
                    raise ValueError("El test debe pertenecer al proyecto")
                target = (root / str(path)).resolve()
                relative = target.relative_to(root).as_posix()
                if relative.startswith("-") or not target.is_file():
                    raise ValueError("El archivo de test no existe")
                if relative not in selected:
                    selected.append(relative)
        tests_dir = self.project_root / "tests"
        if tests_dir.is_dir() or selected:
            from nexo.test_runner import TestFrameworkDetector

            detected = TestFrameworkDetector().detect(self.project_root)
            command = list(detected.default_command)
            if selected:
                if not any("{target}" in item for item in detected.focused_command_template):
                    raise ValueError("No se detecto un runner para seleccionar tests")
                command = []
                for item in detected.focused_command_template:
                    if "{target}" in item:
                        command.extend(item.replace("{target}", path) for path in selected)
                    else:
                        command.append(item)
            if not command:
                command = [sys.executable, "-m", "pytest", "-q"]
            if _is_recognized_test_profile(command):
                # Perfil de test reconocido: misma clasificacion (TEST_EXECUTION)
                # y mismo aislamiento que `run_tests`; sin esto la suite interna
                # caia en SANDBOX y nunca entraba al contenedor.
                return replace(
                    self._prepare_safe_test_profile(command),
                    description="Ejecutar suite automatica de tests post-patch",
                )
            decision = self.risk_policy.classify_shell(
                raw_command=" ".join(command),
                argv=command,
                cwd=str(self.project_root),
                origin="agent",
            )
            return PendingAction(
                description="Ejecutar suite automatica de tests post-patch",
                argv=command,
                cwd=str(self.project_root),
                requires_confirmation=decision.requires_confirmation,
                origin="agent",
                risk_class=decision.risk_class.value,
                confirmation_policy=decision.confirmation_policy,
                confirmation_token=decision.confirmation_token,
            )
        return None

    def prepare_test_command(self, command_text: str) -> PendingAction:
        """Prepara un comando de tests SIN relajar nunca la decision de riesgo.

        - Si el comando es un perfil de test reconocido (`python -m pytest|
          unittest [targets/flags]`) se ejecuta como TEST_EXECUTION
          auto-aprobado con entorno saneado.
        - En cualquier otro caso (git, pip, npm, make, scripts arbitrarios) se
          conserva EXACTAMENTE la clasificacion de prepare_command: requiere
          confirmacion/grant. Un comando libre nunca se auto-aprueba como test.
        """
        raw = command_text.strip()
        if not raw:
            raise ValueError("Debes indicar un comando de tests.")
        # Mismas verjas lexicas que prepare_command (el perfil de test puede no
        # pasar por prepare_command, asi que las aplicamos aqui explicitamente).
        if any(segment in raw for segment in FORBIDDEN_SEGMENTS):
            raise ValueError("No se permiten operadores de shell, tuberias ni redirecciones.")
        self._reject_forbidden_command_words(raw)
        argv = _split_command(raw)
        if not argv:
            raise ValueError("No se pudo interpretar el comando de tests.")
        if _is_recognized_test_profile(argv):
            return self._prepare_safe_test_profile(argv)
        # No es un perfil seguro: clasifica con la politica completa y preserva
        # la decision real (la mas estricta entre "declarado test" y argv real
        # es siempre la real, porque NO degradamos).
        pending = self.prepare_command(raw)
        return PendingAction(
            description=f"Ejecutar comando de tests (sin perfil seguro): {pending.command_text}",
            argv=pending.argv,
            cwd=pending.cwd,
            requires_confirmation=pending.requires_confirmation,
            origin="agent",
            risk_class=pending.risk_class,
            confirmation_policy=pending.confirmation_policy,
            confirmation_token=pending.confirmation_token,
            env=pending.env,
        )

    def _prepare_safe_test_profile(self, argv: list[str]) -> PendingAction:
        module = argv[2]
        targets = argv[3:]
        # Los argumentos restantes deben ser flags o rutas dentro del proyecto.
        self._validate_python_path_arguments(targets)
        decision = self.risk_policy.decision_for_class(RiskClass.TEST_EXECUTION)
        detail = f"{module} {' '.join(targets)}".strip()
        requires_confirmation = decision.requires_confirmation
        confirmation_policy = decision.confirmation_policy
        confirmation_token = decision.confirmation_token
        if self._untrusted_without_isolation():
            # Sin aislamiento real, correr tests de un repo no confiable = ejecutar
            # codigo arbitrario: nunca auto-aprobar (defensa en profundidad, GAP-NEXO-005).
            requires_confirmation = True
            if confirmation_policy == "auto_approve":
                confirmation_policy = "confirm"
        elif getattr(self.risk_policy, "risk_profile", "") == "untrusted_repo" and self.isolation.can_execute_untrusted:
            # Con aislamiento real verificado, el perfil untrusted_repo puede
            # ejecutar SOLO perfiles de test reconocidos dentro del provider.
            requires_confirmation = False
            confirmation_policy = "auto_approve"
            confirmation_token = ""
        # Normaliza al interprete actual cuando corre en host. Si la accion se va a
        # aislar, conserva `python` para que exista dentro del contenedor.
        exe = argv[0]
        if _is_current_python_executable(exe) or _normalized_executable(exe) in {
            "python",
            "python.exe",
            "py",
            "py.exe",
        }:
            on_host = requires_confirmation and sandbox_host_on_approval()
            exe = "python" if self._isolates_agent_runs() and not on_host else sys.executable
        safe_argv = [exe, "-m", module, *targets]
        return PendingAction(
            description=f"Ejecutar perfil de tests reconocido: {detail}",
            argv=safe_argv,
            cwd=str(self.project_root),
            requires_confirmation=requires_confirmation,
            origin="agent",
            risk_class=decision.risk_class.value,
            confirmation_policy=confirmation_policy,
            confirmation_token=confirmation_token,
        )

    # ------------------------------------------------------------------ #
    # Python                                                               #
    # ------------------------------------------------------------------ #

    def _prepare_python(self, argv: list[str]) -> PendingAction:
        if len(argv) == 2 and argv[1] == "--version":
            decision = self.risk_policy.classify_shell(
                raw_command=" ".join(argv),
                argv=argv,
                cwd=str(self.project_root),
                origin="user",
            )
            return PendingAction(
                description="Consultar version de Python",
                argv=argv,
                cwd=str(self.project_root),
                requires_confirmation=decision.requires_confirmation,
                risk_class=decision.risk_class.value,
                confirmation_policy=decision.confirmation_policy,
                confirmation_token=decision.confirmation_token,
            )

        if len(argv) < 2:
            raise ValueError("Para python solo se permite '--version' o ejecutar un script del proyecto.")

        script = _resolve_project_path_argument(argv[1], self.project_root)

        if script.suffix.lower() != ".py":
            raise ValueError("Solo se permite ejecutar scripts .py del proyecto.")
        if not script.is_file():
            raise FileNotFoundError(f"No existe el script: {script}")

        safe_argv = [argv[0], str(script), *argv[2:]]
        self._validate_python_path_arguments(safe_argv[2:])
        decision = self.risk_policy.classify_shell(
            raw_command=" ".join(argv),
            argv=safe_argv,
            cwd=str(script.parent),
            origin="user",
        )
        return PendingAction(
            description=f"Ejecutar script Python: {script.name}",
            argv=safe_argv,
            cwd=str(script.parent),
            requires_confirmation=decision.requires_confirmation,
            risk_class=decision.risk_class.value,
            confirmation_policy=decision.confirmation_policy,
            confirmation_token=decision.confirmation_token,
        )

    def _reject_forbidden_command_words(self, raw: str) -> None:
        for token in _split_command(raw):
            normalized = token.strip().strip('"').strip("'").lower()
            if not normalized:
                continue
            basename = normalized.replace("\\", "/").rsplit("/", 1)[-1]
            if normalized in FORBIDDEN_COMMAND_WORDS or basename in FORBIDDEN_COMMAND_WORDS:
                raise ValueError("Comando bloqueado por politica de seguridad local.")
            if normalized.endswith((".ps1", ".bat", ".cmd")):
                raise ValueError("No se permite ejecutar scripts PowerShell, batch o cmd desde shell_runner.")
            if basename.endswith((".ps1", ".bat", ".cmd")):
                raise ValueError("No se permite ejecutar scripts PowerShell, batch o cmd desde shell_runner.")
            if normalized in {"ni", "rm", "rmdir", "del", "erase", "iex", "iwr", "irm"} or basename in {
                "ni",
                "rm",
                "rmdir",
                "del",
                "erase",
                "iex",
                "iwr",
                "irm",
            }:
                raise ValueError("Alias PowerShell sospechoso bloqueado por politica local.")

    def _validate_python_path_arguments(self, args: list[str]) -> None:
        expect_option_value = False
        for raw_arg in args:
            value = raw_arg.strip().strip('"').strip("'")
            if not value:
                continue
            if value == "--":
                expect_option_value = False
                continue
            if value.startswith("-"):
                expect_option_value = False
                if "=" in value:
                    option_value = value.split("=", 1)[1].strip().strip('"').strip("'")
                    if option_value:
                        self._validate_python_path_argument_value(option_value)
                    continue
                expect_option_value = True
                continue
            self._validate_python_path_argument_value(value)
            if expect_option_value:
                expect_option_value = False

    def _validate_python_path_argument_value(self, value: str) -> None:
        if "://" in value:
            raise ValueError("No se permiten URLs como argumento de scripts locales.")
        if not _looks_like_path_argument(value):
            return
        _resolve_project_path_argument(value, self.project_root)

    # ------------------------------------------------------------------ #
    # Git                                                                  #
    # ------------------------------------------------------------------ #

    def _prepare_git(self, argv: list[str], raw_command: str) -> PendingAction:
        if len(argv) < 2:
            raise ValueError("El comando git requiere un subcomando.")
        sub = argv[1].lower()
        if sub == "worktree":
            return self._prepare_git_worktree(argv, raw_command)
        if sub in GIT_READ_SUBCOMMANDS:
            return self._prepare_git_read(argv, raw_command)
        if sub in GIT_WRITE_SUBCOMMANDS:
            return self._prepare_git_write(argv, sub, raw_command)
        raise ValueError(
            "Subcomando git no permitido. "
            "Lectura: " + ", ".join(sorted(GIT_READ_SUBCOMMANDS)) + ". "
            "Escritura: " + ", ".join(sorted(GIT_WRITE_SUBCOMMANDS)) + "."
        )

    def _prepare_git_worktree(self, argv: list[str], raw_command: str) -> PendingAction:
        if len(argv) < 3:
            raise ValueError("git worktree requiere operacion.")
        op = argv[2].lower()
        if op in GIT_WORKTREE_READ_SUBCOMMANDS:
            self._validate_prepared_git_worktree(argv)
            decision = self.risk_policy.classify_shell(
                raw_command=raw_command,
                argv=argv,
                cwd=str(self.project_root),
                origin="user",
            )
            return PendingAction(
                description=f"Ejecutar git worktree de solo lectura: {' '.join(argv[2:])}",
                argv=argv,
                cwd=str(self.project_root),
                requires_confirmation=decision.requires_confirmation,
                risk_class=decision.risk_class.value,
                confirmation_policy=decision.confirmation_policy,
                confirmation_token=decision.confirmation_token,
            )
        if op in GIT_WORKTREE_WRITE_SUBCOMMANDS:
            self._validate_prepared_git_worktree(argv)
            return PendingAction(
                description=f"Ejecutar git worktree gestionado: {' '.join(argv[2:])}",
                argv=argv,
                cwd=str(self.project_root),
                requires_confirmation=True,
                risk_class=RiskClass.SHELL_GIT_WRITE.value,
                confirmation_policy="confirm_strict",
                confirmation_token="git worktree",
            )
        raise ValueError("Solo se permiten git worktree list, add gestionado y remove gestionado.")

    def _prepare_git_read(self, argv: list[str], raw_command: str) -> PendingAction:
        sub = argv[1].lower()
        if sub == "diff" and any(_is_no_index_flag(token) for token in argv[2:]):
            raise ValueError(
                "git diff --no-index no esta permitido: podria leer rutas fuera del workspace (bloqueo fail-closed)."
            )
        # git <read> --output=RUTA / -o RUTA escribe ficheros arbitrarios: bloqueo duro.
        for token in argv[2:]:
            low = token.lower()
            if low in {"-o", "--output"} or low.startswith("--output="):
                raise ValueError(
                    "git con redirección a fichero (--output/-o) no está permitido: "
                    "escribiría ficheros arbitrarios fuera del control del patcher."
                )
        # git branch con flags mutadores es destructivo: exige token estricto en vez
        # de auto-aprobarse como lectura.
        if sub == "branch" and any(token.lower() in _GIT_BRANCH_MUTATING_FLAGS for token in argv[2:]):
            return PendingAction(
                description=f"Ejecutar comando git branch mutador: {' '.join(argv[1:])}",
                argv=argv,
                cwd=str(self.project_root),
                requires_confirmation=True,
                risk_class=RiskClass.SHELL_GIT_WRITE.value,
                confirmation_policy="confirm_strict",
                confirmation_token="git branch",
            )
        decision = self.risk_policy.classify_shell(
            raw_command=raw_command,
            argv=argv,
            cwd=str(self.project_root),
            origin="user",
        )
        return PendingAction(
            description=f"Ejecutar comando git de solo lectura: {' '.join(argv[1:])}",
            argv=argv,
            cwd=str(self.project_root),
            requires_confirmation=decision.requires_confirmation,
            risk_class=decision.risk_class.value,
            confirmation_policy=decision.confirmation_policy,
            confirmation_token=decision.confirmation_token,
        )

    def _prepare_git_write(self, argv: list[str], sub: str, raw_command: str) -> PendingAction:
        if sub in GIT_STRICT_SUBCOMMANDS:
            decision = RiskDecision(
                risk_class=RiskClass.SHELL_GIT_WRITE,
                confirmation_policy="confirm_strict",
                confirmation_token=f"git {sub}",
            )
        else:
            decision = self.risk_policy.decision_for_class(RiskClass.SHELL_GIT_WRITE)
        return PendingAction(
            description=f"Ejecutar comando git de escritura: {' '.join(argv[1:])}",
            argv=argv,
            cwd=str(self.project_root),
            requires_confirmation=decision.requires_confirmation,
            risk_class=decision.risk_class.value,
            confirmation_policy=decision.confirmation_policy,
            confirmation_token=decision.confirmation_token,
        )

    # ------------------------------------------------------------------ #
    # Ollama                                                               #
    # ------------------------------------------------------------------ #

    def _prepare_ollama(self, argv: list[str], raw_command: str) -> PendingAction:
        if len(argv) < 2 or argv[1] not in READ_ONLY_OLLAMA_SUBCOMMANDS:
            raise ValueError("Solo se permiten subcomandos de ollama de solo lectura: list, ps, show.")
        decision = self.risk_policy.classify_shell(
            raw_command=raw_command,
            argv=argv,
            cwd=str(self.project_root),
            origin="user",
        )
        return PendingAction(
            description=f"Ejecutar comando ollama de solo lectura: {' '.join(argv[1:])}",
            argv=argv,
            cwd=str(self.project_root),
            requires_confirmation=decision.requires_confirmation,
            risk_class=decision.risk_class.value,
            confirmation_policy=decision.confirmation_policy,
            confirmation_token=decision.confirmation_token,
        )

    # ------------------------------------------------------------------ #
    # Pip                                                                  #
    # ------------------------------------------------------------------ #

    def _prepare_pip(self, argv: list[str], raw_command: str) -> PendingAction:
        if len(argv) < 2 or argv[1].lower() not in PIP_ALLOWED_SUBCOMMANDS:
            allowed = ", ".join(sorted(PIP_ALLOWED_SUBCOMMANDS))
            raise ValueError(f"Subcomando pip no permitido. Permitidos: {allowed}.")
        if _argv_contains_network_source(argv):
            raise ValueError("No se permiten fuentes de red en pip desde el runner local.")
        sub = argv[1].lower()
        if sub in {"install", "uninstall", "download"}:
            decision = RiskDecision(
                risk_class=RiskClass.SHELL_BUILD_TOOL,
                confirmation_policy="confirm_strict",
                confirmation_token=f"pip {sub}",
            )
        elif sub in PIP_READ_SUBCOMMANDS:
            decision = self.risk_policy.decision_for_class(RiskClass.READ_ONLY)
        else:
            decision = self.risk_policy.decision_for_class(RiskClass.SHELL_BUILD_TOOL)
        return PendingAction(
            description=f"Ejecutar pip {sub}: {' '.join(argv[2:])}" if argv[2:] else f"Ejecutar pip {sub}",
            argv=argv,
            cwd=str(self.project_root),
            requires_confirmation=decision.requires_confirmation,
            risk_class=decision.risk_class.value,
            confirmation_policy=decision.confirmation_policy,
            confirmation_token=decision.confirmation_token,
        )

    # ------------------------------------------------------------------ #
    # npm                                                                  #
    # ------------------------------------------------------------------ #

    def _prepare_npm(self, argv: list[str], raw_command: str) -> PendingAction:
        if len(argv) < 2 or argv[1].lower() not in NPM_ALLOWED_SUBCOMMANDS:
            allowed = ", ".join(sorted(NPM_ALLOWED_SUBCOMMANDS))
            raise ValueError(f"Subcomando npm no permitido. Permitidos: {allowed}.")
        if _argv_contains_network_source(argv):
            raise ValueError("No se permiten fuentes de red en npm desde el runner local.")
        sub = argv[1].lower()
        if sub in {"install", "ci"}:
            decision = RiskDecision(
                risk_class=RiskClass.SHELL_BUILD_TOOL,
                confirmation_policy="confirm_strict",
                confirmation_token=f"npm {sub}",
            )
        elif sub in NPM_READ_SUBCOMMANDS:
            decision = self.risk_policy.decision_for_class(RiskClass.READ_ONLY)
        else:
            # run/test/build/start/stop ejecutan scripts arbitrarios del package.json
            # (que el agente pudo escribir via patch) -> confirm_strict, no confirm.
            decision = RiskDecision(
                risk_class=RiskClass.SHELL_BUILD_TOOL,
                confirmation_policy="confirm_strict",
                confirmation_token=f"npm {sub}",
            )
        return PendingAction(
            description=f"Ejecutar npm {sub}",
            argv=argv,
            cwd=str(self.project_root),
            requires_confirmation=decision.requires_confirmation,
            risk_class=decision.risk_class.value,
            confirmation_policy=decision.confirmation_policy,
            confirmation_token=decision.confirmation_token,
        )

    # ------------------------------------------------------------------ #
    # make                                                                 #
    # ------------------------------------------------------------------ #

    def _prepare_make(self, argv: list[str], raw_command: str) -> PendingAction:
        makefile = self.project_root / "Makefile"
        if not makefile.exists():
            raise FileNotFoundError("No existe un Makefile en la raiz del proyecto.")
        target = "default"
        for arg in argv[1:]:
            normalized = arg.strip().lower()
            if (
                normalized in {"-f", "--file", "--makefile", "-c", "--directory"}
                or normalized.startswith(("-f", "-c"))
                or normalized.startswith(("--file=", "--makefile=", "--directory="))
            ):
                raise ValueError("make no puede cambiar de directorio ni usar Makefiles externos.")
            if normalized.startswith("-"):
                raise ValueError("No se permiten flags de make desde el runner local.")
            if _looks_like_path_argument(arg):
                raise ValueError("Los targets de make no pueden ser rutas.")
            if "=" in arg:
                variable = arg.split("=", 1)[0].strip().lower()
                if variable in MAKE_FORBIDDEN_VARIABLE_OVERRIDES:
                    raise ValueError("make no puede sobrescribir SHELL, MAKEFILES ni variables de control de make.")
                # Es un override de variable (VAR=valor) benigno; no es el target.
                continue
            if target == "default":
                target = arg
        # make <target> ejecuta recetas arbitrarias del Makefile (que el agente pudo
        # escribir via patch) -> confirm_strict, no confirm.
        decision = RiskDecision(
            risk_class=RiskClass.SHELL_BUILD_TOOL,
            confirmation_policy="confirm_strict",
            confirmation_token="make",
        )
        return PendingAction(
            description=f"Ejecutar make {target}",
            argv=argv,
            cwd=str(self.project_root),
            requires_confirmation=decision.requires_confirmation,
            risk_class=decision.risk_class.value,
            confirmation_policy=decision.confirmation_policy,
            confirmation_token=decision.confirmation_token,
        )


def _looks_like_path_argument(value: str) -> bool:
    return shell_runner_helpers.looks_like_path_argument(value)


def _resolve_project_cwd(value: str, project_root: Path) -> Path:
    return shell_runner_helpers.resolve_project_cwd(value, project_root)


def _normalized_executable(value: str) -> str:
    return shell_runner_helpers.normalized_executable(value)


def _is_path_like_executable(value: str) -> bool:
    return shell_runner_helpers.is_path_like_executable(value)


def _is_current_python_executable(value: str) -> bool:
    return shell_runner_helpers.is_current_python_executable(value)


def _is_recognized_test_profile(argv: list[str]) -> bool:
    """True solo para `python -m pytest|unittest [args]` (incluye sys.executable).

    Reconoce la FORMA del invocador de tests; la validacion de los argumentos
    (rutas dentro del proyecto) la hace _prepare_safe_test_profile. Un comando
    que no encaje aqui conserva su clasificacion de riesgo real.
    """
    return shell_runner_helpers.is_recognized_test_profile(argv, SAFE_TEST_MODULES)


def _is_secret_env_key(key: str) -> bool:
    return shell_runner_helpers.is_secret_env_key(key, _SECRET_ENV_MARKERS)


def _kill_process_tree(proc: subprocess.Popen) -> None:
    """Mata el proceso y, best-effort, todos sus descendientes.

    POSIX: SIGKILL al grupo de proceso (requiere start_new_session=True).
    Windows: taskkill /F /T que aniquila el arbol. Fallback: proc.kill().
    """
    pid = proc.pid
    # sys.platform (no os.name) permite a mypy estrechar la rama por plataforma:
    # en Windows ignora el bloque POSIX (os.killpg/SIGKILL no existen ahi) y en
    # POSIX ignora el bloque Windows. Equivalente en runtime a os.name para win/linux/mac.
    if sys.platform != "win32":  # pragma: no cover - platform branch (dead en Windows)
        try:
            import signal

            os.killpg(os.getpgid(pid), signal.SIGKILL)
            return
        except (ProcessLookupError, PermissionError, OSError):
            pass
    elif sys.platform == "win32":  # pragma: no cover - platform branch (dead en POSIX)
        try:
            subprocess.run(
                ["taskkill", "/F", "/T", "/PID", str(pid)],
                capture_output=True,
                timeout=10,
                check=False,
            )
            return
        except Exception:
            LOGGER.debug("No se pudo terminar el grupo de procesos; se intenta kill", exc_info=True)
            pass
    try:
        proc.kill()
    except Exception as exc:
        # Solo el tipo en WARNING: el texto de la excepcion podria arrastrar contenido.
        LOGGER.warning("No se pudo terminar el proceso (%s)", type(exc).__name__)
        LOGGER.debug("Detalle del fallo al terminar el proceso", exc_info=True)


def _is_static_observation_action(action: PendingAction, project_root: Path) -> bool:
    executable = _normalized_executable(action.argv[0])
    if executable not in {"powershell", "powershell.exe"}:
        return False
    if str(action.risk_class or "") not in {"SCREEN_CAPTURE", "CLIPBOARD_READ", "WINDOW_READ"}:
        return False
    try:
        from nexo.local_observer import (
            _CLIPBOARD_SCRIPT,
            _SCREENSHOT_SCRIPT,
            _SCREENSHOT_TARGET_ENV,
            _WINDOW_TITLE_SCRIPT,
        )
    except Exception:
        return False
    if action.risk_class == "SCREEN_CAPTURE":
        env_target = str(action.env.get(_SCREENSHOT_TARGET_ENV, ""))
        try:
            target_path = _resolve_project_path_argument(env_target, project_root)
        except ValueError:
            return False
        return (
            action.argv == ["powershell", "-NoProfile", "-NonInteractive", "-Command", _SCREENSHOT_SCRIPT]
            and set(action.env) == {_SCREENSHOT_TARGET_ENV}
            and target_path.suffix.lower() == ".png"
        )
    if action.env:
        return False
    if action.risk_class == "CLIPBOARD_READ":
        return action.argv == ["powershell", "-NoProfile", "-Command", _CLIPBOARD_SCRIPT]
    if action.risk_class == "WINDOW_READ":
        return action.argv == ["powershell", "-NoProfile", "-Command", _WINDOW_TITLE_SCRIPT]
    return False


def _split_command(raw: str) -> list[str]:
    return shell_runner_helpers.split_command(raw)


def _is_no_index_flag(value: str) -> bool:
    normalized = value.strip().strip('"').strip("'").lower()
    return normalized == "--no-index" or normalized.startswith("--no-index=")


def _resolve_project_path_argument(value: str, project_root: Path) -> Path:
    return shell_runner_helpers.resolve_project_path_argument(value, project_root)


def _argv_contains_network_source(argv: list[str]) -> bool:
    return shell_runner_helpers.argv_contains_network_source(argv)


def _minimal_subprocess_env(extra: dict[str, str]) -> dict[str, str]:
    return shell_runner_helpers.minimal_subprocess_env(extra, _SECRET_ENV_MARKERS)


def scrubbed_subprocess_env(extra: dict[str, str] | None = None) -> dict[str, str]:
    """Entorno para herramientas del agente: el del usuario menos los secretos."""
    return shell_runner_helpers.scrubbed_subprocess_env(extra or {}, _SECRET_ENV_MARKERS)


def _confine_in_job(proc: Any, action: PendingAction | None) -> os_sandbox.JobObject | None:
    """Mete el proceso del agente en un Job Object de Windows; None si no aplica."""
    pid = getattr(proc, "pid", None)
    if sys.platform != "win32" or action is None or action.origin != "agent" or not isinstance(pid, int):
        return None
    # La memoria solo se acota si el usuario la fijo: un tope por defecto romperia suites pesadas.
    memory = os_sandbox.parse_memory_bytes(os.environ.get(SANDBOX_MEMORY_ENV, ""))
    return os_sandbox.confine_process(pid, max_processes=int(sandbox_limits()["pids_limit"]), memory_bytes=memory)


def _kill_container(engine: str, cidfile: Path) -> None:
    try:
        cid = cidfile.read_text(encoding="utf-8", errors="replace").strip()
    except OSError:
        cid = ""
    if not cid:
        return
    try:
        subprocess.run([engine, "rm", "-f", cid], capture_output=True, timeout=10, check=False)
    except Exception:
        LOGGER.debug("No se pudo retirar el contenedor durante cleanup", exc_info=True)
        pass
