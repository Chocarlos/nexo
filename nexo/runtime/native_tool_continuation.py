"""Continuacion nativa server-owned comun a CLI, HTTP, TUI y Desktop."""

from __future__ import annotations

import json
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import replace
from pathlib import Path
from typing import Any, cast

from nexo.contracts import ReasoningEffort
from nexo.execution_capabilities import capability_scope
from nexo.mcp_runtime import McpRuntimeRegistry
from nexo.model_targets import ModelTarget, ModelTargetBinding, ModelTargetOrigin, ModelTargetScope, model_target_id
from nexo.native_tool_state import NativeToolApprovalRequired, NativeToolLoopError, NativeToolWebTaintBlocked
from nexo.skills.execution import enforcement_mode, scope_for_job
from nexo.skills.execution_context import skill_scopes
from nexo.tool_schemas import registry_tool_definitions
from nexo.tools import AgentToolRegistry
from nexo.turn_tool_loop import ToolLoopStepResult, TurnToolLoop


@contextmanager
def native_cloud_scope(runtime: Any, job: Any, snapshot: Any) -> Iterator[AgentToolRegistry | None]:
    checkpoint = getattr(snapshot, "native_loop", None)
    if checkpoint is None:
        yield None
        return
    ranks = {"off": 0, "audit": 1, "enforce": 2}
    if ranks[enforcement_mode()] < ranks[checkpoint.skill_enforcement]:
        raise NativeToolLoopError("La politica de Skills se debilito durante la pausa; no se reanudo el intento.")
    executor = getattr(runtime, "executor", None)
    resolver: Any = getattr(executor, "_effective_action_executor", None)
    if not callable(resolver):
        raise NativeToolLoopError("No hay executor propietario para reanudar herramientas nativas.")
    owner, error = cast("tuple[Any, Any]", resolver(job))
    if error:
        raise NativeToolLoopError(f"El workspace propietario no esta disponible: {error}")
    registry = getattr(owner, "tool_registry", None)
    root = getattr(getattr(getattr(owner, "project_context", None), "profile", None), "root_path", None)
    if not isinstance(registry, (AgentToolRegistry, McpRuntimeRegistry)) or root is None:
        raise NativeToolLoopError("No hay registry/workspace propietario para reanudar herramientas nativas.")
    # La fachada de produccion conserva discovery/fences y delega al registry
    # base; desenvolverla perderia las herramientas MCP y su aprobacion host.
    registry = cast(AgentToolRegistry, registry)
    root = Path(root).resolve(strict=True)
    scopes = []
    expected = {
        "skill_workspace",
        "mission_mode",
        "skill_ids",
        "skill_digests",
        "skill_allowed_tools",
        "skill_runtime_error",
    }
    for encoded in checkpoint.skill_snapshots:
        artifacts = json.loads(encoded)
        if set(artifacts) != expected:
            raise NativeToolLoopError("El snapshot privado de Skills es invalido.")
        scopes.append(scope_for_job(replace(job, artifacts=artifacts), registry, root))
    scopes.append(scope_for_job(job, registry, root))
    if any(scope.invalid_reason for scope in scopes):
        raise NativeToolLoopError("Una Skill fue revocada o cambio durante la pausa; no se reanudo el intento.")
    with (
        capability_scope(artifacts=job.artifacts),
        capability_scope(checkpoint.capability_mode, artifacts={"execution_read_only": checkpoint.read_only}),
        skill_scopes(tuple(scopes)),
    ):
        live = {tool.name: tool for tool in registry_tool_definitions(registry, limit=1024)}
        if any(live.get(tool.name) != tool for tool in checkpoint.tools):
            raise NativeToolLoopError("El manifiesto de herramientas cambio durante la pausa.")
        yield registry


def continue_native_result(
    runtime: Any, job: Any, snapshot: Any, result: Any, registry: AgentToolRegistry | None
) -> Any:
    checkpoint = getattr(snapshot, "native_loop", None)
    if checkpoint is None:
        if getattr(result, "tool_calls", ()):
            raise NativeToolLoopError("La respuesta contiene herramientas sin un checkpoint nativo autorizado.")
        return result
    if registry is None:
        raise NativeToolLoopError("Falta el registry propietario del checkpoint.")
    if checkpoint.phase == "final" and result.tool_calls:
        raise NativeToolLoopError("El proveedor devolvio herramientas durante la fase final sin herramientas.")
    caller = runtime.model_caller
    profile = caller.model_registry.resolve(snapshot.selected_cloud_profile)
    binding = ModelTargetBinding(
        ModelTarget(
            model_target_id(profile.provider, profile.model),
            profile.provider,
            profile.model,
            profile.model,
            ModelTargetOrigin.CONFIGURED,
            ModelTargetScope.CLOUD,
            True,
        ),
        profile_alias=snapshot.selected_cloud_profile,
    )
    effort = ReasoningEffort(snapshot.reasoning_effort) if snapshot.reasoning_effort else None

    def step(messages, tools, *, streaming=False):  # la reanudacion no tiene destino de streaming
        called = caller.call_model(
            messages,
            snapshot.selected_cloud_profile,
            tools=tools,
            reasoning_effort=effort,
            model_target_binding=binding,
            target_allow_runtime_switching=False,
        )
        return ToolLoopStepResult(
            called.response, tuple(called.tool_calls), called.finish_reason, called.prompt_tokens, called.output_tokens
        )

    outcome = TurnToolLoop(step_caller=step, registry=registry).run(
        list(snapshot.messages),
        checkpoint.tools,
        checkpoint=checkpoint,
        live_definitions=lambda: registry_tool_definitions(registry, limit=1024),
        initial_step=ToolLoopStepResult(
            result.response, tuple(result.tool_calls), result.finish_reason, result.prompt_tokens, result.output_tokens
        ),
    )
    if outcome.stopped_reason == "approval_required":
        raise NativeToolApprovalRequired("Una herramienta requiere aprobación.")
    if outcome.stopped_reason == "web_taint_blocked":
        raise NativeToolWebTaintBlocked(outcome.tool_error)
    if outcome.stopped_reason == "error":
        raise NativeToolLoopError(outcome.tool_error or "El ciclo de herramientas no pudo concluir.")
    content = outcome.content
    if outcome.stopped_reason == "max_iterations":
        content = f"{content}\n\nEl ciclo de herramientas alcanzo el limite de iteraciones.".strip()
    if not content.strip():
        raise NativeToolLoopError("El proveedor no devolvio una conclusion despues de las herramientas.")
    latest = runtime.job_store.get(job.job_id)
    artifacts = dict(latest.artifacts)
    artifacts["native_tool_loop_result"] = {
        "iterations": outcome.iterations,
        "tool_steps": len(outcome.steps),
        "stopped_reason": outcome.stopped_reason,
        "prompt_tokens": outcome.prompt_tokens,
        "output_tokens": outcome.output_tokens,
    }
    runtime.job_store.save(replace(latest, artifacts=artifacts))
    return replace(
        result,
        response=content,
        tool_calls=(),
        finish_reason=outcome.finish_reason,
        prompt_tokens=outcome.prompt_tokens,
        output_tokens=outcome.output_tokens,
    )
