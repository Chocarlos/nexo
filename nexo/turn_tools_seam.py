"""Seam del loop de tools del turno (Ola C2, T-INTEGRACION-ARNES).

Punto unico de integracion entre el ciclo conversacional
(``response_cycle_flow._generate_initial_response``) y ``TurnToolLoop``.
Todo el peso vive aqui y en ``turn_tool_loop`` para no engordar el hotspot.

Decision de seguridad (pjm): cada paso del loop es una llamada NORMAL de
``model_caller.call_model`` con las tools del manifiesto congelado — los gates
de egress cloud, las aprobaciones y la redaccion outbound aplican POR PASO;
nada de este seam bypasa model_caller. El prepass heuristico NO se elimina:
convive y el loop entra cuando el alias resuelve a un provider y el registro
expone tools del modo vigente (transporte nativo o por texto).
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any, Protocol

from nexo.contracts import ProgressUpdate, ReasoningEffort
from nexo.llm_providers.base import ModelMessageInput, ModelProvider, ToolDefinition
from nexo.native_tool_state import NativeToolApprovalRequired, NativeToolLoopError, NativeToolWebTaintBlocked
from nexo.tool_schemas import registry_tool_definitions
from nexo.turn_tool_loop import StepCaller, ToolLoopOutcome, ToolLoopStepResult, TurnToolLoop


class _TurnFlow(Protocol):
    """Superficie del ciclo conversacional que el seam toca (tipado, no duck)."""

    model_caller: Any
    tool_registry: Any

    def _call_model(self, messages: list, alias: str, **kwargs: Any) -> str: ...


def _effort_max_iterations(effort: ReasoningEffort | None) -> int:
    normalized = effort if isinstance(effort, ReasoningEffort) else ReasoningEffort.default()
    return {
        ReasoningEffort.NONE: 4,
        ReasoningEffort.LOW: 4,
        ReasoningEffort.MEDIUM: 8,
        ReasoningEffort.HIGH: 12,
        ReasoningEffort.XHIGH: 12,
    }[normalized]


# Traduccion del modo conversacional (espanol, nexo/modes.py) al vocabulario
# de exposicion de ``ToolSpec.allowed_in_modes`` (BUILD/DEBUG/...). Sin esta
# traduccion el turno solo anunciaria tools ANY: el ciclo editar->probar->
# corregir no existiria en la conversacion. La traduccion vive SOLO aqui:
# el discovery externo (HTTP/MCP, mode="") y los subagentes (allowlist) no
# cambian, y anunciar no es ejecutar: las fences de permisos centrales y el
# corte approval_required del loop siguen aplicando igual.
_EXPOSURE_MODE_ALIASES = {
    "programacion": "BUILD",
    "depuracion": "DEBUG",
}


def _model_caller_step(
    flow: _TurnFlow,
    alias: str,
    attachment_context: object = None,
    stream_callback: Callable[[str], None] | None = None,
) -> StepCaller:
    """Cada paso atraviesa ``_call_model`` del ciclo (rebaseline/avisos/patcheo
    de tests operan igual) y recupera tool_calls/usage del ``last_call_result``
    del model_caller: el loop es secuencial, el ultimo resultado ES este paso.
    Cuando ``_call_model`` esta parcheado (tests de caracterizacion) devuelve
    str y el caller real nunca corrio: el str es la respuesta del paso.

    ``attachment_context`` viaja en cada paso (un turno con adjuntos no pierde
    el contexto tipado por entrar al loop); el streaming no viaja en pasos
    intermedios (se completarian y re-emitirian fragmentos): SOLO la llamada
    final forzada sin tools (``streaming=True``, nunca produce tool_calls)
    conecta el ``stream_callback`` del turno.
    """

    def call(
        messages: list[ModelMessageInput], tools: tuple[ToolDefinition, ...], *, streaming: bool = False
    ) -> ToolLoopStepResult:
        returned = flow._call_model(  # noqa: SLF001 - seam autorizado del ciclo
            list(messages),
            alias,
            tools=tools,
            attachment_context=attachment_context,
            stream_callback=stream_callback if streaming else None,
        )
        result = getattr(getattr(flow, "model_caller", None), "last_call_result", None)
        tool_calls = tuple(result.tool_calls or ()) if result is not None else ()
        content = ""
        if result is not None and (tool_calls or not result.response):
            content = str(result.response or "")
        if not content and isinstance(returned, str):
            content = returned
        return ToolLoopStepResult(
            content=content,
            tool_calls=tool_calls,
            finish_reason=str(result.finish_reason) if result is not None else "",
            prompt_tokens=int(result.prompt_tokens) if result is not None else 0,
            output_tokens=int(result.output_tokens) if result is not None else 0,
        )

    return call


def _step_progress_adapter(progress_callback: Callable[[ProgressUpdate], None] | None):
    """Traduce (iteration, limit, tool, status) del loop a ProgressUpdate."""
    if progress_callback is None:
        return None

    def on_step_progress(iteration: int, limit: int, tool_name: str, status: str) -> None:
        if status == "running":
            message = f"Ejecutando {tool_name} ({iteration}/{limit})..."
        elif status == "ok":
            message = f"{tool_name} ({iteration}/{limit}) termino"
        else:
            message = f"{tool_name} ({iteration}/{limit}): {status}"
        progress_callback(ProgressUpdate(stage="tool_loop", message=message, iteration=iteration))

    return on_step_progress


def turn_tool_loop_available(flow: Any, aliases: tuple[str, ...], effective_mode: str) -> bool:
    """Gate compartido: el loop del turno entraria con alguno de ``aliases``.

    Mismo criterio que el seam (provider REAL del contrato con transporte de tools y
    tools anunciadas para el modo vigente); lo usa tambien el ciclo para decidir
    el lean prepass ANTES de ensamblar el contexto. ``aliases`` permite cubrir
    el rebaseline a cloud_fallback.
    """
    registry = getattr(flow, "tool_registry", None)
    if registry is None:
        return False
    model_caller = getattr(flow, "model_caller", None)
    if model_caller is None:
        return False
    speaks_tools = False
    for candidate in aliases:
        try:
            with model_caller._registry_lock:  # noqa: SLF001 - mismo patron que supports_attachment_context
                provider = model_caller.providers.get(candidate)
        except AttributeError:
            provider = None
        # Solo providers REALES del contrato: dobles de test (MagicMock) afirman
        # cualquier metodo y activarian el loop por accidente.
        if isinstance(provider, ModelProvider):
            speaks_tools = True
            break
    if not speaks_tools:
        return False
    mode = _EXPOSURE_MODE_ALIASES.get(effective_mode, effective_mode)
    return bool(registry_tool_definitions(registry, mode=mode))


def lean_prepass_enabled(flow: Any, alias: str, effective_mode: str) -> bool:
    """Lean prepass (#0223): True cuando el loop de tools entraria para ``alias``.

    Replica EXACTO el gate del seam para el alias preferido. Edge residual
    aceptado: si el rebaseline salta despues a un ``cloud_fallback`` sin tools,
    el turno cae al one-shot con contexto lean (raro: el lean encoge el prompt
    y hace menos probable el rebaseline).
    """
    return turn_tool_loop_available(flow, (alias,), effective_mode)


def maybe_run_turn_tool_loop(
    flow: Any,
    *,
    messages: list[dict[str, str]],
    alias: str,
    reasoning_effort: ReasoningEffort | None,
    effective_mode: str,
    attachment_context: object = None,
    progress_callback: Callable[[ProgressUpdate], None] | None = None,
    stream_callback: Callable[[str], None] | None = None,
) -> ToolLoopOutcome | None:
    """Ejecuta el loop de tools del turno o devuelve None (camino actual).

    None cuando: no hay registry de tools en el ciclo, el alias no resuelve a
    un provider, o el modo no expone tools. En ese caso el
    caller sigue con la llamada unica de siempre (fallback JSON intacto).

    Telemetria (#0223): cada tool del loop emite ``ProgressUpdate`` de stage
    ``tool_loop`` (pill de Desktop/TUI/CLI en vivo); el streaming del turno se
    conecta SOLO a la llamada final forzada del loop.
    """

    registry = getattr(flow, "tool_registry", None)
    if registry is None:
        return None
    model_caller = getattr(flow, "model_caller", None)
    if model_caller is None:
        return None
    # Un provider registrado dispone de transporte nativo o por texto.
    try:
        with model_caller._registry_lock:  # noqa: SLF001 - mismo patron que supports_attachment_context
            provider = model_caller.providers.get(alias)
    except AttributeError:
        provider = None
    # Solo providers REALES del contrato: dobles de test (MagicMock) afirman
    # cualquier metodo y activarian el loop por accidente.
    if not isinstance(provider, ModelProvider):
        return None
    mode = _EXPOSURE_MODE_ALIASES.get(effective_mode, effective_mode)
    tools = registry_tool_definitions(registry, mode=mode)
    if not tools:
        return None
    from nexo.conversation_scope import PermissionMode
    from nexo.subagent_orchestration import subagent_turn_scope

    scope_resolver = getattr(registry, "filesystem_scope_resolver", None)
    conv_scope = getattr(scope_resolver, "conversation_scope", None)
    perm_mode = PermissionMode.parse(getattr(conv_scope, "permission_mode", PermissionMode.ASK) or PermissionMode.ASK)
    loop = TurnToolLoop(
        step_caller=_model_caller_step(flow, alias, attachment_context, stream_callback),
        registry=registry,
    )
    with subagent_turn_scope(
        model_caller=model_caller,
        settings=getattr(flow, "settings", None),
        permission_mode=perm_mode,
        mission_mode=mode or "EXPLORE",
        dispatch=getattr(flow, "subagent_dispatch", None),
        job_id=str(getattr(flow, "current_job_id", "") or ""),
    ):
        return loop.run(
            list(messages),
            tools,
            max_iterations=_effort_max_iterations(reasoning_effort),
            live_definitions=lambda: registry_tool_definitions(registry, mode=mode, limit=1024),
            on_step_progress=_step_progress_adapter(progress_callback),
        )


def run_turn_tool_loop_result(
    flow: Any,
    *,
    messages: list[dict[str, str]],
    alias: str,
    reasoning_effort: ReasoningEffort | None,
    effective_mode: str,
    attachment_context: object,
    budgets: tuple[int, int, int, int],
    nodes: list[str],
    progress_callback: Callable[[ProgressUpdate], None] | None = None,
    stream_callback: Callable[[str], None] | None = None,
) -> tuple[str, int, int, int, int] | None:
    """Envoltorio del seam para ``_generate_initial_response``: delega y arma
    la tupla de retorno para que el hotspot solo llame y devuelva."""

    outcome = maybe_run_turn_tool_loop(
        flow,
        messages=messages,
        alias=alias,
        reasoning_effort=reasoning_effort,
        effective_mode=effective_mode,
        attachment_context=attachment_context,
        progress_callback=progress_callback,
        stream_callback=stream_callback,
    )
    if outcome is None:
        return None
    if outcome.stopped_reason == "approval_required":
        raise NativeToolApprovalRequired(
            "Una herramienta requiere aprobación.",
            blocked_call=outcome.blocked_call,
        )
    if outcome.stopped_reason == "web_taint_blocked":
        raise NativeToolWebTaintBlocked(outcome.tool_error)
    if outcome.stopped_reason == "error":
        raise NativeToolLoopError(outcome.tool_error or "El ciclo de herramientas no pudo concluir.")
    if outcome.steps:
        nodes.append("tool_loop")
    nodes.append("call_model")
    prompt_tokens, budget_input_tokens, budget_reasoning_tokens, budget_output_tokens = budgets
    notice = outcome_notice(outcome)
    content = f"{outcome.content}\n\n{notice}".strip() if notice else outcome.content
    return content, prompt_tokens, budget_input_tokens, budget_reasoning_tokens, budget_output_tokens


def outcome_notice(outcome: ToolLoopOutcome) -> str:
    """Nota visible (sin secretos) cuando el loop no termino normalmente."""

    if outcome.stopped_reason == "approval_required":
        return "Una herramienta requiere tu aprobacion antes de continuar."
    if outcome.stopped_reason == "max_iterations":
        return "El ciclo de herramientas alcanzo el limite de iteraciones."
    return ""
