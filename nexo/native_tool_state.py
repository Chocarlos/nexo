"""Checkpoint privado del loop; no contiene autoridad para ejecutar herramientas."""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass, field
from typing import Any

from nexo.llm_providers.base import NonFallbackProviderError, ToolDefinition, snapshot_tool_definitions


class NativeToolLoopError(NonFallbackProviderError):
    """El loop no puede concluir ni ejecutar efectos adicionales de forma segura."""


@dataclass(frozen=True)
class BlockedNativeCall:
    """Llamada nativa bloqueada por permisos: lo minimo para registrarla como pendiente aprobable."""

    call_id: str
    name: str
    arguments: dict[str, Any]
    preview: str = ""
    strict: bool = False
    blocked_reason: str = ""
    capability_mode: str = ""
    read_only: bool = False
    skill_snapshots: tuple[str, ...] = ()


class NativeToolApprovalRequired(NativeToolLoopError):
    """La aprobacion de una herramienta pertenece al host, no al grant del modelo."""

    def __init__(self, message: str = "", blocked_call: BlockedNativeCall | None = None) -> None:
        super().__init__(message)
        self.blocked_call = blocked_call


class NativeToolWebTaintBlocked(NativeToolLoopError):
    """Tras contenido web en el turno se pidio un comando o borrado (guarda de contaminacion).

    No es una aprobacion pendiente: no hay entrada en la Bandeja. El mensaje dice que se pidio
    y que el usuario puede repetirlo en un mensaje nuevo."""


@dataclass(frozen=True)
class ToolLoopStep:
    index: int
    tool_name: str
    status: str
    output_chars: int
    requires_approval: bool = False


@dataclass(frozen=True)
class NativeToolCheckpoint:
    max_iterations: int
    iteration: int
    phase: str
    tools: tuple[ToolDefinition, ...]
    observation_budget: int
    steps: tuple[ToolLoopStep, ...] = ()
    prompt_tokens: int = 0
    output_tokens: int = 0
    last_content: str = ""
    last_finish_reason: str = ""
    capability_mode: str = ""
    read_only: bool = False
    skill_enforcement: str = "enforce"
    skill_snapshots: tuple[str, ...] = field(default_factory=tuple)

    def __post_init__(self) -> None:
        if type(self.max_iterations) is not int or not 1 <= self.max_iterations <= 12:
            raise ValueError("Limite original del loop invalido")
        if type(self.iteration) is not int or not 1 <= self.iteration <= self.max_iterations:
            raise ValueError("Cursor original del loop invalido")
        if self.phase not in {"tools", "final"} or (self.phase == "final" and self.iteration != self.max_iterations):
            raise ValueError("Fase original del loop invalida")
        for value in (self.observation_budget, self.prompt_tokens, self.output_tokens):
            if type(value) is not int or not 0 <= value <= 10**9:
                raise ValueError("Presupuesto nativo invalido")
        if self.observation_budget > 24_000 or len(self.steps) > 192 or len(self.skill_snapshots) > 32:
            raise ValueError("Checkpoint nativo excede sus limites")
        if type(self.read_only) is not bool or self.skill_enforcement not in {"off", "audit", "enforce"}:
            raise ValueError("Politica nativa invalida")
        if any(
            not isinstance(value, str) for value in (self.last_content, self.last_finish_reason, self.capability_mode)
        ):
            raise ValueError("Metadata nativa invalida")
        for item in self.skill_snapshots:
            if not isinstance(item, str) or len(item) > 64 * 1024 or not isinstance(json.loads(item), dict):
                raise ValueError("Snapshot de restricciones de Skill invalido")
        object.__setattr__(self, "tools", snapshot_tool_definitions(self.tools))
        object.__setattr__(self, "steps", tuple(self.steps))
        object.__setattr__(self, "skill_snapshots", tuple(self.skill_snapshots))

    def to_dict(self) -> dict[str, object]:
        return {"schema_version": 1, **asdict(self)}

    @classmethod
    def from_dict(cls, payload: object) -> NativeToolCheckpoint:
        fields = set(cls.__dataclass_fields__)
        if (
            not isinstance(payload, dict)
            or set(payload) != fields | {"schema_version"}
            or payload["schema_version"] != 1
        ):
            raise ValueError("Checkpoint nativo privado invalido")
        values = {key: payload[key] for key in fields}
        tools = values["tools"]
        steps = values["steps"]
        skills = values["skill_snapshots"]
        if (
            not isinstance(tools, (list, tuple))
            or not isinstance(steps, (list, tuple))
            or not isinstance(skills, (list, tuple))
        ):
            raise ValueError("Colecciones del checkpoint invalidas")
        parsed_tools: list[ToolDefinition] = []
        for tool in tools:
            if not isinstance(tool, dict) or set(tool) != {"name", "description", "parameters"}:
                raise ValueError("Manifiesto del checkpoint invalido")
            parsed_tools.append(ToolDefinition(**tool))
        parsed_steps: list[ToolLoopStep] = []
        for step in steps:
            if not isinstance(step, dict) or set(step) != set(ToolLoopStep.__dataclass_fields__):
                raise ValueError("Evidencia del checkpoint invalida")
            parsed_steps.append(ToolLoopStep(**step))
        values.update(tools=tuple(parsed_tools), steps=tuple(parsed_steps), skill_snapshots=tuple(skills))
        return cls(**values)


def capture_skill_snapshots() -> tuple[str, ...]:
    from nexo.skills.execution_context import current_skill_scopes

    return tuple(
        json.dumps(
            {
                "skill_workspace": str(scope.root),
                "mission_mode": scope.mode,
                "skill_ids": [record.manifest.skill_id for record in scope.records],
                "skill_digests": {record.manifest.skill_id: record.digest_sha256 for record in scope.records},
                "skill_allowed_tools": list(scope.allowed_tools) if scope.allowed_tools is not None else None,
                "skill_runtime_error": scope.invalid_reason,
            },
            sort_keys=True,
            separators=(",", ":"),
        )
        for scope in current_skill_scopes()
    )
