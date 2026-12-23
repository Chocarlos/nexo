"""Un turno sin interaccion (``nexo exec``, bloque 4): objetivo -> motor real -> resultado.

``run_headless_turn`` crea una conversacion nueva sobre el workspace (proyecto abierto,
modo, esfuerzo y permisos fijados en su ``ConversationScope``), ejecuta UN turno con el
mismo ``ChatbotEngine`` que usan la CLI y el Desktop, y devuelve un ``HeadlessTurnResult``:
respuesta, herramientas ejecutadas, diff real del workspace, validacion, aprobaciones
pendientes y uso. No hay aprobaciones interactivas: lo que las requiere termina el turno
con ``needs_approval`` y lo pendiente en el resultado.

Estados y codigos de salida (los usa ``nexo.cli_exec``):

- ``completed`` (0): el turno termino.
- ``failed`` / ``timeout`` (1): el turno fallo, quedo bloqueado o excedio el tiempo.
- ``needs_approval`` (2): hace falta que el usuario apruebe algo (herramienta, patch, accion)
  o la guarda de contaminacion web detuvo un comando.
- ``error`` (3): uso o entorno (flags invalidos, workspace inexistente, sin modelo...).

El diff sale de ``workspace_diff`` (foto antes/despues), no del ``RepoPatcher``: las
ediciones del bucle de tools no dejan registro de parche.
"""

from __future__ import annotations

import threading
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from time import perf_counter
from typing import Any
from uuid import uuid4

from nexo.cancellation import OperationCancelled, cancellation_scope
from nexo.contracts import ProgressUpdate, ReasoningEffort
from nexo.conversation_scope import (
    NETWORK_ACCESS_LEVELS,
    ConversationScope,
    ConversationScopeStore,
    PermissionMode,
)
from nexo.egress_policy import assess_egress_posture
from nexo.execution_isolation import ExecutionIsolation, known_isolation
from nexo.modes import DEFAULT_MODE, available_modes, is_valid_mode
from nexo.redaction import redact_known_secrets
from nexo.tool_observation_hints import HINT_EVENT, HINT_KINDS
from nexo.workspace_diff import WorkspaceDiff, WorkspaceSnapshot

SCHEMA = "nexo.exec/1"
EXIT_COMPLETED = 0
EXIT_FAILED = 1
EXIT_NEEDS_APPROVAL = 2
EXIT_USAGE = 3

DEFAULT_EFFORT = "medium"
DEFAULT_PERMISSION = "ask"
DEFAULT_NETWORK_ACCESS = "off"
DEFAULT_TIMEOUT_SECONDS = 600.0
PERMISSIONS = tuple(mode.value for mode in PermissionMode)
EFFORTS = tuple(effort.value for effort in ReasoningEffort)
MODES = tuple(available_modes())

_CANCEL_GRACE_SECONDS = 20.0
_MAX_TOOLS = 200
_MAX_RESPONSE_CHARS = 40_000
_TEST_TOOLS = frozenset({"run_tests", "run_relevant_tests", "run_full_test_suite"})
_WEB_TAINT_ERROR = "NativeToolWebTaintBlocked"
_APPROVAL_ERROR = "NativeToolApprovalRequired"

EngineFactory = Callable[[ConversationScope, ConversationScopeStore], Any]


@dataclass(frozen=True)
class HeadlessToolCall:
    name: str
    status: str
    ok: bool
    duration_ms: int | None = None
    args: dict[str, object] = field(default_factory=dict)

    def to_dict(self) -> dict[str, object]:
        return {
            "name": self.name,
            "status": self.status,
            "ok": self.ok,
            "duration_ms": self.duration_ms,
            "args": self.args,
        }


@dataclass(frozen=True)
class HeadlessTurnResult:
    status: str  # completed | failed | timeout | needs_approval | error
    exit_code: int
    response: str = ""
    reason: str = ""
    error: str = ""
    conversation_id: str = ""
    workspace: str = ""
    objective: str = ""
    mode: str = ""
    effort: str = ""
    permission: str = ""
    network_access: str = ""
    model: str = ""
    egress_policy: dict[str, object] = field(default_factory=dict)
    tools: tuple[HeadlessToolCall, ...] = ()
    changes: WorkspaceDiff = field(default_factory=WorkspaceDiff)
    validation: dict[str, object] = field(default_factory=dict)
    pending: dict[str, object] | None = None
    usage: dict[str, object] = field(default_factory=dict)
    # Cuantas veces el arnes aviso al modelo (aviso de sintaxis/imports, pie de impacto, pie de memoria).
    hints: dict[str, int] = field(default_factory=dict)

    def to_dict(self) -> dict[str, object]:
        diff = self.changes
        return {
            "schema": SCHEMA,
            "status": self.status,
            "exit_code": self.exit_code,
            "reason": self.reason,
            "error": self.error,
            "conversation_id": self.conversation_id,
            "workspace": self.workspace,
            "objective": self.objective,
            "mode": self.mode,
            "effort": self.effort,
            "permission": self.permission,
            "network_access": self.network_access,
            "egress_policy": self.egress_policy,
            "model": self.model,
            "response": self.response,
            "tools": [tool.to_dict() for tool in self.tools],
            "changes": {
                "paths": list(diff.paths),
                "kinds": {change.path: change.kind for change in diff.changes[: len(diff.paths)]},
                "diff": redact_known_secrets(diff.text),
                "diff_truncated": diff.diff_truncated,
                "scan_truncated": diff.scan_truncated,
            },
            "validation": self.validation,
            "pending": self.pending,
            "usage": self.usage,
            "hints": self.hints,
        }


class _Meter:
    """Suma tokens por llamada al modelo y cuenta iteraciones del bucle de tools."""

    def __init__(self) -> None:
        self.prompt_tokens = 0
        self.output_tokens = 0
        self.calls = 0
        self.iterations = 0
        self._seen: int | None = None

    def add(self, result: object) -> None:
        if result is None or id(result) == self._seen:
            return
        self._seen = id(result)
        self.calls += 1
        self.prompt_tokens += int(getattr(result, "prompt_tokens", 0) or 0)
        self.output_tokens += int(getattr(result, "output_tokens", 0) or 0)


def run_headless_turn(
    workspace: Path | str,
    objective: str,
    *,
    mode: str = DEFAULT_MODE,
    effort: str = DEFAULT_EFFORT,
    permission: str = DEFAULT_PERMISSION,
    network_access: str = DEFAULT_NETWORK_ACCESS,
    timeout: float = DEFAULT_TIMEOUT_SECONDS,
    model_target: str = "auto",
    data_root: Path | str | None = None,
    register_project: bool = True,
    engine_factory: EngineFactory | None = None,
    on_progress: Callable[[ProgressUpdate], None] | None = None,
) -> HeadlessTurnResult:
    """Ejecuta un unico turno sin interaccion; nunca lanza por fallos esperados (devuelve ``error``)."""
    root = Path(workspace).expanduser()
    base: dict[str, Any] = {
        "workspace": str(root),
        "objective": redact_known_secrets(" ".join(str(objective).split()), 500),
        "mode": mode,
        "effort": effort,
        "permission": permission,
        "network_access": network_access,
    }
    problem = _validate(root, objective, mode, effort, permission, network_access, timeout)
    if problem:
        return HeadlessTurnResult(status="error", exit_code=EXIT_USAGE, reason="usage", error=problem, **base)
    root = root.resolve()
    base["workspace"] = str(root)
    conversation_id = f"exec-{uuid4().hex[:12]}"
    base["conversation_id"] = conversation_id
    store: ConversationScopeStore | None = None
    engine: Any = None
    try:
        store = ConversationScopeStore(Path(data_root) if data_root else None)
        scope = _build_scope(
            store, conversation_id, root, objective, effort, permission, network_access, model_target, register_project
        )
        engine = (engine_factory or _default_engine)(scope, store)
        _sync_model_settings(engine, scope, store)
        engine.mode = mode
        base["egress_policy"] = _egress_policy_snapshot(engine, network_access)
    except Exception as exc:  # noqa: BLE001 - entorno: el motivo es el tipo y un mensaje corto y redactado
        return HeadlessTurnResult(
            status="error",
            exit_code=EXIT_USAGE,
            reason="environment",
            error=f"{type(exc).__name__}: {redact_known_secrets(str(exc), 300)}",
            **base,
        )
    try:
        unavailable = _model_unavailable(engine)
        if unavailable:
            return HeadlessTurnResult(
                status="error", exit_code=EXIT_USAGE, reason="model_unavailable", error=unavailable, **base
            )
        return _run_turn(engine, root, objective, timeout, on_progress, base)
    finally:
        _close(engine)


def _validate(
    root: Path, objective: str, mode: str, effort: str, permission: str, network_access: str, timeout: float
) -> str:
    if not " ".join(str(objective).split()):
        return "El objetivo no puede estar vacio."
    if not root.is_dir():
        return f"El workspace no existe o no es una carpeta: {root}"
    if not is_valid_mode(mode):
        return f"Modo invalido: {mode}. Opciones: {', '.join(MODES)}"
    if effort not in EFFORTS:
        return f"Esfuerzo invalido: {effort}. Opciones: {', '.join(EFFORTS)}"
    if permission not in PERMISSIONS:
        return f"Permiso invalido: {permission}. Opciones: {', '.join(PERMISSIONS)}"
    if network_access not in NETWORK_ACCESS_LEVELS:
        return f"Red invalida: {network_access}. Opciones: {', '.join(NETWORK_ACCESS_LEVELS)}"
    if not isinstance(timeout, (int, float)) or isinstance(timeout, bool) or not 1 <= timeout <= 86_400:
        return "El timeout debe estar entre 1 y 86400 segundos."
    return ""


def _build_scope(
    store: ConversationScopeStore,
    conversation_id: str,
    root: Path,
    objective: str,
    effort: str,
    permission: str,
    network_access: str,
    model_target: str,
    register_project: bool,
) -> ConversationScope:
    title = "exec: " + " ".join(str(objective).split())[:60]
    scope = store.create(conversation_id, title=title).open_as_project(root, data_root=store.data_root)
    if register_project:
        # Mismo contrato que `nexo --workspace`: abrir un repo cuenta como activacion (limite comercial).
        from nexo.engine_creation import _register_startup_project_or_raise

        _register_startup_project_or_raise(root)
    # `automatic` requiere aceptar la advertencia reforzada: pasar --permission automatic ES esa aceptacion.
    scope = scope.with_permission_mode(permission, warning_accepted=permission == PermissionMode.AUTOMATIC.value)
    scope = scope.with_reasoning_effort(effort).with_network_access(network_access)
    if model_target and model_target != "auto":
        scope = scope.with_model_target(model_target)
    store.save(scope)
    return scope


def _default_engine(scope: ConversationScope, store: ConversationScopeStore) -> Any:
    from nexo.app_factory import create_engine_for_conversation
    from nexo.config import Settings
    from nexo.core import ChatbotEngine

    # primary_working_directory es None exactamente cuando el scope no es proyecto:
    # el `or` conserva la eleccion (proyecto -> su raiz; otherwise -> scratch).
    root = scope.primary_working_directory or scope.scratch_directory
    return create_engine_for_conversation(ChatbotEngine, Settings(workspace_path=root), scope, store, resume_jobs=False)


def _sync_model_settings(engine: Any, scope: ConversationScope, store: ConversationScopeStore) -> None:
    """Aplica al engine el modelo y el esfuerzo fijados en el scope, igual que el puente del Desktop antes de cada
    turno (``ConversationModelSettingsAdapter.sync_engine``). Sin esto ``engine.process`` ignora ambos: el scope
    guarda el objetivo de modelo pero quien lo traduce a un binding es este adaptador.

    Un objetivo desconocido o no listo (p.ej. un modelo no instalado) lanza ``ValueError`` con el motivo.
    """
    from nexo.bridge.production_services import ConversationModelSettingsAdapter
    from nexo.model_inventory import ModelInventoryService
    from nexo.model_targets import ConversationModelSettingsService
    from nexo.models import is_cloud_egress_profile

    provider_registry = getattr(engine, "provider_registry", None)
    if provider_registry is None:
        raise RuntimeError("ProviderRegistry no disponible para resolver el modelo")
    inventory = ModelInventoryService(
        settings=engine.settings,
        model_registry=engine.model_registry,
        provider_registry=provider_registry,
        ollama_client=engine.client,
        cloud_contact_policy=lambda profile: (
            not is_cloud_egress_profile(profile)
        ),  # el eval y exec no contactan la nube
    )
    ConversationModelSettingsAdapter(inventory, ConversationModelSettingsService(inventory), store).sync_engine(
        engine, scope
    )


def _egress_policy_snapshot(engine: Any, web_level: str) -> dict[str, object]:
    """Report per-channel egress posture without claiming unverified native containment."""
    settings = getattr(engine, "settings", None)
    if settings is None:
        return {}
    registry = getattr(engine, "tool_registry", None)
    runner = getattr(registry, "shell_runner", None)
    from nexo.execution_isolation import sandbox_host_on_approval

    isolation = known_isolation(runner)
    if isolation is None:
        isolation = ExecutionIsolation.detect()
    host_bypass = sandbox_host_on_approval()
    mcp_runtime = getattr(engine, "mcp_runtime", None)
    mcp_count = (
        len(mcp_runtime.connected_names()) if mcp_runtime is not None and hasattr(mcp_runtime, "connected_names") else 0
    )
    posture = assess_egress_posture(
        privacy_mode=settings.model_privacy_mode,
        allow_cloud_fallback=settings.allow_cloud_fallback,
        web_access=web_level,
        web_search_backend=getattr(settings, "web_search_backend", "none"),
        web_search_url=getattr(settings, "web_search_url", ""),
        ollama_base_url=getattr(settings, "ollama_base_url", "http://localhost:11434"),
        risk_profile=getattr(settings, "risk_profile", ""),
        isolation=isolation,
        mcp_connected_count=mcp_count,
        telemetry_enabled=False,
        daemon_contained=bool(isolation.can_execute_untrusted and isolation.net_isolated and not host_bypass),
    )
    return posture.to_dict()


def _model_unavailable(engine: Any) -> str:
    """Motivo si el modelo que se usaria no responde (se comprueba ANTES de gastar el turno); vacio si todo bien.

    Con un modelo fijado (``model_target_binding``) ``_sync_model_settings`` ya exigio que estuviera listo. Sin datos
    de salud no se bloquea: solo un backend que declara no estar disponible detiene el turno.
    """
    if getattr(engine, "model_target_binding", None) is not None:
        return ""
    snapshot_of = getattr(getattr(engine, "model_caller", None), "runtime_snapshot", None)
    if not callable(snapshot_of):
        return ""
    try:
        snapshot = snapshot_of(force=True)
    except Exception:  # noqa: BLE001 - sin snapshot no se bloquea; el turno informara su propio fallo
        return ""
    active = snapshot.get("active") if isinstance(snapshot, dict) else None
    providers = snapshot.get("providers") if isinstance(snapshot, dict) else None
    if not isinstance(active, dict) or not isinstance(providers, list):
        return ""
    alias = str(active.get("alias") or "")
    health = next((item for item in providers if isinstance(item, dict) and item.get("alias") == alias), None)
    if health is None or health.get("available"):
        return ""
    detail = redact_known_secrets(str(health.get("error") or "no responde"), 200)
    return f"El modelo activo ({alias}: {active.get('provider')}/{active.get('model')}) no esta disponible: {detail}"


def _close(engine: Any) -> None:
    close = getattr(engine, "close", None)
    if callable(close):
        try:
            close()
        except Exception:  # noqa: BLE001 - liberar recursos nunca cambia el resultado del turno
            return


# ───────────────────────── el turno ─────────────────────────


def _run_turn(
    engine: Any,
    root: Path,
    objective: str,
    timeout: float,
    on_progress: Callable[[ProgressUpdate], None] | None,
    base: dict[str, Any],
) -> HeadlessTurnResult:
    meter = _Meter()
    tools: list[HeadlessToolCall] = []
    raw_ignored = getattr(getattr(engine, "project_context", None), "ignored_dirs", None) or ()
    ignored: set[str] = {str(item) for item in raw_ignored}
    before = WorkspaceSnapshot.take(root, ignored) if ignored else WorkspaceSnapshot.take(root)

    def on_evidence(event: Any) -> None:
        call = _tool_call(event)
        if call is not None and len(tools) < _MAX_TOOLS:
            tools.append(call)

    def progress(update: ProgressUpdate) -> None:
        if update.stage == "tool_loop":
            meter.iterations = max(meter.iterations, int(update.iteration or 0))
        if on_progress is not None:
            try:
                on_progress(update)
            except Exception:  # noqa: BLE001 - el progreso es informativo
                return

    hints: dict[str, int] = dict.fromkeys(HINT_KINDS, 0)

    def on_hint(event: Any) -> None:
        for kind in (getattr(event, "payload", None) or {}).get("kinds", ()):
            if kind in hints:
                hints[kind] += 1

    bus = getattr(engine, "event_bus", None)
    if bus is not None:
        bus.subscribe("tool_evidence_recorded", on_evidence)
        bus.subscribe(HINT_EVENT, on_hint)
    unmeter = _meter_model_calls(engine, meter)
    cancel = threading.Event()
    result: dict[str, Any] = {}

    def work() -> None:
        try:
            with cancellation_scope(cancel):
                result["response"] = engine.process(objective, progress_callback=progress)
        except OperationCancelled:
            result["cancelled"] = True
        except BaseException as exc:  # noqa: BLE001 - se informa como fallo del turno, no revienta el CLI
            result["error"] = exc

    started = perf_counter()
    worker = threading.Thread(target=work, name="nexo-exec-turn", daemon=True)
    worker.start()
    worker.join(timeout)
    timed_out = worker.is_alive()
    if timed_out:
        cancel.set()
        worker.join(_CANCEL_GRACE_SECONDS)
    elapsed_ms = int((perf_counter() - started) * 1000)
    try:
        if bus is not None:
            bus.unsubscribe("tool_evidence_recorded", on_evidence)
            bus.unsubscribe(HINT_EVENT, on_hint)
        unmeter()
        after = WorkspaceSnapshot.take(root, ignored) if ignored else WorkspaceSnapshot.take(root)
        changes = before.diff_to(after)
        return _result(engine, base, result, timed_out, tuple(tools), changes, meter, elapsed_ms, hints)
    except Exception as exc:  # noqa: BLE001 - un fallo al ensamblar el resultado se informa, no se pierde el turno
        return HeadlessTurnResult(
            status="failed",
            exit_code=EXIT_FAILED,
            reason="result_assembly",
            error=f"{type(exc).__name__}: {redact_known_secrets(str(exc), 300)}",
            response=redact_known_secrets(str(result.get("response", "")), _MAX_RESPONSE_CHARS),
            **base,
        )


def _tool_call(event: Any) -> HeadlessToolCall | None:
    payload = getattr(event, "payload", None) or {}
    name = str(payload.get("tool_name") or "")
    if not name or name == "response_guard":
        return None
    evidence = (getattr(event, "ephemeral_payload", None) or {}).get("evidence", {})
    evidence = evidence if isinstance(evidence, dict) else {}
    args = evidence.get("sanitized_input")
    duration = evidence.get("duration_ms")
    return HeadlessToolCall(
        name=name[:128],
        status=str(payload.get("status") or "")[:64],
        ok=payload.get("ok") is True,
        duration_ms=duration if isinstance(duration, int) else None,
        args=args if isinstance(args, dict) else {},
    )


def _meter_model_calls(engine: Any, meter: _Meter) -> Callable[[], None]:
    """Envuelve ``model_caller.call_model`` en la instancia para sumar tokens; devuelve el deshacer."""
    caller = getattr(engine, "model_caller", None)
    original = getattr(caller, "call_model", None)
    if caller is None or not callable(original):
        return lambda: None

    def metered(*args: Any, **kwargs: Any) -> Any:
        try:
            return original(*args, **kwargs)
        finally:
            meter.add(getattr(caller, "last_call_result", None))

    caller.call_model = metered

    def restore() -> None:
        try:
            del caller.call_model  # vuelve al metodo de la clase
        except AttributeError:
            return

    return restore


# ───────────────────────── resultado ─────────────────────────


def _result(
    engine: Any,
    base: dict[str, Any],
    result: dict[str, Any],
    timed_out: bool,
    tools: tuple[HeadlessToolCall, ...],
    changes: WorkspaceDiff,
    meter: _Meter,
    elapsed_ms: int,
    hints: dict[str, int],
) -> HeadlessTurnResult:
    response = redact_known_secrets(str(result.get("response", "")), _MAX_RESPONSE_CHARS)
    job = _current_job(engine)
    artifacts = getattr(job, "artifacts", None)
    artifacts = artifacts if isinstance(artifacts, dict) else {}
    task = getattr(engine, "last_task_state", None)
    step = str(getattr(task, "current_step", "") or "")
    task_status = str(getattr(task, "status", "") or "")
    job_status = str(getattr(job, "status", "") or "")
    loop_error = str(artifacts.get("tool_loop_error_type") or "")
    model_error = str(artifacts.get("model_error") or "")
    pending = _pending(engine, tools, response, loop_error)
    exception = result.get("error")

    if timed_out:
        status, code, reason = "timeout", EXIT_FAILED, "timeout"
    elif exception is not None:
        status, code, reason = "failed", EXIT_FAILED, type(exception).__name__
    elif loop_error == _WEB_TAINT_ERROR:
        status, code, reason = "needs_approval", EXIT_NEEDS_APPROVAL, "web_taint"
    elif step == "tool_approval" or loop_error == _APPROVAL_ERROR:
        status, code, reason = "needs_approval", EXIT_NEEDS_APPROVAL, "tool_approval"
    elif pending is not None:
        status, code, reason = "needs_approval", EXIT_NEEDS_APPROVAL, str(pending.get("kind", "approval"))
    elif job_status in {"awaiting_approval", "awaiting_user_decision"}:
        status, code, reason = "needs_approval", EXIT_NEEDS_APPROVAL, job_status
    elif step == "model_call" or model_error:
        status, code, reason = "error", EXIT_USAGE, "model_unavailable"
    elif (
        result.get("cancelled")
        or task_status in {"blocked", "failed"}
        or job_status in {"blocked", "failed", "cancelled"}
    ):
        status, code, reason = "failed", EXIT_FAILED, step or job_status or task_status or "cancelled"
    else:
        status, code, reason = "completed", EXIT_COMPLETED, ""
    last = getattr(getattr(engine, "model_caller", None), "last_call_result", None)
    return HeadlessTurnResult(
        status=status,
        exit_code=code,
        reason=reason,
        error=redact_known_secrets(model_error, 300) if status == "error" else "",
        response=response,
        model=str(artifacts.get("model_name") or getattr(last, "model", "") or ""),
        tools=tools,
        changes=changes,
        validation=_validation(tools, artifacts),
        pending=pending,
        usage={
            "latency_ms": elapsed_ms,
            "tool_calls": len(tools),
            "iterations": meter.iterations,
            "model_calls": meter.calls,
            "prompt_tokens": meter.prompt_tokens if meter.calls else None,
            "output_tokens": meter.output_tokens if meter.calls else None,
        },
        hints=dict(hints),
        **base,
    )


def _current_job(engine: Any) -> Any:
    job_id = str(getattr(getattr(engine, "response_cycle", None), "current_job_id", "") or "")
    runtime = getattr(engine, "agent_runtime", None)
    if not job_id or runtime is None:
        return None
    try:
        return runtime.get_job(job_id)
    except Exception:  # noqa: BLE001 - sin job el estado sale del task_state
        return None


def _validation(tools: tuple[HeadlessToolCall, ...], artifacts: dict[str, Any]) -> dict[str, object]:
    runs = [tool for tool in tools if tool.name in _TEST_TOOLS]
    return {
        "tests_ran": bool(runs),
        "tests_passed": runs[-1].ok if runs else None,
        "test_runs": [{"name": tool.name, "ok": tool.ok} for tool in runs[-5:]],
        "job_validation_status": str(artifacts.get("validation_status") or "") or None,
    }


def _pending(
    engine: Any, tools: tuple[HeadlessToolCall, ...], response: str, loop_error: str
) -> dict[str, object] | None:
    """Lo que espera una decision del usuario, redactado y acotado; ``None`` si no hay nada."""
    patch = getattr(engine, "pending_patch", None)
    if patch is not None:
        changes = getattr(patch, "changes", ()) or ()
        return {
            "kind": "patch",
            "paths": [str(getattr(change, "path", "")) for change in changes][:50],
            "risk_class": str(getattr(patch, "risk_class", "") or ""),
        }
    action = getattr(engine, "pending_action", None)
    if action is not None:
        return {
            "kind": "action",
            "command": redact_known_secrets(
                str(getattr(action, "command_text", "") or getattr(action, "command", "")), 300
            ),
            "risk_class": str(getattr(action, "risk_class", "") or ""),
        }
    if loop_error in {_APPROVAL_ERROR, _WEB_TAINT_ERROR}:
        blocked = [tool.name for tool in tools if tool.status == "blocked"]
        return {
            "kind": "web_taint" if loop_error == _WEB_TAINT_ERROR else "tool",
            "blocked_tools": blocked[-5:],
            "message": redact_known_secrets(response, 600),
        }
    return None
