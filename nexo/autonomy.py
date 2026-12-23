from __future__ import annotations

import json
import logging
import re
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from enum import Enum
from pathlib import Path

from nexo.cancellation import OperationCancelled
from nexo.intent_classifier import IntentClassification, IntentKind
from nexo.job_memory import memory_from_job, modified_paths_from_memory
from nexo.jobs import new_job_id, utc_now
from nexo.mission_mode import mode_profile_for_objective
from nexo.mission_state import can_transition_unified
from nexo.mission_todo import MissionTodo, build_default_todos, serialize_todos, update_todos_for_job
from nexo.objective_evaluator import ObjectiveEvaluator as EvidenceObjectiveEvaluator
from nexo.storage import JsonlStore, atomic_write_json

LOGGER = logging.getLogger(__name__)
_MISSION_ID_RE = re.compile(r"mission_[0-9a-f]{12}")


def _looks_like_test_command(command: str) -> bool:
    normalized = command.lower()
    return any(marker in normalized for marker in ("pytest", "unittest", "test_clean.py", "test_phases.py"))


class MissionStatus(str, Enum):
    CREATED = "created"
    UNDERSTANDING = "understanding"
    PLANNING = "planning"
    GATHERING_CONTEXT = "gathering_context"
    EXECUTING = "executing"
    PATCHING = "patching"
    VALIDATING = "validating"
    REPAIRING = "repairing"
    AWAITING_APPROVAL = "awaiting_approval"
    COMPLETED = "completed"
    PARTIALLY_COMPLETED = "partially_completed"
    BLOCKED = "blocked"
    FAILED = "failed"
    CANCELLED = "cancelled"


class AutonomyLevel(str, Enum):
    ASSISTED = "assisted"
    SAFE_AUTO = "safe_auto"
    HIGH_AUTO = "high_auto"


@dataclass(frozen=True)
class MissionStep:
    name: str
    status: str = "pending"
    detail: str = ""

    def to_dict(self) -> dict[str, object]:
        return {"name": self.name, "status": self.status, "detail": self.detail}

    @classmethod
    def from_dict(cls, payload: dict[str, object]) -> MissionStep:
        return cls(
            name=str(payload.get("name", "")),
            status=str(payload.get("status", "pending")),
            detail=str(payload.get("detail", "")),
        )


@dataclass(frozen=True)
class MissionDecision:
    decision: str
    reason: str = ""
    created_at: str = field(default_factory=utc_now)

    def to_dict(self) -> dict[str, object]:
        return {"decision": self.decision, "reason": self.reason, "created_at": self.created_at}


@dataclass(frozen=True)
class MissionToolCall:
    name: str
    status: str
    artifacts: dict[str, object] = field(default_factory=dict)
    created_at: str = field(default_factory=utc_now)

    def to_dict(self) -> dict[str, object]:
        return {"name": self.name, "status": self.status, "artifacts": self.artifacts, "created_at": self.created_at}


@dataclass(frozen=True)
class MissionApproval:
    reason: str
    action: str
    risk: str
    status: str = "pending"

    def to_dict(self) -> dict[str, object]:
        return {"reason": self.reason, "action": self.action, "risk": self.risk, "status": self.status}


@dataclass(frozen=True)
class MissionWorkingMemory:
    observations: tuple[str, ...] = ()

    def add(self, observation: str) -> MissionWorkingMemory:
        return replace(self, observations=(*self.observations, observation))


@dataclass(frozen=True)
class AgentMission:
    mission_id: str
    objective: str
    original_user_input: str
    status: str = MissionStatus.CREATED.value
    autonomy_level: str = AutonomyLevel.SAFE_AUTO.value
    reasoning_effort: str = "high"
    mission_mode: str = ""
    mission_mode_sequence: tuple[str, ...] = ()
    created_at: str = field(default_factory=utc_now)
    updated_at: str = field(default_factory=utc_now)
    plan: tuple[str, ...] = ()
    current_phase: str = ""
    steps: tuple[MissionStep, ...] = ()
    todos: tuple[MissionTodo, ...] = ()
    tool_calls: tuple[MissionToolCall, ...] = ()
    decisions: tuple[MissionDecision, ...] = ()
    files_read: tuple[str, ...] = ()
    files_modified: tuple[str, ...] = ()
    commands_run: tuple[str, ...] = ()
    tests_run: tuple[str, ...] = ()
    patches_proposed: tuple[dict[str, object], ...] = ()
    patches_applied: tuple[dict[str, object], ...] = ()
    rollbacks: tuple[dict[str, object], ...] = ()
    repair_attempts: int = 0
    approvals_required: tuple[MissionApproval, ...] = ()
    blocked_reason: str = ""
    final_summary: str = ""
    objective_completed: bool = False
    final_confidence: float = 0.0

    @classmethod
    def create(
        cls,
        *,
        objective: str,
        original_user_input: str,
        autonomy_level: str = AutonomyLevel.SAFE_AUTO.value,
        reasoning_effort: str = "high",
        mission_mode: str = "",
        expected_actions: tuple[str, ...] = (),
    ) -> AgentMission:
        profile = mode_profile_for_objective(
            objective,
            mode_hint=mission_mode,
            autonomous=autonomy_level in {AutonomyLevel.SAFE_AUTO.value, AutonomyLevel.HIGH_AUTO.value},
            expected_actions=expected_actions,
        )
        plan = (
            "Entender objetivo",
            "Inspeccionar contexto local",
            "Ejecutar acciones internas seguras",
            "Validar resultado",
            "Cerrar con resumen verificable",
        )
        return cls(
            mission_id=new_job_id("mission"),
            objective=objective.strip(),
            original_user_input=original_user_input.strip(),
            autonomy_level=autonomy_level,
            reasoning_effort=reasoning_effort,
            mission_mode=profile.mode.value,
            mission_mode_sequence=tuple(item.value for item in profile.sequence),
            plan=plan,
            steps=tuple(MissionStep(name=item) for item in plan),
            todos=build_default_todos(objective, mode=profile.mode.value, expected_actions=expected_actions),
        )

    def transition(self, status: MissionStatus, *, phase: str = "", reason: str = "") -> AgentMission:
        # Valida (suave) contra la máquina de estados unificada: observabilidad sin
        # bloquear. Es el consumidor en producción de UnifiedMissionState.
        try:
            if not can_transition_unified(self.status, status.value):
                LOGGER.warning("Transición de misión no canónica: %s → %s", self.status, status.value)
        except ValueError:
            LOGGER.debug("Estado de misión no validable: %s → %s", self.status, status.value)
        decision = MissionDecision(status.value, reason) if reason else None
        return replace(
            self,
            status=status.value,
            current_phase=phase or status.value,
            updated_at=utc_now(),
            decisions=(*self.decisions, decision) if decision else self.decisions,
        )

    def with_summary(self, summary: str, *, completed: bool, confidence: float) -> AgentMission:
        return replace(
            self,
            updated_at=utc_now(),
            final_summary=summary,
            objective_completed=completed,
            final_confidence=confidence,
        )

    def to_dict(self) -> dict[str, object]:
        return {
            "mission_id": self.mission_id,
            "objective": self.objective,
            "original_user_input": self.original_user_input,
            "status": self.status,
            "autonomy_level": self.autonomy_level,
            "reasoning_effort": self.reasoning_effort,
            "mission_mode": self.mission_mode,
            "mission_mode_sequence": list(self.mission_mode_sequence),
            "created_at": self.created_at,
            "updated_at": self.updated_at,
            "plan": list(self.plan),
            "current_phase": self.current_phase,
            "steps": [step.to_dict() for step in self.steps],
            "todos": serialize_todos(self.todos),
            "tool_calls": [item.to_dict() for item in self.tool_calls],
            "decisions": [item.to_dict() for item in self.decisions],
            "files_read": list(self.files_read),
            "files_modified": list(self.files_modified),
            "commands_run": list(self.commands_run),
            "tests_run": list(self.tests_run),
            "patches_proposed": list(self.patches_proposed),
            "patches_applied": list(self.patches_applied),
            "rollbacks": list(self.rollbacks),
            "repair_attempts": self.repair_attempts,
            "approvals_required": [item.to_dict() for item in self.approvals_required],
            "blocked_reason": self.blocked_reason,
            "final_summary": self.final_summary,
            "objective_completed": self.objective_completed,
            "final_confidence": self.final_confidence,
        }


@dataclass(frozen=True)
class MissionResult:
    mission: AgentMission
    response: str

    @property
    def rendered(self) -> str:
        return self.response


class ObjectiveEvaluator:
    def __init__(self) -> None:
        self._evidence = EvidenceObjectiveEvaluator()

    def evaluate(self, mission: AgentMission) -> MissionStatus:
        evaluation = self._evidence.evaluate_mission(mission)
        return {
            "completed": MissionStatus.COMPLETED,
            "partially_completed": MissionStatus.PARTIALLY_COMPLETED,
            "awaiting_approval": MissionStatus.AWAITING_APPROVAL,
            "blocked": MissionStatus.BLOCKED,
            "failed": MissionStatus.FAILED,
            "cancelled": MissionStatus.CANCELLED,
        }.get(evaluation.status, MissionStatus.PARTIALLY_COMPLETED)


class MissionController:
    def __init__(
        self,
        *,
        data_dir: Path,
        tools=None,
        runtime=None,
        activity_logger=None,
        objective_evaluator: ObjectiveEvaluator | None = None,
        max_steps: int = 8,
    ) -> None:
        self.data_dir = data_dir
        self.missions_dir = data_dir / "missions"
        self.missions_dir.mkdir(parents=True, exist_ok=True)
        self.events_store = JsonlStore(data_dir / "events.jsonl")
        self.tools = tools
        self.runtime = runtime
        self.activity_logger = activity_logger
        self.objective_evaluator = objective_evaluator or ObjectiveEvaluator()
        self.max_steps = max(1, int(max_steps or 8))
        # Observadores de cada guardado (p. ej. la proyeccion de mision del bridge). Corren en el
        # hilo que guarda; un fallo del observador nunca interrumpe la mision.
        self.listeners: list[Callable[[AgentMission], None]] = []

    def create_mission(self, objective: str, intent: IntentClassification) -> AgentMission:
        autonomy_level = AutonomyLevel.ASSISTED.value
        if intent.kind == IntentKind.AUTONOMOUS_MISSION:
            autonomy_level = (
                AutonomyLevel.HIGH_AUTO.value if intent.reasoning_effort == "xhigh" else AutonomyLevel.SAFE_AUTO.value
            )
        mission = AgentMission.create(
            objective=objective,
            original_user_input=objective,
            autonomy_level=autonomy_level,
            reasoning_effort=intent.reasoning_effort,
            mission_mode=intent.mission_mode or intent.mode_hint,
            expected_actions=intent.expected_actions,
        ).transition(MissionStatus.UNDERSTANDING, phase="understanding", reason=intent.reason)
        self.save(mission)
        self._event(mission, "mission_created", {"intent": intent.kind.value})
        return mission

    def run(
        self,
        objective: str,
        intent: IntentClassification,
        executor: Callable[[AgentMission], str] | None = None,
    ) -> MissionResult:
        mission = self.create_mission(objective, intent)
        mission = mission.transition(MissionStatus.PLANNING, phase="planning", reason="plan autonomo inicial")
        self.save(mission)
        try:
            mission = self._gather_context(mission)
            if executor is None:
                response = self._run_internal_read_only(mission)
            else:
                mission = mission.transition(
                    MissionStatus.EXECUTING, phase="executing", reason="delegado a ChatbotEngine"
                )
                self.save(mission)
                response = executor(mission)
                mission = self._sync_from_runtime(mission)
            evidence_evaluation = EvidenceObjectiveEvaluator().evaluate_mission(mission)
            mission = mission.with_summary(
                response[:1200],
                completed=evidence_evaluation.status == "completed",
                confidence=evidence_evaluation.confidence,
            )
            final_status = self.objective_evaluator.evaluate(mission)
        except OperationCancelled:
            self._record_aborted(mission, MissionStatus.CANCELLED, "Mision cancelada por el usuario")
            raise
        except Exception:
            self._record_aborted(mission, MissionStatus.FAILED, "Error durante la ejecucion de la mision")
            raise
        mission = mission.transition(final_status, phase=final_status.value, reason="evaluacion de objetivo")
        self.save(mission)
        self._event(mission, "mission_finished", {"status": mission.status})
        return MissionResult(mission=mission, response=self._render_response(mission, response))

    def _record_aborted(self, mission: AgentMission, status: MissionStatus, reason: str) -> None:
        # Context gathering/execution may have saved newer immutable evidence.
        latest = load_mission(self.missions_dir, mission.mission_id) or mission
        terminal = latest.with_summary(reason, completed=False, confidence=0.0).transition(
            status, phase=status.value, reason=reason
        )
        self.save(terminal)
        self._event(terminal, "mission_finished", {"status": terminal.status})

    def _sync_from_runtime(self, mission: AgentMission) -> AgentMission:
        if self.runtime is None:
            return mission
        linked = self._linked_runtime_job(mission.mission_id)
        if linked is None:
            return mission
        memory = memory_from_job(linked)
        files_read: list[str] = list(mission.files_read)
        tests_run: list[str] = list(mission.tests_run)
        tool_calls: list[MissionToolCall] = list(mission.tool_calls)
        for observation in memory.observations:
            if observation.action_type in {"read_file", "search_repo", "retrieve_context", "inspect_inventory"}:
                files_read.extend(observation.paths)
            if observation.action_type == "run_tests":
                tests_run.append(observation.summary)
            tool_calls.append(
                MissionToolCall(
                    name=observation.action_type,
                    status=observation.status,
                    artifacts={
                        "action_id": observation.action_id,
                        "paths": list(observation.paths),
                        "summary": observation.summary,
                        "output_excerpt": observation.output_excerpt,
                    },
                )
            )
        approvals = mission.approvals_required
        if linked.status == "awaiting_approval" or linked.requires_approval:
            approvals = (
                *approvals,
                MissionApproval(
                    reason=linked.blocked_reason or "runtime requiere aprobacion",
                    action=linked.job_id,
                    risk=str(linked.artifacts.get("pending_action", {}).get("risk_class", ""))
                    if isinstance(linked.artifacts.get("pending_action"), dict)
                    else "",
                ),
            )
        evaluation = EvidenceObjectiveEvaluator().evaluate_job(linked, memory)
        return replace(
            mission,
            updated_at=utc_now(),
            files_read=tuple(dict.fromkeys(files_read)),
            files_modified=tuple(dict.fromkeys([*mission.files_modified, *modified_paths_from_memory(memory)])),
            tests_run=tuple(dict.fromkeys(tests_run)),
            tool_calls=tuple(tool_calls),
            approvals_required=approvals,
            blocked_reason=linked.blocked_reason or mission.blocked_reason,
            objective_completed=evaluation.status == "completed",
            final_confidence=evaluation.confidence,
            todos=update_todos_for_job(linked),
        )

    def _linked_runtime_job(self, mission_id: str):
        try:
            jobs = self.runtime.list_jobs()
        except AttributeError:
            return None
        linked = [
            job
            for job in jobs
            if isinstance(job.artifacts, dict) and str(job.artifacts.get("mission_id", "")) == mission_id
        ]
        if linked:
            return sorted(linked, key=lambda item: item.updated_at, reverse=True)[0]
        active_id = getattr(self.runtime, "active_job_id", "")
        if active_id:
            try:
                return self.runtime.get_job(active_id)
            except (FileNotFoundError, ValueError):
                return None
        return None

    def save(self, mission: AgentMission) -> None:
        target = self.missions_dir / f"{mission.mission_id}.json"
        # Redaccion field-aware antes de persistir: objective/summary/reason y
        # demas texto libre se redactan; mission_id y otros campos estructurales
        # se preservan. Antes era el unico sink crudo (redact=False) -> GAP-006.
        atomic_write_json(target, mission.to_dict(), redact=True)
        for listener in tuple(self.listeners):
            try:
                listener(mission)
            except Exception:  # noqa: BLE001 - observabilidad no rompe la mision
                LOGGER.warning("observador de mision fallo", exc_info=True)

    def load(self, mission_id: str) -> AgentMission | None:
        return load_mission(self.missions_dir, mission_id)

    def last_incomplete(self) -> AgentMission | None:
        candidates = sorted(
            self.missions_dir.glob("mission_*.json"), key=lambda path: path.stat().st_mtime, reverse=True
        )
        for path in candidates:
            try:
                payload = json.loads(path.read_text(encoding="utf-8", errors="replace"))
            except json.JSONDecodeError:
                continue
            status = str(payload.get("status", ""))
            if status not in {MissionStatus.COMPLETED.value, MissionStatus.FAILED.value, MissionStatus.CANCELLED.value}:
                return _mission_from_payload(payload)
        return None

    def _run_internal_read_only(self, mission: AgentMission) -> str:
        if self.tools is None:
            return "Mision creada. No hay herramientas internas configuradas para ejecutar esta solicitud."
        inspect_result = self.tools.execute(
            "inspect_project",
            _source="mission_controller",
            _mission_id=mission.mission_id,
        )
        retrieve_result = self.tools.execute(
            "retrieve_context",
            query=mission.objective,
            max_chunks=4,
            _source="mission_controller",
            _mission_id=mission.mission_id,
        )
        return "\n\n".join(part for part in [inspect_result.output, retrieve_result.output] if part)

    def _gather_context(self, mission: AgentMission) -> AgentMission:
        if self.tools is None:
            return mission
        mission = mission.transition(
            MissionStatus.GATHERING_CONTEXT,
            phase="gathering_context",
            reason="herramientas internas de contexto",
        )
        mission = self._record_tool_result(
            mission,
            self.tools.execute(
                "inspect_project",
                _source="mission_controller",
                _mission_id=mission.mission_id,
            ),
        )
        mission = self._record_tool_result(
            mission,
            self.tools.execute(
                "retrieve_context",
                query=mission.objective,
                max_chunks=6,
                _source="mission_controller",
                _mission_id=mission.mission_id,
            ),
        )
        if _objective_requests_tests(mission.objective):
            mission = self._record_tool_result(
                mission,
                self.tools.execute(
                    "run_tests",
                    _source="mission_controller",
                    _mission_id=mission.mission_id,
                ),
            )
        self.save(mission)
        return mission

    def _record_tool_result(self, mission: AgentMission, result) -> AgentMission:
        artifacts = dict(getattr(result, "artifacts", {}) or {})
        tool_call = MissionToolCall(
            name=str(getattr(result, "name", "")),
            status=str(getattr(result, "status", "")),
            artifacts=artifacts,
        )
        files_read = tuple(mission.files_read)
        selected_paths = artifacts.get("selected_paths") or artifacts.get("paths")
        if isinstance(selected_paths, list):
            files_read = tuple(dict.fromkeys([*files_read, *(str(item) for item in selected_paths)]))
        elif isinstance(artifacts.get("path"), str):
            files_read = tuple(dict.fromkeys([*files_read, str(artifacts["path"])]))

        commands_run = tuple(mission.commands_run)
        tests_run = tuple(mission.tests_run)
        if isinstance(artifacts.get("command"), str):
            command = str(artifacts["command"])
            commands_run = tuple(dict.fromkeys([*commands_run, command]))
            if _looks_like_test_command(command):
                tests_run = tuple(dict.fromkeys([*tests_run, command]))

        blocked_reason = mission.blocked_reason
        approvals = mission.approvals_required
        if bool(getattr(result, "requires_approval", False)):
            approvals = (
                *approvals,
                MissionApproval(
                    reason=str(getattr(result, "blocked_reason", "") or "herramienta requiere aprobacion"),
                    action=tool_call.name,
                    risk=str(artifacts.get("risk_class", "")),
                ),
            )
        if str(getattr(result, "status", "")) in {"blocked", "failed"}:
            blocked_reason = blocked_reason or str(getattr(result, "blocked_reason", "") or tool_call.name)

        return replace(
            mission,
            updated_at=utc_now(),
            tool_calls=(*mission.tool_calls, tool_call),
            files_read=files_read,
            commands_run=commands_run,
            tests_run=tests_run,
            approvals_required=approvals,
            blocked_reason=blocked_reason,
        )

    def _render_response(self, mission: AgentMission, body: str) -> str:
        if mission.autonomy_level == AutonomyLevel.ASSISTED.value:
            return body
        plan = "\n".join(f"{index}. {item}" for index, item in enumerate(mission.plan[: self.max_steps], start=1))
        header = (
            "Mision autonoma iniciada.\n"
            f"Nivel: {mission.autonomy_level}\n"
            f"Modo: {' -> '.join(mission.mission_mode_sequence) or mission.mission_mode}\n"
            f"Objetivo: {mission.objective}\n"
            f"Estado: {mission.status}\n\n"
            "Plan:\n"
            f"{plan}\n\n"
            "Progreso:\n"
            + "\n".join(f"- {todo.title}: {todo.status}" for todo in mission.todos[: self.max_steps])
            + "\n\n"
            "Resultado:\n"
        )
        return header + body

    def _event(self, mission: AgentMission, event_type: str, payload: dict[str, object]) -> None:
        self.events_store.append(
            {
                "event_type": event_type,
                "mission_id": mission.mission_id,
                "status": mission.status,
                "payload": payload,
            }
        )
        if self.activity_logger:
            self.activity_logger.info(f"{event_type}: {mission.mission_id} ({mission.status})")


def load_mission(missions_dir: Path, mission_id: str) -> AgentMission | None:
    """Mision persistida por id (redactada), o None si el id no es valido, no existe o esta corrupta."""
    if not _MISSION_ID_RE.fullmatch(str(mission_id)):
        return None
    try:
        payload = json.loads((Path(missions_dir) / f"{mission_id}.json").read_text(encoding="utf-8", errors="replace"))
    except (OSError, json.JSONDecodeError):
        return None
    return _mission_from_payload(payload) if isinstance(payload, dict) else None


def _mission_from_payload(payload: dict[str, object]) -> AgentMission:
    return AgentMission(
        mission_id=str(payload.get("mission_id", "")),
        objective=str(payload.get("objective", "")),
        original_user_input=str(payload.get("original_user_input", "")),
        status=str(payload.get("status", MissionStatus.CREATED.value)),
        autonomy_level=str(payload.get("autonomy_level", AutonomyLevel.SAFE_AUTO.value)),
        reasoning_effort=str(payload.get("reasoning_effort", "high")),
        mission_mode=str(payload.get("mission_mode", "")),
        mission_mode_sequence=tuple(str(item) for item in payload.get("mission_mode_sequence", []) or []),
        created_at=str(payload.get("created_at", "")),
        updated_at=str(payload.get("updated_at", "")),
        plan=tuple(str(item) for item in payload.get("plan", []) or []),
        current_phase=str(payload.get("current_phase", "")),
        steps=tuple(MissionStep.from_dict(item) for item in payload.get("steps", []) or [] if isinstance(item, dict)),
        todos=tuple(MissionTodo.from_dict(item) for item in payload.get("todos", []) or [] if isinstance(item, dict)),
        files_read=tuple(str(item) for item in payload.get("files_read", []) or []),
        files_modified=tuple(str(item) for item in payload.get("files_modified", []) or []),
        commands_run=tuple(str(item) for item in payload.get("commands_run", []) or []),
        tests_run=tuple(str(item) for item in payload.get("tests_run", []) or []),
        final_summary=str(payload.get("final_summary", "")),
        objective_completed=bool(payload.get("objective_completed", False)),
        final_confidence=float(payload.get("final_confidence", 0.0) or 0.0),
    )


def _objective_requests_tests(objective: str) -> bool:
    lowered = objective.lower()
    return any(marker in lowered for marker in ("test", "tests", "pruebas", "valida", "validar", "pasando"))
