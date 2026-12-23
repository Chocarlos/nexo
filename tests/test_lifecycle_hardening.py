"""Regression tests for chatbot/runtime/lifecycle.py hardening.

Cubren dos clases de defectos confirmados:

1. Concurrencia: varios mutadores del ciclo de vida hacian read-modify-write
   sobre el JobStore (y sobre `active_job_id`) SIN tomar `_mutation_lock`, asi
   que podian intercalarse con el `tick()` del daemon y perder actualizaciones
   (lost update). Estos tests verifican, por comportamiento, que el lock esta
   tomado mientras el metodo persiste el job.

2. Correctitud: `resume_job` sobre un job BLOCKED por una accion en estado
   'failed'/'blocked' no reabria la accion, asi que el siguiente tick la
   re-bloqueaba al instante (bucle RUNNING->BLOCKED irrecuperable).

Cada test FALLA sin el fix y PASA con el.
"""

from __future__ import annotations

import shutil
import threading
import unittest
from pathlib import Path
from uuid import uuid4

from nexo.agent_actions import AgentAction
from nexo.agent_runtime import AgentRuntime, JobExecutor, JobStore
from nexo.event_bus import AgentEvent
from nexo.jobs import JobStatus


class _DepthTrackingLock:
    """RLock real que registra la profundidad maxima de adquisicion vista.

    Sirve para comprobar, por comportamiento, que un metodo se ejecuto bajo
    `_mutation_lock`: el codigo instrumentado consulta `depth` mientras corre.
    """

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self.depth = 0

    def acquire(self, *args: object, **kwargs: object) -> bool:
        acquired = self._lock.acquire(*args, **kwargs)
        if acquired:
            self.depth += 1
        return acquired

    def release(self) -> None:
        self.depth -= 1
        self._lock.release()

    def __enter__(self) -> _DepthTrackingLock:
        self.acquire()
        return self

    def __exit__(self, *exc: object) -> None:
        self.release()


class LifecycleHardeningTests(unittest.TestCase):
    def setUp(self) -> None:
        workspace_root = Path(__file__).resolve().parents[1]
        self.root = workspace_root / ".test_tmp" / f"lifecycle-harden-{uuid4().hex}"
        self.root.mkdir(parents=True, exist_ok=True)
        self.store = JobStore(self.root / "jobs")

    def tearDown(self) -> None:
        shutil.rmtree(self.root, ignore_errors=True)

    def _runtime_with_tracked_lock(self) -> tuple[AgentRuntime, _DepthTrackingLock, list[int]]:
        """Crea un runtime cuyo `_mutation_lock` registra profundidad.

        Devuelve tambien una lista que captura la profundidad del lock en cada
        `job_store.save(...)`, para verificar que el metodo persiste bajo el lock.
        """
        runtime = AgentRuntime(job_store=self.store, executor=JobExecutor())
        tracker = _DepthTrackingLock()
        runtime._mutation_lock = tracker
        save_depths: list[int] = []
        original_save = runtime.job_store.save

        def _recording_save(job):  # type: ignore[no-untyped-def]
            save_depths.append(tracker.depth)
            return original_save(job)

        runtime.job_store.save = _recording_save  # type: ignore[assignment]
        return runtime, tracker, save_depths

    # --- Concurrencia: mutadores deben correr bajo _mutation_lock --------------

    def test_start_turn_job_holds_mutation_lock_on_save(self) -> None:
        runtime, _tracker, save_depths = self._runtime_with_tracked_lock()

        runtime.start_turn_job(kind="task", objective="obj", input_query="q")

        self.assertTrue(save_depths, "start_turn_job no persistio el job")
        self.assertTrue(
            all(depth >= 1 for depth in save_depths),
            f"start_turn_job hizo save() fuera de _mutation_lock (profundidades={save_depths})",
        )

    def test_attach_cycle_result_holds_mutation_lock_on_save(self) -> None:
        runtime, _tracker, save_depths = self._runtime_with_tracked_lock()
        planned = runtime.start_turn_job(kind="task", objective="obj", input_query="q")
        save_depths.clear()

        runtime.attach_cycle_result(
            planned.job_id,
            plan=None,
            pending_patch=None,
            task_state=None,
            artifacts=None,
            affected_paths=(),
            final_result="listo",
        )

        self.assertTrue(save_depths, "attach_cycle_result no persistio el job")
        self.assertTrue(
            all(depth >= 1 for depth in save_depths),
            f"attach_cycle_result hizo save() fuera de _mutation_lock (profundidades={save_depths})",
        )

    def test_attach_cycle_result_blocks_operational_close_without_evidence(self) -> None:
        runtime = AgentRuntime(job_store=self.store, executor=JobExecutor())
        planned = runtime.start_turn_job(
            kind="task",
            objective="lee app.py",
            input_query="lee app.py",
            expected_actions=("read_file",),
        )

        closed = runtime.attach_cycle_result(
            planned.job_id,
            plan=None,
            pending_patch=None,
            task_state=None,
            artifacts={"expected_actions": ["read_file"], "intent_kind": "assisted_analysis"},
            affected_paths=(),
            final_result="Lei app.py y todo esta bien.",
        )

        self.assertEqual(closed.status, JobStatus.BLOCKED.value)
        self.assertIn("cierre rechazado", closed.blocked_reason)
        self.assertIn("mission_verification", closed.artifacts)

    def test_handle_drift_event_holds_mutation_lock_on_save(self) -> None:
        runtime, _tracker, save_depths = self._runtime_with_tracked_lock()
        # Job activo cuyos paths colisionan con el drift -> el handler lo bloquea.
        job = runtime.create_job(
            kind="task",
            objective="obj",
            input_query="q",
            affected_paths=("src/foo.py",),
        )
        job = job.transition_to(JobStatus.PLANNING.value).transition_to(JobStatus.RUNNING.value)
        self.store.save(job)
        save_depths.clear()

        runtime._handle_drift_event(
            AgentEvent(
                event_type="drift_detected",
                source="test",
                payload={"paths": ["src/foo.py"]},
            )
        )

        self.assertTrue(save_depths, "el handler de drift no bloqueo/persistio el job afectado")
        self.assertTrue(
            all(depth >= 1 for depth in save_depths),
            f"_handle_drift_event hizo save() fuera de _mutation_lock (profundidades={save_depths})",
        )

    def test_handle_repair_signal_holds_mutation_lock_on_save(self) -> None:
        runtime, _tracker, save_depths = self._runtime_with_tracked_lock()
        job = runtime.create_job(kind="task", objective="obj", input_query="q")
        job = (
            job.transition_to(JobStatus.PLANNING.value)
            .transition_to(JobStatus.RUNNING.value)
            .transition_to(JobStatus.VALIDATING.value)
        )
        self.store.save(job)
        save_depths.clear()

        runtime._handle_repair_signal(AgentEvent(event_type="patch_failed", source="test", job_id=job.job_id))

        self.assertTrue(save_depths, "el handler de repair no transiciono/persistio el job")
        self.assertTrue(
            all(depth >= 1 for depth in save_depths),
            f"_handle_repair_signal hizo save() fuera de _mutation_lock (profundidades={save_depths})",
        )

    # --- Correctitud: resume_job reabre la accion fallida ----------------------

    def _blocked_job_with_failed_action(self, runtime: AgentRuntime):
        failed_action = AgentAction(
            action_type="read_file",
            args={"path": "src/foo.py"},
            status="failed",
            result={"error": "boom"},
        )
        job = runtime.create_job(kind="task", objective="obj", input_query="q")
        job = job.transition_to(JobStatus.PLANNING.value).transition_to(JobStatus.RUNNING.value)
        job = job.with_runtime_payload(artifacts={"actions": [failed_action.to_dict()]})
        job = job.transition_to(JobStatus.BLOCKED.value, reason="action_failed: read_file")
        self.store.save(job)
        return job, failed_action

    def test_resume_job_reopens_failed_action_to_pending(self) -> None:
        runtime = AgentRuntime(job_store=self.store, executor=JobExecutor())
        job, failed_action = self._blocked_job_with_failed_action(runtime)

        resumed = runtime.resume_job(job.job_id)

        self.assertEqual(resumed.status, JobStatus.RUNNING.value)
        actions = JobExecutor._actions_for(resumed)
        self.assertEqual(len(actions), 1)
        reopened = actions[0]
        self.assertEqual(reopened.action_id, failed_action.action_id)
        # Sin el fix la accion seguiria en 'failed' y el siguiente tick la
        # re-bloquearia de inmediato.
        self.assertEqual(reopened.status, "pending")
        self.assertIsNone(reopened.result)

    def test_resume_job_does_not_immediately_reblock(self) -> None:
        runtime = AgentRuntime(job_store=self.store, executor=JobExecutor())
        job, _failed_action = self._blocked_job_with_failed_action(runtime)

        runtime.resume_job(job.job_id)
        # El guard de _run_reactive_step re-bloquea cualquier accion en
        # 'failed'/'blocked'; tras reabrirla, ese guard ya no debe dispararse.
        next_index = JobExecutor._next_action_index(JobExecutor._actions_for(runtime.get_job(job.job_id)))
        self.assertIsNotNone(next_index)
        action = JobExecutor._actions_for(runtime.get_job(job.job_id))[next_index]
        self.assertNotIn(action.status, {"failed", "blocked"})


if __name__ == "__main__":
    unittest.main()
