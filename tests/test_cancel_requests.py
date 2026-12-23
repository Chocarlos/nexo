"""Cancelacion cooperativa lock-safe de misiones por HTTP (ProjectMem #0020)."""

from __future__ import annotations

import json
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from pathlib import Path

from nexo.agent_runtime import AgentRuntime
from nexo.cancellation import OperationCancelled, cancellation_scope, raise_if_cancelled
from nexo.event_bus import AgentEvent, EventBus
from nexo.http_server import start_server
from nexo.jobs import AgentJob, JobStatus
from nexo.runtime.execution import JobExecutor
from nexo.runtime.storage import JobStore


class _BlockingExecutor(JobExecutor):
    """Simula un paso LLM largo que sondea la cancelacion cooperativa."""

    def __init__(self) -> None:
        super().__init__()
        self.started = threading.Event()
        self.release = threading.Event()
        self.executed: list[str] = []

    def execute(self, job: AgentJob) -> AgentJob:
        self.executed.append(job.job_id)
        self.started.set()
        deadline = time.monotonic() + 20
        while not self.release.is_set() and time.monotonic() < deadline:
            raise_if_cancelled()
            time.sleep(0.01)
        return job


class CancelRequestsHttpTests(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.executor = _BlockingExecutor()
        self.events: list[AgentEvent] = []
        bus = EventBus()
        bus.subscribe("job_cancelled", self.events.append)
        self.runtime = AgentRuntime(
            job_store=JobStore(Path(tmp.name) / "jobs"),
            executor=self.executor,
            event_bus=bus,
        )
        self.server = start_server(self.runtime, host="127.0.0.1", port=0, auth_token="tok-cancel")
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        self.addCleanup(self.executor.release.set)
        self.base = f"http://127.0.0.1:{self.server.server_address[1]}"

    def _post(self, path: str) -> tuple[int, dict]:
        request = urllib.request.Request(self.base + path, data=json.dumps({}).encode(), method="POST")
        request.add_header("Authorization", "Bearer tok-cancel")
        request.add_header("Content-Type", "application/json")
        try:
            with urllib.request.urlopen(request, timeout=15) as response:
                return response.status, json.loads(response.read() or b"{}")
        except urllib.error.HTTPError as exc:
            return exc.code, json.loads(exc.read() or b"{}")

    def _job(self, objective: str, priority: int = 0) -> AgentJob:
        return self.runtime.create_job(kind="task", objective=objective, input_query=objective, priority=priority)

    def _start_tick(self) -> None:
        code, _ = self._post("/tick")
        self.assertEqual(code, 202)
        self.assertTrue(self.executor.started.wait(5))

    def _wait_tick_done(self) -> None:
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            if self.runtime._mutation_lock.acquire(timeout=0.05):
                self.runtime._mutation_lock.release()
                return
        self.fail("el tick no termino")

    def test_active_job_cancel_with_lock_held_answers_202_and_aborts_step(self) -> None:
        job = self._job("paso largo")
        self._start_tick()
        code, body = self._post(f"/missions/{job.job_id}/cancel")
        self.assertEqual((code, body), (202, {"job_id": job.job_id, "status": "cancelling"}))
        self._wait_tick_done()
        stored = self.runtime.get_job(job.job_id)
        self.assertEqual(stored.status, JobStatus.CANCELLED.value)
        self.assertEqual(self.runtime.active_job_id, "")
        self.assertEqual([e.job_id for e in self.events], [job.job_id])
        self.assertNotIn("runtime_lock", stored.artifacts)

    def test_queued_job_cancelled_during_other_tick_never_runs(self) -> None:
        running = self._job("en vuelo", priority=10)
        queued = self._job("en cola", priority=0)
        self._start_tick()
        code, body = self._post(f"/missions/{queued.job_id}/cancel")
        self.assertEqual((code, body["status"]), (202, "cancelling"))
        self.executor.release.set()
        self._wait_tick_done()
        self.assertEqual(self.runtime.get_job(queued.job_id).status, JobStatus.CANCELLED.value)
        self.runtime.tick()
        self.assertNotIn(queued.job_id, self.executor.executed)
        self.assertIn(running.job_id, self.executor.executed)

    def test_double_cancel_is_idempotent(self) -> None:
        job = self._job("doble")
        self._start_tick()
        first = self._post(f"/missions/{job.job_id}/cancel")
        second = self._post(f"/missions/{job.job_id}/cancel")
        self.assertEqual(first[0], 202)
        # La segunda ve la solicitud pendiente (202) o el job ya cancelado (400), nunca un doble efecto.
        self.assertIn(second[0], (202, 400))
        self._wait_tick_done()
        self.assertEqual(self.runtime.get_job(job.job_id).status, JobStatus.CANCELLED.value)
        self.assertEqual(len(self.events), 1)

    def test_conflicts_are_released_once(self) -> None:
        job = self._job("conflictos")
        calls: list[str] = []
        original = self.runtime._cancel_job_conflicts

        def spy(target: AgentJob, *, reason: str) -> AgentJob:
            calls.append(target.job_id)
            return original(target, reason=reason)

        self.runtime._cancel_job_conflicts = spy  # type: ignore[method-assign]
        self._start_tick()
        self._post(f"/missions/{job.job_id}/cancel")
        self._wait_tick_done()
        self.assertEqual(calls, [job.job_id])
        self.assertEqual(self.runtime.workspace_locks.list_locks(), ())

    def test_terminal_job_keeps_current_error_with_free_and_busy_lock(self) -> None:
        job = self._job("terminal")
        self.runtime.cancel_job(job.job_id)
        free_code, _ = self._post(f"/missions/{job.job_id}/cancel")
        other = self._job("otro")
        self._start_tick()
        busy_code, body = self._post(f"/missions/{job.job_id}/cancel")
        self.assertEqual((free_code, busy_code), (400, 400), body)
        self.executor.release.set()
        self._wait_tick_done()
        self.assertEqual(self.runtime.get_job(other.job_id).status, JobStatus.QUEUED.value)

    def test_unknown_job_is_404_even_with_lock_held(self) -> None:
        self._job("ocupa")
        self._start_tick()
        code, _ = self._post("/missions/no-existe/cancel")
        self.assertEqual(code, 404)

    def test_synchronous_cancel_still_answers_200(self) -> None:
        job = self._job("sincrona")
        code, body = self._post(f"/missions/{job.job_id}/cancel")
        self.assertEqual((code, body["status"]), (200, JobStatus.CANCELLED.value))

    def test_outer_turn_cancellation_still_propagates(self) -> None:
        job = self._job("turno")
        outer = threading.Event()
        timer = threading.Timer(0.2, outer.set)
        timer.start()
        self.addCleanup(timer.cancel)
        with self.assertRaises(OperationCancelled), cancellation_scope(outer):
            self.runtime.run_next()
        self.assertNotEqual(self.runtime.get_job(job.job_id).status, JobStatus.CANCELLED.value)


class CancelRequestsLockTests(unittest.TestCase):
    def test_apply_cancel_requests_takes_the_mutation_lock(self) -> None:
        # tick() la llama tambien fuera de run_next: debe tomar _mutation_lock ella misma.
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        runtime = AgentRuntime(job_store=JobStore(Path(tmp.name) / "jobs"), executor=_BlockingExecutor())
        job = runtime.create_job(kind="task", objective="cola", input_query="cola")
        runtime.request_cancel_job(job.job_id)
        owned: list[bool] = []
        original = runtime._cancel_locked

        def spy(job_id: str) -> AgentJob:
            owned.append(runtime._mutation_lock._is_owned())  # type: ignore[attr-defined]
            return original(job_id)

        runtime._cancel_locked = spy  # type: ignore[method-assign]
        runtime._apply_cancel_requests()

        self.assertEqual(owned, [True])
        self.assertEqual(runtime.get_job(job.job_id).status, JobStatus.CANCELLED.value)


class _NonCooperativeExecutor(JobExecutor):
    """Paso (tool/shell/run_tests) que no sondea la cancelacion: la solicitud llega a mitad."""

    def __init__(self) -> None:
        super().__init__()
        self.runtime: AgentRuntime | None = None

    def execute(self, job: AgentJob) -> AgentJob:
        assert self.runtime is not None
        self.runtime.request_cancel_job(job.job_id)  # como la ruta HTTP con el lock ocupado
        return job


class CancelRequestsRegressionTests(unittest.TestCase):
    def _runtime(self, executor: JobExecutor) -> tuple[AgentRuntime, list[AgentEvent]]:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        events: list[AgentEvent] = []
        bus = EventBus()
        bus.subscribe("job_cancelled", events.append)
        bus.subscribe("cancel_request_dropped", events.append)
        runtime = AgentRuntime(job_store=JobStore(Path(tmp.name) / "jobs"), executor=executor, event_bus=bus)
        return runtime, events

    def test_cancel_accepted_during_non_cooperative_step_is_applied(self) -> None:
        # Revision Ola 1 (B1): si el paso termina sin sondear, la solicitud aceptada
        # con 202 no puede descartarse; el job queda cancelado tras el tick.
        executor = _NonCooperativeExecutor()
        runtime, events = self._runtime(executor)
        executor.runtime = runtime
        job = runtime.create_job(kind="task", objective="paso largo", input_query="q")

        runtime.tick()

        self.assertEqual(runtime.get_job(job.job_id).status, JobStatus.CANCELLED.value)
        self.assertEqual([event.event_type for event in events], ["job_cancelled"])
        self.assertEqual(runtime._cancel_reqs().drain(), [])

    def test_dropped_cancel_request_is_visible(self) -> None:
        # Revision Ola 1 (I2): el cliente ya recibio 202; el descarte emite un evento.
        runtime, events = self._runtime(_BlockingExecutor())
        job = runtime.create_job(kind="task", objective="ya cancelado", input_query="q")
        runtime.cancel_job(job.job_id)
        runtime._cancel_reqs().request(job.job_id)  # solicitud que ya no aplica

        runtime._apply_cancel_requests()

        dropped = [event for event in events if event.event_type == "cancel_request_dropped"]
        self.assertEqual(len(dropped), 1)
        self.assertEqual(dropped[0].job_id, job.job_id)
        self.assertEqual(dropped[0].severity, "warning")


if __name__ == "__main__":
    unittest.main()
