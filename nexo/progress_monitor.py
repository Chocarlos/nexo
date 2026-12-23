from __future__ import annotations

import hashlib
from dataclasses import dataclass
from typing import Literal

from nexo.job_memory import JobWorkingMemory


@dataclass(frozen=True)
class ProgressAssessment:
    has_progress: bool
    progress_score: float
    repeated_actions: tuple[str, ...]
    repeated_outputs: tuple[str, ...]
    stagnant_criteria: tuple[str, ...]
    recommendation: Literal[
        "continue",
        "change_strategy",
        "enter_repair",
        "request_user_input",
        "block",
    ]
    reason: str = ""

    def to_dict(self) -> dict[str, object]:
        return {
            "has_progress": self.has_progress,
            "progress_score": self.progress_score,
            "repeated_actions": list(self.repeated_actions),
            "repeated_outputs": list(self.repeated_outputs),
            "stagnant_criteria": list(self.stagnant_criteria),
            "recommendation": self.recommendation,
            "reason": self.reason,
        }


def _action_fingerprint(action_type: str, paths: tuple[str, ...]) -> str:
    normalized = action_type.strip().lower() + "|" + ",".join(sorted(str(p) for p in paths))
    return hashlib.sha256(normalized.encode()).hexdigest()[:12]


def _output_fingerprint(output: str) -> str:
    normalized = " ".join(output.lower().split())
    return hashlib.sha256(normalized.encode()).hexdigest()[:12]


def _patch_fingerprint(patch_repr: str) -> str:
    normalized = " ".join(patch_repr.lower().split())
    return hashlib.sha256(normalized.encode()).hexdigest()[:12]


class ProgressMonitor:
    """Detects stagnation and loops in agentic job execution.

    Computes fingerprints of actions, test outputs and phases to identify
    when the job is cycling without making verifiable progress.
    """

    def __init__(
        self,
        *,
        max_repeated_actions: int = 2,
        max_stagnant_phases: int = 4,
        stagnation_threshold: float = 0.25,
    ) -> None:
        self.max_repeated_actions = max(1, max_repeated_actions)
        self.max_stagnant_phases = max(2, max_stagnant_phases)
        self.stagnation_threshold = max(0.0, min(1.0, stagnation_threshold))

    def assess(
        self,
        working_memory: JobWorkingMemory,
        *,
        current_phase: str = "",
        criteria_status: dict[str, str] | None = None,
    ) -> ProgressAssessment:
        observations = working_memory.observations
        checkpoints = working_memory.semantic_checkpoints

        # --- Repeated action detection ---
        action_fp_counts: dict[str, int] = {}
        action_fp_labels: dict[str, str] = {}
        for obs in observations:
            fp = _action_fingerprint(obs.action_type, obs.paths)
            action_fp_counts[fp] = action_fp_counts.get(fp, 0) + 1
            action_fp_labels[fp] = obs.action_type
        repeated_actions = tuple(
            action_fp_labels[fp] for fp, count in action_fp_counts.items() if count > self.max_repeated_actions
        )

        # --- Repeated test output detection ---
        test_fp_counts: dict[str, int] = {}
        for obs in observations:
            if obs.action_type == "run_tests":
                fp = _output_fingerprint(obs.output_excerpt)
                test_fp_counts[fp] = test_fp_counts.get(fp, 0) + 1
        repeated_outputs = tuple(fp for fp, count in test_fp_counts.items() if count > 1)

        # --- Phase stagnation ---
        phase_history = [chk.phase for chk in checkpoints]
        stagnant_phase = _is_phase_stagnant(phase_history, current_phase, self.max_stagnant_phases)

        # --- Criteria stagnation ---
        stagnant_criteria: tuple[str, ...] = ()
        if criteria_status:
            stagnant_criteria = tuple(
                k for k, v in criteria_status.items() if str(v).strip().lower() in {"pending", "unknown"}
            )

        # --- Progress score ---
        total_obs = len(observations)
        unique_action_types = len({obs.action_type for obs in observations})
        unique_paths = len({path for obs in observations for path in obs.paths})
        new_facts = len(working_memory.facts)
        if total_obs == 0:
            progress_score = 0.5
        else:
            progress_score = min(
                1.0,
                (unique_action_types * 0.3 + unique_paths * 0.4 + new_facts * 0.3) / max(1, total_obs),
            )

        has_progress = bool(
            not repeated_actions
            and not repeated_outputs
            and not stagnant_phase
            and progress_score > self.stagnation_threshold
        )

        # --- Recommendation ---
        if repeated_outputs:
            recommendation: Literal["continue", "change_strategy", "enter_repair", "request_user_input", "block"] = (
                "enter_repair"
            )
            reason = f"Test output repetido {len(repeated_outputs)} veces sin patch intermedio."
        elif repeated_actions and stagnant_phase:
            recommendation = "block"
            reason = f"Acciones repetidas ({', '.join(repeated_actions[:3])}) con fase estancada."
        elif repeated_actions:
            recommendation = "change_strategy"
            reason = f"Accion repetida mas de {self.max_repeated_actions} veces: {', '.join(repeated_actions[:3])}."
        elif stagnant_phase:
            if len(stagnant_criteria) > 3:
                recommendation = "request_user_input"
                reason = f"Fase {current_phase!r} estancada y {len(stagnant_criteria)} criterios sin avanzar."
            else:
                recommendation = "block"
                reason = f"Fase {current_phase!r} sin transicion tras {self.max_stagnant_phases} checkpoints."
        elif progress_score <= self.stagnation_threshold and total_obs >= 4:
            recommendation = "change_strategy"
            reason = f"Progreso bajo ({progress_score:.2f}) tras {total_obs} observaciones."
        else:
            recommendation = "continue"
            reason = "Progreso nominal detectado."

        return ProgressAssessment(
            has_progress=has_progress,
            progress_score=round(progress_score, 4),
            repeated_actions=repeated_actions,
            repeated_outputs=repeated_outputs,
            stagnant_criteria=stagnant_criteria,
            recommendation=recommendation,
            reason=reason,
        )

    def is_stalled(self, assessment: ProgressAssessment) -> bool:
        return assessment.recommendation in {"block", "change_strategy", "enter_repair"}

    def should_block(self, assessment: ProgressAssessment) -> bool:
        return assessment.recommendation == "block"

    def should_change_strategy(self, assessment: ProgressAssessment) -> bool:
        return assessment.recommendation == "change_strategy"

    def should_enter_repair(self, assessment: ProgressAssessment) -> bool:
        return assessment.recommendation == "enter_repair"


def _is_phase_stagnant(
    phase_history: list[str],
    current_phase: str,
    max_stagnant: int,
) -> bool:
    if not phase_history or not current_phase:
        return False
    recent = phase_history[-max_stagnant:]
    return len(recent) >= max_stagnant and all(p == current_phase for p in recent)


def assess_progress(
    working_memory: JobWorkingMemory,
    *,
    current_phase: str = "",
    criteria_status: dict[str, str] | None = None,
    max_repeated_actions: int = 2,
    max_stagnant_phases: int = 4,
) -> ProgressAssessment:
    return ProgressMonitor(
        max_repeated_actions=max_repeated_actions,
        max_stagnant_phases=max_stagnant_phases,
    ).assess(
        working_memory,
        current_phase=current_phase,
        criteria_status=criteria_status,
    )
