from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, replace
from typing import Any

from nexo.agent_actions import ActionExecutionResult, AgentAction
from nexo.jobs import AgentJob, utc_now
from nexo.test_evidence_history import ValidationHistory, history_for_memory

MAX_OBSERVATION_EXCERPT_CHARS = 1200
MAX_READ_OBSERVATION_EXCERPT_CHARS = 7000
MAX_MEMORY_OBSERVATIONS = 12
MAX_SEMANTIC_CHECKPOINTS = 10
WRITE_ACTION_TYPES = {"apply_patch", "repair_patch", "rollback_patch"}
SUCCESS_STATUSES = {"pass", "ok", "completed", "success"}


@dataclass(frozen=True)
class JobObservation:
    action_id: str
    action_type: str
    summary: str
    output_excerpt: str
    paths: tuple[str, ...] = ()
    status: str = "PASS"
    created_at: str = ""

    def to_dict(self) -> dict[str, object]:
        return {
            "action_id": self.action_id,
            "action_type": self.action_type,
            "summary": self.summary,
            "output_excerpt": self.output_excerpt,
            "paths": list(self.paths),
            "status": self.status,
            "created_at": self.created_at,
        }

    @classmethod
    def from_dict(cls, payload: dict[str, object]) -> JobObservation:
        return cls(
            action_id=str(payload.get("action_id", "")),
            action_type=str(payload.get("action_type", "")),
            summary=str(payload.get("summary", "")),
            output_excerpt=str(payload.get("output_excerpt", "")),
            paths=tuple(str(item) for item in payload.get("paths", []) or []),
            status=str(payload.get("status", "PASS") or "PASS"),
            created_at=str(payload.get("created_at", "")),
        )


@dataclass(frozen=True)
class SemanticCheckpoint:
    checkpoint_id: str
    phase: str
    summary: str
    evidence: tuple[str, ...] = ()
    state_hash: str = ""
    files_touched: tuple[str, ...] = ()
    tests_status: str = ""
    next_action_hint: str = ""
    created_at: str = ""
    # Extended fields for richer resume/audit
    action_taken: str = ""
    action_result_summary: str = ""
    risks_detected: tuple[str, ...] = ()
    blockers: tuple[str, ...] = ()
    criteria_status: dict[str, str] = ()  # type: ignore[assignment]
    resume_summary: str = ""

    def __post_init__(self) -> None:
        if not isinstance(self.criteria_status, dict):
            object.__setattr__(self, "criteria_status", {})

    def to_dict(self) -> dict[str, object]:
        return {
            "checkpoint_id": self.checkpoint_id,
            "phase": self.phase,
            "summary": self.summary,
            "evidence": list(self.evidence),
            "state_hash": self.state_hash,
            "files_touched": list(self.files_touched),
            "tests_status": self.tests_status,
            "next_action_hint": self.next_action_hint,
            "created_at": self.created_at,
            "action_taken": self.action_taken,
            "action_result_summary": self.action_result_summary,
            "risks_detected": list(self.risks_detected),
            "blockers": list(self.blockers),
            "criteria_status": dict(self.criteria_status),
            "resume_summary": self.resume_summary,
        }

    @classmethod
    def from_dict(cls, payload: dict[str, object]) -> SemanticCheckpoint:
        raw_criteria = payload.get("criteria_status")
        criteria_status: dict[str, str] = {}
        if isinstance(raw_criteria, dict):
            criteria_status = {str(k): str(v) for k, v in raw_criteria.items()}
        return cls(
            checkpoint_id=str(payload.get("checkpoint_id", "")),
            phase=str(payload.get("phase", "")),
            summary=str(payload.get("summary", "")),
            evidence=tuple(str(item) for item in payload.get("evidence", []) or []),
            state_hash=str(payload.get("state_hash", "")),
            files_touched=tuple(str(item) for item in payload.get("files_touched", []) or []),
            tests_status=str(payload.get("tests_status", "")),
            next_action_hint=str(payload.get("next_action_hint", "")),
            created_at=str(payload.get("created_at", "")),
            action_taken=str(payload.get("action_taken", "")),
            action_result_summary=str(payload.get("action_result_summary", "")),
            risks_detected=tuple(str(item) for item in payload.get("risks_detected", []) or []),
            blockers=tuple(str(item) for item in payload.get("blockers", []) or []),
            criteria_status=criteria_status,
            resume_summary=str(payload.get("resume_summary", "")),
        )


@dataclass(frozen=True)
class JobWorkingMemory:
    job_id: str
    observations: tuple[JobObservation, ...] = ()
    facts: tuple[str, ...] = ()
    open_questions: tuple[str, ...] = ()
    semantic_checkpoints: tuple[SemanticCheckpoint, ...] = ()
    last_updated: str = ""

    test_history: ValidationHistory | None = None

    def add_action_result(
        self,
        action: AgentAction,
        result: ActionExecutionResult | dict[str, object] | None = None,
    ) -> JobWorkingMemory:
        completed_action = result.action if isinstance(result, ActionExecutionResult) else action
        raw_result = completed_action.result or {}
        message = result.message if isinstance(result, ActionExecutionResult) else ""
        status = _observation_status(completed_action, raw_result)
        summary = message or f"{completed_action.action_type} -> {completed_action.status}"
        observation = JobObservation(
            action_id=completed_action.action_id,
            action_type=completed_action.action_type,
            summary=summary[:240],
            output_excerpt=_result_excerpt(raw_result, action_type=completed_action.action_type),
            paths=_paths_from_result(raw_result),
            status=status,
            created_at=utc_now(),
        )
        observations = (*self.observations, observation)
        facts = self.facts
        if len(observations) > MAX_MEMORY_OBSERVATIONS:
            overflow = observations[:-MAX_MEMORY_OBSERVATIONS]
            facts = (*facts, *tuple(_fact_from_observation(item) for item in overflow))[-MAX_MEMORY_OBSERVATIONS:]
            observations = observations[-MAX_MEMORY_OBSERVATIONS:]
        history = history_for_memory(self).advance(
            completed_action.action_type, completed_action.action_id, status, raw_result
        )
        return replace(self, observations=observations, facts=facts, test_history=history, last_updated=utc_now())

    def add_checkpoint(
        self,
        *,
        phase: str,
        summary: str,
        evidence: tuple[str, ...] = (),
        files_touched: tuple[str, ...] = (),
        tests_status: str = "",
        next_action_hint: str = "",
        action_taken: str = "",
        action_result_summary: str = "",
        risks_detected: tuple[str, ...] = (),
        blockers: tuple[str, ...] = (),
        criteria_status: dict[str, str] | None = None,
        resume_summary: str = "",
    ) -> JobWorkingMemory:
        checkpoint = SemanticCheckpoint(
            checkpoint_id=f"chk_{len(self.semantic_checkpoints) + 1:04d}",
            phase=phase,
            summary=summary[:360],
            evidence=tuple(item[:360] for item in evidence if item),
            state_hash=_state_hash(self, phase, summary),
            files_touched=tuple(dict.fromkeys(files_touched)),
            tests_status=tests_status,
            next_action_hint=next_action_hint[:240],
            created_at=utc_now(),
            action_taken=action_taken[:240],
            action_result_summary=action_result_summary[:360],
            risks_detected=tuple(item[:240] for item in risks_detected if item),
            blockers=tuple(item[:240] for item in blockers if item),
            criteria_status=dict(criteria_status) if criteria_status else {},
            resume_summary=resume_summary[:480],
        )
        checkpoints = (*self.semantic_checkpoints, checkpoint)[-MAX_SEMANTIC_CHECKPOINTS:]
        return replace(self, semantic_checkpoints=checkpoints, last_updated=utc_now())

    def summarize(self, max_chars: int = 4000) -> str:
        lines = [f"Working memory job={self.job_id}"]
        if self.facts:
            lines.append("Facts:")
            lines.extend(f"- {fact}" for fact in self.facts[-8:])
        if self.open_questions:
            lines.append("Open questions:")
            lines.extend(f"- {question}" for question in self.open_questions[-6:])
        if self.observations:
            lines.append("Recent observations:")
            for observation in self.observations[-8:]:
                paths = f" paths={', '.join(observation.paths)}" if observation.paths else ""
                if observation.action_type in {"read_file", "read_many_files"}:
                    excerpt = observation.output_excerpt[:MAX_READ_OBSERVATION_EXCERPT_CHARS]
                    lines.append(
                        f"- {observation.action_type}/{observation.status}: {observation.summary}{paths};\n{excerpt}"
                    )
                else:
                    excerpt = observation.output_excerpt.replace("\n", " ")[:420]
                    lines.append(
                        f"- {observation.action_type}/{observation.status}: {observation.summary}{paths}; {excerpt}"
                    )
        if self.semantic_checkpoints:
            lines.append("Semantic checkpoints:")
            for checkpoint in self.semantic_checkpoints[-4:]:
                tests = f" tests={checkpoint.tests_status}" if checkpoint.tests_status else ""
                blockers = f" blockers={checkpoint.blockers[0][:60]}" if checkpoint.blockers else ""
                hint = f" next={checkpoint.next_action_hint}" if checkpoint.next_action_hint else ""
                lines.append(f"- {checkpoint.phase}: {checkpoint.summary}{tests}{blockers}{hint}")
        return "\n".join(lines)[:max_chars]

    def to_dict(self) -> dict[str, object]:
        return {
            "job_id": self.job_id,
            "observations": [item.to_dict() for item in self.observations],
            "facts": list(self.facts),
            "open_questions": list(self.open_questions),
            "semantic_checkpoints": [item.to_dict() for item in self.semantic_checkpoints],
            "last_updated": self.last_updated,
            "test_history": history_for_memory(self).to_dict(),
        }

    @classmethod
    def from_dict(cls, payload: dict[str, object]) -> JobWorkingMemory:
        raw_history = payload.get("test_history")
        observations = tuple(
            JobObservation.from_dict(item) for item in payload.get("observations", []) or [] if isinstance(item, dict)
        )[-MAX_MEMORY_OBSERVATIONS:]
        checkpoints = tuple(
            SemanticCheckpoint.from_dict(item)
            for item in payload.get("semantic_checkpoints", []) or []
            if isinstance(item, dict)
        )[-MAX_SEMANTIC_CHECKPOINTS:]
        return cls(
            job_id=str(payload.get("job_id", "")),
            observations=observations,
            facts=tuple(str(item)[:360] for item in payload.get("facts", []) or [])[-MAX_MEMORY_OBSERVATIONS:],
            open_questions=tuple(str(item)[:360] for item in payload.get("open_questions", []) or [])[
                -MAX_MEMORY_OBSERVATIONS:
            ],
            semantic_checkpoints=checkpoints,
            last_updated=str(payload.get("last_updated", "")),
            test_history=ValidationHistory.from_dict(raw_history)
            if isinstance(raw_history, dict)
            else ValidationHistory(incomplete=True)
            if "test_history" in payload
            else None,
        )


def memory_from_job(job: AgentJob) -> JobWorkingMemory:
    raw = job.artifacts.get("working_memory")
    if isinstance(raw, dict):
        memory = JobWorkingMemory.from_dict(raw)
        if memory.job_id:
            return memory
    return JobWorkingMemory(job_id=job.job_id, last_updated=utc_now())


def modified_paths_from_memory(memory: JobWorkingMemory) -> tuple[str, ...]:
    paths: list[str] = []
    for observation in memory.observations:
        if observation.action_type not in WRITE_ACTION_TYPES:
            continue
        if observation.status.strip().lower() not in SUCCESS_STATUSES:
            continue
        paths.extend(observation.paths)
    return tuple(dict.fromkeys(path for path in paths if path))


def artifact_with_memory(job: AgentJob, memory: JobWorkingMemory) -> dict[str, object]:
    artifacts = dict(job.artifacts)
    artifacts["working_memory"] = memory.to_dict()
    return artifacts


_OUTCOME_TO_OBSERVATION_STATUS = {
    "pass": "PASS",
    "fail": "FAIL",
    "skipped": "SKIP",
    "unknown": "UNKNOWN",
}


def _observation_status(action: AgentAction, raw_result: dict[str, object]) -> str:
    """Estado de la observacion respetando el OUTCOME de validacion.

    P0-2: una accion (p.ej. run_tests) puede quedar 'completed' como ejecucion
    pero fallar como validacion (returncode!=0). En ese caso la memoria debe
    registrar FAIL, no PASS. Si no hay outcome explicito, cae al estado de
    ejecucion (completed -> PASS) como antes.
    """
    outcome = str(raw_result.get("outcome", "")).strip().lower()
    if outcome:
        return _OUTCOME_TO_OBSERVATION_STATUS.get(outcome, outcome.upper())
    if action.status == "completed":
        return "PASS"
    return action.status.upper()


def _result_excerpt(result: dict[str, object], *, action_type: str = "") -> str:
    pieces: list[str] = []
    for key in (
        "command",
        "returncode",
        "status",
        "content",
        "stdout",
        "stderr",
        "context",
        "report",
        "error",
        "detail",
        "final_result",
    ):
        value = result.get(key)
        if value is not None and value != "":
            pieces.append(f"{key}: {value}")
    if not pieces:
        pieces.append(json.dumps(result, ensure_ascii=False, sort_keys=True, default=str))
    max_chars = (
        MAX_READ_OBSERVATION_EXCERPT_CHARS
        if action_type in {"read_file", "read_many_files"}
        else MAX_OBSERVATION_EXCERPT_CHARS
    )
    return "\n".join(pieces)[:max_chars]


def _paths_from_result(result: dict[str, object]) -> tuple[str, ...]:
    paths: list[str] = []
    for key in ("path", "paths", "selected_paths", "applied_paths"):
        value: Any = result.get(key)
        if isinstance(value, str):
            paths.append(value)
        elif isinstance(value, (list, tuple)):
            paths.extend(str(item) for item in value)
    return tuple(dict.fromkeys(paths))


def _fact_from_observation(observation: JobObservation) -> str:
    path_text = f" ({', '.join(observation.paths[:3])})" if observation.paths else ""
    return f"{observation.action_type}/{observation.status}{path_text}: {observation.summary}"


def _state_hash(memory: JobWorkingMemory, phase: str, summary: str) -> str:
    raw = "|".join(
        [
            memory.job_id,
            phase,
            summary,
            str(len(memory.observations)),
            str(len(memory.semantic_checkpoints)),
        ]
    )
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:12]
