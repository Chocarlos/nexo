from __future__ import annotations

import logging
import threading
import warnings
from dataclasses import replace
from pathlib import Path
from typing import TYPE_CHECKING
from uuid import uuid4

from nexo.agent_actions import ActionExecutor
from nexo.conflict_resolution import ConflictResolutionManager
from nexo.data_paths import DATA_DIR_NAMES
from nexo.event_bus import AgentEvent, EventBus
from nexo.execution_isolation import known_isolation
from nexo.job_decider import JobStepDecider
from nexo.job_evaluator import JobObjectiveEvaluator
from nexo.job_planner import JobPlanner
from nexo.jobs import AgentJob, JobStatus
from nexo.licensing import LicenseGate
from nexo.mission_validation import MissionValidationGate
from nexo.operational_memory import OperationalMemory
from nexo.runtime import (
    ApprovalGate,
    JobExecutor,
    JobStore,
    RuntimeLifecycleMixin,
    RuntimeScheduler,
    RuntimeSnapshot,
)
from nexo.runtime.budget_ledger import BudgetLedgerError
from nexo.runtime.cancel_requests import RuntimeCancelMixin
from nexo.runtime.conflicts import (
    RuntimeConflictMixin,
    _requested_lock_strategy,
)
from nexo.runtime.locking import synchronized
from nexo.runtime.product_state import RuntimeProductStateMixin
from nexo.runtime.reporting import RuntimeReportingMixin
from nexo.workspace_locks import WorkspaceLockManager

if TYPE_CHECKING:
    from nexo.subagent_acceptance import DelegationRequirement, JsonDict
    from nexo.subagent_orchestration import SharedTurnBudget
    from nexo.subagents import SubAgentTask

LOGGER = logging.getLogger(__name__)


def _infer_project_root_from_data_dir(data_dir: Path) -> Path:
    resolved = Path(data_dir).resolve()
    if resolved.parent.name in DATA_DIR_NAMES:
        return resolved.parent.parent
    return resolved.parent


# Facade legacy: agent_runtime re-exporta estos simbolos del paquete runtime
# (tests y consumidores acceden a nexo.agent_runtime.<Name>).
__all__ = [
    "AgentRuntime",
    "ApprovalGate",
    "JobExecutor",
    "JobStore",
    "RuntimeScheduler",
    "RuntimeSnapshot",
]


class AgentRuntime(
    RuntimeLifecycleMixin,
    RuntimeCancelMixin,
    RuntimeConflictMixin,
    RuntimeReportingMixin,
    RuntimeProductStateMixin,
):
    def __init__(
        self,
        *,
        job_store: JobStore,
        project_root: Path | None = None,
        data_dir: Path | None = None,
        scheduler: RuntimeScheduler | None = None,
        approval_gate: ApprovalGate | None = None,
        executor: JobExecutor | None = None,
        event_bus: EventBus | None = None,
        operational_memory: OperationalMemory | None = None,
        workspace_locks: WorkspaceLockManager | None = None,
    ) -> None:
        self.job_store = job_store
        self.project_root = Path(project_root).resolve() if project_root is not None else None
        self.data_dir = Path(data_dir).resolve() if data_dir is not None else job_store.jobs_dir.parent.resolve()
        self.operational_memory = operational_memory
        self.budget_ledger = None
        self.budget_ledger_error = ""
        try:
            from nexo.runtime.budget_ledger import BudgetLedger

            self.budget_ledger = BudgetLedger(self.data_dir)
        except Exception as exc:  # noqa: BLE001 - storage unavailable degrades explicitly without crashing ctor
            self.budget_ledger_error = str(exc)
        # Serializa las mutaciones del runtime (job store + estado en memoria)
        # cuando el hilo del daemon (tick) y el hilo del servidor HTTP operan a
        # la vez sobre el mismo runtime. RLock por reentrancia: tick()->run_next().
        self._mutation_lock = threading.RLock()
        self.approval_gate = approval_gate or ApprovalGate()
        self.executor = executor or JobExecutor(approval_gate=self.approval_gate)
        try:
            self.executor.budget_ledger = self.budget_ledger  # type: ignore[attr-defined]
            self.executor.budget_ledger_error = self.budget_ledger_error  # type: ignore[attr-defined]
        except AttributeError:
            pass
        self.event_bus = event_bus
        self.workspace_locks = workspace_locks or WorkspaceLockManager.for_data_dir(job_store.jobs_dir.parent)
        self.license_gate = LicenseGate()
        action_executor = getattr(self.executor, "action_executor", None)
        if action_executor is not None:
            if getattr(action_executor, "workspace_locks", None) is None:
                action_executor.workspace_locks = self.workspace_locks
            # El patcher es compartido por las 4 rutas de escritura; cablear el lock
            # manager aquí activa la verja de lock ajeno en /apply, /repair y tools.
            _patcher = getattr(action_executor, "patcher", None)
            if _patcher is not None and getattr(_patcher, "workspace_locks", None) is None:
                _patcher.workspace_locks = self.workspace_locks
        self.model_caller = None
        self.conflict_resolution = ConflictResolutionManager.for_data_dir(
            job_store.jobs_dir.parent,
            workspace_locks=self.workspace_locks,
        )
        self.scheduler = scheduler or RuntimeScheduler(
            operational_memory,
            conflict_resolution=self.conflict_resolution,
        )
        self.scheduler.conflict_resolution = self.conflict_resolution
        self.active_job_id = ""
        self.interrupted_recovery_job_id = ""
        self.last_tick_at = ""
        self.last_error = ""
        self.runtime_id = f"runtime_{uuid4().hex[:8]}"
        self._runtime_lock_loss_guard = threading.RLock()
        self._runtime_lock_loss_episodes: set[tuple[str, str, int]] = set()
        if self.event_bus:
            self.event_bus.subscribe("approval_received", self._handle_approval_event)
            self.event_bus.subscribe("patch_failed", self._handle_repair_signal)
            self.event_bus.subscribe("test_failed", self._handle_repair_signal)
            self.event_bus.subscribe("drift_detected", self._handle_drift_event)

    @classmethod
    def for_project(
        cls,
        *,
        project_root: Path | None = None,
        data_dir: Path,
        event_bus: EventBus | None = None,
        operational_memory: OperationalMemory | None = None,
        action_executor: ActionExecutor | None = None,
        model_caller=None,
        inventory=None,
        activity_logger=None,
        code_graph=None,
    ) -> AgentRuntime:
        gate = ApprovalGate()
        planner = (
            JobPlanner(model_caller=model_caller, inventory=inventory, activity_logger=activity_logger)
            if model_caller
            else None
        )
        decider = JobStepDecider(model_caller=model_caller, activity_logger=activity_logger) if model_caller else None
        evaluator = JobObjectiveEvaluator(model_caller=model_caller, activity_logger=activity_logger)
        from nexo.lsp import LspManager
        from nexo.patch_record import PatchRecordStore

        if project_root is None:
            project_root = _infer_project_root_from_data_dir(data_dir)
            warnings.warn(
                "AgentRuntime.for_project(data_dir=...) sin project_root esta obsoleto; "
                "pasa project_root y data_dir explicitamente.",
                DeprecationWarning,
                stacklevel=2,
            )
        project_root = Path(project_root).resolve()
        data_dir = Path(data_dir).resolve()

        # code_graph opcional (vista C): si falta/no esta listo/truncado, el gate se
        # comporta exactamente como antes (impacto = None, sin bloqueo nuevo).
        _gate_runner = getattr(action_executor, "shell_runner", None)
        validation_gate = MissionValidationGate(
            record_store=PatchRecordStore.for_data_dir(data_dir),
            # Informe #25 1.2: hereda perfil de riesgo/aislamiento del runner del
            # executor para que el gate no ejecute pyright en host en repo untrusted.
            lsp_manager=LspManager(
                project_root,
                risk_policy=getattr(_gate_runner, "risk_policy", None),
                isolation=known_isolation(_gate_runner),
            ),
            code_graph=code_graph,
        )
        workspace_locks = WorkspaceLockManager.for_data_dir(data_dir)
        if action_executor is not None:
            if getattr(action_executor, "workspace_locks", None) is None:
                action_executor.workspace_locks = workspace_locks
            _patcher = getattr(action_executor, "patcher", None)
            if _patcher is not None and getattr(_patcher, "workspace_locks", None) is None:
                _patcher.workspace_locks = workspace_locks
        return cls(
            job_store=JobStore.for_data_dir(data_dir),
            project_root=project_root,
            data_dir=data_dir,
            scheduler=RuntimeScheduler(operational_memory),
            approval_gate=gate,
            executor=JobExecutor(
                action_executor=action_executor,
                approval_gate=gate,
                planner=planner,
                step_decider=decider,
                objective_evaluator=evaluator,
                validation_gate=validation_gate,
            ),
            event_bus=event_bus,
            operational_memory=operational_memory,
            workspace_locks=workspace_locks,
        )

    def configure_reasoning(
        self,
        *,
        model_caller=None,
        inventory=None,
        activity_logger=None,
    ) -> None:
        if model_caller is None:
            return
        self.model_caller = model_caller
        self.executor.planner = JobPlanner(
            model_caller=model_caller,
            inventory=inventory,
            activity_logger=activity_logger,
        )
        self.executor.step_decider = JobStepDecider(
            model_caller=model_caller,
            activity_logger=activity_logger,
        )
        self.executor.objective_evaluator = JobObjectiveEvaluator(
            model_caller=model_caller,
            activity_logger=activity_logger,
        )

    def _delegation_project_root(self) -> Path | None:
        if isinstance(self.project_root, Path):
            return self.project_root
        if isinstance(self.project_root, str) and self.project_root:
            return Path(self.project_root).resolve()
        patcher = getattr(getattr(self.executor, "action_executor", None), "patcher", None)
        context = getattr(patcher, "project_context", None)
        root = getattr(getattr(context, "profile", None), "root_path", None)
        return Path(root).resolve() if root is not None else None

    def _effective_delegation_root(self, job: AgentJob) -> Path | None:
        base_root = self._delegation_project_root()
        worktree = job.artifacts.get("worktree") if isinstance(job.artifacts, dict) else None
        if isinstance(worktree, dict) and base_root is not None:
            raw_root = str(worktree.get("isolated_root", "") or worktree.get("path", "") or "").strip()
            raw_name = str(worktree.get("name", "") or worktree.get("slug", "") or "").strip()
            if raw_root or raw_name:
                resolve_wt = getattr(self.executor, "_resolve_job_worktree_root", None)
                belongs_wt = getattr(self.executor, "_isolated_root_belongs_to_repo", None)
                if callable(resolve_wt) and callable(belongs_wt):
                    resolved = resolve_wt(base_root, raw_root, raw_name)
                    if isinstance(resolved, tuple) and len(resolved) == 2:
                        isolated_root, err = resolved
                        if (
                            not err
                            and isinstance(isolated_root, Path)
                            and isolated_root.exists()
                            and belongs_wt(base_root, isolated_root)
                        ):
                            return isolated_root
        return base_root

    def _delegation_ledger(self) -> object | None:
        ledger = getattr(getattr(self.executor, "action_executor", None), "tool_evidence_ledger", None)
        if ledger is not None and callable(getattr(ledger, "recent", None)):
            return ledger
        return None

    def run_subagents_for_job(
        self,
        job_id: str,
        *,
        roles: tuple[str, ...],
        objective: str = "",
        requirements: tuple[DelegationRequirement, ...] | None = None,
        decompose_with_model: bool = False,
        verify_staged_patches: bool = False,
        planned_tasks: tuple[SubAgentTask, ...] | None = None,
        shared_budget: SharedTurnBudget | None = None,
        max_concurrency: int | None = None,
    ) -> dict | None:
        """Dispatch scoped children only after freezing their parent-owned contract."""
        from nexo.agent_profiles import default_agent_profile_registry
        from nexo.config import Settings
        from nexo.context_items import ContextItemStore
        from nexo.execution_capabilities import current_capabilities
        from nexo.filesystem_scope import normalize_project_relative_parts
        from nexo.mission_verification import MissionVerifier
        from nexo.runtime.execution_budget import llm_budget_limit, record_subagent_call
        from nexo.subagent_acceptance import (
            AUTHORIZED_TEST_EXECUTORS,
            build_test_evidence_record,
            compute_files_digest,
            new_receipt,
            result_receipt,
        )
        from nexo.subagent_evidence import build_delegation_audit_record
        from nexo.subagent_orchestration import SharedTurnBudget
        from nexo.subagent_runtime import (
            _fence_is_valid,
            build_subagent_tasks,
            patcher_file_reader,
            run_staged_patch_verification,
            run_subagents,
        )
        from nexo.subagents import _path_escapes_scope

        registry = default_agent_profile_registry()
        verifier = MissionVerifier(tool_evidence_ledger=self._delegation_ledger())
        with self._mutation_lock, self.job_store.mutation_guard():
            try:
                job = self.job_store.get(job_id)
            except (KeyError, FileNotFoundError):
                return None
            if job.status == JobStatus.CANCELLED.value:
                return {"job_id": job.job_id, "status": JobStatus.CANCELLED.value, "dispatched": 0, "results": []}
            if self.model_caller is None or not roles:
                return None
            project_root = self._effective_delegation_root(job)
            context_item_ids = tuple(str(x) for x in (job.artifacts.get("context_item_ids") or ()))
            mission_mode = str(job.artifacts.get("mission_mode") or "")
            parent_scope = job.affected_paths
            if planned_tasks is not None:
                resolver = getattr(getattr(self.executor, "action_executor", None), "permission_scope_resolver", None)
                scope = getattr(resolver, "conversation_scope", None)
                primary = getattr(scope, "primary_working_directory", None)
                capabilities = current_capabilities()
                allow_implementers = (
                    capabilities.mode in {"BUILD", "DEBUG"}
                    and not capabilities.read_only
                    and mission_mode in {"BUILD", "DEBUG"}
                    and job.artifacts.get("file_changes_enabled") is True
                    and bool({"propose_patch", "apply_patch"} & set(job.artifacts.get("expected_actions") or ()))
                    and project_root is not None
                    and isinstance(primary, Path)
                    and primary.resolve() == project_root
                    and not getattr(resolver, "is_degraded", False)
                )
                tasks = tuple(
                    replace(task, workspace_scope=task.workspace_scope or parent_scope) for task in planned_tasks
                )
                for task in tasks:
                    if not task.is_explorer and (not allow_implementers or not task.workspace_scope):
                        return {"status": "blocked", "reason": "implementer_authority_or_scope_required", "results": []}
                    for path in task.workspace_scope:
                        try:
                            parts = normalize_project_relative_parts(path)
                            if "/".join(parts) != path or _path_escapes_scope(path, parent_scope):
                                raise ValueError(path)
                        except ValueError:
                            return {"status": "blocked", "reason": "subagent_outside_parent_scope", "results": []}
            else:
                tasks = build_subagent_tasks(
                    roles=tuple(roles),
                    parent_job_id=job.job_id,
                    objective=objective or job.objective,
                    profile_registry=registry,
                    context_item_ids=context_item_ids,
                    workspace_scope=parent_scope,
                )
            if len(tasks) != len(roles):
                return {
                    "job_id": job.job_id,
                    "status": "rejected",
                    "reason": "unknown_roles",
                    "dispatched": 0,
                    "results": [],
                }
            ledger = self.budget_ledger
            if ledger is None:
                return {
                    "job_id": job_id,
                    "status": "blocked",
                    "reason": "budget_ledger_unavailable",
                    **({"detail": self.budget_ledger_error} if self.budget_ledger_error else {}),
                    "dispatched": 0,
                }
            limit = llm_budget_limit(job, default_llm_token_budget=self.executor.default_llm_token_budget)
            legacy = job.artifacts.get("llm_usage")
            try:
                balance = ledger.import_legacy_if_needed(
                    job_id, legacy if isinstance(legacy, dict) else None, budget_limit=limit
                )
            except BudgetLedgerError as exc:
                self.budget_ledger_error = str(exc)
                return {
                    "job_id": job_id,
                    "status": "blocked",
                    "reason": "budget_ledger_unavailable",
                    "detail": str(exc),
                    "dispatched": 0,
                }
            if 0 < limit <= balance.total_tokens:
                return {"job_id": job_id, "status": "blocked", "reason": "llm_token_budget_exceeded", "dispatched": 0}
            frozen_targets = tuple(dict.fromkeys(path for task in tasks for path in task.workspace_scope))
            contract = verifier.freeze_delegation(
                replace(job, affected_paths=frozen_targets) if planned_tasks is not None else job,
                objective or job.objective,
                requirements,
                model_caller=self.model_caller,
                decompose_with_model=decompose_with_model,
                project_root=project_root,
            )
            tasks = tuple(replace(task, delegation_contract=contract) for task in tasks)
            record = new_receipt(contract, tuple((task.task_id, task.role) for task in tasks))
            self.job_store.save_delegation(job_id, contract.delegation_id, record)

        def observe_usage(task: SubAgentTask, call_number: int, phase: str, result: object, estimate: int) -> None:
            record_subagent_call(
                ledger,
                job_id=job_id,
                delegation_id=contract.delegation_id,
                task_id=task.task_id,
                call_number=call_number,
                phase=phase,
                result=result,
                fallback_estimate=estimate,
                budget_limit=limit,
            )

        store = ContextItemStore(self.data_dir) if context_item_ids else None
        action_executor = getattr(self.executor, "action_executor", None)
        patcher = getattr(action_executor, "patcher", None)
        tool_registry = getattr(action_executor, "tool_registry", None)
        shell_runner = getattr(action_executor, "shell_runner", None)
        settings = Settings()
        budget = shared_budget or SharedTurnBudget(
            max_tasks=settings.subagent_max_tasks_per_turn,
            max_tokens=min(40_000, limit - balance.total_tokens) if limit > 0 else 40_000,
        )
        if limit > 0:
            budget.limit_remaining_tokens(limit - balance.total_tokens)
        try:
            outcome = run_subagents(
                tasks=tasks,
                model_caller=self.model_caller,
                context_store=store,
                profile_registry=registry,
                patch_materializer=getattr(patcher, "materialize_proposed_patch", None),
                tool_registry=tool_registry,
                file_reader=patcher_file_reader(patcher),
                evidence_brief=self._parent_evidence_brief(job, tool_registry),
                project_root=project_root,
                observe_usage=observe_usage,
                wrap_registry_view=True,
                budget=budget,
                max_concurrency=max_concurrency
                if max_concurrency is not None
                else settings.subagent_default_concurrency,
                staging_mode=mission_mode if planned_tasks is not None else "",
                parent_risk_profile=str(job.artifacts.get("risk_profile") or "safe_auto"),
            )
            usage = ledger.artifact_projection(job_id)
        except BudgetLedgerError as exc:
            self.budget_ledger_error = str(exc)
            return {
                "job_id": job_id,
                "status": "blocked",
                "reason": "budget_ledger_unavailable",
                "detail": str(exc),
                "dispatched": 0,
                "results": [],
            }
        # Si hay patches propuestos por un rol autorizado que ejecuto pruebas (o se pidio --verify),
        # verificalos en staging aislado SIN mutar el arbol principal ni saltar aprobaciones.
        staged_evidence_by_task: dict[str, JsonDict] = {}
        pre_check_job = self.job_store.get(job_id)
        if (
            pre_check_job.status != JobStatus.CANCELLED.value
            and project_root is not None
            and project_root.is_dir()
            and shell_runner is not None
        ):
            ev_ledger = self._delegation_ledger()
            val_revision = MissionVerifier.delegation_revision(pre_check_job)
            for res in outcome["results"]:
                t_id = str(res.get("task_id") or "")
                t_role = str(res.get("role") or "")
                staged_patch = res.get("proposed_patch")
                tools_used = tuple(res.get("tools_used") or ())
                ran_test_tool = any(
                    tool_name in {"run_tests", "run_relevant_tests", "run_full_test_suite"} for tool_name in tools_used
                )
                if not (
                    isinstance(staged_patch, dict)
                    and staged_patch
                    and t_role in AUTHORIZED_TEST_EXECUTORS
                    and (ran_test_tool or verify_staged_patches)
                ):
                    continue
                prev_evs = list(res.get("test_evidence") or [])
                cmd_hint = str(prev_evs[-1].get("command") or "") if prev_evs else ""
                staged = run_staged_patch_verification(
                    base_root=project_root,
                    proposed_patch=staged_patch,
                    command=cmd_hint,
                    shell_runner=shell_runner,
                    workspace_locks=self.workspace_locks,
                    job_id=job_id,
                    task_role=t_role,
                    target_paths=tuple(contract.target_paths),
                    base_revision=contract.base_revision,
                )
                ledger_id = ""
                if ev_ledger is not None:
                    record_tool_result = getattr(ev_ledger, "record_tool_result", None)
                    if callable(record_tool_result):
                        recorded = record_tool_result(
                            tool_name="run_tests",
                            action_type="run_tests",
                            input_payload={
                                "executor_role": t_role,
                                "base_revision": contract.base_revision,
                                "validation_revision": val_revision,
                                "patch_digest": staged["patch_digest"],
                                "files_digest": staged["files_digest"],
                                "base_files_digest": staged["base_files_digest"],
                                "task_id": t_id,
                                "delegation_id": contract.delegation_id,
                                "staging": True,
                            },
                            status="ok" if staged["passed"] else "failed",
                            ok=bool(staged["passed"]),
                            output=str(staged["output"]),
                            artifacts={
                                "command": staged["command"],
                                "returncode": staged["returncode"],
                                "staging": True,
                            },
                            workspace=project_root,
                            source=t_role,
                            job_id=job_id,
                            mission_id=str(pre_check_job.artifacts.get("mission_id") or ""),
                            outcome="pass" if staged["passed"] else "fail",
                        )
                        ledger_id = str(getattr(recorded, "evidence_id", "") or "")
                staged_evidence_by_task[t_id] = build_test_evidence_record(
                    executor_role=t_role,
                    command=str(staged["command"]),
                    output=str(staged["output"]),
                    passed=bool(staged["passed"]),
                    base_revision=contract.base_revision,
                    validation_revision=val_revision,
                    tested_patch_digest=str(staged["patch_digest"]),
                    target_paths=tuple(staged["target_paths"]),  # type: ignore[arg-type]
                    files_digest=str(staged["files_digest"]),
                    base_files_digest=str(staged["base_files_digest"]),
                    fence_valid=bool(staged["fence_valid"]),
                    ledger_evidence_id=ledger_id,
                    task_id=t_id,
                    delegation_id=contract.delegation_id,
                )

        with self._mutation_lock, self.job_store.mutation_guard():
            current = self.job_store.get(job_id)
            cancelled = current.status == JobStatus.CANCELLED.value
            results = [] if cancelled else outcome["results"]
            delivered = {result["task_id"]: result for result in results}
            if cancelled:
                record["tasks"] = [
                    {**task, "status": "cancelled", "delivery_state": "not_delivered"} for task in record["tasks"]
                ]
                self.job_store.save_delegation(job_id, contract.delegation_id, record)
                return {
                    "job_id": job_id,
                    "status": JobStatus.CANCELLED.value,
                    "dispatched": len(tasks),
                    "results": [],
                }
            recorded_ids = {task.task_id for task in tasks}
            composites = tuple(
                (str(result["task_id"]), "parent")
                for result in results
                if result["task_id"] not in recorded_ids and result.get("role") == "parent"
            )
            if composites:
                record["tasks"].extend(new_receipt(contract, composites)["tasks"])
            updated_tasks: list[JsonDict] = []
            test_ev_rows: list[JsonDict] = []
            for task in record["tasks"]:
                task_id = str(task["task_id"])
                merged_task = result_receipt(task, delivered.get(task_id, {"status": "failed"}))
                if task_id in staged_evidence_by_task:
                    ev = dict(staged_evidence_by_task[task_id])
                    if (
                        project_root is not None
                        and ev.get("base_files_digest")
                        and ev.get("target_paths")
                        and compute_files_digest(project_root, tuple(ev["target_paths"])) != ev["base_files_digest"]
                    ) or not _fence_is_valid(
                        self.workspace_locks, job_id=job_id, paths=tuple(ev.get("target_paths") or ())
                    ):
                        ev["passed"] = False
                        ev["fence_valid"] = False
                    merged_task["test_evidence"] = [ev]
                else:
                    merged_task["test_evidence"] = [
                        {**ev, "task_id": task_id, "delegation_id": contract.delegation_id}
                        for ev in (merged_task.get("test_evidence") or ())
                        if isinstance(ev, dict)
                    ]
                updated_tasks.append(merged_task)
                for ev in merged_task.get("test_evidence", []):
                    if isinstance(ev, dict):
                        test_ev_rows.append({**ev, "task_id": task_id, "delegation_id": contract.delegation_id})
            record["tasks"] = updated_tasks
            artifacts_delta = dict(outcome.get("artifacts_delta") or outcome["artifacts"])
            artifacts_delta["llm_usage"] = usage
            artifacts_delta["subagent_delegation_audit"] = build_delegation_audit_record(
                parent_id=job_id,
                mission_mode=str(job.artifacts.get("mission_mode") or job.kind).upper(),
                permission_mode="runtime",
                tasks=[task.to_dict() for task in tasks],
                results=results,
                budget_snapshot=budget.snapshot(),
                conflicts=outcome.get("reconciliation_conflicts", []),
            )
            artifacts_delta["subagent_contracts"] = {contract.delegation_id: contract.to_dict()}
            if test_ev_rows:
                artifacts_delta["subagent_test_evidence"] = test_ev_rows
            self.job_store.project_artifacts_delta(
                job_id,
                artifacts_delta,
                owned_keys=frozenset(artifacts_delta.keys()),
                cursor={"delegation": contract.delegation_id},
                event_type="subagents_delegated",
                reason=f"delegation={contract.delegation_id}",
                metadata={"delegation_id": contract.delegation_id, "roles": list(roles)},
            )
            self.job_store.save_delegation(job_id, contract.delegation_id, record)
        return {
            "job_id": job_id,
            "delegation_id": contract.delegation_id,
            "dispatched": len(tasks),
            "results": results,
            "job_tokens_used": usage["total_tokens"],
        }

    def subagent_receipts(self, job_id: str, delegation_id: str | None = None) -> list[JsonDict]:
        from nexo.mission_verification import MissionVerifier

        job = self.job_store.get(job_id)
        return MissionVerifier(tool_evidence_ledger=self._delegation_ledger()).read_delegation_receipts(
            self.job_store, job, delegation_id, project_root=self._effective_delegation_root(job)
        )

    def apply_subagent_proposal(
        self,
        job_id: str,
        delegation_id: str,
        task_id: str,
        *,
        approved_digest: str = "",
        confirmation_token: str = "",
    ) -> JsonDict:
        """Apply the exact staged delivery of an accepted I1 receipt from an operator command."""
        from nexo.conversation_scope import PermissionMode
        from nexo.execution_capabilities import capability_scope
        from nexo.patcher import PendingPatch
        from nexo.redaction import redact_sensitive_text
        from nexo.subagent_acceptance import patch_digest
        from nexo.subagent_runtime import _fence_is_valid
        from nexo.subagent_staging import StagedSubAgentProposal, integrate_staged_proposal

        with self._mutation_lock, self.job_store.mutation_guard():
            job = self.job_store.get(job_id)
            if job.status == JobStatus.CANCELLED.value or job.artifacts.get("file_changes_enabled") is not True:
                return {"status": "blocked", "reason": "parent_authority_required"}
            previous = job.artifacts.get("subagent_integrations")
            integrations: JsonDict = dict(previous) if isinstance(previous, dict) else {}
            receipt_key = f"{delegation_id}:{task_id}"
            if receipt_key in integrations:
                return {"status": "blocked", "reason": "proposal_already_integrated"}
            receipts = self.subagent_receipts(job_id, delegation_id)
            receipt = next(
                (row for entry in receipts for row in entry.get("tasks", []) if row["task_id"] == task_id),
                None,
            )
            if receipt is None or receipt.get("parent_verdict") != "accepted" or receipt.get("accredited") is not True:
                return {"status": "blocked", "reason": "accepted_delegation_receipt_required"}
            staged: JsonDict = next(
                (
                    row
                    for row in job.artifacts.get("subagent_proposed_patches", [])
                    if isinstance(row, dict) and row.get("task_id") == task_id
                ),
                {},
            )
            payload = staged.get("staged_proposal")
            if not isinstance(payload, dict):
                return {"status": "blocked", "reason": "staging_manifest_required"}
            proposal = StagedSubAgentProposal.from_dict(payload)
            if (
                proposal.subagent_id != task_id
                or proposal.proposal_digest != payload.get("proposal_digest")
                or patch_digest(proposal.proposed_patch) != receipt.get("patch_digest")
                or patch_digest(staged.get("patch")) != receipt.get("patch_digest")
            ):
                return {"status": "blocked", "reason": "staged_proposal_changed"}
            root = self._effective_delegation_root(job)
            executor = self.executor.action_executor
            resolver = getattr(executor, "permission_scope_resolver", None)
            scope = getattr(resolver, "conversation_scope", None)
            primary = getattr(scope, "primary_working_directory", None)
            patcher = getattr(executor, "patcher", None)
            if root is None or patcher is None or not isinstance(primary, Path) or primary.resolve() != root:
                return {"status": "blocked", "reason": "workspace_authority_required"}
            if not _fence_is_valid(self.workspace_locks, job_id=job_id, paths=proposal.affected_files):
                return {"status": "blocked", "reason": "workspace_fence_invalid"}
            with capability_scope(artifacts=job.artifacts):
                result = integrate_staged_proposal(
                    proposal,
                    project_root=root,
                    patcher=patcher,
                    permission_mode=PermissionMode.parse(getattr(scope, "permission_mode", PermissionMode.ASK)),
                    parent_reviewed=True,
                    approved=bool(approved_digest),
                    approved_digest=approved_digest,
                    confirmation_token=confirmation_token,
                    owner_job_id=job_id,
                    event_bus=self.event_bus,
                    shell_runner=getattr(executor, "shell_runner", None),
                )
            reply: JsonDict = {"status": result.status, "reason": result.reason, "risk": result.risk_level}
            if result.status == "awaiting_approval":
                pending = PendingPatch.from_dict(proposal.proposed_patch)
                assert pending is not None
                reply["preview"] = redact_sensitive_text(patcher.preview(pending), 5000)
                reply["proposal_digest"] = proposal.proposal_digest
                reply["confirmation_token"] = result.confirmation_token if result.strict else ""
            if result.status == "applied":
                reply["applied_paths"] = list(result.applied_paths)
                integrations[receipt_key] = {
                    "proposal_digest": proposal.proposal_digest,
                    "patch_digest": patch_digest(proposal.proposed_patch),
                    "paths": reply["applied_paths"],
                }
                self.job_store.project_artifacts_delta(
                    job_id,
                    {"subagent_integrations": integrations},
                    owned_keys=frozenset({"subagent_integrations"}),
                    event_type="subagent_proposal_applied",
                    metadata={"delegation_id": delegation_id, "task_id": task_id},
                )
            return reply

    def record_subagent_test_evidence(
        self,
        job_id: str,
        delegation_id: str,
        task_id: str,
        *,
        executor_role: str,
        command: str,
        output: str,
        passed: bool = True,
        patch_digest_override: str | None = None,
        target_paths: tuple[str, ...] = (),
        files_digest_override: str | None = None,
        base_files_digest: str = "",
        fence_valid: bool = True,
        ledger_evidence_id: str = "",
        actor: str = "parent",
    ) -> JsonDict:
        """Record verifiable test evidence bound to current revision and patch digest."""
        from nexo.mission_verification import MissionVerifier
        from nexo.subagent_acceptance import (
            AUTHORIZED_TEST_EXECUTORS,
            build_test_evidence_record,
            checked_contract,
            compute_files_digest,
            patch_digest,
        )

        if actor not in AUTHORIZED_TEST_EXECUTORS:
            raise PermissionError("Actor sin autoridad para registrar evidencia de pruebas.")
        if executor_role not in AUTHORIZED_TEST_EXECUTORS:
            raise PermissionError(f"Rol sin autoridad para certificar pruebas: {executor_role or 'desconocido'}.")
        with self._mutation_lock, self.job_store.mutation_guard():
            job = self.job_store.get(job_id)
            if job.status == JobStatus.CANCELLED.value:
                raise ValueError("El trabajo padre esta cancelado.")
            project_root = self._effective_delegation_root(job)
            record = self.job_store.get_delegation(job_id, delegation_id)
            contract = checked_contract(record, job_id=job_id, delegation_id=delegation_id)
            tasks = record.get("tasks")
            if not isinstance(tasks, list):
                raise ValueError("Recibo de delegacion invalido.")
            for index, receipt in enumerate(tasks):
                if receipt.get("task_id") != task_id:
                    continue
                staged = job.artifacts.get("subagent_proposed_patches", [])
                current_patch = (
                    next(
                        (
                            item.get("patch")
                            for item in staged
                            if isinstance(item, dict) and item.get("task_id") == task_id
                        ),
                        None,
                    )
                    if isinstance(staged, list)
                    else None
                )
                tested_digest = (
                    str(patch_digest_override) if patch_digest_override is not None else patch_digest(current_patch)
                )
                resolved_paths = tuple(target_paths) or tuple(
                    str(p) for p in (contract.get("target_paths") or ()) if isinstance(p, str)
                )
                files_digest = (
                    str(files_digest_override)
                    if files_digest_override is not None
                    else compute_files_digest(project_root, resolved_paths)
                )
                val_revision = MissionVerifier.delegation_revision(job)
                effective_ledger_id = ledger_evidence_id
                ledger = self._delegation_ledger()
                if not effective_ledger_id and ledger is not None and actor == "parent":
                    record_tool_result = getattr(ledger, "record_tool_result", None)
                    if callable(record_tool_result):
                        recorded = record_tool_result(
                            tool_name="run_tests",
                            action_type="run_tests",
                            input_payload={
                                "executor_role": executor_role,
                                "base_revision": contract["base_revision"],
                                "validation_revision": val_revision,
                                "patch_digest": tested_digest,
                                "files_digest": files_digest,
                                "base_files_digest": base_files_digest,
                                "task_id": task_id,
                                "delegation_id": delegation_id,
                                "content_digest": tested_digest or files_digest,
                            },
                            status="ok" if passed else "failed",
                            ok=bool(passed),
                            output=output,
                            artifacts={"command": command, "returncode": 0 if passed else 1},
                            workspace=project_root or "",
                            source="parent",
                            job_id=job_id,
                            mission_id=str(job.artifacts.get("mission_id") or ""),
                            outcome="pass" if passed else "fail",
                        )
                        effective_ledger_id = str(getattr(recorded, "evidence_id", "") or "")
                ev_record = build_test_evidence_record(
                    executor_role=executor_role,
                    command=command,
                    output=output,
                    passed=passed,
                    base_revision=contract["base_revision"],
                    validation_revision=val_revision,
                    tested_patch_digest=tested_digest,
                    target_paths=resolved_paths,
                    files_digest=files_digest,
                    base_files_digest=base_files_digest,
                    fence_valid=fence_valid,
                    ledger_evidence_id=effective_ledger_id,
                    task_id=task_id,
                    delegation_id=delegation_id,
                )
                existing_ev = list(receipt.get("test_evidence") or [])
                existing_ev.append(ev_record)
                tasks[index] = {**receipt, "test_evidence": existing_ev}
                self.job_store.save_delegation(job_id, delegation_id, record)
                self.job_store.project_artifacts_delta(
                    job_id,
                    {"subagent_test_evidence": [ev_record]},
                    owned_keys=frozenset({"subagent_test_evidence"}),
                    cursor={"test_evidence_task": task_id},
                )
                return ev_record
            raise ValueError("El recibo no contiene la tarea indicada.")

    def verify_subagent_patch_tests(
        self,
        job_id: str,
        delegation_id: str,
        task_id: str,
        *,
        command: str = "",
        actor: str = "parent",
    ) -> JsonDict:
        """Verify a staged subagent patch in isolated staging from the parent before acceptance."""
        from nexo.subagent_acceptance import checked_contract
        from nexo.subagent_runtime import run_staged_patch_verification

        if actor != "parent":
            raise PermissionError("Solo el padre autorizado puede verificar patches pendientes en staging.")
        job = self.job_store.get(job_id)
        if job.status == JobStatus.CANCELLED.value:
            raise ValueError("El trabajo padre esta cancelado.")
        project_root = self._effective_delegation_root(job)
        if project_root is None or not project_root.is_dir():
            raise ValueError("No hay workspace protegido disponible para verificar el patch.")
        record = self.job_store.get_delegation(job_id, delegation_id)
        contract = checked_contract(record, job_id=job_id, delegation_id=delegation_id)
        staged = job.artifacts.get("subagent_proposed_patches", [])
        current_patch = (
            next(
                (item.get("patch") for item in staged if isinstance(item, dict) and item.get("task_id") == task_id),
                None,
            )
            if isinstance(staged, list)
            else None
        )
        if not isinstance(current_patch, dict) or not current_patch:
            raise ValueError("No hay un patch propuesto para la tarea indicada.")
        action_executor = getattr(self.executor, "action_executor", None)
        shell_runner = getattr(action_executor, "shell_runner", None)
        staged_res = run_staged_patch_verification(
            base_root=project_root,
            proposed_patch=current_patch,
            command=command,
            shell_runner=shell_runner,
            workspace_locks=self.workspace_locks,
            job_id=job_id,
            task_role="parent",
            target_paths=tuple(str(p) for p in (contract.get("target_paths") or ()) if isinstance(p, str)),
            base_revision=contract["base_revision"],
        )
        return self.record_subagent_test_evidence(
            job_id,
            delegation_id,
            task_id,
            executor_role="parent",
            command=str(staged_res["command"]),
            output=str(staged_res["output"]),
            passed=bool(staged_res["passed"]),
            patch_digest_override=str(staged_res["patch_digest"]),
            target_paths=tuple(staged_res["target_paths"]),  # type: ignore[arg-type]
            files_digest_override=str(staged_res["files_digest"]),
            base_files_digest=str(staged_res["base_files_digest"]),
            fence_valid=bool(staged_res["fence_valid"]),
            actor="parent",
        )

    def review_subagent_delivery(
        self,
        job_id: str,
        delegation_id: str,
        task_id: str,
        decisions: object,
        *,
        actor: str = "parent",
    ) -> JsonDict:
        """Record the operator's decisions from the parent job's local command surface."""
        from nexo.mission_verification import MissionVerifier
        from nexo.subagent_acceptance import checked_contract, decision_payload

        if actor != "parent":
            raise PermissionError("Solo el padre autorizado puede registrar veredictos de delegacion.")
        project_root = self._delegation_project_root()
        verifier = MissionVerifier(tool_evidence_ledger=self._delegation_ledger())
        with self._mutation_lock, self.job_store.mutation_guard():
            job = self.job_store.get(job_id)
            if job.status == JobStatus.CANCELLED.value:
                raise ValueError("El trabajo padre esta cancelado.")
            record = self.job_store.get_delegation(job_id, delegation_id)
            contract = checked_contract(record, job_id=job_id, delegation_id=delegation_id)
            tasks = record.get("tasks")
            if not isinstance(tasks, list):
                raise ValueError("Recibo de delegacion invalido.")
            for index, receipt in enumerate(tasks):
                if receipt.get("task_id") != task_id:
                    continue
                if receipt.get("status") in {"pending", "cancelled"}:
                    raise ValueError("No hay una entrega disponible para revisar.")
                parsed = decision_payload(decisions, {requirement["id"] for requirement in contract["requirements"]})
                reviewed = verifier.delegation_verdicts(
                    job, contract, receipt, parsed, actor=actor, project_root=project_root
                )
                tasks[index] = reviewed
                self.job_store.save_delegation(job_id, delegation_id, record)
                existing_rows = job.artifacts.get("subagent_results")
                existing_row = (
                    next(
                        (
                            dict(item)
                            for item in existing_rows
                            if isinstance(item, dict) and item.get("task_id") == task_id
                        ),
                        {"task_id": task_id, "role": reviewed.get("role", "")},
                    )
                    if isinstance(existing_rows, list)
                    else {"task_id": task_id, "role": reviewed.get("role", "")}
                )
                projected_row = {
                    **existing_row,
                    "receipt_id": reviewed.get("receipt_id", ""),
                    "delegation_id": delegation_id,
                    "contract_id": delegation_id,
                    "contract_digest": reviewed.get("contract_digest", ""),
                    "delivery_state": reviewed.get("delivery_state", "not_delivered"),
                    "parent_verdict": reviewed["parent_verdict"],
                    "accredited": reviewed["accredited"],
                    "covered_requirement_ids": reviewed["covered_requirement_ids"],
                    "missing_requirement_ids": reviewed["missing_requirement_ids"],
                    "evidence_refs": reviewed["evidence_refs"],
                    "base_revision": reviewed["base_revision"],
                    "patch_digest": reviewed.get("patch_digest", ""),
                    "decided_by": reviewed.get("decided_by", ""),
                    "decided_at": reviewed.get("decided_at", ""),
                    "requirement_verdicts": reviewed["requirement_verdicts"],
                }
                self.job_store.project_artifacts_delta(
                    job_id,
                    {"subagent_results": [projected_row]},
                    owned_keys=frozenset({"subagent_results"}),
                    cursor={"verdict_task": task_id},
                    event_type="subagent_verdict_recorded",
                    reason=f"task={task_id} verdict={reviewed['parent_verdict']}",
                    metadata={
                        "delegation_id": delegation_id,
                        "task_id": task_id,
                        "parent_verdict": reviewed["parent_verdict"],
                        "accredited": reviewed["accredited"],
                    },
                )
                return reviewed
            raise ValueError("El recibo no contiene la tarea indicada.")

    def _parent_evidence_brief(self, job: AgentJob, tool_registry) -> str:
        """Pizarra de evidencia del padre (#0220): rutas ya leidas + simbolos.

        Best-effort: sin ledger o sin records no hay ficha y el subagente
        arranca como siempre; la ficha nunca bloquea el despacho.
        """
        from nexo.subagent_evidence import build_shared_evidence_brief

        ledger = getattr(getattr(self.executor, "action_executor", None), "tool_evidence_ledger", None)
        if ledger is None:
            return ""
        try:
            records = ledger.recent(job_id=job.job_id, limit=120)
            if not records:
                records = ledger.recent(mission_id=getattr(job, "mission_id", "") or "", limit=120)
        except Exception:  # noqa: BLE001 - la pizarra nunca bloquea el despacho
            return ""
        graph = getattr(tool_registry, "code_graph", None) if tool_registry is not None else None
        return build_shared_evidence_brief(records, graph)

    @synchronized
    def create_job(
        self,
        *,
        kind: str,
        objective: str,
        input_query: str,
        priority: int = 0,
        requires_approval: bool = False,
        autonomous: bool = False,
        affected_paths: tuple[str, ...] = (),
        artifacts: dict[str, object] | None = None,
        lock_strategy: str = "",
    ) -> AgentJob:
        allowed, reason = self.license_gate.check_job_limit("max_persistent_jobs", self.job_store.list())
        if not allowed:
            raise ValueError(reason)
        artifacts = self._initial_product_artifacts(
            objective=objective,
            kind=kind,
            autonomous=autonomous,
            artifacts=artifacts,
        )
        from nexo.skills.execution import initialize_skill_artifacts

        project_root = self.project_root if isinstance(self.project_root, Path) else Path.cwd()
        action_executor = getattr(self.executor, "action_executor", None)
        initialize_skill_artifacts(project_root, objective, artifacts, getattr(action_executor, "tool_registry", None))
        artifacts.setdefault("requested_file_changes_enabled", bool(artifacts.get("file_changes_enabled", True)))
        if lock_strategy:
            artifacts["requested_lock_strategy"] = _requested_lock_strategy(lock_strategy)
        job = AgentJob.create(
            kind=kind,
            objective=objective,
            input_query=input_query,
            priority=priority,
            requires_approval=requires_approval,
            autonomous=autonomous,
            affected_paths=affected_paths,
            artifacts=artifacts,
        )
        job = self._apply_workspace_locks(job)
        if job.status in {JobStatus.COMPLETED.value, JobStatus.FAILED.value, JobStatus.CANCELLED.value}:
            job = self._attach_mission_report(self._enrich_product_state(job))
        stored = self.job_store.create(job)
        if self.event_bus:
            self.event_bus.emit(
                AgentEvent(
                    event_type="mission_created",
                    source="agent_runtime",
                    job_id=stored.job_id,
                    payload={"objective": stored.objective, "kind": stored.kind, "autonomous": stored.autonomous},
                )
            )
        return stored
