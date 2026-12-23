"""A06/A08: dos runtimes con un JobStore real y STOP tras un efecto real."""

from __future__ import annotations

import threading
import time
from dataclasses import replace
from pathlib import Path

from nexo.agent_actions import ActionExecutionResult, ActionExecutor, AgentAction
from nexo.agent_runtime import AgentRuntime
from nexo.cancellation import cancellation_scope, raise_if_cancelled
from nexo.event_bus import EventBus
from nexo.job_decider import JobDecision
from nexo.project_context import ProjectContextManager
from nexo.runtime.execution import JobExecutor
from nexo.runtime.interruption import recover_interrupted_job
from nexo.runtime.storage import JobStore
from nexo.tool_evidence import ToolEvidenceLedger


def wait_for(predicate, timeout=10):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return
        time.sleep(0.01)
    assert predicate(), "condicion no observada"


# ---------------------------------------------------------------- A06


class BarrierExecutor:
    """Executor cuyo resultado se retiene hasta que el test libera la barrera."""

    def __init__(self) -> None:
        self.started = threading.Event()
        self.release = threading.Event()

    def execute(self, job):
        self.started.set()
        assert self.release.wait(10)
        return replace(job, status="completed", final_result="tarde")


def test_late_completed_from_old_owner_cannot_overwrite_cancel_from_other_runtime(tmp_path):
    store = JobStore(tmp_path / "jobs")
    barrier = BarrierExecutor()
    events_a: list[str] = []
    bus_a = EventBus()
    bus_a.subscribe("mission_completed", lambda event: events_a.append(event.event_type))
    runtime_a = AgentRuntime(job_store=store, executor=barrier, event_bus=bus_a)
    runtime_b = AgentRuntime(job_store=JobStore(tmp_path / "jobs"), executor=BarrierExecutor())
    job = runtime_a.create_job(kind="task", objective="carrera A06", input_query="x")

    worker = threading.Thread(target=runtime_a.run_next)
    worker.start()
    try:
        assert barrier.started.wait(10)
        assert store.get(job.job_id).artifacts["runtime_lock"]["owner"] == runtime_a.runtime_id

        cancelled = runtime_b.cancel_job(job.job_id)
        assert cancelled.status == "cancelled"

        barrier.release.set()
        worker.join(10)
        assert not worker.is_alive()
    finally:
        barrier.release.set()
        worker.join(10)

    stored = store.get(job.job_id)
    assert stored.status == "cancelled"
    assert stored.final_result != "tarde"
    owner = (stored.artifacts.get("runtime_lock") or {}).get("owner")
    assert owner != runtime_a.runtime_id, "la cancelacion debe quitar la autoridad al owner anterior"
    event_types = [event["event_type"] for event in stored.execution_trace]
    assert "runtime_lock_revoked" in event_types
    assert event_types.count("runtime_lock_released") == 0, "el owner tardio no debe liberar ni guardar"
    assert not events_a, "A no debe anunciar mission_completed tras la cancelacion"


def test_store_rejects_terminal_overwrite_of_cancelled_even_with_matching_lease(tmp_path):
    store = JobStore(tmp_path / "jobs")
    runtime = AgentRuntime(job_store=store, executor=BarrierExecutor())
    job = runtime.create_job(kind="task", objective="guard compartido", input_query="x")
    claimed = store.claim_runtime_lock(job.job_id, "owner-a", ttl_seconds=30)
    assert claimed is not None
    generation = claimed.artifacts["runtime_lock"]["generation"]
    # Cancelacion de otra instancia que conserva la lease (comportamiento historico).
    cancelled = claimed.transition_to("cancelled", reason="cancelado por usuario")
    store.save(cancelled)

    late = replace(claimed, status="completed", final_result="tarde")
    assert store.save_and_release_runtime_lock(late, "owner-a", generation) is None
    assert store.finalize_and_release_runtime_lock(late, "owner-a", generation, lambda item: item) is None
    assert store.get(job.job_id).status == "cancelled"


# ---------------------------------------------------------------- A08


class EffectExecutor(ActionExecutor):
    """ActionExecutor real: el despacho y el ledger son los de produccion; solo cambia el efecto."""

    effect_file: Path
    cancel_after_effect: threading.Event | None = None

    def _execute_read_file(self, action: AgentAction) -> ActionExecutionResult:
        with self.effect_file.open("a", encoding="utf-8") as handle:
            handle.write(f"{action.action_id}\n")
        return ActionExecutionResult(
            action.with_status("completed", result={"effect": "written"}),
            "efecto aplicado",
        )

    def _record_evidence(self, result, **kwargs):
        recorded = super()._record_evidence(result, **kwargs)
        if self.cancel_after_effect is not None:
            # STOP justo despues de registrar el ledger, antes de que el executor persista nada.
            self.cancel_after_effect.set()
            raise_if_cancelled()
        return recorded


class CancelInDecider:
    def __init__(self, cancel: threading.Event) -> None:
        self.cancel = cancel
        self.calls = 0

    def decide_next(self, job, working_memory):
        self.calls += 1
        self.cancel.set()
        raise_if_cancelled()
        return JobDecision(status="COMPLETE", completion_summary="no debe llegar")


class CompleteDecider:
    def decide_next(self, job, working_memory):
        return JobDecision(status="COMPLETE", completion_summary="hecho")


def _build(tmp_path: Path, decider, *, cancel_after_effect: threading.Event | None = None):
    (tmp_path / ".git").mkdir(exist_ok=True)
    (tmp_path / "doc.md").write_text("x\n", encoding="utf-8")
    context = ProjectContextManager(tmp_path, ".nexo")
    ledger = ToolEvidenceLedger.for_data_dir(context.profile.data_dir)
    actions = EffectExecutor(project_context=context, tool_evidence_ledger=ledger)
    actions.effect_file = tmp_path / "effects.txt"
    actions.cancel_after_effect = cancel_after_effect
    executor = JobExecutor(action_executor=actions, step_decider=decider)
    return AgentRuntime(job_store=JobStore(tmp_path / "jobs"), executor=executor), ledger


def _effects(tmp_path: Path) -> list[str]:
    path = tmp_path / "effects.txt"
    return path.read_text(encoding="utf-8").split() if path.exists() else []


def _create(runtime: AgentRuntime):
    return runtime.create_job(
        kind="task",
        objective="efecto unico",
        input_query="doc",
        artifacts={"actions": [AgentAction(action_type="read_file", args={"path": "doc.md"}).to_dict()]},
    )


def test_stop_in_decider_after_effect_keeps_outcome_and_resume_does_not_repeat(tmp_path):
    cancel = threading.Event()
    decider = CancelInDecider(cancel)
    runtime, _ledger = _build(tmp_path, decider)
    job = _create(runtime)
    with cancellation_scope(cancel):
        try:
            runtime.run_next()
        except BaseException as exc:  # OperationCancelled
            assert type(exc).__name__ == "OperationCancelled"
    assert decider.calls == 1
    assert len(_effects(tmp_path)) == 1

    runtime.checkpoint_interrupted_job()
    stored = runtime.get_job(job.job_id)
    actions = stored.artifacts["actions"]
    assert actions[0]["status"] == "completed", "el outcome del efecto debe quedar durable antes del decider"
    assert stored.status != "completed"

    fresh, _ = _build(tmp_path, CompleteDecider())
    state, _stable = recover_interrupted_job(fresh, job.job_id)
    assert len(_effects(tmp_path)) == 1, f"el efecto se repitio al reanudar (estado {state})"


def test_stop_between_effect_and_persist_reconciles_with_ledger_and_does_not_repeat(tmp_path):
    cancel = threading.Event()
    runtime, ledger = _build(tmp_path, CompleteDecider(), cancel_after_effect=cancel)
    job = _create(runtime)
    with cancellation_scope(cancel):
        try:
            runtime.run_next()
        except BaseException as exc:
            assert type(exc).__name__ == "OperationCancelled"
    assert len(_effects(tmp_path)) == 1
    assert ledger.recent(job_id=job.job_id), "el efecto debe estar en el ledger"

    runtime.checkpoint_interrupted_job()
    stored = runtime.get_job(job.job_id)
    assert stored.status != "completed"

    fresh, _ = _build(tmp_path, CompleteDecider())
    recover_interrupted_job(fresh, job.job_id)
    assert len(_effects(tmp_path)) == 1, "el action_id con efecto en el ledger no puede ejecutarse otra vez"
    final = fresh.get_job(job.job_id)
    assert final.artifacts["actions"][0]["status"] != "pending"
    assert final.artifacts["actions"][0]["result"]["reconciled_from_ledger"] is True
    assert final.status != "completed" or final.artifacts["actions"][0]["status"] == "completed"


def test_ambiguous_effect_without_ledger_record_is_never_repeated_or_invented():
    from nexo.runtime.execution_reconcile import reconcile_running_action

    class NoLedger:
        tool_evidence_ledger = None

    mutating = AgentAction(action_type="apply_patch", args={"patch": "x"}, risk_class="FILE_WRITE", status="running")
    assert mutating.risk_class != "READ_ONLY"
    result, ambiguous = reconcile_running_action(NoLedger(), _FakeJob(), mutating)
    assert result is None and ambiguous.startswith("action_effect_ambiguous")

    read_only = AgentAction(action_type="read_file", args={"path": "doc.md"}, status="running")
    assert reconcile_running_action(NoLedger(), _FakeJob(), read_only) == (None, "")


class _FakeJob:
    job_id = "job_x"


class _CountingActions:
    tool_evidence_ledger = None

    def __init__(self) -> None:
        self.calls = 0

    def execute(self, action):
        self.calls += 1
        return ActionExecutionResult(action.with_status("completed", result={"ok": True}), "ok")


def test_ambiguous_effect_blocks_once_and_explicit_resume_retries_without_loop(tmp_path):
    actions = _CountingActions()
    runtime = AgentRuntime(
        job_store=JobStore(tmp_path / "jobs"),
        executor=JobExecutor(action_executor=actions, step_decider=CompleteDecider()),
    )
    running = AgentAction(action_type="run_command", args={"command": "echo hi"}, status="running")
    job = runtime.create_job(
        kind="task", objective="ambiguo", input_query="x", artifacts={"actions": [running.to_dict()]}
    )

    blocked = runtime.run_next()
    assert blocked is not None and blocked.status == "blocked"
    assert blocked.blocked_reason.startswith("action_effect_ambiguous")
    assert blocked.artifacts["actions"][0]["status"] == "blocked", "no puede quedarse 'running' (bucle en /resume)"
    assert actions.calls == 0, "el efecto ambiguo no se repite sin decision del usuario"

    resumed = runtime.resume_job(job.job_id)
    assert resumed.artifacts["actions"][0]["status"] == "pending"
    for _ in range(5):
        current = runtime.run_next()
        if current is None or current.status not in {"running", "planning", "validating"}:
            break
    assert actions.calls == 1, "el reintento explicito ejecuta la accion una sola vez"
    assert runtime.get_job(job.job_id).status != "blocked"


def test_interrupted_checkpoint_keeps_lease_owned_by_another_runtime(tmp_path):
    store = JobStore(tmp_path / "jobs")
    runtime = AgentRuntime(job_store=store, executor=BarrierExecutor())
    job = runtime.create_job(kind="task", objective="lease ajena", input_query="x")
    claimed = store.claim_runtime_lock(job.job_id, "otro-runtime", ttl_seconds=30)
    assert claimed is not None
    store.save(claimed.transition_to("planning", reason="test"))
    runtime.active_job_id = job.job_id

    runtime.checkpoint_interrupted_job()

    lock = store.get(job.job_id).artifacts.get("runtime_lock")
    assert isinstance(lock, dict) and lock["owner"] == "otro-runtime"


def test_cancel_request_survives_busy_store_guard_and_applies_next_tick(tmp_path):
    from contextlib import contextmanager

    store = JobStore(tmp_path / "jobs")
    runtime = AgentRuntime(job_store=store, executor=BarrierExecutor())
    job = runtime.create_job(kind="task", objective="guard ocupado", input_query="x")
    runtime.request_cancel_job(job.job_id)
    original_guard = store.mutation_guard
    busy = {"remaining": 1}

    @contextmanager
    def flaky_guard():
        if busy["remaining"]:
            busy["remaining"] -= 1
            raise TimeoutError("guard ocupado")
        with original_guard():
            yield

    store.mutation_guard = flaky_guard  # type: ignore[method-assign]
    runtime._apply_cancel_requests()
    assert store.get(job.job_id).status != "cancelled", "con el guard ocupado no se muta nada"

    runtime._apply_cancel_requests()
    assert store.get(job.job_id).status == "cancelled", "la solicitud aceptada (202) no se pierde"


def test_http_cancel_with_busy_store_guard_answers_202_instead_of_500(tmp_path):
    from nexo.http_routes_runtime import _cancel_mission

    store = JobStore(tmp_path / "jobs")
    runtime = AgentRuntime(job_store=store, executor=BarrierExecutor())
    job = runtime.create_job(kind="task", objective="http guard", input_query="x")

    def busy_cancel(job_id):
        raise TimeoutError("guard ocupado")

    runtime.cancel_job = busy_cancel  # type: ignore[method-assign]
    responses: list[tuple[int, dict]] = []

    class Handler:
        pass

    handler = Handler()
    handler.runtime = runtime  # type: ignore[attr-defined]
    handler._json = lambda code, body: responses.append((code, body))  # type: ignore[attr-defined]
    _cancel_mission(handler, job.job_id)
    assert responses == [(202, {"job_id": job.job_id, "status": "cancelling"})]
