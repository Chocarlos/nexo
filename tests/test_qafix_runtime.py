"""Regresiones QA: I8 (active_job_id) e I11 (ambiguedad de path en assess)."""

from __future__ import annotations

from pathlib import Path

from nexo.agent_runtime import AgentRuntime
from nexo.jobs import AgentJob, JobStatus
from nexo.patcher import PendingPatch, ProposedFileChange, RepoPatcher
from nexo.project_context import ProjectContextManager
from nexo.runtime.storage import JobStore


class _CompletingExecutor:
    """Ejecutor falso que lleva el job a COMPLETED en un solo paso."""

    def execute(self, job: AgentJob) -> AgentJob:
        current = job
        for target in (
            JobStatus.PLANNING.value,
            JobStatus.RUNNING.value,
            JobStatus.VALIDATING.value,
            JobStatus.COMPLETED.value,
        ):
            if current.status != target:
                current = current.transition_to(target, reason="fake")
        return current


def test_run_next_clears_active_job_id_on_terminal(tmp_path: Path) -> None:
    store = JobStore(tmp_path / "jobs")
    runtime = AgentRuntime(job_store=store, executor=_CompletingExecutor())  # type: ignore[arg-type]
    job = AgentJob.create(kind="debug", objective="x", input_query="x")
    store.create(job)

    executed = runtime.run_next()

    assert executed is not None
    assert executed.status == JobStatus.COMPLETED.value
    # I8: no queda apuntando a un job ya cerrado.
    assert runtime.active_job_id == ""


def test_assess_denies_ambiguous_duplicate_paths(tmp_path: Path) -> None:
    root = tmp_path / "repo"
    root.mkdir()
    (root / ".git").mkdir()
    context = ProjectContextManager(root, ".chatbot_data")
    patcher = RepoPatcher(context)
    # Dos cambios que escriben la MISMA ruta -> ambiguo -> deny (I11).
    pending = PendingPatch(
        changes=(
            ProposedFileChange(path="app.py", content="x = 1\n"),
            ProposedFileChange(path="app.py", content="x = 2\n"),
        )
    )
    decision = patcher.assess(pending)
    assert decision.confirmation_policy == "deny"
    assert "ambiguo" in decision.reason.lower()


def test_assess_allows_distinct_paths(tmp_path: Path) -> None:
    root = tmp_path / "repo"
    root.mkdir()
    (root / ".git").mkdir()
    context = ProjectContextManager(root, ".chatbot_data")
    patcher = RepoPatcher(context)
    pending = PendingPatch(
        changes=(
            ProposedFileChange(path="a.py", content="x = 1\n"),
            ProposedFileChange(path="b.py", content="y = 2\n"),
        )
    )
    decision = patcher.assess(pending)
    assert decision.confirmation_policy != "deny"
