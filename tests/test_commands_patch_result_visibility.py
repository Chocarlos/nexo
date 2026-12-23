"""NEXO-1bn.5 M5: /cancel y el registro del resultado de patch no fallan en silencio."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import MagicMock

from nexo.commands.shared import CommandSharedMixin
from nexo.contracts import TaskRuntimeState
from nexo.patcher import PendingPatch, ProposedFileChange

GUARD_ERROR = "El job espera una decision humana; el patch no puede reanudarlo ni cerrarlo."


def _pending_patch() -> PendingPatch:
    return PendingPatch(changes=(ProposedFileChange(path="a.py", content="x = 1", reason="test"),))


def _context(job: SimpleNamespace) -> MagicMock:
    runtime = MagicMock()
    runtime.active_job_id = job.job_id
    runtime.get_job.return_value = job
    context = MagicMock()
    context.agent_runtime = runtime
    context.pending_action = None
    context.pending_patch = _pending_patch()
    return context


def test_record_patch_result_rejected_by_guard_is_logged_and_reported(caplog) -> None:
    job = SimpleNamespace(job_id="job-1", status="awaiting_user_decision")
    context = _context(job)
    context.agent_runtime.record_patch_result.side_effect = ValueError(GUARD_ERROR)
    details = ["Patch aplicado."]

    with caplog.at_level("WARNING", logger="nexo.commands.shared"):
        CommandSharedMixin._record_runtime_patch_result(
            context,
            details,
            passed=True,
            applied_paths=("a.py",),
            task_state=TaskRuntimeState(status="running", current_step="review", loop_iteration=0),
            approval_confirmed=False,
        )

    assert any("decision humana" in record.getMessage() for record in caplog.records)
    context.activity_logger.warning.assert_called_once()
    assert details[-1].startswith("Aviso: el resultado no se registro en el job job-1")


def test_cancel_clears_local_patch_when_job_is_not_awaiting_approval() -> None:
    patch = _pending_patch()
    job = SimpleNamespace(
        job_id="job-2", status="blocked", requires_approval=False, pending_patch=patch.to_dict(), artifacts={}
    )
    context = _context(job)
    context.agent_runtime.reject_approval.side_effect = ValueError("El job no tiene una aprobacion pendiente.")

    result = CommandSharedMixin()._cancel_pending_or_active(context)

    assert result.clear_pending_patch is True
    assert "no tenia una aprobacion pendiente" in result.user_message
    context.activity_logger.warning.assert_called_once()
    context.agent_runtime.cancel_job.assert_not_called()


def test_cancel_keeps_local_patch_when_reject_fails_while_awaiting_approval() -> None:
    patch = _pending_patch()
    job = SimpleNamespace(
        job_id="job-3", status="awaiting_approval", requires_approval=True, pending_patch=patch.to_dict(), artifacts={}
    )
    context = _context(job)
    context.agent_runtime.reject_approval.side_effect = ValueError("Provider egress cambio antes del rechazo")

    result = CommandSharedMixin()._cancel_pending_or_active(context)

    assert not result.clear_pending_patch
    assert "No pude rechazar el patch pendiente" in result.user_message
