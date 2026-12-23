"""Adapter durable de aprobaciones runtime para Desktop.

No transforma una aprobacion en texto de chat: relee el job, verifica el
fingerprint visible y ejecuta el snapshot privado exacto bajo el lock runtime.
"""

from __future__ import annotations

import hmac
from typing import Any, cast

from nexo.bridge.approval_identity import approval_fingerprint as _approval_fingerprint
from nexo.cloud_retry_store import CloudRetryStore
from nexo.contracts import TaskRuntimeState
from nexo.conversation_scope import ConversationScope
from nexo.jobs import AgentJob, JobStatus
from nexo.runtime import native_tool_approval


def _detect_pending_approval(engine: Any, *, job_id: str = "") -> dict[str, Any] | None:
    """Consulta diferida a la fuente autoritativa tras cargar el bridge."""

    from nexo.bridge.session import _detect_pending_approval as detect_pending_approval

    return detect_pending_approval(engine, job_id=job_id) if job_id else detect_pending_approval(engine)


def _project_resolution(engine: object, status: str, step: str, *, decision: str) -> None:
    cast(Any, engine).last_task_state = TaskRuntimeState(status=status, current_step=step, loop_iteration=0)
    if decision == "approve" and status not in {
        JobStatus.COMPLETED.value,
        JobStatus.BLOCKED.value,
        JobStatus.FAILED.value,
    }:
        raise RuntimeError("La decision no termino en un estado definitivo")


def _project_cloud_resolution(engine: object, job: AgentJob, step: str, *, previous_fingerprint: str) -> None:
    if job.status == JobStatus.AWAITING_APPROVAL.value and job.requires_approval:
        pending = _detect_pending_approval(engine, job_id=job.job_id)
        if (
            pending is not None
            and pending.get("job_id") == job.job_id
            and _approval_fingerprint(pending) != previous_fingerprint
        ):
            cast(Any, engine).last_task_state = TaskRuntimeState(status=job.status, current_step=step, loop_iteration=0)
            return
    _project_resolution(engine, job.status, step, decision="approve")


class DurableRuntimeApprovalAdapter:
    def resolve(
        self,
        engine: object,
        scope: ConversationScope,
        *,
        decision: str,
        conversation_id: str,
        turn_id: str,
        job_id: str,
        token: str,
        expected_fingerprint: str,
    ) -> object:
        del turn_id  # El turn_id coordina el bridge; la autoridad es job+fingerprint.
        if decision not in {"approve", "reject"}:
            raise ValueError("Decision de aprobacion runtime invalida")
        if scope.conversation_id != conversation_id:
            raise ValueError("La aprobacion runtime pertenece a otra conversacion")
        runtime = getattr(engine, "agent_runtime", None)
        model_caller = getattr(engine, "model_caller", None)
        if runtime is None or model_caller is None:
            raise RuntimeError("Runtime/model caller no disponibles")
        runtime_lock = getattr(runtime, "_mutation_lock", None)
        if runtime_lock is None:
            raise RuntimeError("Runtime sin lock de mutacion")
        with runtime_lock:
            current = _detect_pending_approval(engine, job_id=job_id)
            if current is None or str(current.get("job_id", "") or "") != job_id:
                raise ValueError("La aprobacion runtime ya no esta pendiente")
            actual_fingerprint = _approval_fingerprint(current)
            if not (
                isinstance(expected_fingerprint, str)
                and len(expected_fingerprint) == 64
                and hmac.compare_digest(actual_fingerprint, expected_fingerprint)
            ):
                raise ValueError("La aprobacion runtime cambio antes del grant")
            job = runtime.job_store.get(job_id)
            provider_approval = job.artifacts.get("provider_egress_approval")
            if isinstance(provider_approval, dict):
                response = self._resolve_provider_egress(
                    runtime,
                    model_caller,
                    job,
                    decision=decision,
                )
                if decision == "approve":
                    settled = runtime.job_store.get(job_id)
                    _project_cloud_resolution(
                        engine, settled, "provider_egress", previous_fingerprint=actual_fingerprint
                    )
                return response
            approval = job.artifacts.get("cloud_fallback_approval")
            if not isinstance(approval, dict):
                response = self._resolve_generic(runtime, job, decision=decision, token=token)
                settled = runtime.job_store.get(job_id)
                _project_resolution(engine, settled.status, "tool_approval", decision=decision)
                if native_tool_approval.is_native_job(job):
                    save = getattr(getattr(engine, "session", None), "save", None)
                    if callable(save):
                        save()
                    if settled.status == JobStatus.FAILED.value:
                        raise RuntimeError(str(response))
                return response
            if (
                job.status != JobStatus.AWAITING_APPROVAL.value
                or not job.requires_approval
                or str(approval.get("conversation_id", "") or "") != conversation_id
                or str(approval.get("status", "") or "") != "pending"
            ):
                raise ValueError("El job cloud no esta pendiente para esta conversacion")
            if decision == "reject":
                runtime.reject_approval(job_id, reason="cloud fallback rechazado por usuario")
                return "Cloud fallback rechazado. No se envio ningun dato al proveedor."
            retry_fingerprint = approval.get("retry_binding_digest")
            if not isinstance(retry_fingerprint, str):
                raise ValueError("El job cloud no tiene snapshot durable ligado")
            retry_store = CloudRetryStore.for_data_dir(runtime.data_dir)
            retry_store.load(job_id, expected_fingerprint=retry_fingerprint)
            resolved, output = runtime.resolve_cloud_egress_approval(job_id, confirmation_token=token)
            _project_cloud_resolution(engine, resolved, "cloud_egress", previous_fingerprint=actual_fingerprint)
            if resolved.status == JobStatus.FAILED.value:
                raise RuntimeError(output)
            return output

    @staticmethod
    def _resolve_provider_egress(runtime, model_caller, job, *, decision: str) -> object:
        if decision == "reject":
            rejected = model_caller.reject_provider_egress_from_job(job)
            if not rejected:
                raise ValueError("Provider egress cambio antes del rechazo")
            runtime.job_store.save(job)
            runtime.reject_approval(job.job_id, reason="provider egress rechazado por usuario")
            return "Transferencia de adjuntos rechazada. No se envio ningun dato al proveedor."
        hidden_cloud = job.artifacts.get("cloud_fallback_retry_state")
        if not isinstance(hidden_cloud, dict):
            raise RuntimeError(
                "Provider egress no tiene continuation snapshot server-owned; la aprobacion permanece pendiente"
            )
        retry_digest = hidden_cloud.get("retry_binding_digest")
        if not isinstance(retry_digest, str):
            raise ValueError("Provider egress no esta ligado al snapshot cloud durable")
        store = CloudRetryStore.for_data_dir(runtime.data_dir)
        store.load(job.job_id, expected_fingerprint=retry_digest)
        resolved, output = runtime.resolve_cloud_egress_approval(job.job_id)
        if resolved.status == JobStatus.FAILED.value:
            raise RuntimeError(output)
        return output

    @staticmethod
    def _resolve_generic(runtime, job, *, decision: str, token: str) -> object:
        if decision == "reject":
            runtime.reject_approval(job.job_id, reason="approval runtime rechazado por usuario")
            return "Aprobacion runtime rechazada."
        runtime.approve_job(job.job_id, confirmation_token=token)
        runtime.active_job_id = job.job_id
        continued = runtime.run_next(job_id=job.job_id)
        if continued is None or continued.job_id != job.job_id:
            settled = runtime.job_store.get(job.job_id)
            if native_tool_approval.is_native_job(settled) and settled.status in {"completed", "blocked", "failed"}:
                # NEXO-sv7.1: una herramienta nativa aprobada ya se ejecuto dentro de approve_job.
                return settled.final_result or f"Job {settled.job_id}: {settled.status}"
            raise RuntimeError(
                "El job fue aprobado pero su continuation server-owned no pudo ejecutarse; conserva estado runtime"
            )
        return continued.final_result or f"Job {continued.job_id}: {continued.status}"
