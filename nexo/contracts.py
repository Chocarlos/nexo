from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Any

from nexo.input_validation import optional_bool

HONESTY_CONSTRAINT = (
    "No afirmar ejecucion, cambios aplicados o archivos modificados si no se realizaron de verdad, "
    "ni diagnosticos no observados en la evidencia local recuperada."
)

JsonDict = dict[str, Any]


class ReasoningEffort(str, Enum):
    NONE = "none"
    LOW = "low"
    MEDIUM = "medium"
    HIGH = "high"
    XHIGH = "xhigh"

    @classmethod
    def default(cls) -> ReasoningEffort:
        return cls.MEDIUM

    @classmethod
    def from_value(cls, raw_value: str | None) -> ReasoningEffort | None:
        if raw_value is None:
            return None
        normalized = str(raw_value).strip().lower()
        for effort in cls:
            if effort.value == normalized:
                return effort
        return None

    @property
    def max_loop_iterations(self) -> int:
        return effort_to_budget(self).max_loop_iterations

    @property
    def max_dependency_depth(self) -> int:
        return effort_to_budget(self).max_dependency_depth

    @property
    def max_dependency_files(self) -> int:
        return effort_to_budget(self).max_file_budget

    @property
    def max_repair_iterations(self) -> int:
        return effort_to_budget(self).repair_attempts

    @property
    def reasoning_budget_ratio(self) -> float:
        return effort_to_budget(self).reasoning_token_fraction

    @property
    def conditional_dependency_depth(self) -> int:
        return effort_to_budget(self).conditional_dependency_depth

    @property
    def max_evidence_items(self) -> int:
        return effort_to_budget(self).max_evidence_items

    @property
    def prepass_actions(self) -> int:
        return effort_to_budget(self).prepass_actions

    @property
    def requires_hypothesis_pass(self) -> bool:
        return effort_to_budget(self).requires_hypothesis_pass

    @property
    def requires_adversarial_review(self) -> bool:
        return effort_to_budget(self).requires_adversarial_review

    @property
    def requires_completion_checklist(self) -> bool:
        return effort_to_budget(self).requires_completion_checklist

    @property
    def requires_test_mapping(self) -> bool:
        return effort_to_budget(self).requires_test_mapping

    @property
    def allow_multi_window_context(self) -> bool:
        return effort_to_budget(self).allow_multi_window_context

    @property
    def early_stop_confidence(self) -> float:
        return effort_to_budget(self).early_stop_confidence


@dataclass(frozen=True)
class EffortBudget:
    max_loop_iterations: int
    max_dependency_depth: int
    max_file_budget: int
    repair_attempts: int
    reasoning_token_fraction: float
    conditional_dependency_depth: int = 0
    max_evidence_items: int = 12
    prepass_actions: int = 0
    requires_hypothesis_pass: bool = False
    requires_adversarial_review: bool = False
    requires_completion_checklist: bool = False
    requires_test_mapping: bool = False
    allow_multi_window_context: bool = False
    early_stop_confidence: float = 1.01


def effort_to_budget(effort: ReasoningEffort) -> EffortBudget:
    return {
        ReasoningEffort.NONE: EffortBudget(0, 0, 4, 0, 0.25, 0, 4, 0, False, False, False, False, False, 1.01),
        ReasoningEffort.LOW: EffortBudget(1, 1, 8, 1, 0.40, 1, 8, 1, False, False, False, False, False, 0.95),
        ReasoningEffort.MEDIUM: EffortBudget(2, 2, 12, 2, 0.60, 2, 16, 1, False, False, False, False, False, 0.90),
        ReasoningEffort.HIGH: EffortBudget(3, 3, 16, 3, 0.80, 3, 24, 2, False, False, False, False, False, 0.88),
        ReasoningEffort.XHIGH: EffortBudget(6, 3, 24, 4, 1.00, 4, 32, 6, True, True, True, True, True, 0.86),
    }[effort]


@dataclass(frozen=True)
class StrategyDecision:
    expand_dependencies_immediately: bool
    load_related_tests: bool
    preferred_model_alias: str
    max_loop_iterations: int
    response_style: str
    risk_paths: tuple[str, ...]
    reasoning_effort: ReasoningEffort
    conditional_dependency_depth: int = 0
    max_evidence_items: int = 12
    prepass_actions: int = 0
    requires_hypothesis_pass: bool = False
    requires_adversarial_review: bool = False
    requires_completion_checklist: bool = False
    requires_test_mapping: bool = False
    allow_multi_window_context: bool = False
    early_stop_confidence: float = 1.01


@dataclass(frozen=True)
class PipelineSubtask:
    key: str
    objective: str
    status: str = "pending"
    detail: str = ""

    def to_dict(self) -> dict[str, str]:
        return {
            "key": self.key,
            "objective": self.objective,
            "status": self.status,
            "detail": self.detail,
        }

    @classmethod
    def from_dict(cls, payload: JsonDict) -> PipelineSubtask:
        return cls(
            key=str(payload.get("key", "")),
            objective=str(payload.get("objective", "")),
            status=str(payload.get("status", "pending")),
            detail=str(payload.get("detail", "")),
        )


@dataclass(frozen=True)
class ProgressUpdate:
    stage: str
    message: str
    iteration: int = 0

    def to_dict(self) -> JsonDict:
        return {
            "stage": self.stage,
            "message": self.message,
            "iteration": self.iteration,
        }

    @classmethod
    def from_dict(cls, payload: JsonDict) -> ProgressUpdate:
        return cls(
            stage=str(payload.get("stage", "")),
            message=str(payload.get("message", "")),
            iteration=int(payload.get("iteration", 0) or 0),
        )


@dataclass(frozen=True)
class TaskRuntimeState:
    status: str
    current_step: str
    loop_iteration: int
    read_paths: tuple[str, ...] = ()
    completed_steps: tuple[str, ...] = ()
    subtasks: tuple[PipelineSubtask, ...] = ()
    dynamic_context: tuple[str, ...] = ()

    def to_dict(self) -> JsonDict:
        return {
            "status": self.status,
            "current_step": self.current_step,
            "loop_iteration": self.loop_iteration,
            "read_paths": list(self.read_paths),
            "completed_steps": list(self.completed_steps),
            "subtasks": [item.to_dict() for item in self.subtasks],
            "dynamic_context": list(self.dynamic_context),
        }

    @classmethod
    def from_dict(cls, payload: JsonDict | None) -> TaskRuntimeState | None:
        if not payload:
            return None
        raw_subtasks = payload.get("subtasks", [])
        subtasks = tuple(PipelineSubtask.from_dict(item) for item in raw_subtasks if isinstance(item, dict))
        return cls(
            status=str(payload.get("status", "")),
            current_step=str(payload.get("current_step", "")),
            loop_iteration=int(payload.get("loop_iteration", 0) or 0),
            read_paths=tuple(str(item) for item in payload.get("read_paths", []) or []),
            completed_steps=tuple(str(item) for item in payload.get("completed_steps", []) or []),
            subtasks=subtasks,
            dynamic_context=tuple(str(item) for item in payload.get("dynamic_context", []) or []),
        )


@dataclass(frozen=True)
class PendingPlan:
    original_input: str
    effective_query: str
    summary: str
    kind: str
    output_paths: tuple[str, ...] = ()
    adjustment: str = ""
    title: str = ""
    objective: str = ""
    source_research_id: str = ""
    tasks: tuple[str, ...] = ()
    affected_paths: tuple[str, ...] = ()
    risk_level: str = ""
    suggested_effort: str = ""
    verification_steps: tuple[str, ...] = ()
    success_criteria: tuple[str, ...] = ()
    created_at: str = ""
    origin_mode: str = ""

    def __post_init__(self) -> None:
        from nexo.execution_capabilities import current_capabilities

        cap = current_capabilities()
        if cap.read_only:
            object.__setattr__(self, "origin_mode", cap.mode or "PLAN")

    def to_dict(self) -> JsonDict:
        return {
            "original_input": self.original_input,
            "effective_query": self.effective_query,
            "summary": self.summary,
            "kind": self.kind,
            "output_paths": list(self.output_paths),
            "adjustment": self.adjustment,
            "title": self.title,
            "objective": self.objective,
            "source_research_id": self.source_research_id,
            "tasks": list(self.tasks),
            "affected_paths": list(self.affected_paths),
            "risk_level": self.risk_level,
            "suggested_effort": self.suggested_effort,
            "verification_steps": list(self.verification_steps),
            "success_criteria": list(self.success_criteria),
            "created_at": self.created_at,
            **({"origin_mode": self.origin_mode} if self.origin_mode else {}),
        }

    @classmethod
    def from_dict(cls, payload: JsonDict | None) -> PendingPlan | None:
        if not payload:
            return None
        summary = str(payload.get("summary", "")).strip()
        original_input = str(payload.get("original_input", "")).strip()
        if not summary or not original_input:
            return None
        return cls(
            original_input=original_input,
            effective_query=str(payload.get("effective_query", "")),
            summary=summary,
            kind=str(payload.get("kind", "")),
            output_paths=tuple(str(item) for item in payload.get("output_paths", []) or []),
            adjustment=str(payload.get("adjustment", "")),
            title=str(payload.get("title", "")),
            objective=str(payload.get("objective", "")),
            source_research_id=str(payload.get("source_research_id", "")),
            tasks=tuple(str(item) for item in payload.get("tasks", []) or []),
            affected_paths=tuple(str(item) for item in payload.get("affected_paths", []) or []),
            risk_level=str(payload.get("risk_level", "")),
            suggested_effort=str(payload.get("suggested_effort", "")),
            verification_steps=tuple(str(item) for item in payload.get("verification_steps", []) or []),
            success_criteria=tuple(str(item) for item in payload.get("success_criteria", []) or []),
            created_at=str(payload.get("created_at", "")),
            origin_mode=str(payload.get("origin_mode", "")),
        )

    def with_adjustment(self, adjustment: str) -> PendingPlan:
        return PendingPlan(
            original_input=self.original_input,
            effective_query=self.effective_query,
            summary=self.summary,
            kind=self.kind,
            output_paths=self.output_paths,
            adjustment=adjustment,
            origin_mode=self.origin_mode,
            title=self.title,
            objective=self.objective,
            source_research_id=self.source_research_id,
            tasks=self.tasks,
            affected_paths=self.affected_paths,
            risk_level=self.risk_level,
            suggested_effort=self.suggested_effort,
            verification_steps=self.verification_steps,
            success_criteria=self.success_criteria,
            created_at=self.created_at,
        )


AGENT_RUNTIME_STATUSES = {
    "planning",
    "acting",
    "observing",
    "replanning",
    "validating",
    "awaiting_confirmation",
    "completed",
    "blocked",
    "failed",
}

ACTION_RESULT_STATUSES = {"success", "failed", "skipped", "blocked"}
HIGH_RISK_LEVELS = {"high", "dangerous", "confirm", "confirm_strict", "write"}


class AgentRuntimeStatus(str, Enum):
    PLANNING = "planning"
    ACTING = "acting"
    OBSERVING = "observing"
    REPLANNING = "replanning"
    VALIDATING = "validating"
    AWAITING_CONFIRMATION = "awaiting_confirmation"
    COMPLETED = "completed"
    BLOCKED = "blocked"
    FAILED = "failed"


@dataclass(frozen=True)
class AgentGoal:
    raw_user_input: str
    normalized_goal: str
    kind: str
    success_criteria: tuple[str, ...] = ()
    constraints: tuple[str, ...] = ()
    risk_level: str = "low"

    def to_dict(self) -> JsonDict:
        return {
            "raw_user_input": self.raw_user_input,
            "normalized_goal": self.normalized_goal,
            "kind": self.kind,
            "success_criteria": list(self.success_criteria),
            "constraints": list(self.constraints),
            "risk_level": self.risk_level,
        }

    @classmethod
    def from_dict(cls, payload: JsonDict | None) -> AgentGoal | None:
        if not payload:
            return None
        raw_user_input = str(payload.get("raw_user_input", "") or "")
        normalized_goal = str(payload.get("normalized_goal", "") or raw_user_input).strip()
        if not raw_user_input and not normalized_goal:
            return None
        return cls(
            raw_user_input=raw_user_input,
            normalized_goal=normalized_goal,
            kind=str(payload.get("kind", "general") or "general"),
            success_criteria=tuple(str(item) for item in payload.get("success_criteria", []) or []),
            constraints=tuple(str(item) for item in payload.get("constraints", []) or []),
            risk_level=str(payload.get("risk_level", "low") or "low"),
        )


@dataclass(frozen=True)
class AgentAction:
    name: str
    args: JsonDict = field(default_factory=dict)
    reason: str = ""
    expected_output: str = ""
    risk_level: str = "low"
    requires_confirmation: bool = False

    def __post_init__(self) -> None:
        if not self.name.strip():
            raise ValueError("AgentAction requiere name.")
        if self.risk_level.strip().lower() in HIGH_RISK_LEVELS and not self.requires_confirmation:
            object.__setattr__(self, "requires_confirmation", True)

    def to_dict(self) -> JsonDict:
        return {
            "name": self.name,
            "args": self.args,
            "reason": self.reason,
            "expected_output": self.expected_output,
            "risk_level": self.risk_level,
            "requires_confirmation": self.requires_confirmation,
        }

    @classmethod
    def from_dict(cls, payload: JsonDict | None) -> AgentAction | None:
        if not payload:
            return None
        args = payload.get("args", {})
        return cls(
            name=str(payload.get("name", "") or payload.get("action_type", "")),
            args=dict(args if isinstance(args, dict) else {}),
            reason=str(payload.get("reason", "")),
            expected_output=str(payload.get("expected_output", "")),
            risk_level=str(payload.get("risk_level", payload.get("risk_class", "low")) or "low"),
            requires_confirmation=optional_bool(payload, "requires_confirmation", default=False),
        )


@dataclass(frozen=True)
class ActionResult:
    action_name: str
    status: str
    output: str
    artifacts: JsonDict = field(default_factory=dict)
    error: str = ""

    def __post_init__(self) -> None:
        if self.status not in ACTION_RESULT_STATUSES:
            raise ValueError(f"Estado de ActionResult invalido: {self.status}")

    def to_dict(self) -> JsonDict:
        return {
            "action_name": self.action_name,
            "status": self.status,
            "output": self.output,
            "artifacts": self.artifacts,
            "error": self.error,
        }

    @classmethod
    def from_dict(cls, payload: JsonDict | None) -> ActionResult | None:
        if not payload:
            return None
        artifacts = payload.get("artifacts", {})
        return cls(
            action_name=str(payload.get("action_name", "")),
            status=str(payload.get("status", "failed") or "failed"),
            output=str(payload.get("output", "")),
            artifacts=dict(artifacts if isinstance(artifacts, dict) else {}),
            error=str(payload.get("error", "")),
        )


@dataclass(frozen=True)
class AgentDecision:
    next_action: AgentAction | None
    stop: bool
    reason: str
    confidence: float

    def to_dict(self) -> JsonDict:
        return {
            "next_action": self.next_action.to_dict() if self.next_action else None,
            "stop": self.stop,
            "reason": self.reason,
            "confidence": self.confidence,
        }

    @classmethod
    def from_dict(cls, payload: JsonDict | None) -> AgentDecision | None:
        if not payload:
            return None
        return cls(
            next_action=AgentAction.from_dict(
                payload.get("next_action") if isinstance(payload.get("next_action"), dict) else None
            ),
            stop=bool(payload.get("stop", False)),
            reason=str(payload.get("reason", "")),
            confidence=_bounded_confidence(payload.get("confidence", 0.0)),
        )


@dataclass(frozen=True)
class AgentRuntimeState:
    goal: AgentGoal | None = None
    current_plan: tuple[AgentAction, ...] = ()
    completed_actions: tuple[AgentAction, ...] = ()
    pending_actions: tuple[AgentAction, ...] = ()
    observations: tuple[ActionResult, ...] = ()
    blocked_reason: str = ""
    confidence: float = 0.0
    loop_iteration: int = 0
    status: str = AgentRuntimeStatus.PLANNING.value

    def __post_init__(self) -> None:
        if self.status not in AGENT_RUNTIME_STATUSES:
            raise ValueError(f"Estado agentic invalido: {self.status}")
        object.__setattr__(self, "confidence", _bounded_confidence(self.confidence))

    def to_dict(self) -> JsonDict:
        return {
            "goal": self.goal.to_dict() if self.goal else None,
            "current_plan": [action.to_dict() for action in self.current_plan],
            "completed_actions": [action.to_dict() for action in self.completed_actions],
            "pending_actions": [action.to_dict() for action in self.pending_actions],
            "observations": [observation.to_dict() for observation in self.observations],
            "blocked_reason": self.blocked_reason,
            "confidence": self.confidence,
            "loop_iteration": self.loop_iteration,
            "status": self.status,
        }

    @classmethod
    def from_dict(cls, payload: JsonDict | None) -> AgentRuntimeState | None:
        if not payload:
            return None
        return cls(
            goal=AgentGoal.from_dict(payload.get("goal") if isinstance(payload.get("goal"), dict) else None),
            current_plan=_actions_from_payload(payload.get("current_plan")),
            completed_actions=_actions_from_payload(payload.get("completed_actions")),
            pending_actions=_actions_from_payload(payload.get("pending_actions")),
            observations=_results_from_payload(payload.get("observations")),
            blocked_reason=str(payload.get("blocked_reason", "")),
            confidence=_bounded_confidence(payload.get("confidence", 0.0)),
            loop_iteration=int(payload.get("loop_iteration", 0) or 0),
            status=str(payload.get("status", AgentRuntimeStatus.PLANNING.value) or AgentRuntimeStatus.PLANNING.value),
        )


def _actions_from_payload(raw_value: object) -> tuple[AgentAction, ...]:
    if not isinstance(raw_value, list):
        return ()
    actions: list[AgentAction] = []
    for item in raw_value:
        parsed = AgentAction.from_dict(item if isinstance(item, dict) else None)
        if parsed:
            actions.append(parsed)
    return tuple(actions)


def _results_from_payload(raw_value: object) -> tuple[ActionResult, ...]:
    if not isinstance(raw_value, list):
        return ()
    results: list[ActionResult] = []
    for item in raw_value:
        parsed = ActionResult.from_dict(item if isinstance(item, dict) else None)
        if parsed:
            results.append(parsed)
    return tuple(results)


def _bounded_confidence(value: object) -> float:
    if not isinstance(value, (int, float, str)):
        return 0.0
    try:
        parsed = float(value)
    except (TypeError, ValueError):
        return 0.0
    return max(0.0, min(1.0, parsed))
