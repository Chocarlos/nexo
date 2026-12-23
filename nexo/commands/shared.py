from __future__ import annotations

import logging
import os
from typing import TYPE_CHECKING, Any

import requests

from nexo.agent_action_patching import assess_patch_permission
from nexo.approval_tokens import matches_strict_token, normalize_confirmation_token
from nexo.commands.base import OLLAMA_STATUS_TIMEOUT_SECONDS, CommandContext, CommandResult
from nexo.contracts import TaskRuntimeState
from nexo.egress_policy import is_privacy_strict
from nexo.event_bus import AgentEvent
from nexo.file_mutation import record_automatic_critical_mutation
from nexo.filesystem_scope import MutationPathChangedError
from nexo.ollama_client import loopback_proxies
from nexo.patcher import PendingPatch, WorkspaceLockConflict
from nexo.patcher_paths import LinkTraversalError
from nexo.permission_policy import AUTOMATIC_CRITICAL_MUTATION
from nexo.post_patch import PostPatchVerifier
from nexo.redaction import redact_sensitive_text
from nexo.validator import ResponseValidator

if TYPE_CHECKING:
    from nexo.shell_runner import PendingAction


LOGGER = logging.getLogger(__name__)


def safe_ollama_status(
    base_url: str | None = None,
    *,
    timeout: float = OLLAMA_STATUS_TIMEOUT_SECONDS,
    requester: Any = None,
) -> str:
    """Consulta local de /api/tags sin heredar proxy ni salir del host en privacy_strict."""
    resolved = (base_url if base_url is not None else os.getenv("OLLAMA_BASE_URL", "http://localhost:11434")).rstrip(
        "/"
    )
    proxies = loopback_proxies(resolved)
    if is_privacy_strict() and proxies is None:
        return f"bloqueado en {resolved} (privacy_strict impide Ollama remoto)"
    get = requester or requests.get
    try:
        response = get(
            f"{resolved}/api/tags",
            timeout=timeout,
            proxies=proxies,
            allow_redirects=False,
        )
        response.raise_for_status()
    except requests.RequestException as exc:
        return f"sin respuesta en {resolved} ({exc.__class__.__name__})"
    payload = response.json()
    models = payload.get("models", [])
    if not isinstance(models, list):
        return f"activo en {resolved}, pero la respuesta no incluye modelos"
    names = [str(model.get("name", "")).strip() for model in models[:4] if isinstance(model, dict)]
    return f"activo en {resolved}; modelos: {', '.join(name for name in names if name) or 'ninguno'}"


class CommandSharedMixin:
    """Shared helpers for Nexo's supported command surface."""

    if TYPE_CHECKING:  # pragma: no cover
        # Miembros aportados por la clase host concreta (BuiltinCommandPlugin).
        @staticmethod
        def _synthetic_job_approval_id(pending_action: PendingAction | None) -> str: ...

    @staticmethod
    def _post_patch_verifier(context: CommandContext) -> PostPatchVerifier:
        return PostPatchVerifier(
            inventory=context.inventory,
            validator=ResponseValidator(
                project_context=context.project_context,
                inventory=context.inventory,
                patcher=context.patcher,
            ),
            shell_runner=context.shell_runner,
            activity_logger=context.activity_logger,
        )

    @staticmethod
    def _help_text() -> str:
        return (
            "Nexo funciona por objetivos naturales.\n\n"
            "Ejemplos:\n"
            '- "Revisa este modulo y corrige lo seguro."\n'
            '- "Arregla este error y valida con tests."\n'
            '- "Crea el modulo de cache con sus tests."\n'
            '- "Analiza el repo y dime que falta para beta."\n\n'
            "Comandos disponibles:\n"
            "- /status   Ver estado actual\n"
            "- /cancel   Cancelar mision o accion pendiente\n"
            "- /approve  Aprobar accion sensible pendiente\n"
            "- /effort   Ajustar intensidad de razonamiento\n"
            "- /doctor   Diagnostico tecnico\n"
        )

    @staticmethod
    def _matches_strict_confirmation(normalized_input: str, context: CommandContext) -> str | None:
        if context.pending_patch and context.pending_patch.confirmation_policy == "confirm_strict":
            if matches_strict_token(normalized_input, context.pending_patch.confirmation_token):
                return "patch"
        if context.pending_action and context.pending_action.confirmation_policy == "confirm_strict":
            if matches_strict_token(normalized_input, context.pending_action.confirmation_token):
                return "action"
        return None

    @staticmethod
    def _normalize(text: str) -> str:
        return normalize_confirmation_token(text)

    @staticmethod
    def _task_status_line(context: CommandContext) -> str:
        if not context.last_task_state:
            return "sin estado reciente"
        return (
            f"{context.last_task_state.status} "
            f"(paso={context.last_task_state.current_step}, iteracion={context.last_task_state.loop_iteration})"
        )

    @staticmethod
    def _runtime_status_line(snapshot) -> str:
        if not snapshot:
            return "no disponible"
        active = snapshot.active_job_id[:12] if snapshot.active_job_id else "none"
        error = f", error={snapshot.last_error[:40]}" if snapshot.last_error else ""
        return (
            f"active={active}, queued={snapshot.queued_count}, running={snapshot.running_count}, "
            f"blocked={snapshot.blocked_count}, completed={snapshot.completed_count}{error}"
        )

    @staticmethod
    def _runtime_agent_detail(context: CommandContext) -> str:
        if not context.agent_runtime:
            return "auto=0, decision=none"
        jobs = context.agent_runtime.list_jobs()
        autonomous_count = sum(1 for job in jobs if job.autonomous)
        decision = "none"
        active_id = context.agent_runtime.active_job_id
        if active_id:
            try:
                active_job = context.agent_runtime.get_job(active_id)
                raw_decision = active_job.artifacts.get("last_decision")
                if isinstance(raw_decision, dict):
                    decision = str(raw_decision.get("status", "none") or "none")
            except (FileNotFoundError, ValueError):
                decision = "unavailable"
        return f"auto={autonomous_count}, decision={decision}"

    @staticmethod
    def _resolve_job(job_id: str, context: CommandContext):
        if context.agent_runtime is None:
            raise ValueError("runtime no disponible")
        needle = job_id.strip()
        try:
            return context.agent_runtime.get_job(needle)
        except FileNotFoundError:
            matches = [job for job in context.agent_runtime.list_jobs() if job.job_id.startswith(needle)]
            if len(matches) == 1:
                return matches[0]
            if len(matches) > 1:
                raise ValueError("prefijo ambiguo") from None
            raise

    @staticmethod
    def _split_approval_target(raw: str) -> tuple[str, str]:
        parts = str(raw or "").strip().split(maxsplit=1)
        if not parts:
            return "", ""
        return parts[0], parts[1] if len(parts) > 1 else ""

    @staticmethod
    def _strict_job_token(job) -> str:
        if isinstance(getattr(job, "pending_patch", None), dict):
            patch = job.pending_patch
            if str(patch.get("confirmation_policy", "")).strip() == "confirm_strict":
                return str(patch.get("confirmation_token", "") or "")
        pending_action = job.artifacts.get("pending_action") if isinstance(job.artifacts, dict) else None
        if (
            isinstance(pending_action, dict)
            and str(pending_action.get("confirmation_policy", "")).strip() == "confirm_strict"
        ):
            return str(pending_action.get("confirmation_token", "") or "")
        return ""

    @staticmethod
    def _risk_status_line(profile) -> str:
        if not profile or not getattr(profile, "module_risk_scores", None):
            return "ninguno"
        top_risks = sorted(profile.module_risk_scores.items(), key=lambda item: (-item[1], item[0]))[:2]
        return ", ".join(f"{path} ({score:.2f})" for path, score in top_risks)

    @staticmethod
    def _cloud_approval_followup(job) -> str:
        artifacts = job.artifacts if isinstance(getattr(job, "artifacts", None), dict) else {}
        approval = artifacts.get("cloud_fallback_approval")
        if not isinstance(approval, dict):
            return ""
        if str(approval.get("approval_kind", "")) != "cloud_fallback":
            return ""
        if str(approval.get("status", "")).strip().lower() != "approved":
            return ""
        if not bool(approval.get("grant_registered", False)):
            return ""
        return str(getattr(job, "input_query", "") or "").strip()

    @staticmethod
    def _cloud_approval_grant_id(job) -> str:
        artifacts = job.artifacts if isinstance(getattr(job, "artifacts", None), dict) else {}
        approval = artifacts.get("cloud_fallback_approval")
        if not isinstance(approval, dict):
            return ""
        if not bool(approval.get("grant_registered", False)):
            return ""
        return str(approval.get("grant_attempt_id", "") or "").strip()

    @staticmethod
    def _task_state_after_patch(
        context: CommandContext,
        *,
        pending_patch: PendingPatch | None = None,
        status: str,
        current_step: str,
        extra_context: tuple[str, ...],
    ) -> TaskRuntimeState:
        seed = context.last_task_state or TaskRuntimeState(status="running", current_step="review", loop_iteration=0)
        dynamic_context = list(seed.dynamic_context)
        for item in extra_context:
            if item and item not in dynamic_context:
                dynamic_context.append(item)
        completed = tuple(dict.fromkeys([*seed.completed_steps, "post_patch_validation"]))
        return TaskRuntimeState(
            status=status,
            current_step=current_step,
            loop_iteration=seed.loop_iteration,
            read_paths=seed.read_paths
            or tuple(
                pending_patch.paths if pending_patch else (context.pending_patch.paths if context.pending_patch else ())
            ),
            completed_steps=completed,
            subtasks=seed.subtasks,
            dynamic_context=tuple(dynamic_context),
        )

    def _cancel_pending_or_active(self, context: CommandContext) -> CommandResult:
        if context.pending_patch and context.agent_runtime:
            active_job = self._active_job_waiting_for_user(context)
            if active_job and self._runtime_patch_matches_active_job(context, context.pending_patch):
                try:
                    context.agent_runtime.reject_approval(
                        active_job.job_id,
                        reason="patch rechazado por usuario",
                    )
                except (FileNotFoundError, ValueError) as exc:
                    return self._cancel_patch_after_reject_error(context, active_job.job_id, exc)
                return CommandResult(
                    handled=True,
                    user_message="Accion pendiente cancelada.",
                    memory_note=f"Se rechazo el patch pendiente del job {active_job.job_id}.",
                    clear_pending_action=True,
                    clear_pending_patch=True,
                )
        if not context.pending_action and not context.pending_patch:
            active_job = self._active_job_waiting_for_user(context)
            if active_job and context.agent_runtime:
                if self._is_cloud_fallback_approval_job(active_job):
                    cancelled = context.agent_runtime.reject_approval(active_job.job_id, reason="cancelado por usuario")
                else:
                    cancelled = context.agent_runtime.cancel_job(active_job.job_id)
                return CommandResult(
                    handled=True,
                    user_message=f"Job pendiente cancelado: {cancelled.job_id}",
                    memory_note=f"Se cancelo el job pendiente {cancelled.job_id}.",
                    clear_pending_action=True,
                    clear_pending_patch=True,
                )
            if context.agent_runtime and context.agent_runtime.active_job_id:
                try:
                    cancelled = context.agent_runtime.cancel_job(context.agent_runtime.active_job_id)
                except (FileNotFoundError, ValueError) as exc:
                    return CommandResult(handled=True, user_message=f"No pude cancelar la mision activa: {exc}")
                return CommandResult(
                    handled=True,
                    user_message=f"Mision cancelada: {cancelled.job_id}",
                    memory_note=f"Se cancelo la mision activa {cancelled.job_id}.",
                    clear_pending_action=True,
                    clear_pending_patch=True,
                )
            return CommandResult(handled=True, user_message="No habia acciones pendientes.")
        return CommandResult(
            handled=True,
            user_message="Accion pendiente cancelada.",
            memory_note="Se cancelo una accion local pendiente.",
            clear_pending_action=True,
            clear_pending_patch=True,
        )

    @staticmethod
    def _cancel_patch_after_reject_error(context: CommandContext, job_id: str, exc: Exception) -> CommandResult:
        """Si el job ya no espera aprobacion, el patch local no es aprobable: se descarta de forma visible."""
        reason = redact_sensitive_text(str(exc), 300) or exc.__class__.__name__
        try:
            status = context.agent_runtime.get_job(job_id).status if context.agent_runtime else ""
        except (FileNotFoundError, ValueError):
            status = "inexistente"
        if status == "awaiting_approval":
            return CommandResult(handled=True, user_message=f"No pude rechazar el patch pendiente: {reason}")
        LOGGER.warning(
            "/cancel: job %s sin aprobacion pendiente (status=%s); se descarta el patch local", job_id, status
        )
        context.activity_logger.warning(f"Patch local descartado: el job {job_id} no tenia aprobacion pendiente")
        return CommandResult(
            handled=True,
            user_message=(
                f"Descarte el patch pendiente local. El job {job_id} no tenia una aprobacion pendiente "
                f"(estado: {status}); no se modifico el job."
            ),
            memory_note=f"Se descarto el patch local; el job {job_id} estaba en {status}.",
            clear_pending_action=True,
            clear_pending_patch=True,
        )

    @staticmethod
    def _is_cloud_fallback_approval_job(job) -> bool:
        artifacts = job.artifacts if isinstance(getattr(job, "artifacts", None), dict) else {}
        approval = artifacts.get("cloud_fallback_approval")
        return isinstance(approval, dict) and str(approval.get("approval_kind", "")) == "cloud_fallback"

    @staticmethod
    def _is_durable_cloud_approval_job(job) -> bool:
        """Los dos gates cloud se reanudan desde el snapshot privado, nunca texto."""

        artifacts = job.artifacts if isinstance(getattr(job, "artifacts", None), dict) else {}
        return isinstance(artifacts.get("cloud_fallback_approval"), dict) or isinstance(
            artifacts.get("provider_egress_approval"), dict
        )

    def _approve_pending(self, context: CommandContext) -> CommandResult:
        if context.pending_action:
            synthetic_job_id = ""
            if bool(getattr(self, "_approve_pending_action_via_runtime", lambda: False)()):
                synthetic_job_id = self._synthetic_job_approval_id(context.pending_action)
            if synthetic_job_id and context.agent_runtime:
                if context.pending_action.confirmation_policy == "confirm_strict":
                    return CommandResult(
                        handled=True,
                        user_message=(
                            "La accion pendiente requiere confirmacion estricta. "
                            f"Escribe exactamente: {context.pending_action.confirmation_token}"
                        ),
                    )
                try:
                    pending_job = context.agent_runtime.get_job(synthetic_job_id)
                    cloud_result = ""
                    if self._is_durable_cloud_approval_job(pending_job):
                        approved, cloud_result = context.agent_runtime.resolve_cloud_egress_approval(synthetic_job_id)
                    else:
                        approved = context.agent_runtime.approve_job(synthetic_job_id)
                except (FileNotFoundError, ValueError) as exc:
                    return CommandResult(handled=True, user_message=f"No pude aprobar el job pendiente: {exc}")
                if context.event_bus:
                    context.event_bus.emit(
                        AgentEvent(
                            event_type="approval_received",
                            source="command",
                            job_id=approved.job_id,
                            payload={"command": "/approve"},
                        )
                    )
                return CommandResult(
                    handled=True,
                    user_message=cloud_result or f"Aprobacion registrada: {approved.job_id} -> {approved.status}",
                    memory_note=f"Se aprobo la accion sensible pendiente del job {approved.job_id}.",
                    clear_pending_action=True,
                    inject_followup=self._cloud_approval_followup(approved) or None,
                    cloud_grant_attempt_id=self._cloud_approval_grant_id(approved),
                    followup_progress_message="Continuando tras aprobacion cloud.",
                )
            if context.pending_action.confirmation_policy == "confirm_strict":
                return CommandResult(
                    handled=True,
                    user_message=(
                        "La accion pendiente requiere confirmacion estricta. "
                        f"Escribe exactamente: {context.pending_action.confirmation_token}"
                    ),
                )
            result = context.shell_runner.execute(context.pending_action)
            rendered = result.render(context.max_command_output_chars)
            return CommandResult(
                handled=True,
                user_message=rendered,
                memory_note=f"Se aprobo y ejecuto una accion local: {result.command_text}",
                context_note=rendered,
                clear_pending_action=True,
            )
        if context.pending_patch:
            return self._apply_pending_patch(context)
        pending_jobs = context.agent_runtime.pending_approvals() if context.agent_runtime else ()
        if context.agent_runtime and context.agent_runtime.active_job_id:
            try:
                active_job = context.agent_runtime.get_job(context.agent_runtime.active_job_id)
            except (FileNotFoundError, ValueError):
                active_job = None
            if active_job and (active_job.status == "awaiting_approval" or active_job.requires_approval):
                pending_jobs = (active_job,)
        if not pending_jobs:
            return CommandResult(handled=True, user_message="No hay ninguna aprobacion pendiente.")
        if len(pending_jobs) > 1:
            rendered = "\n".join(
                ["Hay varias aprobaciones pendientes. Usa /approve <id>:"]
                + [f"- {job.job_id}: {job.objective[:90]}" for job in pending_jobs]
            )
            return CommandResult(handled=True, user_message=rendered)
        strict_token = self._strict_job_token(pending_jobs[0])
        if strict_token:
            return CommandResult(
                handled=True,
                user_message=(
                    "El job pendiente requiere confirmacion estricta. "
                    f"Usa /approve {pending_jobs[0].job_id} {strict_token}"
                ),
            )
        cloud_result = ""
        if context.agent_runtime and self._is_durable_cloud_approval_job(pending_jobs[0]):
            approved, cloud_result = context.agent_runtime.resolve_cloud_egress_approval(pending_jobs[0].job_id)
        else:
            approved = (
                context.agent_runtime.approve_job(pending_jobs[0].job_id) if context.agent_runtime else pending_jobs[0]
            )
        if context.event_bus:
            context.event_bus.emit(
                AgentEvent(
                    event_type="approval_received",
                    source="command",
                    job_id=approved.job_id,
                    payload={"command": "/approve"},
                )
            )
        return CommandResult(
            handled=True,
            user_message=cloud_result or f"Aprobacion registrada: {approved.job_id} -> {approved.status}",
            memory_note=f"Se aprobo la accion sensible pendiente del job {approved.job_id}.",
            inject_followup=self._cloud_approval_followup(approved) or None,
            cloud_grant_attempt_id=self._cloud_approval_grant_id(approved),
            followup_progress_message="Continuando tras aprobacion cloud.",
        )

    def _approve_job(self, job_id: str, context: CommandContext) -> CommandResult:
        if not context.agent_runtime:
            return CommandResult(handled=True, user_message="Runtime de jobs no disponible.")
        try:
            approval_target, confirmation_token = self._split_approval_target(job_id)
            job = self._resolve_job(approval_target, context)
            strict_token = self._strict_job_token(job)
            if strict_token and not matches_strict_token(confirmation_token, strict_token):
                return CommandResult(
                    handled=True,
                    user_message=(f"El job requiere confirmacion estricta. Usa /approve {job.job_id} {strict_token}"),
                )
            cloud_result = ""
            if self._is_durable_cloud_approval_job(job):
                approved, cloud_result = context.agent_runtime.resolve_cloud_egress_approval(
                    job.job_id,
                    confirmation_token=confirmation_token,
                )
            else:
                approved = context.agent_runtime.approve_job(job.job_id, confirmation_token=confirmation_token)
        except (FileNotFoundError, ValueError) as exc:
            return CommandResult(handled=True, user_message=f"No pude aprobar el job: {exc}")
        if context.event_bus:
            context.event_bus.emit(
                AgentEvent(
                    event_type="approval_received",
                    source="command",
                    job_id=approved.job_id,
                    payload={"command": "/approve"},
                )
            )
        return CommandResult(
            handled=True,
            user_message=cloud_result or f"Job aprobado: {approved.job_id} -> {approved.status}",
            memory_note=f"Se aprobo el job {approved.job_id}.",
            inject_followup=self._cloud_approval_followup(approved) or None,
            cloud_grant_attempt_id=self._cloud_approval_grant_id(approved),
            followup_progress_message="Continuando tras aprobacion cloud.",
        )

    def _apply_pending_patch(self, context: CommandContext, *, confirmation_token: str = "") -> CommandResult:
        pending_patch, _ = self._pending_patch_for_context(context)
        if not pending_patch:
            return CommandResult(handled=True, user_message="No hay ningun patch pendiente para aplicar.")
        runtime_patch_matches = self._runtime_patch_matches_active_job(context, pending_patch)
        resolver = getattr(context.tool_registry, "filesystem_scope_resolver", None)
        decision, _ = assess_patch_permission(context.patcher, pending_patch, resolver, classic=True)
        automatic = decision.reason == AUTOMATIC_CRITICAL_MUTATION
        strict = decision.confirmation_policy == "confirm_strict" or (
            not automatic and pending_patch.confirmation_policy == "confirm_strict"
        )
        expected_token = decision.confirmation_token or pending_patch.confirmation_token
        pending_patch = pending_patch.with_confirmation(
            risk_class=decision.risk_class.value,
            confirmation_policy="confirm_strict" if strict and not decision.denied else decision.confirmation_policy,
            confirmation_token=expected_token if strict else "",
            safety_reasons=pending_patch.safety_reasons,
        )
        if pending_patch.confirmation_policy == "deny":
            return CommandResult(
                handled=True,
                user_message="Patch bloqueado por politica de riesgo (deny). Cambia el perfil de riesgo y genera un nuevo patch si corresponde.",
                memory_note="Se bloqueo la aplicacion de un patch denegado por la politica de riesgo.",
                context_note="Patch denegado por politica de riesgo; no se aplicaron cambios.",
            )
        if strict and not matches_strict_token(confirmation_token, expected_token):
            return CommandResult(
                handled=True,
                user_message=(
                    "El patch pendiente requiere confirmacion estricta. "
                    f"Escribe exactamente: {pending_patch.confirmation_token}"
                ),
                pending_patch=pending_patch,
            )

        # WIRING:P3
        from nexo.hooks import run_post_patch_hooks, run_pre_patch_hooks

        pre_hook = run_pre_patch_hooks(context.project_context, pending_patch, shell_runner=context.shell_runner)
        if pre_hook.blocked:
            return CommandResult(
                handled=True,
                user_message=pre_hook.message or "Patch bloqueado por hook PrePatchApply.",
                memory_note=f"Patch bloqueado por hook PrePatchApply ({pre_hook.blocked_reason}).",
                pending_patch=pending_patch,
            )

        try:
            snapshot = context.patcher.snapshot(pending_patch)
            pre_hashes = context.patcher.pre_hashes_for(pending_patch)
            record_automatic_critical_mutation(
                context.project_context, "apply_patch", pending_patch.paths, decision.reason
            )
            applied = context.patcher.apply(pending_patch)
        except (WorkspaceLockConflict, MutationPathChangedError, LinkTraversalError) as exc:
            return CommandResult(handled=True, user_message=str(exc))
        context.patcher.record_apply(
            pending_patch, applied, pre_hashes=pre_hashes, applied_by="classic", risk_decision=decision
        )
        run_post_patch_hooks(
            context.project_context,
            pending_patch,
            applied_paths=tuple(applied.applied_paths),
            shell_runner=context.shell_runner,
        )
        context.activity_logger.command(f"Patch aplicado: {', '.join(applied.applied_paths)}")
        report = self._post_patch_verifier(context).verify(applied_paths=applied.applied_paths)
        context.patcher.mark_record_validation("PASS" if report.passed else "FAIL")
        if not report.passed:
            try:
                restored = context.patcher.restore(snapshot, expected_hashes=applied.post_hashes or None)
            except (MutationPathChangedError, WorkspaceLockConflict):
                context.patcher.mark_record_rollback(status="rollback_failed", reason="workspace_changed")
                return CommandResult(
                    handled=True,
                    user_message="La validación falló y el workspace cambió. Se conservaron las ediciones posteriores.",
                    clear_pending_patch=True,
                    refresh_inventory=True,
                )
            context.patcher.mark_record_rollback(status="rolled_back", reason="verify_patch_failed")
            context.activity_logger.warning("Rollback automatico ejecutado para: " + ", ".join(restored.applied_paths))
            details = [
                "El patch fue revertido automaticamente porque la verificacion post-patch fallo.",
                f"Archivos restaurados: {', '.join(restored.applied_paths)}",
                f"Verificacion estructural: {report.structural.status}",
            ]
            if report.structural.issues:
                details.extend(f"- {item}" for item in report.structural.issues[:6])
            if report.semantic.attempted:
                details.extend(["Verificacion semantica: FAIL", str(report.semantic.detail)])
            else:
                details.append(f"Verificacion semantica: SKIP ({report.semantic.detail})")
            failure_guidance = getattr(self, "_post_patch_failure_guidance", None)
            if callable(failure_guidance):
                guidance_lines = failure_guidance()
                if isinstance(guidance_lines, (list, tuple)):
                    details.extend(str(item) for item in guidance_lines)
            task_state = self._task_state_after_patch(
                context,
                pending_patch=pending_patch,
                status="rolled_back",
                current_step="post_patch_validation",
                extra_context=(
                    "La verificacion post-patch fallo y el agente restauro automaticamente el estado anterior.",
                ),
            )
            self._record_runtime_patch_result(
                context,
                details,
                passed=False,
                applied_paths=restored.applied_paths,
                task_state=task_state,
                approval_confirmed=runtime_patch_matches,
            )
            return CommandResult(
                handled=True,
                user_message="\n".join(details),
                memory_note="Se aplico un patch, fallo la verificacion post-patch y se hizo rollback automatico.",
                task_state=task_state,
                clear_pending_patch=True,
                refresh_inventory=True,
                invalidate_paths=restored.applied_paths,
            )

        details = [
            "Patch aplicado correctamente.",
            f"Archivos afectados: {', '.join(applied.applied_paths)}",
            f"Verificacion estructural: {report.structural.status}",
        ]
        if report.semantic.attempted:
            details.append("Tests automaticos: OK")
            details.append(report.semantic.detail)
        else:
            details.append(f"Tests automaticos: SKIP ({report.semantic.detail})")
        if applied.created_paths:
            details.append(f"Creado(s): {', '.join(applied.created_paths)}")
        if applied.updated_paths:
            details.append(f"Actualizado(s): {', '.join(applied.updated_paths)}")
        task_state = self._task_state_after_patch(
            context,
            pending_patch=pending_patch,
            status="completed",
            current_step="post_patch_validation",
            extra_context=(
                "La verificacion estructural paso correctamente.",
                (
                    "La verificacion semantica paso con tests automaticos."
                    if report.semantic.attempted
                    else "No se detecto una suite de tests automatica para esta tarea."
                ),
            ),
        )
        self._record_runtime_patch_result(
            context,
            details,
            passed=True,
            applied_paths=applied.applied_paths,
            task_state=task_state,
            approval_confirmed=runtime_patch_matches,
        )
        return CommandResult(
            handled=True,
            user_message="\n".join(details),
            memory_note=f"Se aplico un patch confirmado sobre: {', '.join(applied.applied_paths)}.",
            task_state=task_state,
            clear_pending_patch=True,
            refresh_inventory=True,
            invalidate_paths=applied.applied_paths,
        )

    @staticmethod
    def _record_runtime_patch_result(
        context: CommandContext,
        details: list[str],
        *,
        passed: bool,
        applied_paths: tuple[str, ...],
        task_state: TaskRuntimeState,
        approval_confirmed: bool,
    ) -> None:
        """Registra el resultado del patch en el job activo; un rechazo queda visible, nunca se traga."""
        runtime = context.agent_runtime
        if not runtime or not runtime.active_job_id:
            return
        job_id = runtime.active_job_id
        try:
            runtime.record_patch_result(
                job_id,
                passed=passed,
                applied_paths=applied_paths,
                task_state=task_state.to_dict(),
                message="\n".join(details),
                approval_confirmed=approval_confirmed,
            )
        except (FileNotFoundError, ValueError) as exc:
            reason = redact_sensitive_text(str(exc), 300) or exc.__class__.__name__
            LOGGER.warning("record_patch_result rechazado para job %s: %s", job_id, reason)
            context.activity_logger.warning(f"Resultado del patch no registrado en el job {job_id}: {reason}")
            details.append(f"Aviso: el resultado no se registro en el job {job_id}: {reason}")

    @staticmethod
    def _pending_patch_for_context(context: CommandContext) -> tuple[PendingPatch | None, str]:
        if context.pending_patch:
            return context.pending_patch, "sesion"
        if not context.agent_runtime or not context.agent_runtime.active_job_id:
            return None, ""
        try:
            job = context.agent_runtime.get_job(context.agent_runtime.active_job_id)
        except (FileNotFoundError, ValueError):
            return None, ""
        parsed = PendingPatch.from_dict(job.pending_patch)
        if not parsed:
            return None, ""
        return parsed, f"job {job.job_id}"

    @staticmethod
    def _runtime_patch_matches_active_job(context: CommandContext, pending_patch: PendingPatch) -> bool:
        if not context.agent_runtime or not context.agent_runtime.active_job_id:
            return False
        try:
            job = context.agent_runtime.get_job(context.agent_runtime.active_job_id)
        except (FileNotFoundError, ValueError):
            return False
        active_patch = PendingPatch.from_dict(job.pending_patch)
        return active_patch is not None and active_patch.changes == pending_patch.changes

    @staticmethod
    def _active_job_waiting_for_user(context: CommandContext):
        if not context.agent_runtime or not context.agent_runtime.active_job_id:
            return None
        try:
            job = context.agent_runtime.get_job(context.agent_runtime.active_job_id)
        except (FileNotFoundError, ValueError):
            return None
        if job.status == "awaiting_approval" or job.requires_approval or job.pending_patch:
            return job
        return None

    @staticmethod
    def _ollama_status() -> str:
        return safe_ollama_status()
