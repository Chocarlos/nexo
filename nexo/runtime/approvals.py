from __future__ import annotations

from dataclasses import replace

from nexo.agent_actions import AgentAction
from nexo.approval_grants import ApprovalGrant, scrub_reserved_approval_fields
from nexo.approval_tokens import matches_strict_token
from nexo.autonomy_policy import AutonomyPolicy, PermissionDecision
from nexo.jobs import AgentJob, JobStatus, can_transition, utc_now
from nexo.risk_policy import normalize_confirmation_policy


class ApprovalGate:
    def requires_approval(self, job: AgentJob) -> bool:
        if job.requires_approval:
            return True
        if job.pending_patch:
            policy = str(job.pending_patch.get("confirmation_policy", "")).strip()
            if policy:
                policy = normalize_confirmation_policy(policy)
            if policy and policy != "auto_approve" and not job.pending_patch.get("approved_at"):
                return True
        pending_action = job.artifacts.get("pending_action")
        if isinstance(pending_action, dict) and pending_action.get("requires_confirmation"):
            return True
        return False

    def approve(self, job: AgentJob, confirmation_token: str = "") -> AgentJob:
        if not self.requires_approval(job):
            raise ValueError("No hay aprobacion pendiente para este job.")
        artifacts = dict(job.artifacts)
        self._validate_pending_patch_token(job, confirmation_token)
        approved_pending_patch = dict(job.pending_patch) if isinstance(job.pending_patch, dict) else None
        approval_time = utc_now()
        if approved_pending_patch is not None:
            approved_pending_patch["approved_at"] = approval_time
        cloud_approval = artifacts.get("cloud_fallback_approval")
        if isinstance(cloud_approval, dict):
            updated_cloud_approval = dict(cloud_approval)
            updated_cloud_approval["status"] = "approved"
            updated_cloud_approval["approved"] = True
            updated_cloud_approval["approved_at"] = approval_time
            artifacts["cloud_fallback_approval"] = updated_cloud_approval
        pending_action = artifacts.pop("pending_action", None)
        if isinstance(pending_action, dict):
            self._validate_pending_action_token(pending_action, confirmation_token)
            action_id = str(pending_action.get("action_id", ""))
            raw_actions = artifacts.get("actions")
            if isinstance(raw_actions, list):
                # Cuando el pending_action no trae action_id (p. ej. comandos de
                # shell), aprobar TODAS las acciones encoladas violaria el alcance
                # del consentimiento: el operador solo confirmo una accion. En ese
                # caso aprobamos a lo sumo UNA accion (preferentemente la que esta
                # awaiting_approval), nunca la lista completa.
                single_target_index = -1
                if not action_id:
                    single_target_index = self._single_approval_target(raw_actions)
                approved_actions: list[object] = []
                for index, item in enumerate(raw_actions):
                    if not isinstance(item, dict):
                        approved_actions.append(item)
                        continue
                    if action_id:
                        matches = str(item.get("action_id", "")) == action_id
                    else:
                        matches = index == single_target_index
                    if matches:
                        patched = dict(item)
                        args = dict(patched.get("args", {}) if isinstance(patched.get("args"), dict) else {})
                        scrubbed_args = scrub_reserved_approval_fields(args)
                        patched["args"] = (
                            {str(key): value for key, value in scrubbed_args.items()}
                            if isinstance(scrubbed_args, dict)
                            else {}
                        )
                        patched["requires_confirmation"] = False
                        if patched.get("status") == "awaiting_approval":
                            patched["status"] = "pending"
                        self._append_approval_grant(artifacts, job, patched, pending_action, confirmation_token)
                        approved_actions.append(patched)
                    else:
                        approved_actions.append(item)
                artifacts["actions"] = approved_actions
        updated = replace(
            job,
            artifacts=artifacts,
            requires_approval=False,
            approved_at=job.approved_at or approval_time,
            pending_patch=approved_pending_patch,
            updated_at=approval_time,
        )
        if updated.status == JobStatus.AWAITING_APPROVAL.value:
            return updated.transition_to(JobStatus.RUNNING.value, reason="approval recibido")
        if updated.status == JobStatus.BLOCKED.value and can_transition(updated.status, JobStatus.RUNNING.value):
            return updated.transition_to(JobStatus.RUNNING.value, reason="approval desbloqueo el job")
        return updated.with_event("approval_received", reason="approval registrado")

    @staticmethod
    def _single_approval_target(raw_actions: list[object]) -> int:
        """Indice de la unica accion a aprobar cuando el pending_action no trae action_id.

        Prefiere la primera accion en awaiting_approval; si no hay, la primera que
        requiere confirmacion; en ultimo caso la primera accion. Devuelve -1 si no
        hay ninguna accion (dict) candidata, de modo que no se aprueba nada de forma
        ciega.
        """
        first_awaiting = -1
        first_requires_confirmation = -1
        first_dict = -1
        for index, item in enumerate(raw_actions):
            if not isinstance(item, dict):
                continue
            if first_dict == -1:
                first_dict = index
            if first_requires_confirmation == -1 and item.get("requires_confirmation"):
                first_requires_confirmation = index
            if first_awaiting == -1 and item.get("status") == "awaiting_approval":
                first_awaiting = index
                break
        if first_awaiting != -1:
            return first_awaiting
        if first_requires_confirmation != -1:
            return first_requires_confirmation
        return first_dict

    @staticmethod
    def _validate_pending_patch_token(job: AgentJob, confirmation_token: str) -> None:
        pending_patch = job.pending_patch
        if not isinstance(pending_patch, dict):
            return
        policy = str(pending_patch.get("confirmation_policy", "")).strip()
        if policy:
            policy = normalize_confirmation_policy(policy)
        if policy != "confirm_strict":
            return
        if not matches_strict_token(confirmation_token, pending_patch.get("confirmation_token", "")):
            raise ValueError("La aprobacion estricta requiere el confirmation_token exacto.")

    @staticmethod
    def _validate_pending_action_token(pending_action: dict, confirmation_token: str) -> None:
        policy = str(pending_action.get("confirmation_policy", "")).strip()
        if policy:
            policy = normalize_confirmation_policy(policy)
        if policy != "confirm_strict":
            return
        if not matches_strict_token(confirmation_token, pending_action.get("confirmation_token", "")):
            raise ValueError("La aprobacion estricta requiere el confirmation_token exacto.")

    @staticmethod
    def _append_approval_grant(
        artifacts: dict,
        job: AgentJob,
        action_payload: dict,
        pending_action: dict,
        confirmation_token: str,
    ) -> None:
        action_type = str(action_payload.get("action_type", ""))
        action_id = str(action_payload.get("action_id", ""))
        args = action_payload.get("args") if isinstance(action_payload.get("args"), dict) else {}
        risk_class = str(pending_action.get("risk_class", action_payload.get("risk_class", "")) or "")
        confirmation_policy = str(
            pending_action.get(
                "confirmation_policy",
                action_payload.get("confirmation_policy", "confirm"),
            )
            or "confirm"
        )
        grant = ApprovalGrant.create(
            job_id=job.job_id,
            action_id=action_id,
            action_type=action_type,
            args=args,
            risk_class=risk_class,
            confirmation_policy=confirmation_policy,
            confirmation_token=confirmation_token if confirmation_policy == "confirm_strict" else "",
        )
        raw_grants = artifacts.get("approval_grants")
        grants = [item for item in raw_grants if isinstance(item, dict)] if isinstance(raw_grants, list) else []
        grants.append(grant.to_dict())
        artifacts["approval_grants"] = grants


def can_auto_approve_action(job: AgentJob, action: AgentAction, risk_class: str | None = None) -> bool:
    if not job.autonomous:
        return False
    paths = _paths_for_action(action)
    profile = (
        str(job.artifacts.get("autonomy_profile", "safe_auto")) if isinstance(job.artifacts, dict) else "safe_auto"
    )
    decision = AutonomyPolicy(profile).decide(
        action.action_type,
        paths=tuple(paths),
        risk_class=str(risk_class or action.risk_class or ""),
    )
    if action.action_type == "capture_observation":
        return str(action.args.get("source", "agent")).lower() in {"agent", "note", "text"}
    return decision.decision == PermissionDecision.AUTO_APPROVE.value


def _paths_for_action(action: AgentAction) -> list[str]:
    paths: list[str] = []
    raw_path = action.args.get("path")
    if raw_path:
        paths.append(str(raw_path))
    raw_changes = action.args.get("changes")
    if isinstance(raw_changes, list):
        for item in raw_changes:
            if isinstance(item, dict) and item.get("path"):
                paths.append(str(item.get("path")))
    return paths
