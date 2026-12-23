"""Regression tests para el endurecimiento de chatbot/runtime/conflicts.py.

Cubre el hallazgo confirmado: ``resolve_conflict`` hacia read-modify-write sobre
el ``JobStore`` y los workspace locks SIN tomar ``self._mutation_lock``, por lo
que corria concurrentemente con el tick del daemon (mismo bug de lost-update que
ya guardan ``cancel_job``/``approve_job`` via ``@synchronized``).

Estos tests fallan sin el decorador ``@synchronized`` sobre ``resolve_conflict``
y pasan con el.
"""

from __future__ import annotations

import shutil
import threading
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4

from nexo.agent_runtime import AgentRuntime, JobExecutor, JobStore
from nexo.conflict_resolution import ConflictResolutionManager, ConflictStateError
from nexo.jobs import AgentJob
from nexo.runtime.scheduler import RuntimeScheduler


class ConflictLedgerFailClosedTests(unittest.TestCase):
    def test_corrupt_conflict_file_raises_without_overwrite(self) -> None:
        with TemporaryDirectory() as tmp:
            conflict_file = Path(tmp) / "workspace_conflicts.json"
            conflict_file.write_text("{not-json", encoding="utf-8")
            manager = ConflictResolutionManager(conflict_file)

            with self.assertRaises(ConflictStateError):
                manager.list_conflicts()

            self.assertEqual(conflict_file.read_text(encoding="utf-8"), "{not-json")

    def test_scheduler_waits_when_conflict_manager_state_is_untrusted(self) -> None:
        class BrokenConflictManager:
            def list_conflicts(self, *, job_id=None, state=None):  # type: ignore[no-untyped-def]
                raise ConflictStateError("ledger corrupto")

        job = AgentJob.create(kind="patch", objective="edit", input_query="edit", affected_paths=("app.py",))
        scheduler = RuntimeScheduler(conflict_resolution=BrokenConflictManager())  # type: ignore[arg-type]

        self.assertIsNone(scheduler.select_next((job,)))


class ResolveConflictSynchronizationTests(unittest.TestCase):
    def _runtime(self) -> tuple[AgentRuntime, Path]:
        root = Path(__file__).resolve().parents[1] / ".test_tmp" / f"confl-hard-{uuid4().hex}"
        root.mkdir(parents=True, exist_ok=True)
        runtime = AgentRuntime(job_store=JobStore(root / "jobs"), executor=JobExecutor())
        return runtime, root

    def _make_waiting_conflict(self, runtime: AgentRuntime) -> str:
        """Crea un job bloqueado en espera de un lock que sostiene 'owner'."""
        runtime.workspace_locks.acquire(job_id="owner", targets=("app.py",), mode="write")
        waiting = runtime.create_job(
            kind="patch",
            objective="retry app edit",
            input_query="retry",
            affected_paths=("app.py",),
            lock_strategy="wait",
        )
        return str(waiting.artifacts["conflict_id"])

    def test_resolve_conflict_holds_mutation_lock_during_read_modify_write(self) -> None:
        """Mientras resolve_conflict hace get->mutate->save debe tener tomado
        _mutation_lock, de modo que el hilo del daemon no pueda intercalar su
        propio read-modify-write sobre los mismos jobs/locks (lost-update)."""
        runtime, root = self._runtime()
        try:
            conflict_id = self._make_waiting_conflict(runtime)
            runtime.workspace_locks.release_job("owner")
            runtime.conflict_resolution.mark_owner_released("owner")

            other_thread_acquired_lock: list[bool] = []
            original_get = runtime.job_store.get

            def spying_get(job_id: str):
                # Este get se invoca DENTRO de resolve_conflict (lee el job
                # bloqueado antes de mutarlo). En ese instante un hilo AJENO
                # intenta tomar el lock de mutacion sin bloquear: si lo consigue,
                # significa que resolve_conflict NO esta serializado. (El acquire
                # debe hacerse desde otro hilo: el RLock es reentrante para el
                # hilo que ejecuta resolve_conflict, asi que un acquire en este
                # mismo hilo siempre tendria exito y no probaria nada.)
                result = original_get(job_id)
                done = threading.Event()

                def probe() -> None:
                    got = runtime._mutation_lock.acquire(blocking=False)
                    if got:
                        try:
                            other_thread_acquired_lock.append(True)
                        finally:
                            runtime._mutation_lock.release()
                    else:
                        other_thread_acquired_lock.append(False)
                    done.set()

                t = threading.Thread(target=probe)
                t.start()
                done.wait(timeout=5)
                t.join(timeout=5)
                return result

            runtime.job_store.get = spying_get  # type: ignore[method-assign]
            try:
                runtime.resolve_conflict(conflict_id, strategy="retry_after_release")
            finally:
                runtime.job_store.get = original_get  # type: ignore[method-assign]

            self.assertTrue(other_thread_acquired_lock, "el get espia no se invoco dentro de resolve_conflict")
            # Desde OTRO hilo el acquire no-bloqueante debe FALLAR (False),
            # porque resolve_conflict mantiene tomado el RLock de mutacion.
            self.assertFalse(
                any(other_thread_acquired_lock),
                "resolve_conflict no mantiene _mutation_lock durante su read-modify-write "
                "(falta @synchronized): un hilo concurrente pudo tomar el lock",
            )
        finally:
            shutil.rmtree(root, ignore_errors=True)

    def test_resolve_conflict_blocks_concurrent_mutation_until_done(self) -> None:
        """Comprobacion de exclusion mutua extremo a extremo: si el hilo del
        daemon ya tiene _mutation_lock, resolve_conflict (en otro hilo) debe
        esperar y NO completar su trabajo hasta que el lock se libere."""
        runtime, root = self._runtime()
        try:
            conflict_id = self._make_waiting_conflict(runtime)
            runtime.workspace_locks.release_job("owner")
            runtime.conflict_resolution.mark_owner_released("owner")

            completed = threading.Event()
            error: list[BaseException] = []

            def call_resolve() -> None:
                try:
                    runtime.resolve_conflict(conflict_id, strategy="retry_after_release")
                except BaseException as exc:  # noqa: BLE001 - se reporta al test
                    error.append(exc)
                finally:
                    completed.set()

            # El test mantiene el lock como lo haria el tick del daemon.
            with runtime._mutation_lock:
                worker = threading.Thread(target=call_resolve)
                worker.start()
                # Con @synchronized, resolve_conflict no puede completar mientras
                # sostenemos el lock desde este hilo distinto.
                finished_while_locked = completed.wait(timeout=1.0)
                self.assertFalse(
                    finished_while_locked,
                    "resolve_conflict completo mientras otro hilo tenia _mutation_lock "
                    "(no esta serializado; falta @synchronized)",
                )

            # Liberado el lock, debe completar sin error.
            self.assertTrue(completed.wait(timeout=5), "resolve_conflict no completo tras liberar el lock")
            worker.join(timeout=5)
            self.assertEqual(error, [], f"resolve_conflict fallo: {error}")

            retried = runtime.get_job(runtime.list_conflicts()[0].blocked_job_id)
            self.assertFalse(retried.artifacts["waiting_for_lock"])
            self.assertTrue(retried.artifacts["file_changes_enabled"])
        finally:
            shutil.rmtree(root, ignore_errors=True)


if __name__ == "__main__":
    unittest.main()
