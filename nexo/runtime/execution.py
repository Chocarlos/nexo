from __future__ import annotations

from dataclasses import replace
from pathlib import Path
from typing import Any

from nexo.agent_actions import ActionExecutor, AgentAction
from nexo.cancellation import OperationCancelled
from nexo.execution_capabilities import bounded_job
from nexo.git_workflow import is_managed_worktree_path, resolve_managed_worktree_target
from nexo.job_decider import JobDecision, JobStepDecider
from nexo.job_evaluator import JobObjectiveEvaluator
from nexo.job_memory import JobWorkingMemory, artifact_with_memory, memory_from_job
from nexo.job_planner import JobPlanner
from nexo.jobs import AgentJob, JobStatus
from nexo.mission_validation import MissionValidationGate
from nexo.mission_verification import MissionVerifier
from nexo.progress_monitor import ProgressMonitor
from nexo.runtime import (
    execution_approvals,
    execution_budget,
    execution_invoke,
    execution_reconcile,
    execution_transitions,
    native_tool_approval,
)
from nexo.runtime.approvals import ApprovalGate, can_auto_approve_action
from nexo.runtime.budget_ledger import LedgerUnavailableError
from nexo.runtime.skill_audit import safe_audit_skill_tool_use


def _result_demands_explicit_confirmation(result: Any) -> bool:
    """True si el RESULTADO ejecutado exige confirmacion explicita del operador.

    can_auto_approve_action() clasifica la ACCION (propose_patch es preview
    auto-aprobable porque no escribe en disco), pero el resultado puede traer un
    contrato de confirmacion propio: un pending_patch con politica
    confirm/confirm_strict, o un confirmation_policy explicito en el payload.
    Auto-aprobar en ese caso re-ejecutaba la accion en bucle hasta agotar el
    presupuesto y cerraba el job sin exponer nunca la aprobacion (NX-01).
    """
    pending = getattr(result, "pending_patch", None)
    if pending is not None:
        policy = str(getattr(pending, "confirmation_policy", "") or "")
        if policy and policy != "auto_approve":
            return True
    payload = getattr(getattr(result, "action", None), "result", None)
    if isinstance(payload, dict):
        raw = str(payload.get("confirmation_policy", "") or "")
        if raw and raw != "auto_approve":
            return True
    return False


class JobExecutor:
    def __init__(
        self,
        *,
        action_executor: ActionExecutor | None = None,
        approval_gate: ApprovalGate | None = None,
        planner: JobPlanner | None = None,
        step_decider: JobStepDecider | None = None,
        objective_evaluator: JobObjectiveEvaluator | None = None,
        max_decision_steps: int = 8,
        default_llm_token_budget: int = 24000,
        progress_monitor: ProgressMonitor | None = None,
        validation_gate: MissionValidationGate | None = None,
    ) -> None:
        self.action_executor = action_executor
        self.approval_gate = approval_gate or ApprovalGate()
        self.planner = planner
        self.step_decider = step_decider
        self.objective_evaluator = objective_evaluator
        self.max_decision_steps = max(1, int(max_decision_steps or 8))
        self.default_llm_token_budget = max(0, int(default_llm_token_budget or 0))
        self._progress_monitor = progress_monitor or ProgressMonitor()
        self.validation_gate = validation_gate
        # Lo inyecta el runtime por ejecucion: persiste estado intermedio bajo la lease del owner.
        self.checkpoint_sink: execution_reconcile.CheckpointSink | None = None
        self.budget_ledger: Any | None = None
        self.budget_ledger_error: str = ""

    @bounded_job
    def execute(self, job: AgentJob) -> AgentJob:
        current = job
        try:
            if current.status == JobStatus.QUEUED.value:
                current = current.transition_to(JobStatus.PLANNING.value, reason="scheduler selecciono job")
            if reason := str(getattr(self, "budget_ledger_error", "") or "").strip():
                return execution_reconcile.block_job_for_ledger_unavailable(current, self._transition, reason)
            if self.approval_gate.requires_approval(current):
                return self._transition(current, JobStatus.AWAITING_APPROVAL.value, "requiere aprobacion")
            if current.status == JobStatus.PLANNING.value:
                current = self._plan_job(current)
            if current.status == JobStatus.RUNNING.value:
                return self._run_reactive_step(current)
            if current.status == JobStatus.VALIDATING.value:
                current = self._evaluate_completion(current, memory_from_job(current))
            return current
        except LedgerUnavailableError as exc:
            self.budget_ledger_error = str(exc)
            return execution_reconcile.block_job_for_ledger_unavailable(current, self._transition, str(exc))

    def _plan_job(self, job: AgentJob) -> AgentJob:
        if self._actions_for(job):
            return job.transition_to(JobStatus.RUNNING.value, reason="plan ya contiene acciones")
        if self.planner is None:
            return self._transition(job, JobStatus.BLOCKED.value, "job_planner_unavailable")
        budget_blocked = self._block_if_llm_budget_exceeded(job, "planner")
        if budget_blocked is not None:
            return budget_blocked
        memory = memory_from_job(job)
        result = self.planner.plan(job, working_memory=memory)
        job = self._record_llm_usage(job, "planner", result)
        post_planner_block = self._block_if_llm_budget_exhausted(job, "planner")
        if post_planner_block is not None:
            return post_planner_block
        artifacts = dict(job.artifacts)
        artifacts["planner_raw_response"] = result.raw_response
        if result.fallback_applied:
            artifacts["planner_fallback"] = {"applied": True, "reason": result.fallback_reason}
        if result.status != "PASS" or result.plan is None:
            artifacts["planner_errors"] = list(result.errors)
            reason = "; ".join(result.errors) or "planner_blocked"
            return self._transition(job.with_runtime_payload(artifacts=artifacts), JobStatus.BLOCKED.value, reason)
        artifacts.update(
            {
                "actions": [action.to_dict() for action in result.plan.actions],
                "planner_rationale": result.plan.rationale,
                "planner_confidence": result.plan.confidence,
            }
        )
        planned = job.with_runtime_payload(
            plan={
                "summary": result.plan.rationale,
                "confidence": result.plan.confidence,
                "actions": [action.action_type for action in result.plan.actions],
            },
            artifacts=artifacts,
        )
        if result.plan.requires_approval:
            # La aprobacion se DERIVA del plan (job_planner._actions_require_preapproval),
            # NO se confia en el flag del modelo. Se pausa seteando el artefacto
            # pending_action (via _pause_for_action), igual que la pausa a nivel de
            # accion: antes se transicionaba a AWAITING_APPROVAL sin pending_action y el
            # job quedaba imposible de aprobar (ApprovalGate/dashboard/approve lo leen).
            sensitive = next(
                (
                    candidate
                    for candidate in result.plan.actions
                    if (
                        candidate.requires_confirmation
                        or candidate.action_type in {"apply_patch", "repair_patch", "rollback_patch"}
                    )
                    and not execution_approvals.executor_controls_confirmation(self.action_executor, candidate)
                ),
                None,
            )
            if sensitive is not None:
                return self._pause_for_action(planned, result.plan.actions, sensitive, "planner requiere aprobacion")
        return planned.transition_to(JobStatus.RUNNING.value, reason="planner genero acciones")

    def _run_reactive_step(self, job: AgentJob) -> AgentJob:
        if self.action_executor is None:
            return self._transition(job, JobStatus.BLOCKED.value, "no hay executor de acciones configurado")
        action_executor, executor_error = self._effective_action_executor(job)
        if executor_error:
            return self._transition(job, JobStatus.BLOCKED.value, executor_error)
        memory = memory_from_job(job)
        if self._executed_step_count(job) >= self._max_steps_for(job):
            return self._evaluate_or_block_at_limit(job, memory)
        actions = self._actions_for(job)
        next_index = self._next_action_index(actions)
        if next_index is None:
            return native_tool_approval.finish_checkpoint(self, job, memory)
        action = actions[next_index]
        auto_preapproved = False
        if action.status in {"blocked", "failed"}:
            return self._transition(job, JobStatus.BLOCKED.value, f"action_{action.status}: {action.action_type}")
        controls_confirmation = execution_approvals.executor_controls_confirmation(action_executor, action)
        if (action.status == "awaiting_approval" or action.requires_confirmation) and not controls_confirmation:
            if not can_auto_approve_action(job, action):
                return self._pause_for_action(job, actions, action, "accion requiere aprobacion")
            auto_preapproved = True
        patcher = getattr(action_executor, "patcher", None)
        if patcher is not None and hasattr(patcher, "bind_mission"):
            patcher.bind_mission(job.job_id)
        safe_audit_skill_tool_use(job, action.action_type)
        if action.status != "running":
            # NEXO-sv7.1: antes de cualquier efecto se recomprueba que la accion siga siendo la aprobada.
            native_error = native_tool_approval.verify_before_execute(
                job, action, getattr(action_executor, "tool_registry", None)
            )
            if native_error:
                return self._transition(
                    native_tool_approval.invalidate(job, native_error), JobStatus.BLOCKED.value, native_error
                )
        reconciled = None
        if action.status == "running":
            # Quedo en curso tras un corte: el ledger decide si el efecto ya ocurrio.
            reconciled, ambiguous = execution_reconcile.reconcile_running_action(action_executor, job, action)
            if ambiguous:
                # La accion pasa a 'blocked' (no se queda 'running'): asi /resume la reabre
                # como reintento explicito del usuario en vez de re-bloquear en bucle.
                blocked_job = execution_reconcile.mark_action_ambiguous(job, actions, next_index, ambiguous)
                blocked_job = native_tool_approval.invalidate_ambiguous(blocked_job, ambiguous)
                return self._transition(blocked_job, JobStatus.BLOCKED.value, ambiguous)
        if reconciled is None:
            intent = native_tool_approval.execution_intent(
                execution_reconcile.running_intent(job, actions, next_index), action
            )
            intent_error = execution_reconcile.persist_action_intent(self.checkpoint_sink, intent, action)
            if intent_error == "lost":
                raise OperationCancelled
            if intent_error:
                # Sin intencion durable no hay efecto: queda pendiente y /resume lo reintenta.
                return self._transition(
                    job, JobStatus.BLOCKED.value, f"{intent_error}: {action.action_type} {action.action_id}"
                )
            result = self._invoke_action(action_executor, job, action)
            if native_tool_approval.is_native_job(job):
                job = intent
        else:
            result = reconciled
        updated_actions = list(actions)
        updated_actions[next_index] = result.action
        current = job
        if execution_invoke.execute_supports_scope(action_executor.execute):
            current = self._consume_approval_grant(current, action)
        if auto_preapproved:
            current = current.with_event(
                "auto_approved_action",
                reason="accion de bajo riesgo autoaprobada",
                metadata={"action_id": action.action_id, "action_type": action.action_type},
            )
        current = current.with_event(
            "action_executed",
            reason=result.message,
            metadata={"action_id": action.action_id, "action_type": action.action_type, "status": result.action.status},
        )
        memory = self._checkpoint_for_action(memory.add_action_result(result.action, result), result.action, result)
        artifacts = artifact_with_memory(current, memory)
        artifacts["actions"] = [item.to_dict() for item in updated_actions]
        artifacts["last_completed_action_id"] = result.action.action_id
        # Monotonic step counter, decoupled from the observation window (capped at
        # MAX_MEMORY_OBSERVATIONS=12). len(memory.observations) can never exceed 12,
        # so a job with max_decision_steps > 12 would otherwise never hit the loop guard.
        artifacts["executed_step_count"] = self._executed_step_count(current) + 1
        current = current.with_runtime_payload(artifacts=artifacts, last_completed_action_index=next_index)
        current = self._attach_test_diagnosis(current, result)
        if result.pending_patch:
            if can_auto_approve_action(current, action) and not _result_demands_explicit_confirmation(result):
                artifacts = dict(current.artifacts)
                artifacts["proposed_patch"] = result.pending_patch.to_dict()
                current = current.with_runtime_payload(artifacts=artifacts).with_event(
                    "auto_approved_action",
                    reason="propose_patch preview autoaprobado",
                    metadata={"action_id": action.action_id, "action_type": action.action_type},
                )
            else:
                current = current.with_runtime_payload(pending_patch=result.pending_patch.to_dict())
        if result.pending_action:
            artifacts = dict(current.artifacts)
            artifacts["pending_action"] = {
                # action_id permite a ApprovalGate aprobar EXACTAMENTE esta accion
                # (no toda la cola) cuando llega la confirmacion del operador.
                "action_id": action.action_id,
                "description": result.pending_action.description,
                "argv": list(result.pending_action.argv),
                "requires_confirmation": result.pending_action.requires_confirmation,
                "risk_class": result.pending_action.risk_class,
                "confirmation_policy": result.pending_action.confirmation_policy,
                "confirmation_token": result.pending_action.confirmation_token,
                "no_auto_approval_reason": self._auto_approval_denial_reason(
                    current, action, result.pending_action.risk_class
                ),
            }
            current = current.with_runtime_payload(artifacts=artifacts)
        if action.action_type == "ask_user" and result.requires_approval:
            from nexo.ask_user import AskUserRequest, store_pending

            request = AskUserRequest.from_payload(dict((result.action.result or {}).get("ask_user", {})))
            artifacts = store_pending(dict(current.artifacts), request)
            current = current.with_runtime_payload(artifacts=artifacts).with_event(
                "ask_user",
                reason=request.question,
                metadata={"request_id": request.request_id, "blocking": request.blocking},
            )
            return self._transition(
                replace(current, requires_approval=True),
                JobStatus.AWAITING_USER_DECISION.value,
                f"decision del usuario requerida: {request.question}",
            )
        if result.requires_approval:
            if can_auto_approve_action(current, action) and not _result_demands_explicit_confirmation(result):
                current = current.with_event(
                    "auto_approved_action",
                    reason="accion de bajo riesgo autoaprobada",
                    metadata={"action_id": action.action_id, "action_type": action.action_type},
                )
            else:
                # La guarda es por action_id, no por mera existencia: un
                # pending_action STALE de una accion anterior no debe
                # sobrevivir a una nueva pausa (approve() concederia el
                # action_id viejo con el mensaje de la accion nueva).
                existing_pending = current.artifacts.get("pending_action")
                pending_is_current = (
                    isinstance(existing_pending, dict)
                    and str(existing_pending.get("action_id", "")) == action.action_id
                )
                if not pending_is_current:
                    artifacts = dict(current.artifacts)
                    action_result = dict(result.action.result or {})
                    artifacts["pending_action"] = {
                        "action_id": action.action_id,
                        "action_type": action.action_type,
                        "requires_confirmation": True,
                        "risk_class": action.risk_class,
                        "confirmation_policy": str(action_result.get("confirmation_policy", "confirm") or "confirm"),
                        "confirmation_token": str(action_result.get("confirmation_token", "") or ""),
                        "no_auto_approval_reason": self._auto_approval_denial_reason(
                            current, action, action.risk_class
                        ),
                    }
                    current = current.with_runtime_payload(artifacts=artifacts)
                return self._transition(
                    replace(current, requires_approval=True), JobStatus.AWAITING_APPROVAL.value, result.message
                )
        if native_tool_approval.is_native_job(current):
            return native_tool_approval.finish_result(self, current, result)
        if result.action.status in {"blocked", "failed"} or (result.blocked_reason and not result.completed):
            recovered = self._recover_after_action_failure(current, result, memory, tuple(updated_actions))
            if recovered is not None:
                return recovered
            return self._block_or_fail_action_result(current, result)
        if action.action_type in {"close_job", "close_mission", "final_report"} and result.completed:
            result_payload = result.action.result or {}
            final_result = str(result_payload.get("final_result", "") or result_payload.get("report", ""))
            current = current.with_runtime_payload(final_result=final_result)
        if self._next_action_index(self._actions_for(current)) is None:
            # Outcome autoritativo antes del razonamiento cancelable: un STOP en el decider
            # no puede dejar el efecto ya aplicado como accion pendiente.
            if not execution_reconcile.persist_checkpoint(self.checkpoint_sink, current):
                raise OperationCancelled
            return self._decide_or_evaluate(current, memory_from_job(current))
        return current

    def _invoke_action(self, action_executor: Any, job: AgentJob, action: AgentAction) -> Any:
        grant = self._approval_grant_for_action(job, action)
        return execution_invoke.invoke_action(action_executor, job, action, approval_grant=grant)

    def _effective_action_executor(self, job: AgentJob) -> tuple[Any, str]:
        if self.action_executor is None:
            return None, "no hay executor de acciones configurado"
        worktree = job.artifacts.get("worktree")
        if not isinstance(worktree, dict):
            return self.action_executor, ""
        raw_root = str(worktree.get("isolated_root", "") or worktree.get("path", "") or "").strip()
        raw_name = str(worktree.get("name", "") or worktree.get("slug", "") or "").strip()
        if not raw_root and not raw_name:
            return self.action_executor, ""
        project_context = getattr(self.action_executor, "project_context", None)
        profile = getattr(project_context, "profile", None)
        base_root = getattr(profile, "root_path", None)
        if base_root is None:
            return self.action_executor, "worktree_executor_unavailable"
        isolated_root, resolve_error = self._resolve_job_worktree_root(base_root, raw_root, raw_name)
        if resolve_error:
            return self.action_executor, resolve_error
        if not isolated_root.exists():
            return self.action_executor, "worktree_isolated_root_missing"
        if not self._isolated_root_belongs_to_repo(base_root, isolated_root):
            return self.action_executor, "worktree_isolated_root_not_repo_worktree"
        clone = getattr(self.action_executor, "clone_for_workspace", None)
        if not callable(clone):
            return self.action_executor, "worktree_executor_clone_unavailable"
        return clone(isolated_root), ""

    @staticmethod
    def _isolated_root_belongs_to_repo(base_root: Path, isolated_root: Path) -> bool:
        # Defensa en profundidad (provenance): estar DENTRO de <repo>.worktrees/ no
        # basta; un directorio impostor colocado ahi a mano no debe confiarse. Un
        # worktree linkeado real de ESTE repo tiene un ARCHIVO .git con
        # `gitdir: <base>/.git/worktrees/<name>`. Exigimos que ese gitdir resuelva
        # bajo base_root; si falta, es un dir, o apunta fuera, se bloquea.
        git_marker = Path(isolated_root) / ".git"
        try:
            if git_marker.is_dir():
                return False
            text = git_marker.read_text(encoding="utf-8", errors="replace").strip()
        except OSError:
            return False
        if not text.startswith("gitdir:"):
            return False
        raw_gitdir = text[len("gitdir:") :].strip()
        if not raw_gitdir:
            return False
        gitdir = Path(raw_gitdir)
        if not gitdir.is_absolute():
            gitdir = Path(isolated_root) / gitdir
        try:
            gitdir.resolve().relative_to(Path(base_root).resolve())
        except (OSError, ValueError):
            return False
        return True

    @staticmethod
    def _resolve_job_worktree_root(base_root: Path, raw_root: str, raw_name: str) -> tuple[Path, str]:
        if raw_name:
            try:
                isolated_root = resolve_managed_worktree_target(base_root, raw_name)
            except ValueError:
                return Path(), "worktree_isolated_root_unmanaged"
            if raw_root and "[REDACTED" in raw_root:
                if not JobExecutor._redacted_worktree_root_matches_name(base_root, raw_root, isolated_root.name):
                    return Path(), "worktree_isolated_root_unmanaged"
            elif raw_root:
                try:
                    raw_path = resolve_managed_worktree_target(base_root, raw_root)
                except ValueError:
                    return Path(), "worktree_isolated_root_unmanaged"
                if raw_path != isolated_root:
                    return Path(), "worktree_isolated_root_mismatch"
            return isolated_root, ""
        if not is_managed_worktree_path(base_root, raw_root):
            return Path(), "worktree_isolated_root_unmanaged"
        return Path(raw_root).resolve(), ""

    @staticmethod
    def _redacted_worktree_root_matches_name(base_root: Path, raw_root: str, name: str) -> bool:
        normalized = str(raw_root or "").replace("\\", "/").rstrip("/")
        parts = [part for part in normalized.split("/") if part]
        return len(parts) >= 2 and parts[-2] == f"{Path(base_root).name}.worktrees" and parts[-1] == name

    def _attach_test_diagnosis(self, job: AgentJob, result) -> AgentJob:
        """Adjunta un diagnostico estructurado cuando un run_tests termina en fail.

        Reusa la salida YA capturada por el action (no reejecuta tests). Deja el
        diagnostico en artifacts["last_test_diagnosis"] y emite un evento; el
        reporte de mision lo muestra y el decider puede pedir mas detalle con la
        accion diagnose_test_failure. Es aditivo: nunca altera el flujo de control.
        """
        if getattr(result.action, "action_type", "") != "run_tests":
            return job
        payload = result.action.result or {}
        if str(payload.get("outcome", "")).strip().lower() != "fail":
            return job
        from nexo.test_diagnosis import diagnose_test_output

        raw_rc = payload.get("returncode")
        if isinstance(raw_rc, (int, float, str)):
            try:
                returncode = int(raw_rc)
            except (TypeError, ValueError):
                returncode = 1
        else:
            returncode = 1
        report = diagnose_test_output(
            stdout=str(payload.get("stdout", "") or ""),
            stderr=str(payload.get("stderr", "") or ""),
            command=str(payload.get("command", "") or ""),
            returncode=returncode,
        )
        artifacts = dict(job.artifacts)
        artifacts["last_test_diagnosis"] = report.to_dict()
        return job.with_runtime_payload(artifacts=artifacts).with_event(
            "test_failure_diagnosed",
            reason=report.render(200),
            metadata={
                "failed": report.failed,
                "errors": report.errors,
                "failures": len(report.failures),
            },
        )

    def _decide_or_evaluate(self, job: AgentJob, memory: JobWorkingMemory) -> AgentJob:
        # Anti-loop: check for stagnation before any LLM call (runs even without step_decider)
        current_phase = str((job.task_state or {}).get("current_step", "")) or job.status
        progress = self._progress_monitor.assess(memory, current_phase=current_phase)
        if progress.recommendation == "block":
            artifacts = dict(job.artifacts)
            artifacts["progress_assessment"] = progress.to_dict()
            return self._transition(
                job.with_runtime_payload(artifacts=artifacts).with_event(
                    "progress_stalled",
                    reason=progress.reason,
                    metadata=progress.to_dict(),
                ),
                JobStatus.BLOCKED.value,
                f"stagnation_detected: {progress.reason}",
            )
        if progress.recommendation in {"change_strategy", "enter_repair"}:
            artifacts = dict(job.artifacts)
            artifacts["progress_assessment"] = progress.to_dict()
            job = job.with_runtime_payload(artifacts=artifacts).with_event(
                "progress_stalled",
                reason=progress.reason,
                metadata=progress.to_dict(),
            )

        if str(job.final_result or "").strip():
            return self._evaluate_completion(job, memory)

        if self.step_decider is None:
            return self._evaluate_completion(job, memory)

        budget_blocked = self._block_if_llm_budget_exceeded(job, "decider")
        if budget_blocked is not None:
            return budget_blocked
        decision = self.step_decider.decide_next(job, memory)
        job = self._record_llm_usage(job, "decider", decision)
        artifacts = dict(job.artifacts)
        artifacts["last_decision"] = decision.to_dict()
        if decision.fallback_applied:
            artifacts["decider_fallback"] = {"applied": True, "reason": decision.fallback_reason}
        current = job.with_runtime_payload(artifacts=artifacts).with_event(
            "decision_made",
            reason=decision.status,
            metadata={"rationale": decision.rationale, "blocked_reason": decision.blocked_reason},
        )
        if decision.status == "COMPLETE":
            summary = decision.completion_summary or decision.rationale
            if summary:
                current = current.with_runtime_payload(final_result=summary)
            return self._evaluate_completion(current, memory)
        if decision.status == "BLOCKED":
            return self._transition(current, JobStatus.BLOCKED.value, decision.blocked_reason or "decision_blocked")
        if decision.status == "NEED_APPROVAL":
            return self._append_actions_and_pause(current, decision, "decision requiere aprobacion")
        if decision.status == "CONTINUE":
            post_decider_block = self._block_if_llm_budget_exhausted(current, "decider")
            if post_decider_block is not None:
                return post_decider_block
            if self._executed_step_count(current) >= self._max_steps_for(current):
                return self._transition(current, JobStatus.BLOCKED.value, "max_decision_steps_reached")
            return self._append_decision_actions(current, decision)
        return self._transition(current, JobStatus.BLOCKED.value, "decision_status_invalido")

    def _evaluate_completion(self, job: AgentJob, memory: JobWorkingMemory) -> AgentJob:
        if self.objective_evaluator is None:
            return self._legacy_complete(job)
        budget_blocked = self._block_if_llm_budget_exceeded(job, "evaluator")
        if budget_blocked is not None:
            return budget_blocked
        evaluation = self.objective_evaluator.evaluate(job, memory)
        job = self._record_llm_usage(job, "evaluator", evaluation)
        if self._llm_budget_used(job) >= self._llm_budget_limit(job) > 0:
            return self._transition(job, JobStatus.BLOCKED.value, "llm_token_budget_exceeded")
        artifacts = dict(job.artifacts)
        artifacts["completion_evaluation"] = evaluation.to_dict()
        memory = memory.add_checkpoint(
            phase="objective_evaluation",
            summary=evaluation.summary or evaluation.status,
            evidence=tuple(str(item) for item in getattr(evaluation, "evidence", ()) or ()),
            next_action_hint=str(getattr(evaluation, "next_recommended_action", "") or ""),
        )
        artifacts["working_memory"] = memory.to_dict()
        current = job.with_runtime_payload(artifacts=artifacts)
        evidence_ledger = getattr(self.action_executor, "tool_evidence_ledger", None)
        verification = MissionVerifier(tool_evidence_ledger=evidence_ledger).build_report(current, memory)
        artifacts = dict(current.artifacts)
        artifacts["mission_verification"] = verification.to_dict()
        current = current.with_runtime_payload(artifacts=artifacts)
        if self.validation_gate is not None:
            verdict = self.validation_gate.evaluate(current, memory)
            artifacts = dict(current.artifacts)
            artifacts["validation_level"] = verdict.to_dict()
            current = current.with_runtime_payload(artifacts=artifacts).with_event(
                "validation_level_evaluated",
                reason=verdict.timeline_summary(),
                metadata={
                    "required_level": int(verdict.decision.level),
                    "satisfied": verdict.satisfied,
                },
            )
            if evaluation.status == "COMPLETE" and not verdict.satisfied:
                return self._transition(
                    current,
                    JobStatus.BLOCKED.value,
                    f"{verdict.decision.level.label} no cumplido: {', '.join(verdict.missing)}",
                )
        if evaluation.status == "COMPLETE":
            if verification.status != "pass":
                return self._transition(current, JobStatus.BLOCKED.value, verification.recommended_next_action)
            if current.status == JobStatus.RUNNING.value:
                current = current.transition_to(JobStatus.VALIDATING.value, reason="evaluacion de objetivo")
            if current.status == JobStatus.VALIDATING.value:
                current = current.with_runtime_payload(final_result=evaluation.summary or current.final_result)
                current = current.transition_to(
                    JobStatus.COMPLETED.value, reason=evaluation.summary or "objetivo cumplido"
                )
            return current
        if evaluation.status == "INCOMPLETE" and evaluation.recommended_actions:
            if self._executed_step_count(current) >= self._max_steps_for(current):
                return self._transition(current, JobStatus.BLOCKED.value, "max_decision_steps_reached")
            actions = (*self._actions_for(current), *evaluation.recommended_actions)
            artifacts = dict(current.artifacts)
            artifacts["actions"] = [action.to_dict() for action in actions]
            return current.with_runtime_payload(artifacts=artifacts).with_event(
                "objective_incomplete",
                reason=evaluation.summary,
                metadata={"missing_items": list(evaluation.missing_items)},
            )
        reason = evaluation.summary or ", ".join(evaluation.missing_items) or "objective_incomplete"
        return self._transition(current, JobStatus.BLOCKED.value, reason)

    def _evaluate_or_block_at_limit(self, job: AgentJob, memory: JobWorkingMemory) -> AgentJob:
        evaluated = self._evaluate_completion(job, memory)
        if evaluated.status == JobStatus.COMPLETED.value:
            return evaluated
        if evaluated.status == job.status:
            return self._transition(evaluated, JobStatus.BLOCKED.value, "max_decision_steps_reached")
        return evaluated

    def _block_or_fail_action_result(self, job: AgentJob, result) -> AgentJob:
        reason = (
            result.blocked_reason or result.message or f"action_{result.action.status}: {result.action.action_type}"
        )
        retry_count = job.retry_count + 1
        current = replace(job, retry_count=retry_count)
        if retry_count > max(0, job.max_retries):
            return self._transition(current, JobStatus.FAILED.value, f"max_retries_exceeded: {reason}")
        return self._transition(current, JobStatus.BLOCKED.value, reason)

    def _recover_after_action_failure(
        self,
        job: AgentJob,
        result,
        memory: JobWorkingMemory,
        actions: tuple[AgentAction, ...],
    ) -> AgentJob | None:
        if not job.autonomous or self.step_decider is None:
            return None
        if result.action.action_type not in {"apply_patch", "propose_patch", "repair_patch"}:
            return None
        retry_count = job.retry_count + 1
        if retry_count > max(0, job.max_retries):
            return None
        reason = (
            result.blocked_reason or result.message or f"action_{result.action.status}: {result.action.action_type}"
        )
        artifacts = dict(job.artifacts)
        # Remaining queued actions were planned under the failed patch assumption
        # (for example, a validation run after apply_patch). Drop them and let the
        # decider create a fresh repair sequence from the recorded failure.
        artifacts["actions"] = []
        artifacts["last_recoverable_failure"] = {
            "action_id": result.action.action_id,
            "action_type": result.action.action_type,
            "reason": reason,
        }
        current = replace(job.with_runtime_payload(artifacts=artifacts), retry_count=retry_count).with_event(
            "action_failure_recoverable",
            reason=reason,
            metadata={
                "action_id": result.action.action_id,
                "action_type": result.action.action_type,
                "retry_count": retry_count,
            },
        )
        return self._decide_or_evaluate(current, memory)

    def _append_decision_actions(self, job: AgentJob, decision: JobDecision) -> AgentJob:
        actions = (*self._actions_for(job), *decision.next_actions)
        artifacts = dict(job.artifacts)
        artifacts["actions"] = [action.to_dict() for action in actions]
        return job.with_runtime_payload(artifacts=artifacts).with_event(
            "actions_appended",
            reason=decision.rationale,
            metadata={"count": len(decision.next_actions)},
        )

    def _append_actions_and_pause(self, job: AgentJob, decision: JobDecision, reason: str) -> AgentJob:
        actions = (*self._actions_for(job), *decision.next_actions)
        if not actions:
            return self._transition(job, JobStatus.BLOCKED.value, "decision requiere aprobacion sin accion")
        if not decision.next_actions:
            # NEED_APPROVAL sin acciones nuevas: pausar sobre una accion
            # arbitraria de la cola previa desalinearia el consentimiento
            # del operador respecto a lo que realmente se aprueba.
            return self._transition(job, JobStatus.BLOCKED.value, "decision requiere aprobacion sin accion nueva")
        target = next(
            (
                action
                for action in decision.next_actions
                if action.requires_confirmation
                or action.action_type in {"apply_patch", "repair_patch", "rollback_patch", "request_approval"}
            ),
            decision.next_actions[0],
        )
        return self._pause_for_action(job, actions, target, reason)

    def _pause_for_action(
        self,
        job: AgentJob,
        actions: tuple[AgentAction, ...],
        action: AgentAction,
        reason: str,
    ) -> AgentJob:
        return execution_approvals.pause_for_action(
            job,
            actions,
            action,
            reason,
            action_executor=self.action_executor,
        )

    def _approval_metadata_for_action(self, action: AgentAction) -> dict[str, object]:
        return execution_approvals.approval_metadata_for_action(self.action_executor, action)

    def _legacy_complete(self, job: AgentJob) -> AgentJob:
        return execution_transitions.legacy_complete(job)

    @staticmethod
    def _checkpoint_for_action(
        memory: JobWorkingMemory,
        action: AgentAction,
        result,
    ) -> JobWorkingMemory:
        raw_result = result.action.result or {}
        paths = []
        for key in ("path", "paths", "source", "destination", "selected_paths", "applied_paths"):
            value = raw_result.get(key)
            if isinstance(value, str):
                paths.append(value)
            elif isinstance(value, (list, tuple)):
                paths.extend(str(item) for item in value)
        tests_status = ""
        if action.action_type == "run_tests":
            tests_status = (
                "PASS"
                if result.action.status == "completed" and str(raw_result.get("returncode", "")) == "0"
                else result.action.status.upper()
            )
        return memory.add_checkpoint(
            phase=action.action_type,
            summary=result.message or f"{action.action_type} -> {result.action.status}",
            evidence=(str(result.action.status),),
            files_touched=tuple(dict.fromkeys(paths)),
            tests_status=tests_status,
            next_action_hint="evaluate_objective"
            if action.action_type in {"run_tests", "apply_patch", "close_job", "close_mission"}
            else "",
        )

    def _max_steps_for(self, job: AgentJob) -> int:
        raw = job.artifacts.get("max_decision_steps")
        try:
            return max(1, int(raw))
        except (TypeError, ValueError):
            objective = f"{job.objective}\n{job.input_query}".lower()
            if job.autonomous and ".py" in objective and "python " in objective:
                return max(self.max_decision_steps, 16)
            return self.max_decision_steps

    @staticmethod
    def _executed_step_count(job: AgentJob) -> int:
        return execution_reconcile.executed_step_count(job)

    def _block_if_llm_budget_exceeded(self, job: AgentJob, component: str) -> AgentJob | None:
        limit = self._llm_budget_limit(job)
        if limit <= 0:
            return None
        used = self._llm_budget_used(job)
        if used >= limit:
            return self._transition(job, JobStatus.BLOCKED.value, f"llm_token_budget_exceeded before {component}")
        return None

    def _block_if_llm_budget_exhausted(self, job: AgentJob, component: str) -> AgentJob | None:
        # NEXO-AUDIT-016: tras consumir LLM en planner/decider, si el presupuesto quedo
        # agotado se bloquea ANTES de encolar nuevas acciones, para no gastar mas alla del
        # limite en el mismo tick. Complementa el check pre-etapa (que no veia el gasto de
        # la propia etapa).
        limit = self._llm_budget_limit(job)
        if limit <= 0:
            return None
        if self._llm_budget_used(job) >= limit:
            return self._transition(job, JobStatus.BLOCKED.value, f"llm_token_budget_exceeded after {component}")
        return None

    def _record_llm_usage(self, job: AgentJob, component: str, result: object) -> AgentJob:
        return execution_budget.record_llm_usage(
            job,
            component,
            result,
            budget_limit=self._llm_budget_limit(job),
            ledger=getattr(self, "budget_ledger", None),
        )

    def _llm_budget_limit(self, job: AgentJob) -> int:
        return execution_budget.llm_budget_limit(job, default_llm_token_budget=self.default_llm_token_budget)

    def _llm_budget_used(self, job: AgentJob) -> int:
        return execution_budget.llm_budget_used(job, ledger=getattr(self, "budget_ledger", None))

    @staticmethod
    def _next_action_index(actions: tuple[AgentAction, ...]) -> int | None:
        for index, action in enumerate(actions):
            if action.status in {"pending", "running", "awaiting_approval", "blocked", "failed"}:
                return index
        return None

    @staticmethod
    def _auto_approval_denial_reason(job: AgentJob, action: AgentAction, risk_class: str = "") -> str:
        return execution_approvals.auto_approval_denial_reason(job, action, risk_class)

    @staticmethod
    def _actions_for(job: AgentJob) -> tuple[AgentAction, ...]:
        return execution_reconcile.actions_for_job(job)

    @staticmethod
    def _approval_grant_for_action(job: AgentJob, action: AgentAction) -> dict[str, object] | None:
        return execution_approvals.approval_grant_for_action(job, action)

    @staticmethod
    def _consume_approval_grant(job: AgentJob, action: AgentAction) -> AgentJob:
        return execution_approvals.consume_approval_grant(job, action)

    @staticmethod
    def _transition(job: AgentJob, status: str, reason: str) -> AgentJob:
        return execution_transitions.transition_job(job, status, reason)
