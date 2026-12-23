from __future__ import annotations

import shutil
import threading
import time
import unittest
from pathlib import Path
from uuid import uuid4

from nexo.agent_runtime import AgentRuntime
from nexo.event_bus import EventBus
from nexo.jobs import AgentJob, JobStatus
from nexo.operational_memory import OperationalMemory


class RuntimeConcurrencyTests(unittest.TestCase):
    """El runtime se muta desde el hilo del daemon (tick) y el del HTTP a la vez.

    Verifica que las mutaciones serializadas por `_mutation_lock` no pierden
    jobs (lost update en el read-modify-write del JobStore) ni lanzan errores.
    """

    def setUp(self) -> None:
        workspace_root = Path(__file__).resolve().parents[1]
        self.root = workspace_root / ".test_tmp" / f"runtime-conc-{uuid4().hex}"
        self.root.mkdir(parents=True, exist_ok=True)
        data_dir = self.root / ".chatbot_data" / "test"
        self.runtime = AgentRuntime.for_project(
            project_root=self.root,
            data_dir=data_dir,
            event_bus=EventBus.for_data_dir(data_dir),
            operational_memory=OperationalMemory.for_data_dir(data_dir),
        )

    def tearDown(self) -> None:
        shutil.rmtree(self.root, ignore_errors=True)

    def test_mutation_lock_exists_and_is_reentrant(self) -> None:
        lock = getattr(self.runtime, "_mutation_lock", None)
        self.assertIsNotNone(lock)
        # RLock: el mismo hilo puede adquirirlo de forma anidada (tick->run_next).
        with lock:
            with lock:
                pass

    def test_concurrent_create_and_tick_does_not_lose_jobs(self) -> None:
        n_threads = 8
        per_thread = 10
        errors: list[BaseException] = []
        # n_threads creadores + 1 ticker arrancan a la vez (sin el hilo principal).
        barrier = threading.Barrier(n_threads + 1)

        def _creator(idx: int) -> None:
            barrier.wait()
            try:
                for j in range(per_thread):
                    self.runtime.create_job(
                        kind="task",
                        objective=f"obj-{idx}-{j}",
                        input_query=f"q-{idx}-{j}",
                    )
            except BaseException as exc:  # noqa: BLE001 - se reexpone tras el join
                errors.append(exc)

        def _ticker() -> None:
            barrier.wait()
            try:
                for _ in range(per_thread):
                    self.runtime.tick()
            except BaseException as exc:  # noqa: BLE001
                errors.append(exc)

        threads = [threading.Thread(target=_creator, args=(i,)) for i in range(n_threads)]
        threads.append(threading.Thread(target=_ticker))
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=30)

        self.assertEqual(errors, [], f"Mutaciones concurrentes lanzaron errores: {errors}")
        jobs = self.runtime.job_store.list()
        # Sin lock, el read-modify-write concurrente perderia creaciones.
        self.assertEqual(len(jobs), n_threads * per_thread)
        ids = {job.job_id for job in jobs}
        self.assertEqual(len(ids), n_threads * per_thread, "IDs de job duplicados o perdidos")

    def test_heartbeat_keeps_long_job_from_being_reclaimed(self) -> None:
        job = self.runtime.create_job(kind="task", objective="long", input_query="long")
        started = threading.Event()
        executed_count = 0

        # Tiempos escalados (~10x) para ser robustos en CI lento bajo coverage: con
        # ttl=0.5 el heartbeat refresca cada ttl/3 ~= 167ms contra un TTL de 500ms,
        # tolerando ~2 fallos de scheduling consecutivos. Con ttl=0.05 (heartbeat 20ms
        # vs TTL 50ms) el thread se mataba de hambre en runners cargados y el lock
        # expiraba -> test flaky. Se mantiene la garantia (heartbeat conserva el lock
        # de un job largo): TTL(0.5) < espera-robo(0.9) < ejecucion(1.4).
        class SlowExecutor:
            def execute(self, selected: AgentJob) -> AgentJob:
                nonlocal executed_count
                executed_count += 1
                started.set()
                time.sleep(1.4)
                return _complete(selected)

        self.runtime.executor = SlowExecutor()
        self.runtime._claim_job = lambda selected: self.runtime.job_store.claim_runtime_lock(  # type: ignore[method-assign]
            selected.job_id,
            self.runtime.runtime_id,
            ttl_seconds=0.5,
        )
        worker = threading.Thread(target=self.runtime.run_next)
        worker.start()
        self.assertTrue(started.wait(timeout=2))
        time.sleep(0.9)
        stolen = self.runtime.job_store.claim_runtime_lock(job.job_id, "other-runtime", ttl_seconds=0.5)
        worker.join(timeout=5)

        self.assertIsNone(stolen)
        self.assertFalse(worker.is_alive())
        self.assertEqual(executed_count, 1)
        self.assertEqual(self.runtime.get_job(job.job_id).status, JobStatus.COMPLETED.value)

    def test_second_runtime_does_not_execute_same_locked_job(self) -> None:
        data_dir = self.root / ".chatbot_data" / "test"
        other = AgentRuntime.for_project(project_root=self.root, data_dir=data_dir)
        job = self.runtime.create_job(kind="task", objective="single", input_query="single")
        started = threading.Event()
        first_count = 0
        second_count = 0

        class FirstExecutor:
            def execute(self, selected: AgentJob) -> AgentJob:
                nonlocal first_count
                first_count += 1
                started.set()
                time.sleep(0.08)
                return _complete(selected)

        class SecondExecutor:
            def execute(self, selected: AgentJob) -> AgentJob:
                nonlocal second_count
                second_count += 1
                return _complete(selected)

        self.runtime.executor = FirstExecutor()
        other.executor = SecondExecutor()
        self.runtime._claim_job = lambda selected: self.runtime.job_store.claim_runtime_lock(  # type: ignore[method-assign]
            selected.job_id,
            self.runtime.runtime_id,
            ttl_seconds=0.2,
        )
        worker = threading.Thread(target=self.runtime.run_next)
        worker.start()
        self.assertTrue(started.wait(timeout=2))

        self.assertIsNone(other.run_next())
        worker.join(timeout=2)

        self.assertFalse(worker.is_alive())
        self.assertEqual(first_count, 1)
        self.assertEqual(second_count, 0)
        self.assertEqual(self.runtime.get_job(job.job_id).status, JobStatus.COMPLETED.value)

    def test_lost_lease_emits_event_and_does_not_persist_stale_completion(self) -> None:
        data_dir = self.root / ".chatbot_data" / "test"
        events = []
        self.runtime.event_bus = EventBus.for_data_dir(data_dir)
        self.runtime.event_bus.subscribe("runtime_lock_lost", events.append)
        job = self.runtime.create_job(
            kind="task",
            objective="lost",
            input_query="lost",
            affected_paths=("app.py",),
        )
        self.assertTrue(
            any(lock.owner_job_id == job.job_id for lock in self.runtime.workspace_locks.list_locks()),
            "el job de prueba debe iniciar con workspace lock activo",
        )

        class FencedExecutor:
            def execute(inner_self, selected: AgentJob) -> AgentJob:
                lock = selected.artifacts["runtime_lock"]
                artifacts = dict(selected.artifacts)
                artifacts["runtime_lock"] = {
                    "owner": "other-runtime",
                    "heartbeat": time.time(),
                    "ttl_seconds": 30,
                    "generation": int(lock["generation"]) + 1,
                }
                self.runtime.job_store.save(selected.with_runtime_payload(artifacts=artifacts))
                return _complete(selected)

        self.runtime.executor = FencedExecutor()

        result = self.runtime.run_next()

        self.assertIsNotNone(result)
        self.assertNotEqual(self.runtime.get_job(job.job_id).status, JobStatus.COMPLETED.value)
        self.assertTrue(
            any(lock.owner_job_id == job.job_id for lock in self.runtime.workspace_locks.list_locks()),
            "un runtime fenced-out no debe liberar workspace locks del nuevo owner",
        )
        self.assertFalse(
            (data_dir / "reports" / job.job_id).exists(),
            "un runtime fenced-out no debe escribir reporte terminal obsoleto",
        )
        self.assertTrue(events)
        self.assertEqual(events[0].event_type, "runtime_lock_lost")
        self.assertEqual(self.runtime.active_job_id, "")

    def test_lost_lease_during_terminal_side_effect_does_not_persist_completion(self) -> None:
        data_dir = self.root / ".chatbot_data" / "test"
        events = []
        self.runtime.event_bus = EventBus.for_data_dir(data_dir)
        self.runtime.event_bus.subscribe("runtime_lock_lost", events.append)
        job = self.runtime.create_job(kind="task", objective="lost after terminal", input_query="lost")

        class CompletingExecutor:
            def execute(self, selected: AgentJob) -> AgentJob:
                return _complete(selected)

        def steal_lock_instead_of_report(selected: AgentJob) -> AgentJob:
            lock = selected.artifacts["runtime_lock"]
            stored = self.runtime.job_store.get(job.job_id)
            artifacts = dict(stored.artifacts)
            artifacts["runtime_lock"] = {
                "owner": "other-runtime",
                "heartbeat": time.time(),
                "ttl_seconds": 30,
                "generation": int(lock["generation"]) + 1,
            }
            self.runtime.job_store.save(stored.with_runtime_payload(artifacts=artifacts))
            return selected

        self.runtime.executor = CompletingExecutor()
        self.runtime._attach_mission_report = steal_lock_instead_of_report  # type: ignore[method-assign]

        result = self.runtime.run_next()

        self.assertIsNotNone(result)
        self.assertNotEqual(self.runtime.get_job(job.job_id).status, JobStatus.COMPLETED.value)
        self.assertTrue(events)
        self.assertEqual(events[0].event_type, "runtime_lock_lost")
        self.assertEqual(self.runtime.active_job_id, "")

    def test_runtime_lock_lost_emitted_once_when_heartbeat_and_finalize_observe_same_loss(self) -> None:
        data_dir = self.root / ".chatbot_data" / "test"
        events = []
        self.runtime.event_bus = EventBus.for_data_dir(data_dir)
        self.runtime.event_bus.subscribe("runtime_lock_lost", events.append)
        job = self.runtime.create_job(kind="task", objective="lost once", input_query="lost")
        started = threading.Event()

        class SlowFencedExecutor:
            def execute(inner_self, selected: AgentJob) -> AgentJob:
                started.set()
                lock = selected.artifacts["runtime_lock"]
                artifacts = dict(selected.artifacts)
                artifacts["runtime_lock"] = {
                    "owner": "other-runtime",
                    "heartbeat": time.time(),
                    "ttl_seconds": 30,
                    "generation": int(lock["generation"]) + 1,
                }
                self.runtime.job_store.save(selected.with_runtime_payload(artifacts=artifacts))
                time.sleep(0.08)
                return _complete(selected)

        self.runtime.executor = SlowFencedExecutor()
        self.runtime._claim_job = lambda selected: self.runtime.job_store.claim_runtime_lock(  # type: ignore[method-assign]
            selected.job_id,
            self.runtime.runtime_id,
            ttl_seconds=0.05,
        )

        result = self.runtime.run_next()

        self.assertIsNotNone(result)
        self.assertTrue(started.is_set())
        self.assertEqual([event.event_type for event in events], ["runtime_lock_lost"])
        self.assertNotEqual(self.runtime.get_job(job.job_id).status, JobStatus.COMPLETED.value)

    def test_runtime_lock_lost_dedupe_is_thread_safe_per_generation(self) -> None:
        events = []
        self.runtime.event_bus.subscribe("runtime_lock_lost", events.append)
        job = self.runtime.create_job(kind="task", objective="dedupe", input_query="dedupe")

        threads = [
            threading.Thread(target=self.runtime._emit_runtime_lock_lost, args=(job.job_id, 1)) for _ in range(8)
        ]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=2)

        self.runtime._emit_runtime_lock_lost(job.job_id, 2)

        self.assertEqual(
            [(event.job_id, event.payload["generation"]) for event in events], [(job.job_id, 1), (job.job_id, 2)]
        )

    def test_late_stopped_heartbeat_does_not_reemit_cleared_loss_episode(self) -> None:
        events = []
        self.runtime.event_bus.subscribe("runtime_lock_lost", events.append)
        job = self.runtime.create_job(kind="task", objective="late heartbeat", input_query="late")
        generation = 1
        lock_lost = threading.Event()
        heartbeat_entered = threading.Event()
        release_heartbeat = threading.Event()

        def delayed_lost_renew(job_id: str, runtime_id: str, generation_arg: int):
            heartbeat_entered.set()
            self.assertTrue(release_heartbeat.wait(timeout=2))
            return None

        self.runtime.job_store.renew_runtime_lock = delayed_lost_renew  # type: ignore[method-assign]
        stop_heartbeat, heartbeat = self.runtime._start_runtime_lock_heartbeat(
            job.job_id,
            generation=generation,
            ttl_seconds=0.05,
            lock_lost=lock_lost,
        )
        self.assertTrue(heartbeat_entered.wait(timeout=2))

        self.runtime._emit_runtime_lock_lost(job.job_id, generation)
        stop_heartbeat.set()
        self.runtime._clear_runtime_lock_loss_episode(job.job_id, generation)
        release_heartbeat.set()
        heartbeat.join(timeout=2)

        self.assertFalse(heartbeat.is_alive())
        self.assertFalse(lock_lost.is_set())
        self.assertEqual([event.event_type for event in events], ["runtime_lock_lost"])

    def test_heartbeat_survives_transient_claim_guard_timeout(self) -> None:
        # ProjectMem #0001: un TimeoutError del guard de claim no debe matar el hilo
        # de heartbeat (antes moria en silencio y el lock dejaba de renovarse).
        job = self.runtime.create_job(kind="task", objective="heartbeat timeout", input_query="hb")
        lock_lost = threading.Event()
        calls: list[int] = []
        renewed_after_timeout = threading.Event()

        def flaky_renew(job_id: str, runtime_id: str, generation_arg: int):
            calls.append(generation_arg)
            if len(calls) == 1:
                raise TimeoutError("No se pudo adquirir runtime claim lock.")
            renewed_after_timeout.set()
            return object()

        self.runtime.job_store.renew_runtime_lock = flaky_renew  # type: ignore[method-assign]
        with self.assertLogs("nexo.runtime.heartbeat", level="WARNING") as captured:
            stop_heartbeat, heartbeat = self.runtime._start_runtime_lock_heartbeat(
                job.job_id,
                generation=1,
                ttl_seconds=0.06,
                lock_lost=lock_lost,
            )
            self.assertTrue(renewed_after_timeout.wait(timeout=3))
        stop_heartbeat.set()
        heartbeat.join(timeout=2)

        self.assertGreaterEqual(len(calls), 2)
        self.assertFalse(lock_lost.is_set())
        self.assertTrue(any("guard ocupado" in line for line in captured.output))

    def test_heartbeat_marks_lock_lost_when_claim_guard_stays_busy_beyond_ttl(self) -> None:
        # NEXO-1bn.4 M1: si el guard sigue ocupado mas de un TTL desde la ultima
        # renovacion, el lock pudo expirar; reintentar sin tope ocultaria la perdida.
        job = self.runtime.create_job(kind="task", objective="heartbeat ttl", input_query="hb")
        lock_lost = threading.Event()
        lost_events: list[object] = []
        self.runtime.event_bus.subscribe("runtime_lock_lost", lost_events.append)

        def always_busy(job_id: str, runtime_id: str, generation_arg: int):
            raise TimeoutError("No se pudo adquirir runtime claim lock.")

        self.runtime.job_store.renew_runtime_lock = always_busy  # type: ignore[method-assign]
        with self.assertLogs("nexo.runtime.lifecycle", level="WARNING"):
            stop_heartbeat, heartbeat = self.runtime._start_runtime_lock_heartbeat(
                job.job_id,
                generation=1,
                ttl_seconds=0.06,
                lock_lost=lock_lost,
            )
            self.assertTrue(lock_lost.wait(timeout=3))
            heartbeat.join(timeout=2)
        stop_heartbeat.set()

        self.assertFalse(heartbeat.is_alive())
        self.assertEqual(len(lost_events), 1)

    def test_terminal_finalization_holds_runtime_lock_guard_until_shared_writes_finish(self) -> None:
        job = self.runtime.create_job(
            kind="task",
            objective="guarded terminal",
            input_query="guarded",
            affected_paths=("guarded.py",),
        )
        started_finalizer = threading.Event()
        claim_result: list[AgentJob | None] = []
        contenders: list[threading.Thread] = []

        class CompletingExecutor:
            def execute(self, selected: AgentJob) -> AgentJob:
                return _complete(selected)

        def guarded_report(selected: AgentJob) -> AgentJob:
            started_finalizer.set()
            contender = threading.Thread(
                target=lambda: claim_result.append(
                    self.runtime.job_store.claim_runtime_lock(job.job_id, "runtime-b", ttl_seconds=0.2)
                )
            )
            contenders.append(contender)
            contender.start()
            time.sleep(0.05)
            self.assertEqual(claim_result, [])
            return selected

        self.runtime.executor = CompletingExecutor()
        self.runtime._attach_mission_report = guarded_report  # type: ignore[method-assign]

        result = self.runtime.run_next()

        self.assertTrue(started_finalizer.is_set())
        for contender in contenders:
            contender.join(timeout=2)
            self.assertFalse(contender.is_alive())
        self.assertIsNotNone(result)
        self.assertEqual(self.runtime.get_job(job.job_id).status, JobStatus.COMPLETED.value)
        self.assertTrue(claim_result, "el claim competidor debe terminar despues de liberar el guard")
        claimed_after_release = claim_result[0]
        self.assertIsNotNone(claimed_after_release)
        assert claimed_after_release is not None
        self.assertEqual(claimed_after_release.artifacts["runtime_lock"]["owner"], "runtime-b")
        self.assertFalse(
            any(lock.owner_job_id == job.job_id for lock in self.runtime.workspace_locks.list_locks()),
            "A solo libera workspace locks mientras conserva el guard de runtime",
        )

    def test_executor_exception_releases_lock_and_clears_active_job(self) -> None:
        job = self.runtime.create_job(kind="task", objective="boom", input_query="boom")
        events = []
        self.runtime.event_bus.subscribe("runtime_lock_lost", events.append)

        class FailingExecutor:
            def execute(self, selected: AgentJob) -> AgentJob:
                raise RuntimeError("boom")

        self.runtime.executor = FailingExecutor()

        result = self.runtime.run_next()

        assert result is not None
        stored = self.runtime.get_job(job.job_id)
        self.assertEqual(stored.status, JobStatus.FAILED.value)
        self.assertNotIn("runtime_lock", stored.artifacts)
        self.assertEqual(self.runtime.active_job_id, "")
        self.assertEqual(events, [])


def _complete(job: AgentJob) -> AgentJob:
    current = job
    if current.status == JobStatus.QUEUED.value:
        current = current.transition_to(JobStatus.PLANNING.value, reason="test")
    if current.status == JobStatus.PLANNING.value:
        current = current.transition_to(JobStatus.RUNNING.value, reason="test")
    if current.status == JobStatus.RUNNING.value:
        current = current.transition_to(JobStatus.VALIDATING.value, reason="test")
    if current.status == JobStatus.VALIDATING.value:
        current = current.transition_to(JobStatus.COMPLETED.value, reason="test")
    return current


if __name__ == "__main__":
    unittest.main()
