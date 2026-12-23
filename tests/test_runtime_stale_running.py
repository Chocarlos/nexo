from __future__ import annotations

import shutil
import time
import unittest
from pathlib import Path
from uuid import uuid4

from nexo.agent_runtime import AgentRuntime, JobExecutor, JobStore
from nexo.cloud_retry_store import CloudRetrySnapshot, CloudRetryStore
from nexo.jobs import AgentJob, JobStatus
from nexo.llm_providers.base import ModelMessage


def _fresh_lock(*, owner: str = "runtime_other_live", ttl_seconds: float = 30.0) -> dict[str, object]:
    """runtime_lock artifact de un runtime que sigue vivo (heartbeat reciente)."""
    return {
        "owner": owner,
        "heartbeat": time.time(),
        "ttl_seconds": ttl_seconds,
        "generation": 1,
    }


class ReconcileStaleRunningJobsTests(unittest.TestCase):
    """Cobertura de reconcile_stale_running_jobs (jobs "ejecutante" huerfanos de una
    sesion anterior: running/planning/validating/repairing sin runtime_lock vivo).

    Sigue el estilo de AgentRuntimeTests en test_agent_runtime.py (mismo fixture de
    JobStore sobre .test_tmp/, mismo patron de reconstruir un AgentJob con timestamps
    fabricados via __class__(**{**to_dict(), ...}) para simular antiguedad).
    """

    def setUp(self) -> None:
        workspace_root = Path(__file__).resolve().parents[1]
        self.root = workspace_root / ".test_tmp" / f"stale-running-{uuid4().hex}"
        self.root.mkdir(parents=True, exist_ok=True)
        self.store = JobStore(self.root / "jobs")

    def tearDown(self) -> None:
        shutil.rmtree(self.root, ignore_errors=True)

    @staticmethod
    def _backdated(job: AgentJob, *, updated_at: str) -> AgentJob:
        return job.__class__(**{**job.to_dict(), "updated_at": updated_at})

    def _reloaded_runtime(self) -> AgentRuntime:
        """Simula un runtime nuevo (p.ej. reinicio de la cara Textual) leyendo el
        mismo JobStore en disco: ningun runtime_lock de este proceso esta activo."""
        return AgentRuntime(job_store=JobStore(self.root / "jobs"), executor=JobExecutor())

    # (a) zombi running sin lock y viejo -> blocked al reconciliar; resume_jobs no lo
    # marca activo ni lo devuelve como resumible.
    def test_orphaned_running_job_without_lock_is_blocked_and_excluded_from_resume(self) -> None:
        zombie = AgentJob.create(kind="mission", objective="mision de sesion anterior", input_query="old")
        zombie = zombie.transition_to(JobStatus.PLANNING.value).transition_to(JobStatus.RUNNING.value)
        zombie = self._backdated(zombie, updated_at="2000-01-01T00:00:00Z")
        self.store.save(zombie)
        reloaded_runtime = self._reloaded_runtime()

        resumed = reloaded_runtime.resume_jobs()
        reconciled = reloaded_runtime.get_job(zombie.job_id)

        self.assertEqual(resumed, ())
        self.assertEqual(reconciled.status, JobStatus.BLOCKED.value)
        self.assertIn("huerfano de sesion anterior", reconciled.execution_trace[-1]["reason"])
        self.assertEqual(reloaded_runtime.active_job_id, "")

    def test_reconcile_stale_jobs_chains_running_reconciliation(self) -> None:
        """reconcile_stale_jobs() (llamada por resume_jobs) debe incluir la nueva
        reconciliacion junto a planning/blocked; cubre planning/running/validating/
        repairing, no solo running."""
        zombie = AgentJob.create(kind="mission", objective="validando cuando murio", input_query="old")
        zombie = (
            zombie.transition_to(JobStatus.PLANNING.value)
            .transition_to(JobStatus.RUNNING.value)
            .transition_to(JobStatus.VALIDATING.value)
        )
        zombie = self._backdated(zombie, updated_at="2000-01-01T00:00:00Z")
        self.store.save(zombie)
        runtime = self._reloaded_runtime()

        reconciled = runtime.reconcile_stale_jobs()

        self.assertEqual([job.job_id for job in reconciled], [zombie.job_id])
        self.assertEqual(runtime.get_job(zombie.job_id).status, JobStatus.BLOCKED.value)

    # (b) running con lock FRESCO (otro runtime vivo) -> intacto.
    def test_running_job_with_fresh_lock_is_untouched(self) -> None:
        job = AgentJob.create(kind="mission", objective="viva en otro runtime", input_query="alive")
        job = job.transition_to(JobStatus.PLANNING.value).transition_to(JobStatus.RUNNING.value)
        job = job.with_runtime_payload(artifacts={"runtime_lock": _fresh_lock()})
        # updated_at viejo a proposito: el lock fresco debe proteger el job aunque el
        # campo de fecha por si solo pareciera huerfano (criterio es lock Y antiguedad).
        job = self._backdated(job, updated_at="2000-01-01T00:00:00Z")
        self.store.save(job)
        runtime = self._reloaded_runtime()

        reconciled = runtime.reconcile_stale_running_jobs()

        self.assertEqual(reconciled, ())
        self.assertEqual(runtime.get_job(job.job_id).status, JobStatus.RUNNING.value)

    # (c) running reciente (< umbral) sin lock -> intacto.
    def test_recent_running_job_without_lock_is_untouched(self) -> None:
        job = AgentJob.create(kind="mission", objective="recien arrancado", input_query="new")
        job = job.transition_to(JobStatus.PLANNING.value).transition_to(JobStatus.RUNNING.value)
        self.store.save(job)
        runtime = self._reloaded_runtime()

        reconciled = runtime.reconcile_stale_running_jobs()

        self.assertEqual(reconciled, ())
        self.assertEqual(runtime.get_job(job.job_id).status, JobStatus.RUNNING.value)

    # (d) awaiting_approval viejo -> intacto (pausado esperando a un humano, no a un
    # ejecutor; fuera del contrato de esta reconciliacion).
    def test_stale_awaiting_approval_job_is_untouched(self) -> None:
        job = AgentJob.create(
            kind="patch",
            objective="espera aprobacion",
            input_query="patch",
            requires_approval=True,
        )
        job = job.transition_to(JobStatus.PLANNING.value).transition_to(JobStatus.AWAITING_APPROVAL.value)
        job = self._backdated(job, updated_at="2000-01-01T00:00:00Z")
        self.store.save(job)
        runtime = self._reloaded_runtime()

        reconciled = runtime.reconcile_stale_running_jobs()

        self.assertEqual(reconciled, ())
        self.assertEqual(runtime.get_job(job.job_id).status, JobStatus.AWAITING_APPROVAL.value)

    # (e) updated_at malformado -> intacto (fail-closed: no reconciliar si la fecha no
    # parsea, en vez de asumir "muy viejo").
    def test_malformed_updated_at_is_not_reconciled_fail_closed(self) -> None:
        job = AgentJob.create(kind="mission", objective="timestamp corrupto", input_query="bad")
        job = job.transition_to(JobStatus.PLANNING.value).transition_to(JobStatus.RUNNING.value)
        job = self._backdated(job, updated_at="not-a-timestamp")
        self.store.save(job)
        runtime = self._reloaded_runtime()

        reconciled = runtime.reconcile_stale_running_jobs()

        self.assertEqual(reconciled, ())
        self.assertEqual(runtime.get_job(job.job_id).status, JobStatus.RUNNING.value)

    # (f) el blocked reconciliado se puede reanudar con resume_job (no es un cierre
    # destructivo: el usuario recupera el control con /resume).
    def test_reconciled_zombie_can_be_resumed(self) -> None:
        zombie = AgentJob.create(kind="mission", objective="mision recuperable", input_query="old")
        zombie = zombie.transition_to(JobStatus.PLANNING.value).transition_to(JobStatus.RUNNING.value)
        zombie = self._backdated(zombie, updated_at="2000-01-01T00:00:00Z")
        self.store.save(zombie)
        runtime = self._reloaded_runtime()
        runtime.reconcile_stale_running_jobs()
        self.assertEqual(runtime.get_job(zombie.job_id).status, JobStatus.BLOCKED.value)

        resumed = runtime.resume_job(zombie.job_id)

        self.assertEqual(resumed.status, JobStatus.RUNNING.value)

    def test_reconciled_cloud_retry_discards_private_snapshot_and_runtime_grant(self) -> None:
        zombie = AgentJob.create(kind="cloud_fallback", objective="retry cloud", input_query="opaque")
        zombie = zombie.transition_to(JobStatus.PLANNING.value).transition_to(JobStatus.RUNNING.value)
        zombie = zombie.with_runtime_payload(
            artifacts={
                "cloud_fallback_approval": {
                    "attempt_id": "0123456789abcdef",
                    "status": "retry_committed",
                }
            }
        )
        zombie = self._backdated(zombie, updated_at="2000-01-01T00:00:00Z")
        self.store.save(zombie)
        retry_store = CloudRetryStore.for_data_dir(self.root)
        retry_store.save(
            zombie.job_id,
            CloudRetrySnapshot(
                attempt_id="0123456789abcdef",
                conversation_id="conv-a",
                selected_cloud_profile="cloud_fallback",
                profile_fingerprint="a" * 64,
                reason="private",
                reasoning_effort="high",
                messages=(ModelMessage(role="user", content="private payload"),),
            ),
        )
        retry_path = retry_store._path(zombie.job_id)
        runtime = self._reloaded_runtime()
        discarded: list[str] = []
        runtime.model_caller = type(
            "_Caller",
            (),
            {"discard_cloud_fallback_grant": lambda _self, attempt_id: discarded.append(attempt_id)},
        )()

        reconciled = runtime.reconcile_stale_running_jobs()

        self.assertEqual([job.job_id for job in reconciled], [zombie.job_id])
        self.assertEqual(runtime.get_job(zombie.job_id).status, JobStatus.BLOCKED.value)
        self.assertEqual(discarded, ["0123456789abcdef"])
        self.assertFalse(retry_path.exists())


if __name__ == "__main__":
    unittest.main()
