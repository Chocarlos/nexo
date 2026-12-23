"""Reglas de slot para el limite comercial max_parallel_missions (C2).

Extraido de runtime/lifecycle.py para no engordar ese hotspot (ratchet de LOC del
architecture gate). Las funciones son puras (reciben la lista de jobs y el
LicenseGate; no tocan estado del runtime); ParallelMissionGateMixin envuelve la
politica sobre el estado del host (AgentRuntime) para que lifecycle solo haga
llamadas de una linea.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import TYPE_CHECKING

from nexo.jobs import AgentJob, JobStatus

if TYPE_CHECKING:
    from nexo.licensing import LicenseGate
    from nexo.runtime.scheduler import RuntimeScheduler
    from nexo.runtime.storage import JobStore

# Statuses en los que un job esta ejecutando trabajo. running_count (snapshot de
# observabilidad, runtime/reporting.py) cuenta TODOS los jobs en estos estados. El
# limite comercial max_parallel_missions usa un criterio mas estrecho
# (count_background_mission_slots): solo MISIONES DE FONDO, excluyendo los turn-jobs
# conversacionales de primer plano. awaiting_approval/awaiting_user_decision NO
# aparecen aqui: estan pausados esperando a un humano, no ejecutando.
PARALLEL_EXECUTING_STATUSES = frozenset(
    {
        JobStatus.PLANNING.value,
        JobStatus.RUNNING.value,
        JobStatus.VALIDATING.value,
        JobStatus.REPAIRING.value,
    }
)

# Marca en artifacts que distingue un turn-job conversacional (primer plano,
# efimero, creado por start_turn_job) de una mision de fondo persistente. Ningun
# campo existente separa ambos de forma fiable (kind se solapa; autonomous es
# ortogonal — un turno puede lanzar una mision autonoma; el estado PLANNING y la
# persistencia en jobs/ son compartidos). start_turn_job es el UNICO creador de
# turn-jobs, asi que etiquetar ahi cubre el 100% y solo esos.
FOREGROUND_TURN_ARTIFACT = "foreground_turn"


def is_foreground_turn(job: AgentJob) -> bool:
    """True si el job es un turno conversacional de primer plano (no consume slot)."""
    artifacts = getattr(job, "artifacts", None)
    return bool(isinstance(artifacts, dict) and artifacts.get(FOREGROUND_TURN_ARTIFACT))


def count_background_mission_slots(jobs: Sequence[AgentJob]) -> int:
    """Numero de MISIONES DE FONDO ejecutando (consumidoras de slot de
    max_parallel_missions). Excluye los turn-jobs de primer plano: un turno
    conversacional es efimero y no es una mision paralela facturable, y contarlo
    estrangularia el chat mientras corre una mision (rompe Free)."""
    return sum(1 for job in jobs if job.status in PARALLEL_EXECUTING_STATUSES and not is_foreground_turn(job))


def reentry_block_reason(jobs: Sequence[AgentJob], job: AgentJob, license_gate: LicenseGate) -> str:
    """Motivo por el que NO se puede llevar ``job`` a ejecucion por el limite
    max_parallel_missions; "" si hay slot, es advisory, no hay limite o el job es un
    turno de primer plano.

    Las re-entradas al estado ejecutante (approve/resume/answer) no pasan por el
    chokepoint de run_next(); esta guarda hace que el limite sea un invariante del
    sistema y no de un solo punto. El job en re-entrada esta pausado (awaiting/
    blocked), fuera de PARALLEL_EXECUTING_STATUSES, asi que no se cuenta a si mismo.
    Un turno de primer plano nunca consume slot, asi que activarlo jamas se bloquea.
    """
    if is_foreground_turn(job):
        return ""
    allowed, reason = license_gate.check_limit("max_parallel_missions", count_background_mission_slots(jobs))
    return "" if allowed else reason


class ParallelMissionGateMixin:
    """Politica de max_parallel_missions sobre el estado del runtime host.

    El host (AgentRuntime) aporta job_store, scheduler y license_gate. Se separa de
    lifecycle para mantener ese hotspot bajo su techo de LOC.
    """

    if TYPE_CHECKING:  # pragma: no cover
        job_store: JobStore
        scheduler: RuntimeScheduler
        license_gate: LicenseGate

    # Motivo del ultimo defer de arranque por max_parallel_missions ("" si el ultimo
    # intento fue permitido). Default de clase porque el mixin no controla el __init__.
    _license_parallel_defer_reason: str = ""

    def license_parallel_defer_reason(self) -> str:
        """Motivo del ultimo defer por limite max_parallel_missions; "" si no hubo."""
        return self._license_parallel_defer_reason

    def _parallel_slot_count(self, jobs: Sequence[AgentJob]) -> int:
        return count_background_mission_slots(jobs)

    def _parallel_reentry_block_reason(self, job: AgentJob) -> str:
        return reentry_block_reason(self.job_store.list(), job, self.license_gate)

    def _enforce_parallel_reentry(self, job: AgentJob, action_label: str) -> None:
        """Rechaza llevar ``job`` a ejecucion si no hay slot (enforcement). En
        advisory o para turnos de primer plano no hace nada."""
        block_reason = self._parallel_reentry_block_reason(job)
        if block_reason:
            self._license_parallel_defer_reason = block_reason
            raise ValueError(
                f"no se puede {action_label} ahora: {block_reason}. Espera a que termine una mision en ejecucion."
            )

    def _apply_parallel_start_gate(self, jobs: Sequence[AgentJob], selected: AgentJob | None) -> AgentJob | None:
        """Difiere un arranque QUEUED de mision de fondo si el slot esta lleno; las
        misiones ya activas nunca se estrangulan y los turnos de primer plano no se
        gatean. Devuelve el job a ejecutar (posiblemente re-seleccionado entre los
        no-queued) o el mismo selected."""
        if selected is None or selected.status != JobStatus.QUEUED.value or is_foreground_turn(selected):
            return selected
        allowed, reason = self.license_gate.check_limit("max_parallel_missions", count_background_mission_slots(jobs))
        if allowed:
            self._license_parallel_defer_reason = ""
            return selected
        self._license_parallel_defer_reason = reason
        return self.scheduler.select_next([job for job in jobs if job.status != JobStatus.QUEUED.value])
