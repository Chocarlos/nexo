"""Certifica el limite comercial max_parallel_missions en el scheduler del runtime.

Contrato (docs/contracts/license-artifact.md): las misiones ya activas no se
estrangulan; los arranques nuevos (QUEUED) se difieren mientras el numero de
jobs en ejecucion (planning/running/validating/repairing) alcance el limite.
Los estados pausados por humano (awaiting_approval/awaiting_user_decision) no
consumen slot.
"""

from __future__ import annotations

import os
import shutil
import threading
import unittest
from dataclasses import replace
from pathlib import Path
from unittest import mock
from uuid import uuid4

from nexo.agent_runtime import AgentRuntime, JobExecutor, JobStore
from nexo.jobs import AgentJob, JobStatus
from nexo.licensing import LicenseGate, LicenseService, LicenseSnapshot, entitlements_for_edition
from nexo.runtime.license_slots import (
    FOREGROUND_TURN_ARTIFACT,
    PARALLEL_EXECUTING_STATUSES,
    is_foreground_turn,
)


class KeepRunningExecutor:
    """Executor stub: arranca jobs QUEUED hasta RUNNING y los deja ahi.

    Simula misiones de larga duracion que consumen slot entre ticks sin llegar
    a estado terminal (mismo patron de stubs de tests/test_runtime_concurrency.py).
    Con drop_priority_on_start, el job arrancado baja a prioridad 0 para que los
    QUEUED de prioridad alta sigan siendo los primeros candidatos y el gate de
    licencia se ejercite en cada tick.
    """

    def __init__(self, *, drop_priority_on_start: bool = False) -> None:
        self.executed_job_ids: list[str] = []
        self.drop_priority_on_start = drop_priority_on_start

    def execute(self, job: AgentJob) -> AgentJob:
        self.executed_job_ids.append(job.job_id)
        if job.status == JobStatus.QUEUED.value:
            started = job.transition_to(JobStatus.PLANNING.value, reason="stub: arranque")
            started = started.transition_to(JobStatus.RUNNING.value, reason="stub: en ejecucion")
            if self.drop_priority_on_start:
                started = replace(started, priority=0)
            return started
        return job


class StaticLicenseService(LicenseService):
    """Servicio de licencia fake: edicion fija con sus limites por defecto.

    No toca disco ni firma; devuelve un snapshot valido de la edicion pedida
    (por ejemplo enterprise -> max_parallel_missions=-1, personal -> 2).
    """

    def __init__(self, edition: str) -> None:
        super().__init__()
        self._edition = edition

    def status(self) -> LicenseSnapshot:
        return LicenseSnapshot(
            edition=self._edition,
            effective_edition=self._edition,
            status="valid",
            source="test",
            entitlements=entitlements_for_edition(self._edition, source="test"),
        )


class LicenseSchedulerTests(unittest.TestCase):
    def setUp(self) -> None:
        workspace_root = Path(__file__).resolve().parents[1]
        self.root = workspace_root / ".test_tmp" / f"license-scheduler-{uuid4().hex}"
        self.root.mkdir(parents=True, exist_ok=True)
        self.store = JobStore(self.root / "jobs")

    def tearDown(self) -> None:
        shutil.rmtree(self.root, ignore_errors=True)

    def _runtime(self, executor: KeepRunningExecutor) -> AgentRuntime:
        runtime = AgentRuntime(job_store=self.store, executor=JobExecutor())
        # Patron de tests/test_runtime_concurrency.py: stub asignado tras construir.
        runtime.executor = executor
        return runtime

    def _insert_job(
        self, *, status: str, priority: int = 0, objective: str = "mision", foreground: bool = False
    ) -> AgentJob:
        base = AgentJob.create(kind="debug", objective=objective, input_query="x", priority=priority)
        payload = {**base.to_dict(), "status": status}
        if foreground:
            # Simula un turn-job conversacional: la marca que pone start_turn_job.
            payload["artifacts"] = {**dict(base.artifacts), FOREGROUND_TURN_ARTIFACT: True}
        return self.store.create(AgentJob.from_dict(payload))

    def _enforced_env(self) -> dict[str, str]:
        # NEXO_LICENSE_FILE apunta a un archivo inexistente: edicion free
        # (max_parallel_missions=1) sin depender de la licencia de la maquina.
        return {
            "NEXO_LICENSE_ENFORCEMENT": "1",
            "NEXO_LICENSE_FILE": str(self.root / "license.json"),
        }

    def _count_executing(self) -> int:
        return sum(1 for job in self.store.list() if job.status in PARALLEL_EXECUTING_STATUSES)

    def test_enforced_free_defers_queued_start_when_capacity_full(self) -> None:
        """Invariante: con limite 1 y un job ejecutando, el QUEUED no arranca y queda motivo consultable."""
        for busy_status in (JobStatus.PLANNING.value, JobStatus.RUNNING.value):
            with self.subTest(busy_status=busy_status):
                # Store fresco por subTest para no arrastrar jobs del caso anterior.
                self.store = JobStore(self.root / f"jobs-{busy_status}")
                busy = self._insert_job(status=busy_status, priority=0, objective="mision activa")
                queued = self._insert_job(status=JobStatus.QUEUED.value, priority=10, objective="mision nueva")
                runtime = self._runtime(KeepRunningExecutor())
                with mock.patch.dict(os.environ, self._enforced_env()):
                    result = runtime.run_next()
                self.assertEqual(self.store.get(queued.job_id).status, JobStatus.QUEUED.value)
                self.assertIn("max_parallel_missions", runtime.license_parallel_defer_reason())
                # El job ya en ejecucion sigue elegible y run_next lo procesa.
                self.assertIsNotNone(result)
                assert result is not None
                self.assertEqual(result.job_id, busy.job_id)
                self.assertEqual(self.store.get(busy.job_id).status, busy_status)

    def test_advisory_mode_does_not_defer_queued_start(self) -> None:
        """Invariante: sin enforcement el gate es advisory y el QUEUED arranca aunque haya capacidad llena."""
        self._insert_job(status=JobStatus.RUNNING.value, priority=0, objective="mision activa")
        queued = self._insert_job(status=JobStatus.QUEUED.value, priority=10, objective="mision nueva")
        runtime = self._runtime(KeepRunningExecutor())
        advisory_env = {"NEXO_LICENSE_ENFORCEMENT": "", "NEXO_LICENSE_FILE": str(self.root / "license.json")}
        with mock.patch.dict(os.environ, advisory_env):
            result = runtime.run_next()
        self.assertIsNotNone(result)
        assert result is not None
        self.assertEqual(result.job_id, queued.job_id)
        self.assertEqual(self.store.get(queued.job_id).status, JobStatus.RUNNING.value)
        self.assertEqual(runtime.license_parallel_defer_reason(), "")

    def test_enforced_enterprise_unlimited_does_not_defer(self) -> None:
        """Invariante: limite -1 (enterprise) es ilimitado; enforced no difiere arranques."""
        self._insert_job(status=JobStatus.RUNNING.value, priority=0, objective="mision activa")
        queued = self._insert_job(status=JobStatus.QUEUED.value, priority=10, objective="mision nueva")
        runtime = self._runtime(KeepRunningExecutor())
        runtime.license_gate = LicenseGate(service=StaticLicenseService("enterprise"))
        with mock.patch.dict(os.environ, self._enforced_env()):
            result = runtime.run_next()
        self.assertIsNotNone(result)
        assert result is not None
        self.assertEqual(result.job_id, queued.job_id)
        self.assertEqual(self.store.get(queued.job_id).status, JobStatus.RUNNING.value)
        self.assertEqual(runtime.license_parallel_defer_reason(), "")

    def test_defer_resumes_running_job_instead_of_higher_priority_queued(self) -> None:
        """Invariante: con capacidad llena, run_next reanuda el RUNNING aunque el QUEUED tenga mas prioridad."""
        running = self._insert_job(status=JobStatus.RUNNING.value, priority=0, objective="mision activa")
        queued = self._insert_job(status=JobStatus.QUEUED.value, priority=10, objective="mision nueva")
        executor = KeepRunningExecutor()
        runtime = self._runtime(executor)
        with mock.patch.dict(os.environ, self._enforced_env()):
            result = runtime.run_next()
        self.assertIsNotNone(result)
        assert result is not None
        self.assertEqual(result.job_id, running.job_id)
        self.assertEqual(executor.executed_job_ids, [running.job_id])
        self.assertEqual(self.store.get(running.job_id).status, JobStatus.RUNNING.value)
        self.assertEqual(self.store.get(queued.job_id).status, JobStatus.QUEUED.value)

    def test_concurrent_ticks_never_exceed_parallel_limit(self) -> None:
        """Invariante: bajo ticks concurrentes nunca hay mas jobs ejecutando que el limite (2)."""
        for index in range(6):
            self._insert_job(status=JobStatus.QUEUED.value, priority=10, objective=f"mision {index}")
        executor = KeepRunningExecutor(drop_priority_on_start=True)
        runtime = self._runtime(executor)
        # Edicion personal: max_parallel_missions=2 (enforcement via env).
        runtime.license_gate = LicenseGate(service=StaticLicenseService("personal"))
        samples: list[int] = []
        samples_lock = threading.Lock()

        def _worker() -> None:
            for _ in range(4):
                runtime.run_next()
                observed = self._count_executing()
                with samples_lock:
                    samples.append(observed)

        with mock.patch.dict(os.environ, self._enforced_env()):
            threads = [threading.Thread(target=_worker) for _ in range(8)]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join(timeout=60)
        for thread in threads:
            self.assertFalse(thread.is_alive(), "worker colgado: run_next no retorno")
        self.assertTrue(samples)
        self.assertLessEqual(max(samples), 2)
        executing_final = [job for job in self.store.list() if job.status in PARALLEL_EXECUTING_STATUSES]
        queued_final = self.store.list_by_status(JobStatus.QUEUED.value)
        self.assertEqual(len(executing_final), 2)
        self.assertEqual(len(queued_final), 4)
        self.assertIn("max_parallel_missions", runtime.license_parallel_defer_reason())

    def test_awaiting_approval_does_not_consume_parallel_slot(self) -> None:
        """Invariante: awaiting_approval esta pausado por humano y no cuenta contra el limite."""
        waiting = self._insert_job(status=JobStatus.AWAITING_APPROVAL.value, priority=0, objective="espera humano")
        queued = self._insert_job(status=JobStatus.QUEUED.value, priority=10, objective="mision nueva")
        runtime = self._runtime(KeepRunningExecutor())
        with mock.patch.dict(os.environ, self._enforced_env()):
            result = runtime.run_next()
        self.assertIsNotNone(result)
        assert result is not None
        self.assertEqual(result.job_id, queued.job_id)
        self.assertEqual(self.store.get(queued.job_id).status, JobStatus.RUNNING.value)
        self.assertEqual(self.store.get(waiting.job_id).status, JobStatus.AWAITING_APPROVAL.value)
        self.assertEqual(runtime.license_parallel_defer_reason(), "")

    # --- Re-entrada al estado ejecutante (cierre del bypass approve/resume/answer) ---
    # El gate de run_next solo cubre arranques QUEUED; approve_job/resume_job/
    # answer_user_decision transicionan a RUNNING por fuera de ese chokepoint y
    # son disparables por HTTP publico. La guarda _parallel_reentry_block_reason
    # hace que el limite sea un invariante del sistema y no de un solo punto.

    def test_reentry_approve_blocked_when_capacity_full_enforced(self) -> None:
        """Invariante: con capacidad llena y enforcement, aprobar no puede llevar a RUNNING."""
        self._insert_job(status=JobStatus.RUNNING.value, priority=0, objective="mision activa")
        waiting = self._insert_job(status=JobStatus.AWAITING_APPROVAL.value, priority=10, objective="pendiente")
        runtime = self._runtime(KeepRunningExecutor())
        with mock.patch.dict(os.environ, self._enforced_env()):
            with self.assertRaises(ValueError) as ctx:
                runtime.approve_job(waiting.job_id)
        self.assertIn("max_parallel_missions", str(ctx.exception))
        self.assertEqual(self.store.get(waiting.job_id).status, JobStatus.AWAITING_APPROVAL.value)

    def test_reentry_resume_blocked_when_capacity_full_enforced(self) -> None:
        """Invariante: con capacidad llena y enforcement, reanudar un BLOCKED se rechaza."""
        self._insert_job(status=JobStatus.RUNNING.value, priority=0, objective="mision activa")
        blocked = self._insert_job(status=JobStatus.BLOCKED.value, priority=10, objective="bloqueada")
        runtime = self._runtime(KeepRunningExecutor())
        with mock.patch.dict(os.environ, self._enforced_env()):
            with self.assertRaises(ValueError) as ctx:
                runtime.resume_job(blocked.job_id)
        self.assertIn("max_parallel_missions", str(ctx.exception))
        self.assertEqual(self.store.get(blocked.job_id).status, JobStatus.BLOCKED.value)

    def test_reentry_resume_allowed_in_advisory_does_not_strangle(self) -> None:
        """Invariante: en advisory (default) reanudar no se estrangula aunque haya un activo."""
        self._insert_job(status=JobStatus.RUNNING.value, priority=0, objective="mision activa")
        blocked = self._insert_job(status=JobStatus.BLOCKED.value, priority=10, objective="bloqueada")
        runtime = self._runtime(KeepRunningExecutor())
        advisory_env = {"NEXO_LICENSE_ENFORCEMENT": "", "NEXO_LICENSE_FILE": str(self.root / "license.json")}
        with mock.patch.dict(os.environ, advisory_env):
            resumed = runtime.resume_job(blocked.job_id)
        self.assertEqual(resumed.status, JobStatus.RUNNING.value)

    def test_reentry_attack_resume_cannot_exceed_limit(self) -> None:
        """Reproduce el ataque D de la verificacion adversarial: 3 BLOCKED + free enforced.

        Antes del fix, resume_job x3 dejaba 3 jobs en RUNNING (limite 1 saltado).
        Ahora solo el primero entra; los otros se rechazan hasta liberar slot.
        """
        blocked = [
            self._insert_job(status=JobStatus.BLOCKED.value, priority=10, objective=f"bloqueada {i}") for i in range(3)
        ]
        runtime = self._runtime(KeepRunningExecutor())
        activated = 0
        rejected = 0
        with mock.patch.dict(os.environ, self._enforced_env()):
            for job in blocked:
                try:
                    runtime.resume_job(job.job_id)
                    activated += 1
                except ValueError as exc:
                    self.assertIn("max_parallel_missions", str(exc))
                    rejected += 1
        self.assertEqual(activated, 1)
        self.assertEqual(rejected, 2)
        executing = [j for j in self.store.list() if j.status in PARALLEL_EXECUTING_STATUSES]
        self.assertEqual(len(executing), 1)

    def test_reentry_helper_reflects_capacity_across_all_paths(self) -> None:
        """El helper compartido por approve/resume/answer refleja el slot: lleno bloquea, libre permite."""
        runtime = self._runtime(KeepRunningExecutor())
        self._insert_job(status=JobStatus.RUNNING.value, priority=0, objective="mision activa")
        # Un job de fondo (no foreground) esperando reactivarse: con el slot lleno, bloquea.
        pending = self._insert_job(status=JobStatus.BLOCKED.value, priority=10, objective="pendiente")
        with mock.patch.dict(os.environ, self._enforced_env()):
            self.assertIn("max_parallel_missions", runtime._parallel_reentry_block_reason(pending))
        # Sin nada ejecutando, la misma guarda permite (slot libre).
        empty_runtime = AgentRuntime(job_store=JobStore(self.root / "jobs-empty"), executor=JobExecutor())
        empty_pending = empty_runtime.job_store.create(
            AgentJob.from_dict(
                {
                    **AgentJob.create(kind="debug", objective="p", input_query="x").to_dict(),
                    "status": JobStatus.BLOCKED.value,
                }
            )
        )
        with mock.patch.dict(os.environ, self._enforced_env()):
            self.assertEqual(empty_runtime._parallel_reentry_block_reason(empty_pending), "")

    # --- Turn-jobs de primer plano: no consumen slot (cierre del hallazgo adversarial C2-PAR) ---
    # Un turno conversacional (start_turn_job) es efimero y de primer plano; contarlo
    # inflaba el conteo por status y (a) violaba el invariante literal y (b) podia
    # diferir en falso una mision de fondo legitima o estrangular el chat bajo Free.

    def test_foreground_turn_does_not_consume_parallel_slot(self) -> None:
        """Vector A adversarial: mision de fondo RUNNING + turn-job foreground PLANNING.

        El turn NO cuenta -> slots ocupados = 1 (no 2), respetando free=1 sin
        estrangular el chat mientras corre una mision.
        """
        self._insert_job(status=JobStatus.RUNNING.value, priority=0, objective="mision de fondo")
        self._insert_job(status=JobStatus.PLANNING.value, priority=0, objective="turno chat", foreground=True)
        runtime = self._runtime(KeepRunningExecutor())
        with mock.patch.dict(os.environ, self._enforced_env()):
            self.assertEqual(runtime._parallel_slot_count(self.store.list()), 1)

    def test_reentry_foreground_turn_never_blocked(self) -> None:
        """Reactivar un turn-job de primer plano jamas se bloquea, aunque el unico
        slot free lo ocupe una mision de fondo (el turno no es facturable)."""
        self._insert_job(status=JobStatus.RUNNING.value, priority=0, objective="mision de fondo")
        turn = self._insert_job(status=JobStatus.BLOCKED.value, priority=10, objective="turno chat", foreground=True)
        runtime = self._runtime(KeepRunningExecutor())
        with mock.patch.dict(os.environ, self._enforced_env()):
            self.assertEqual(runtime._parallel_reentry_block_reason(turn), "")

    def test_start_turn_job_marks_foreground(self) -> None:
        """start_turn_job etiqueta el turn-job con la marca de primer plano."""
        runtime = self._runtime(KeepRunningExecutor())
        job = runtime.start_turn_job(kind="debug", objective="responder", input_query="hola")
        self.assertTrue(job.artifacts.get(FOREGROUND_TURN_ARTIFACT))
        self.assertTrue(is_foreground_turn(job))


if __name__ == "__main__":
    unittest.main()
