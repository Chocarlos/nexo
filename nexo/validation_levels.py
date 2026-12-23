from __future__ import annotations

from dataclasses import dataclass
from enum import IntEnum

from nexo.contracts import ReasoningEffort


class ValidationLevel(IntEnum):
    """Explicit post-patch validation depth.

    LEVEL_0 — format/response/structure, no obvious errors.
    LEVEL_1 — safe paths, applicable patch, sensitive files protected, policy ok.
    LEVEL_2 — focused tests / bug reproduction for the concrete change.
    LEVEL_3 — broad suite, cross-module integration, relevant regressions.
    LEVEL_4 — LSP/lint/type-check/build + semantic review + risk + objective met.
    """

    LEVEL_0 = 0
    LEVEL_1 = 1
    LEVEL_2 = 2
    LEVEL_3 = 3
    LEVEL_4 = 4

    @property
    def label(self) -> str:
        return f"VALIDATION_LEVEL_{int(self)}"


# Modules with a history of regressions / high blast radius. A change here
# pushes the floor up regardless of diff size.
_CRITICAL_MODULE_MARKERS = (
    "agent_runtime",
    "response_cycle",
    "patcher",
    "risk_policy",
    "safety_monitor",
    "repair_loop",
    "pipeline",
    "router",
    "jobs",
    "validator",
    "post_patch",
    "validation_levels",
    "patch_record",
)


@dataclass(frozen=True)
class ValidationDecision:
    level: ValidationLevel
    reason: str
    run_focused_tests: bool
    run_full_suite: bool
    require_structural: bool
    require_semantic_review: bool
    require_policy_check: bool
    requires_lsp: bool

    def to_dict(self) -> dict[str, object]:
        return {
            "level": int(self.level),
            "level_label": self.level.label,
            "reason": self.reason,
            "run_focused_tests": self.run_focused_tests,
            "run_full_suite": self.run_full_suite,
            "require_structural": self.require_structural,
            "require_semantic_review": self.require_semantic_review,
            "require_policy_check": self.require_policy_check,
            "requires_lsp": self.requires_lsp,
        }


def _is_critical_path(path: str) -> bool:
    normalized = path.replace("\\", "/").lower()
    return any(marker in normalized for marker in _CRITICAL_MODULE_MARKERS)


def _touches_sensitive(paths: tuple[str, ...]) -> bool:
    from nexo.risk_policy import ProjectRiskPolicy

    return any(ProjectRiskPolicy.is_sensitive_path(path) for path in paths)


class ValidationLevelSelector:
    """Maps task characteristics to the minimum validation level.

    Mapping (contract):
    - explicacion/analisis        -> LEVEL_0
    - patch simple                -> LEVEL_1 (+ focused tests if any)
    - bugfix                      -> LEVEL_2
    - refactor multiarchivo       -> LEVEL_3
    - cambio critico o sensible   -> LEVEL_4

    Inputs that raise the level: risk class, sensitive files, modules with
    failure history, diff size, effective policy, agent profile, effort.
    """

    def select(
        self,
        *,
        task_kind: str = "general",
        risk_level: str = "normal",
        modified_paths: tuple[str, ...] = (),
        diff_line_count: int = 0,
        effort: ReasoningEffort | str = ReasoningEffort.MEDIUM,
        failure_history: tuple[str, ...] = (),
        agent_profile_floor: ValidationLevel | int | None = None,
        sensitive_override: bool | None = None,
    ) -> ValidationDecision:
        effort_value = effort.value if isinstance(effort, ReasoningEffort) else str(effort or "medium").lower().strip()
        kind = (task_kind or "general").lower().strip()
        risk = (risk_level or "normal").lower().strip()

        reasons: list[str] = []
        level = ValidationLevel.LEVEL_0

        if kind in {"explicacion", "explanation", "analisis", "analysis", "question", "simple_answer"}:
            level = ValidationLevel.LEVEL_0
            reasons.append("tarea de explicacion/analisis sin cambios")
        elif kind in {"refactor", "refactor_multiarchivo", "migration", "migracion"}:
            level = ValidationLevel.LEVEL_3
            reasons.append("refactor/migracion multiarchivo")
        elif kind in {"bugfix", "fix", "debug", "stack_trace_o_error", "fix_request"}:
            level = ValidationLevel.LEVEL_2
            reasons.append("bugfix con verificacion focalizada")
        elif kind in {"patch", "code_edit", "patch_simple"}:
            level = ValidationLevel.LEVEL_1
            reasons.append("patch simple")
        else:
            level = ValidationLevel.LEVEL_1 if modified_paths else ValidationLevel.LEVEL_0
            reasons.append("tarea general")

        if modified_paths and len(modified_paths) >= 4:
            if level < ValidationLevel.LEVEL_3:
                level = ValidationLevel.LEVEL_3
                reasons.append(f"cambio multiarchivo ({len(modified_paths)} archivos)")

        if diff_line_count >= 250:
            if level < ValidationLevel.LEVEL_3:
                level = ValidationLevel.LEVEL_3
                reasons.append(f"diff grande ({diff_line_count} lineas)")

        if any(_is_critical_path(path) for path in modified_paths):
            level = ValidationLevel.LEVEL_4
            reasons.append("modulo critico modificado")

        is_sensitive = sensitive_override
        if is_sensitive is None:
            is_sensitive = _touches_sensitive(modified_paths)
        if is_sensitive:
            level = ValidationLevel.LEVEL_4
            reasons.append("archivo sensible afectado")

        if risk in {"high", "dangerous", "sensitive", "critical"}:
            level = ValidationLevel.LEVEL_4
            reasons.append(f"riesgo {risk}")

        if failure_history:
            if level < ValidationLevel.LEVEL_3:
                level = ValidationLevel.LEVEL_3
            reasons.append("historial de fallos en modulos afectados")

        if effort_value in {"xhigh"} and level < ValidationLevel.LEVEL_4:
            level = ValidationLevel.LEVEL_4
            reasons.append("effort xhigh exige cobertura maxima")
        elif effort_value in {"high"} and level < ValidationLevel.LEVEL_3 and modified_paths:
            level = ValidationLevel.LEVEL_3
            reasons.append("effort alto eleva validacion")

        if agent_profile_floor is not None:
            floor = ValidationLevel(int(agent_profile_floor))
            if level < floor:
                level = floor
                reasons.append(f"perfil de agente exige minimo {floor.label}")

        return ValidationDecision(
            level=level,
            reason="; ".join(dict.fromkeys(reasons)),
            run_focused_tests=level >= ValidationLevel.LEVEL_2,
            run_full_suite=level >= ValidationLevel.LEVEL_3,
            require_structural=level >= ValidationLevel.LEVEL_1,
            require_semantic_review=level >= ValidationLevel.LEVEL_4,
            require_policy_check=level >= ValidationLevel.LEVEL_1,
            requires_lsp=level >= ValidationLevel.LEVEL_4,
        )


def level_from_value(value: object, default: ValidationLevel = ValidationLevel.LEVEL_1) -> ValidationLevel:
    try:
        return ValidationLevel(int(value))  # type: ignore[arg-type]
    except (ValueError, TypeError):
        text = str(value or "").strip().upper().replace("VALIDATION_LEVEL_", "")
        try:
            return ValidationLevel(int(text))
        except (ValueError, TypeError):
            return default
