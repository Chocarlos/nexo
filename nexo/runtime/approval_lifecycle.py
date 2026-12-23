"""Ciclo de vida durable de aprobaciones y reintentos cloud del runtime.

Este mixin mantiene juntas las transiciones one-shot y su limpieza terminal.
La clase host aporta persistencia, eventos y finalizacion general de jobs.
"""

from __future__ import annotations

import logging
from dataclasses import replace
from pathlib import Path
from typing import TYPE_CHECKING, Any

from nexo.cancellation import OperationCancelled, cancellation_scope, raise_if_cancelled
from nexo.event_bus import AgentEvent
from nexo.jobs import AgentJob, JobStatus, utc_now
from nexo.model_caller import CloudFallbackApprovalRequired
from nexo.native_tool_state import NativeToolLoopError
from nexo.provider_egress import EgressApprovalRequired
from nexo.redaction import redact_sensitive_text
from nexo.runtime.license_slots import ParallelMissionGateMixin
from nexo.runtime.locking import synchronized
from nexo.runtime.native_tool_approval import mark_rejected, run_after_approval

if TYPE_CHECKING:
    from nexo.event_bus import EventBus
    from nexo.runtime.approvals import ApprovalGate
    from nexo.runtime.cancel_requests import JobAbort
    from nexo.runtime.storage import JobStore

LOGGER = logging.getLogger(__name__)


class RuntimeApprovalLifecycleMixin(ParallelMissionGateMixin):
    """Transiciones de approval con grants y snapshots server-owned."""

    if TYPE_CHECKING:  # pragma: no cover
        job_store: JobStore
        event_bus: EventBus | None
        approval_gate: ApprovalGate
        active_job_id: str
        data_dir: Path
        model_caller: Any

        def _finalize_terminal_job(self, job: AgentJob) -> AgentJob: ...
        def _begin_job_cancellation(self, job_id: str) -> JobAbort: ...
        def _cancel_locked(self, job_id: str) -> AgentJob: ...

        @staticmethod
        def _enrich_product_state(job: AgentJob) -> AgentJob: ...

    @synchronized
    def approve_job(self, job_id: str, *, confirmation_token: str = "") -> AgentJob:
        with self.job_store.mutation_guard():
            approved = self._approve_job_locked(job_id, confirmation_token=confirmation_token)
        # NEXO-sv7.1: la herramienta nativa aprobada se ejecuta una vez, fuera de la guarda de mutacion.
        return run_after_approval(self, approved)

    def _approve_job_locked(self, job_id: str, *, confirmation_token: str = "") -> AgentJob:
        job = self.job_store.get(job_id)
        if job.status in {JobStatus.COMPLETED.value, JobStatus.FAILED.value, JobStatus.CANCELLED.value}:
            raise ValueError("No se puede aprobar una mision terminal")
        self._enforce_parallel_reentry(job, "activar la mision aprobada")
        approved = self.approval_gate.approve(job, confirmation_token=confirmation_token)
        grant_method = getattr(getattr(self, "model_caller", None), "grant_cloud_fallback_once_from_job", None)
        if callable(grant_method):
            grant_id = str(grant_method(approved) or "")
            if grant_id:
                artifacts = dict(approved.artifacts)
                cloud_approval = artifacts.get("cloud_fallback_approval")
                if isinstance(cloud_approval, dict):
                    updated_cloud_approval = dict(cloud_approval)
                    updated_cloud_approval["grant_registered"] = True
                    updated_cloud_approval["grant_attempt_id"] = grant_id
                    artifacts["cloud_fallback_approval"] = updated_cloud_approval
                    approved = approved.with_runtime_payload(artifacts=artifacts)
        approved = self._enrich_product_state(approved)
        self.job_store.save(approved)
        if self.event_bus:
            self.event_bus.emit(AgentEvent(event_type="approval_registered", source="agent_runtime", job_id=job_id))
        return approved

    @synchronized
    def reject_approval(self, job_id: str, *, reason: str = "approval rechazado por usuario") -> AgentJob:
        with self.job_store.mutation_guard():
            return self._reject_approval_locked(job_id, reason=reason)

    def _reject_approval_locked(self, job_id: str, *, reason: str = "approval rechazado por usuario") -> AgentJob:
        job = self.job_store.get(job_id)
        if job.status != JobStatus.AWAITING_APPROVAL.value or not self.approval_gate.requires_approval(job):
            raise ValueError("El job no tiene una aprobacion pendiente.")
        provider_approval = job.artifacts.get("provider_egress_approval")
        if isinstance(provider_approval, dict) and provider_approval.get("status") in {
            "pending",
            "approved",
            "grant_issued",
        }:
            reject_provider = getattr(getattr(self, "model_caller", None), "reject_provider_egress_from_job", None)
            if not callable(reject_provider) or not reject_provider(job):
                raise ValueError("Provider egress cambio antes del rechazo")
        artifacts = dict(job.artifacts)
        artifacts.pop("pending_action", None)
        mark_rejected(artifacts, reason)
        cloud_approval = artifacts.get("cloud_fallback_approval")
        if isinstance(cloud_approval, dict):
            updated_cloud_approval = dict(cloud_approval)
            updated_cloud_approval["status"] = "rejected"
            updated_cloud_approval["approved"] = False
            updated_cloud_approval["rejected_at"] = utc_now()
            artifacts["cloud_fallback_approval"] = updated_cloud_approval
        rejected = replace(job, artifacts=artifacts, requires_approval=False, pending_patch=None)
        if rejected.status == JobStatus.AWAITING_APPROVAL.value:
            rejected = rejected.transition_to(JobStatus.BLOCKED.value, reason=reason)
        else:
            rejected = rejected.with_event("approval_rejected", reason=reason)
        rejected = self._finalize_terminal_job(rejected)
        self.job_store.save(rejected)
        self._discard_cloud_retry_state(job)
        if self.event_bus:
            self.event_bus.emit(AgentEvent(event_type="approval_rejected", source="agent_runtime", job_id=job_id))
        return rejected

    @synchronized
    def resolve_cloud_egress_approval(
        self,
        job_id: str,
        *,
        confirmation_token: str = "",
    ) -> tuple[AgentJob, str]:
        """Aprueba y reanuda el snapshot cloud server-owned exactamente una vez.

        Esta es la ruta comun para CLI/TUI, HTTP y cualquier adaptador que no
        deba reconstruir prompts ni manifests desde una interfaz. Desktop aun
        conserva su adapter para validar su fingerprint de wire antes de llegar
        aqui; las otras superficies invocan esta transicion directamente.
        """

        job = self.job_store.get(job_id)
        provider_approval = job.artifacts.get("provider_egress_approval")
        is_provider_retry = isinstance(provider_approval, dict)
        if is_provider_retry:
            self.approve_provider_egress_retry(job_id)
            running = self.commit_cloud_fallback_retry(job_id)
        else:
            cloud_approval = job.artifacts.get("cloud_fallback_approval")
            if not isinstance(cloud_approval, dict):
                raise ValueError("El job no tiene una aprobacion cloud durable")
            self.approve_job(job_id, confirmation_token=confirmation_token)
            running = self.commit_cloud_fallback_retry(job_id)

        approval = running.artifacts.get("cloud_fallback_approval")
        retry_digest = approval.get("retry_binding_digest") if isinstance(approval, dict) else None
        if not isinstance(retry_digest, str):
            terminal = self.finish_cloud_fallback_retry(
                job_id,
                failed_reason="cloud fallback no tiene snapshot durable ligado",
            )
            return terminal, "Cloud fallback rechazado: no existe un snapshot durable para reanudarlo."

        # Esta continuacion corre fuera de run_next: sin registrar la ejecucion, un STOP aceptado (202) no la
        # alcanza y el job terminaba en completed tras ejecutar otra herramienta.
        abort = self._begin_job_cancellation(job_id)
        aborted = False
        try:
            from nexo.cloud_retry_store import CloudRetryStore
            from nexo.runtime.native_tool_continuation import continue_native_result, native_cloud_scope

            snapshot = CloudRetryStore.for_data_dir(self.data_dir).load(job_id, expected_fingerprint=retry_digest)
            caller = getattr(self, "model_caller", None)
            if caller is None:
                raise RuntimeError("Model caller no disponible para reanudar cloud fallback")
            with cancellation_scope(abort.event), native_cloud_scope(self, running, snapshot) as registry:
                result = caller.resume_cloud_fallback_snapshot(snapshot, running)
                if is_provider_retry and not caller.mark_provider_egress_consumed_from_job(running):
                    terminal = self.finish_cloud_fallback_retry(
                        job_id,
                        failed_reason="el grant provider egress no pudo cerrarse como consumido",
                    )
                    return terminal, "La transferencia aprobada no pudo cerrarse de forma segura."
                self.job_store.save(running)
                raise_if_cancelled()
                result = continue_native_result(self, running, snapshot, result, registry)
                raise_if_cancelled()
            terminal = self.finish_cloud_fallback_retry(job_id, response=result.response)
            return terminal, result.response
        except OperationCancelled:
            aborted = True
            try:
                cancelled = self._cancel_locked(job_id)
            except BaseException as exc:
                latest = self.job_store.get(job_id)
                if latest.status == JobStatus.RUNNING.value:
                    self.finish_cloud_fallback_retry(
                        job_id, failed_reason=f"cancelacion no pudo persistirse: {type(exc).__name__}"
                    )
                raise
            return cancelled, "La mision se cancelo; no se ejecutaron mas herramientas."
        except CloudFallbackApprovalRequired as required:
            try:
                staged = self.stage_native_cloud_retry(job_id, required)
            except BaseException as exc:
                latest = self.job_store.get(job_id)
                if latest.status == JobStatus.RUNNING.value:
                    self.finish_cloud_fallback_retry(
                        job_id, failed_reason=f"continuacion no pudo persistirse: {type(exc).__name__}"
                    )
                raise
            return staged, "El ciclo necesita otro envio al proveedor. Revisa la nueva aprobacion antes de continuar."
        except NativeToolLoopError as error:
            terminal = self.finish_cloud_fallback_retry(job_id, blocked_reason=str(error))
            return terminal, str(error)
        except EgressApprovalRequired as required:
            try:
                self.stage_provider_egress_retry(job_id, required)
            except BaseException as exc:
                latest = self.job_store.get(job_id)
                if latest.status == JobStatus.RUNNING.value:
                    self.finish_cloud_fallback_retry(
                        job_id,
                        failed_reason=f"provider egress no pudo persistirse: {type(exc).__name__}",
                    )
                raise
            staged = self.job_store.get(job_id)
            return (
                staged,
                "El proveedor requiere una segunda aprobacion para transferir los adjuntos del mismo intento.",
            )
        except BaseException as exc:
            latest = self.job_store.get(job_id)
            if latest.status == JobStatus.RUNNING.value:
                terminal = self.finish_cloud_fallback_retry(
                    job_id,
                    failed_reason=f"cloud fallback aprobado fallo: {type(exc).__name__}",
                )
                if isinstance(exc, Exception):
                    return terminal, "El cloud fallback aprobado fallo; la mision quedo cerrada de forma segura."
            raise
        finally:
            abort.finish(consumed=aborted)

    @synchronized
    def stage_native_cloud_retry(self, job_id: str, required: CloudFallbackApprovalRequired) -> AgentJob:
        """Sustituye el intento consumido sin finalizar ni borrar el snapshot siguiente."""
        from nexo.cloud_retry_store import CloudRetryStore

        job = self.job_store.get(job_id)
        old = job.artifacts.get("cloud_fallback_approval")
        snapshot = required.retry_snapshot
        if (
            job.status != JobStatus.RUNNING.value
            or not isinstance(old, dict)
            or old.get("status") != "retry_committed"
            or snapshot is None
            or snapshot.native_loop is None
            or old.get("conversation_id") != required.request.conversation_id
        ):
            raise ValueError("La continuacion nativa no pertenece al intento en ejecucion")
        caller = getattr(self, "model_caller", None)
        if caller is None:
            raise RuntimeError("Model caller no disponible")
        artifacts = dict(job.artifacts)
        for key in (
            "cloud_fallback_approval",
            "cloud_fallback_retry_state",
            "provider_egress_approval",
            "pending_action",
            "actions",
            "approval_grants",
        ):
            artifacts.pop(key, None)
        artifacts["cloud_fallback_approval"] = required.request.to_dict()
        artifacts["pending_action"] = caller.cloud_fallback_pending_action(required.request)
        staged = replace(
            job.transition_to(JobStatus.AWAITING_APPROVAL.value, reason="siguiente paso cloud pendiente"),
            artifacts=artifacts,
            requires_approval=True,
            pending_patch=None,
        )
        staged = staged.with_runtime_payload(
            task_state={
                **(staged.task_state or {}),
                "status": "awaiting_approval",
                "current_step": "cloud_approval",
                "loop_iteration": snapshot.native_loop.iteration,
            }
        )
        caller.discard_cloud_fallback_grant(str(old.get("attempt_id", "")))
        actual = caller.stage_cloud_fallback_approval_from_job(
            staged, required.request, retry_snapshot=snapshot, retry_store=CloudRetryStore.for_data_dir(self.data_dir)
        )
        if actual != required.request.attempt_id:
            raise ValueError("No se pudo ligar la nueva aprobacion al checkpoint privado")
        self.job_store.save(staged)
        return staged

    @synchronized
    def finish_cloud_fallback_retry(
        self,
        job_id: str,
        *,
        response: str = "",
        failed_reason: str = "",
        blocked_reason: str = "",
    ) -> AgentJob:
        """Cierra el intento exacto y elimina grant/snapshot en todo terminal."""

        job = self.job_store.get(job_id)
        approval = job.artifacts.get("cloud_fallback_approval")
        if (
            job.status != JobStatus.RUNNING.value
            or job.requires_approval
            or not isinstance(approval, dict)
            or approval.get("status") != "retry_committed"
        ):
            raise ValueError("El job cloud no esta listo para cierre")
        attempt_id = str(approval.get("attempt_id", "") or "")
        artifacts = dict(job.artifacts)
        for key in (
            "cloud_fallback_approval",
            "cloud_fallback_retry_state",
            "provider_egress_approval",
            "pending_action",
            "actions",
            "approval_grants",
        ):
            artifacts.pop(key, None)
        artifacts["cloud_fallback_result"] = {
            "status": "failed" if failed_reason else "blocked" if blocked_reason else "completed",
            "attempt_id": attempt_id,
            "provider": str(approval.get("provider", "") or ""),
            "model": str(approval.get("model", "") or ""),
        }
        terminal = replace(
            job.with_runtime_payload(
                artifacts=artifacts,
                final_result=redact_sensitive_text(response or blocked_reason, 1200) if not failed_reason else "",
            ),
            artifacts=artifacts,
            requires_approval=False,
            pending_patch=None,
        )
        if failed_reason:
            terminal = terminal.transition_to(
                JobStatus.FAILED.value,
                reason=redact_sensitive_text(failed_reason, 300),
            )
        elif blocked_reason:
            terminal = terminal.transition_to(
                JobStatus.BLOCKED.value, reason=redact_sensitive_text(blocked_reason, 300)
            )
        else:
            terminal = terminal.transition_to(JobStatus.VALIDATING.value, reason="cloud fallback respondio")
            terminal = terminal.transition_to(JobStatus.COMPLETED.value, reason="cloud fallback aprobado completado")
        if terminal.task_state:
            terminal = terminal.with_runtime_payload(task_state={**terminal.task_state, "status": terminal.status})
        terminal = self._finalize_terminal_job(terminal)
        self.job_store.save(terminal)
        self._discard_cloud_retry_state(job)
        if self.active_job_id == job_id:
            self.active_job_id = ""
        return terminal

    @synchronized
    def commit_cloud_fallback_retry(self, job_id: str) -> AgentJob:
        """Marca durablemente el one-shot antes de cualquier contacto de red."""

        job = self.job_store.get(job_id)
        approval = job.artifacts.get("cloud_fallback_approval")
        if (
            job.status != JobStatus.RUNNING.value
            or job.requires_approval
            or not isinstance(approval, dict)
            or approval.get("status") != "grant_issued"
            or "retry_committed_at" in approval
        ):
            raise ValueError("El retry cloud ya fue comprometido o no tiene grant")
        artifacts = dict(job.artifacts)
        committed_approval = dict(approval)
        committed_approval["status"] = "retry_committed"
        committed_approval["retry_committed_at"] = utc_now()
        artifacts["cloud_fallback_approval"] = committed_approval
        committed = replace(job, artifacts=artifacts)
        self.job_store.save(committed)
        return committed

    @synchronized
    def stage_provider_egress_retry(self, job_id: str, approval_required: object) -> AgentJob:
        """Pausa el mismo retry cloud cuando el provider exige un segundo grant."""

        job = self.job_store.get(job_id)
        cloud = job.artifacts.get("cloud_fallback_approval")
        if job.status != JobStatus.RUNNING.value or not isinstance(cloud, dict):
            raise ValueError("El retry cloud no puede entrar a provider approval")
        staged = job.transition_to(JobStatus.AWAITING_APPROVAL.value, reason="provider egress pendiente")
        staged = replace(staged, requires_approval=True)
        artifacts = dict(staged.artifacts)
        retry_state = dict(artifacts.pop("cloud_fallback_approval"))
        retry_state["status"] = "grant_issued"
        retry_state.pop("retry_committed_at", None)
        artifacts["cloud_fallback_retry_state"] = retry_state
        staged = replace(staged, artifacts=artifacts)
        stage = getattr(getattr(self, "model_caller", None), "stage_provider_egress_approval_from_job", None)
        if not callable(stage) or not str(stage(staged, approval_required) or ""):
            raise ValueError("No se pudo ligar el provider egress al retry cloud")
        self.job_store.save(staged)
        return staged

    @synchronized
    def approve_provider_egress_retry(self, job_id: str) -> AgentJob:
        job = self.job_store.get(job_id)
        provider = job.artifacts.get("provider_egress_approval")
        hidden_cloud = job.artifacts.get("cloud_fallback_retry_state")
        if (
            job.status != JobStatus.AWAITING_APPROVAL.value
            or not job.requires_approval
            or not isinstance(provider, dict)
            or provider.get("status") != "pending"
            or not isinstance(hidden_cloud, dict)
        ):
            raise ValueError("Provider egress no esta pendiente sobre un retry durable")
        running = job.transition_to(JobStatus.RUNNING.value, reason="provider egress aprobado")
        running = replace(running, requires_approval=False)
        caller = getattr(self, "model_caller", None)
        batch_digest = str(provider.get("batch_digest", "") or "")
        if caller is None or not caller.approve_provider_egress_from_job(running, batch_digest=batch_digest):
            raise ValueError("Manifest provider egress cambio antes de aprobar")
        if not caller.grant_provider_egress_once_from_job(running):
            raise ValueError("No se pudo emitir el grant provider egress")
        artifacts = dict(running.artifacts)
        artifacts["cloud_fallback_approval"] = artifacts.pop("cloud_fallback_retry_state")
        running = replace(running, artifacts=artifacts)
        self.job_store.save(running)
        return running

    def _discard_cloud_retry_state(self, job: AgentJob) -> None:
        approval = job.artifacts.get("cloud_fallback_approval")
        if not isinstance(approval, dict):
            approval = job.artifacts.get("cloud_fallback_retry_state")
        attempt_id = str(approval.get("attempt_id", "") or "") if isinstance(approval, dict) else ""
        discard = getattr(getattr(self, "model_caller", None), "discard_cloud_fallback_grant", None)
        if callable(discard) and attempt_id:
            discard(attempt_id)
        try:
            from nexo.cloud_retry_store import CloudRetryStore

            CloudRetryStore.for_data_dir(self.data_dir).delete(job.job_id)
        except (OSError, TypeError, ValueError):
            LOGGER.warning("No se pudo limpiar snapshot cloud privado para %s", job.job_id)
