from __future__ import annotations

from dataclasses import dataclass

from nexo.pipeline import PipelineRun
from nexo.validator import ValidationResult

RETRY_TRIGGERS = (
    "intentalo de nuevo",
    "inténtalo de nuevo",
    "reintenta",
    "prueba otra forma",
    "hazlo diferente",
)


@dataclass(frozen=True)
class ReplayRecord:
    original_query: str
    gathered_context: str
    issues: tuple[str, ...]
    attempt: int


class TaskReplayEngine:
    def __init__(self) -> None:
        self._record: ReplayRecord | None = None

    def store(self, pipeline_run: PipelineRun | None, validation: ValidationResult) -> ReplayRecord | None:
        if pipeline_run is None:
            return None
        previous_attempt = self._record.attempt if self._record else 0
        issues = tuple(validation.issues or validation.guidance)
        if not issues:
            issues = (validation.status,)
        self._record = ReplayRecord(
            original_query=pipeline_run.interpretation.raw_query,
            gathered_context=pipeline_run.gathered_context,
            issues=issues,
            attempt=previous_attempt + 1,
        )
        return self._record

    def has_record(self) -> bool:
        return self._record is not None

    def clear(self) -> None:
        self._record = None

    def build_retry_prompt(self, user_input: str) -> str | None:
        if not self.is_retry_trigger(user_input) or self._record is None:
            return None
        issues = "\n".join(f"- {item}" for item in self._record.issues[:8])
        return (
            f"{self._record.original_query}\n\n"
            "Reintento inteligente despues de rollback automatico.\n"
            f"Intento previo: {self._record.attempt}\n"
            "Issues detectados en el intento anterior:\n"
            f"{issues}\n\n"
            "Cambia la estrategia: evita repetir el mismo patch, conserva el objetivo original "
            "y usa el contexto previo como evidencia.\n\n"
            f"Contexto original recuperado:\n{self._record.gathered_context[:5000]}"
        )

    @staticmethod
    def is_retry_trigger(user_input: str) -> bool:
        normalized = " ".join(user_input.lower().strip().split())
        return any(trigger in normalized for trigger in RETRY_TRIGGERS)
