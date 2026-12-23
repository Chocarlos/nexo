"""Loop de tools multi-paso para el turno conversacional (Ola C2, T-INTEGRACION-ARNES).

Ejecucion sincrona (hilos/locks del runtime, CERO asyncio) del ciclo
pensamiento -> tool_call -> observacion, gobernado por los fences vigentes:

- La vista inicial de tools se congela al iniciar el loop (``tools_manifest_hash``)
  Ningun paso puede ampliar esa vista. Cada despacho puede retirar tools
  revocadas o con contrato cambiado antes de enviarlas o ejecutarlas.
- Los args que emite el modelo son input NO confiable: se filtran claves de
  control (``approved``, ``_*``) antes de ejecutar, y ninguna superficie nueva
  auto-aprueba. Side-effects siguen pasando por ``AgentToolRegistry.execute``,
  cuyo backstop fail-closed decide; si exige aprobacion el loop termina en
  ``approval_required`` igual que el runtime de jobs hoy.
- Cada observacion se redacta y se acota (presupuesto individual y acumulado,
  recorte CON aviso, nunca silencioso).
- El paso del modelo se inyecta como ``StepCaller``: la integracion productiva
  pasa por ``model_caller.call_model`` (gates de egress/aprobaciones/redaccion
  aplican POR PASO); ``provider_step_caller`` es solo para providers sin egress
  (ollama/local) y tests.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace
from typing import Any, cast

from nexo.cancellation import raise_if_cancelled
from nexo.llm_providers.base import (
    ModelMessage,
    ModelMessageInput,
    ModelProvider,
    ModelRequest,
    ToolCall,
    ToolDefinition,
    ToolResultContent,
    snapshot_tool_definitions,
)
from nexo.native_tool_state import BlockedNativeCall, NativeToolCheckpoint, capture_skill_snapshots
from nexo.native_tool_state import ToolLoopStep as ToolLoopStep
from nexo.redaction import redact_sensitive_text
from nexo.tool_execution_fences import current_turn_test_workspace
from nexo.turn_observations import OBSERVATION_TOOL_NAMES, observation_scope, retain_observation
from nexo.turn_todos import active_todo_context
from nexo.web_taint import TAINT_GATED_TOOLS, WEB_TOOL_NAMES, block_message, guard_enabled, tainted_by_steps

# Claves de control que el modelo NUNCA puede inyectar en los args de una tool.
_FORBIDDEN_ARG_KEYS = frozenset(
    {
        "approved",
        "_source",
        "_job_id",
        "_mission_id",
        "_workspace_lock_result",
        "_workspace_lock_required",
    }
)

_TOOL_SOURCE = "turn_tool_loop"
_MAX_TOOL_CALLS_PER_STEP = 16  # presupuesto: alineado con el parseo del wire (C1)
_OBSERVATION_MAX_CHARS = 8_000
_OBSERVATION_BUDGET_CHARS = 24_000
_OBSERVATION_STARVED_CHARS = 2_000
# Loop-breaker (#0223): nota de direccion para lecturas repetidas exactas.
_REPEATED_CALL_NOTE = (
    "[Nota del arnes: ya ejecutaste esta misma llamada en este turno. "
    "Usa el resultado previo o prueba otra herramienta como workspace_symbols / search_files.]"
)


@dataclass(frozen=True)
class ToolLoopStepResult:
    """Respuesta de un paso del modelo (transporte, sin interpretacion)."""

    content: str
    tool_calls: tuple[ToolCall, ...] = ()
    finish_reason: str = ""
    prompt_tokens: int = 0
    output_tokens: int = 0


StepCaller = Callable[..., ToolLoopStepResult]
"""Paso del modelo: ``call(messages, tools, *, streaming=False)``.

``streaming=True`` lo usa el loop SOLO en la llamada final forzada sin tools
(nunca produce tool_calls): el caller productivo conecta ahi el stream sink
del turno. Los pasos intermedios no streamean (fragmentos fantasma)."""


@dataclass(frozen=True)
class ToolLoopOutcome:
    content: str
    steps: tuple[ToolLoopStep, ...] = ()
    iterations: int = 0
    # completed | max_iterations | approval_required | web_taint_blocked | error
    stopped_reason: str = "completed"
    finish_reason: str = ""
    prompt_tokens: int = 0
    output_tokens: int = 0
    tool_error: str = ""
    # approval_required: la llamada bloqueada, para registrarla como pendiente aprobable (NEXO-sv7.1)
    blocked_call: BlockedNativeCall | None = None


def tools_manifest_hash(tools: Sequence[ToolDefinition]) -> str:
    """Hash estable del manifiesto congelado (nombre+descripcion+schema)."""

    canonical = json.dumps(
        [
            {"name": tool.name, "description": tool.description, "parameters": tool.parameters}
            for tool in sorted(tools, key=lambda item: item.name)
        ],
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def provider_step_caller(provider: ModelProvider) -> StepCaller:
    """Fabrica de StepCaller para providers SIN egress (ollama/local) y tests.

    La integracion productiva del turno NO usa esto: pasa por
    ``model_caller.call_model`` para que los gates de egress cloud, las
    aprobaciones y la redaccion outbound apliquen en cada paso.
    """

    def call(
        messages: list[ModelMessageInput], tools: tuple[ToolDefinition, ...], *, streaming: bool = False
    ) -> ToolLoopStepResult:
        request = ModelRequest(
            alias=str(getattr(provider, "alias", "") or "tool_loop"),
            model=str(getattr(provider, "model", "") or "tool_loop"),
            messages=list(messages),
            tools=tools,
        )
        response = provider.generate(request)
        return ToolLoopStepResult(
            content=response.content,
            tool_calls=response.tool_calls,
            finish_reason=response.finish_reason,
            prompt_tokens=response.prompt_tokens,
            output_tokens=response.output_tokens,
        )

    return call


def _sanitize_tool_arguments(call: ToolCall) -> dict[str, Any]:
    """Args del modelo (NO confiable) -> kwargs seguros para registry.execute.

    Solo claves de texto sin prefijo ``_`` y sin nombres de control: el modelo
    no puede autoreaprobar (``approved``) ni suplantar fuente/job/mission.
    """

    parsed = call.parsed_arguments()
    if not isinstance(parsed, dict):
        return {}
    return {
        key: value
        for key, value in parsed.items()
        if isinstance(key, str) and key and not key.startswith("_") and key not in _FORBIDDEN_ARG_KEYS
    }


def tool_has_side_effects(registry: Any, name: str) -> bool:
    """Consulta el contrato real; desconocida conserva el comportamiento seguro."""
    specs = getattr(registry, "specs", ())
    if specs is None:
        return True
    if isinstance(specs, dict):
        spec = specs.get(name)
    else:
        spec = next((item for item in specs if getattr(item, "name", "") == name), None)
    return bool(getattr(spec, "side_effects", True))


class TurnToolLoop:
    """Loop multi-paso del turno. Ver contrato del modulo."""

    def __init__(
        self, *, step_caller: StepCaller, registry: Any, redactor: Callable[[str], str] = redact_sensitive_text
    ) -> None:
        if registry is None:
            raise ValueError("TurnToolLoop requiere un AgentToolRegistry.")
        self._step_caller = step_caller
        self._registry = registry
        self._redactor = redactor

    @observation_scope()
    def run(
        self,
        request_messages: list[ModelMessageInput],
        tools: Sequence[ToolDefinition],
        *,
        max_iterations: int = 8,
        checkpoint: NativeToolCheckpoint | None = None,
        initial_step: ToolLoopStepResult | None = None,
        live_definitions: Callable[[], Sequence[ToolDefinition]] | None = None,
        on_step_progress: Callable[[int, int, str, str], None] | None = None,
    ) -> ToolLoopOutcome:
        from nexo.execution_capabilities import current_capabilities
        from nexo.model_caller import CloudFallbackApprovalRequired
        from nexo.provider_egress import EgressApprovalRequired
        from nexo.skills.execution import enforcement_mode

        frozen_tools = snapshot_tool_definitions(tools)
        if checkpoint is not None and tools_manifest_hash(frozen_tools) != tools_manifest_hash(checkpoint.tools):
            raise ValueError("El manifiesto nativo cambio durante la pausa")
        if not frozen_tools and checkpoint is None:
            raise ValueError("TurnToolLoop requiere tools; el camino sin tools lo decide el caller.")
        active_tools = frozen_tools

        def permitted_tools() -> tuple[ToolDefinition, ...]:
            nonlocal active_tools
            if live_definitions is not None:
                live = {tool.name: tool for tool in live_definitions()}
                active_tools = tuple(tool for tool in active_tools if live.get(tool.name) == tool)
            return active_tools

        history: list[ModelMessageInput] = list(request_messages)
        steps: list[ToolLoopStep] = list(checkpoint.steps) if checkpoint else []
        prompt_tokens = checkpoint.prompt_tokens if checkpoint else 0
        output_tokens = checkpoint.output_tokens if checkpoint else 0
        last_content = checkpoint.last_content if checkpoint else ""
        last_finish_reason = checkpoint.last_finish_reason if checkpoint else ""
        observation_budget = checkpoint.observation_budget if checkpoint else _OBSERVATION_BUDGET_CHARS
        limit = checkpoint.max_iterations if checkpoint else min(12, max(1, int(max_iterations)))
        iterations = checkpoint.iteration - 1 if checkpoint else 0
        if checkpoint and checkpoint.phase == "final":
            iterations = limit

        def pause(error, phase):
            caps = current_capabilities()
            scopes = tuple(
                dict.fromkeys((*(checkpoint.skill_snapshots if checkpoint else ()), *capture_skill_snapshots()))
            )
            saved = NativeToolCheckpoint(
                max_iterations=limit,
                iteration=iterations,
                phase=phase,
                tools=active_tools,
                observation_budget=observation_budget,
                steps=tuple(steps),
                prompt_tokens=prompt_tokens,
                output_tokens=output_tokens,
                last_content=last_content,
                last_finish_reason=last_finish_reason,
                capability_mode=caps.mode,
                read_only=caps.read_only,
                skill_enforcement=enforcement_mode(),
                skill_snapshots=scopes,
            )
            if isinstance(error, CloudFallbackApprovalRequired) and error.retry_snapshot is not None:
                error.retry_snapshot = replace(error.retry_snapshot, native_loop=saved)
            else:
                cast(Any, error).native_tool_checkpoint = saved

        # Loop-breaker: lecturas repetidas exactas no se re-ejecutan; el seen
        # se limpia tras cualquier escritura exitosa (el mundo cambio).
        seen_calls: dict[tuple[str, str], int] = {}
        # Restauraciones (checkpoint/initial_step) conservan el camino antiguo:
        # su paso final ya fue generado antes de la interrupcion y no se puede
        # "streamear" retroactivamente.
        restored_turn = checkpoint is not None or initial_step is not None
        # Guarda de contaminacion web (3f): tras una web tool con exito en ESTE loop (o en los pasos
        # restaurados de un checkpoint) los comandos y borrados no se ejecutan en el turno.
        guard = guard_enabled()
        web_tainted = guard and tainted_by_steps(steps)
        turn_workspace = current_turn_test_workspace()
        tool_context = {"_job_id": turn_workspace.job_id} if turn_workspace is not None else {}
        for _ in range(iterations, limit):
            raise_if_cancelled()  # un STOP aceptado gana al paso y a las herramientas pendientes
            iterations += 1
            try:
                if initial_step is not None:
                    step, initial_step = initial_step, None
                else:
                    step = self._step_caller(self._with_todo_context(history), permitted_tools())
            except (CloudFallbackApprovalRequired, EgressApprovalRequired) as required:
                pause(required, "tools")
                raise
            except Exception:  # noqa: BLE001 - un paso roto reintenta una vez, no tumba el turno
                try:
                    step = self._step_caller(self._with_todo_context(history), permitted_tools())
                except (CloudFallbackApprovalRequired, EgressApprovalRequired) as required:
                    pause(required, "tools")
                    raise
                except Exception as exc:  # noqa: BLE001
                    return ToolLoopOutcome(
                        content=last_content,
                        steps=tuple(steps),
                        iterations=iterations,
                        stopped_reason="error",
                        finish_reason=last_finish_reason,
                        prompt_tokens=prompt_tokens,
                        output_tokens=output_tokens,
                        tool_error=str(self._redactor(str(exc))[:400]),
                    )
            prompt_tokens += int(step.prompt_tokens)
            output_tokens += int(step.output_tokens)
            last_content = step.content or last_content
            if not step.tool_calls:
                if not restored_turn:
                    # Respuesta directa sin tools: misma llamada final forzada
                    # (sin tools, streaming=True) que el caso de presupuesto
                    # agotado. Asi el texto llega en vivo al sink del turno
                    # (draft de TUI/Desktop) en vez de aparecer de golpe al
                    # terminar. Si la llamada final falla, la respuesta directa
                    # ya recibida sigue siendo la respuesta del turno.
                    try:
                        final = self._step_caller(self._with_todo_context(history), (), streaming=True)
                        return ToolLoopOutcome(
                            content=final.content or step.content or last_content,
                            steps=tuple(steps),
                            iterations=iterations,
                            stopped_reason="completed",
                            finish_reason=final.finish_reason or step.finish_reason,
                            prompt_tokens=prompt_tokens + final.prompt_tokens,
                            output_tokens=output_tokens + final.output_tokens,
                        )
                    except (CloudFallbackApprovalRequired, EgressApprovalRequired) as required:
                        pause(required, "final")
                        raise
                    except Exception:  # noqa: BLE001 - ya tenemos la respuesta del paso
                        pass
                return ToolLoopOutcome(
                    content=step.content or last_content,
                    steps=tuple(steps),
                    iterations=iterations,
                    stopped_reason="completed",
                    finish_reason=step.finish_reason,
                    prompt_tokens=prompt_tokens,
                    output_tokens=output_tokens,
                )
            # Ollama versions may omit opaque IDs. Give the antecedent and
            # observation the same turn-local identity before either is sent.
            calls = tuple(
                replace(call, id=call.id or f"turn_{iterations}_{index}")
                for index, call in enumerate(tuple(step.tool_calls)[:_MAX_TOOL_CALLS_PER_STEP])
            )
            if len({call.id for call in calls}) != len(calls):
                return ToolLoopOutcome(
                    content=last_content,
                    steps=tuple(steps),
                    iterations=iterations,
                    stopped_reason="error",
                    tool_error="El proveedor devolvio IDs de tools duplicados.",
                )
            history.append(ModelMessage(role="assistant", content=step.content, tool_calls=calls))
            for call in calls:
                manifest_names = {tool.name for tool in permitted_tools()}
                if call.name not in manifest_names:
                    steps.append(ToolLoopStep(index=len(steps), tool_name=call.name, status="blocked", output_chars=0))
                    history.append(self._observation(call, "Tool no expuesta en este turno.", is_error=True))
                    continue
                raise_if_cancelled()
                sanitized = _sanitize_tool_arguments(call)
                if web_tainted and call.name in TAINT_GATED_TOOLS:
                    return ToolLoopOutcome(
                        content=last_content,
                        steps=tuple(steps),
                        iterations=iterations,
                        stopped_reason="web_taint_blocked",
                        finish_reason=step.finish_reason,
                        prompt_tokens=prompt_tokens,
                        output_tokens=output_tokens,
                        tool_error=block_message(call.name, sanitized),
                    )
                call_key = (call.name, json.dumps(sanitized, sort_keys=True, ensure_ascii=False))
                if call_key in seen_calls and not self._spec_has_side_effects(call.name):
                    # Loop-breaker: la misma lectura exacta otra vez no aporta;
                    # se responde con una nota de direccion sin re-ejecutar.
                    self._notify_step_progress(on_step_progress, iterations, limit, call.name, "running")
                    steps.append(ToolLoopStep(index=len(steps), tool_name=call.name, status="blocked", output_chars=0))
                    history.append(self._observation(call, _REPEATED_CALL_NOTE, is_error=False))
                    self._notify_step_progress(on_step_progress, iterations, limit, call.name, "blocked")
                    continue
                self._notify_step_progress(on_step_progress, iterations, limit, call.name, "running")
                try:
                    result = self._registry.execute(call.name, _source=_TOOL_SOURCE, **tool_context, **sanitized)
                except Exception:  # noqa: BLE001 - execute ya encapsula; doble red de seguridad
                    steps.append(ToolLoopStep(index=len(steps), tool_name=call.name, status="failed", output_chars=0))
                    history.append(self._observation(call, "Ejecucion de tool fallo.", is_error=True))
                    self._notify_step_progress(on_step_progress, iterations, limit, call.name, "failed")
                    continue
                if turn_workspace is not None:
                    turn_workspace.record(call.name, f"{iterations}:{len(steps)}", result)
                blocked_reason = str(result.blocked_reason or "")
                if result.status == "blocked" and (
                    result.requires_approval or blocked_reason.startswith("approval_required")
                ):
                    # CERO auto-aprobaciones: el turno termina esperando al host,
                    # igual que el runtime de jobs ante una aprobacion pendiente.
                    result_artifacts = result.artifacts if isinstance(result.artifacts, dict) else {}
                    return ToolLoopOutcome(
                        content=last_content,
                        steps=tuple(steps),
                        iterations=iterations,
                        stopped_reason="approval_required",
                        finish_reason=step.finish_reason,
                        prompt_tokens=prompt_tokens,
                        output_tokens=output_tokens,
                        blocked_call=BlockedNativeCall(
                            call_id=call.id,
                            name=call.name,
                            arguments=dict(sanitized),
                            preview=str(result_artifacts.get("preview", "") or ""),
                            strict=bool(result_artifacts.get("strict", False)),
                            blocked_reason=blocked_reason,
                            capability_mode=current_capabilities().mode,
                            read_only=current_capabilities().read_only,
                            skill_snapshots=capture_skill_snapshots(),
                        ),
                    )
                is_error = result.status != "ok"
                web_tainted = web_tainted or (guard and not is_error and call.name in WEB_TOOL_NAMES)
                observation, budget_left = self._bounded_observation(
                    str(result.output), observation_budget, recoverable=OBSERVATION_TOOL_NAMES <= manifest_names
                )
                observation_budget = budget_left
                step_status = "ok" if not is_error else ("failed" if result.status == "failed" else "blocked")
                steps.append(
                    ToolLoopStep(
                        index=len(steps),
                        tool_name=call.name,
                        status=step_status,
                        output_chars=len(observation),
                    )
                )
                history.append(self._observation(call, observation, is_error=is_error))
                if self._spec_has_side_effects(call.name):
                    if not is_error:
                        # El mundo cambio: las lecturas previas son stale y deben
                        # poder repetirse (el ciclo editar->probar queda intacto).
                        seen_calls.clear()
                else:
                    seen_calls.setdefault(call_key, len(steps))
                self._notify_step_progress(on_step_progress, iterations, limit, call.name, step_status)
        # Presupuesto de iteraciones agotado: una llamada final SIN tools para
        # forzar respuesta textual (el modelo ya no puede posponer). Esta
        # llamada nunca produce tool_calls: es el unico paso que streamea.
        try:
            final = (
                initial_step
                if initial_step is not None
                else self._step_caller(self._with_todo_context(history), (), streaming=True)
            )
            return ToolLoopOutcome(
                content=final.content or last_content,
                steps=tuple(steps),
                iterations=iterations,
                stopped_reason="max_iterations",
                finish_reason=final.finish_reason,
                prompt_tokens=prompt_tokens + final.prompt_tokens,
                output_tokens=output_tokens + final.output_tokens,
            )
        except (CloudFallbackApprovalRequired, EgressApprovalRequired) as required:
            pause(required, "final")
            raise
        except Exception:  # noqa: BLE001
            return ToolLoopOutcome(
                content=last_content,
                steps=tuple(steps),
                iterations=iterations,
                stopped_reason="error",
                finish_reason=last_finish_reason,
                prompt_tokens=prompt_tokens,
                output_tokens=output_tokens,
            )

    def _with_todo_context(self, history: list[ModelMessageInput]) -> list[ModelMessageInput]:
        todos = active_todo_context(self._registry)
        return [*history, {"role": "user", "content": todos}] if todos else list(history)

    def _spec_has_side_effects(self, name: str) -> bool:
        return tool_has_side_effects(self._registry, name)

    @staticmethod
    def _notify_step_progress(
        on_step_progress: Callable[[int, int, str, str], None] | None,
        iteration: int,
        limit: int,
        tool_name: str,
        status: str,
    ) -> None:
        if on_step_progress is None:
            return
        try:
            on_step_progress(iteration, limit, tool_name, status)
        except Exception:  # noqa: BLE001 - telemetria best-effort, nunca tumba el turno
            pass

    def _observation(self, call: ToolCall, text: str, *, is_error: bool) -> ModelMessageInput:
        return ModelMessage(
            role="tool",
            content=(ToolResultContent(tool_call_id=call.id or f"idx-{call.name}", content=text, is_error=is_error),),
        )

    def _bounded_observation(self, raw: str, budget_left: int, *, recoverable: bool = False) -> tuple[str, int]:
        """Observacion redactada con presupuesto individual y acumulado.

        El recorte siempre avisa (sufijo explicito), nunca silencioso.
        """

        redacted = self._redactor(raw)
        if recoverable and len(redacted) > _OBSERVATION_MAX_CHARS:
            ref = retain_observation(redacted)
            if ref is not None:
                stored = f", {ref.retained_bytes} bytes guardados" if ref.retained_bytes < ref.bytes else ""
                marker = f"\n[Salida larga: {ref.obs_id}, {ref.chars} caracteres, {ref.bytes} bytes{stored}.]"
                preview = redacted[: max(0, min(budget_left - len(marker), 600))]
                return preview + marker, max(0, budget_left - len(preview) - len(marker))
        if budget_left <= 0:
            clipped = redacted[:_OBSERVATION_STARVED_CHARS]
            if len(redacted) > len(clipped):
                clipped = f"{clipped}\n[... presupuesto de observaciones agotado ...]"
            return clipped, budget_left
        if len(redacted) <= _OBSERVATION_MAX_CHARS and len(redacted) <= budget_left:
            return redacted, budget_left - len(redacted)
        limit = min(_OBSERVATION_MAX_CHARS, budget_left)
        return f"{redacted[:limit]}\n[... observacion recortada ...]", max(0, budget_left - limit)
