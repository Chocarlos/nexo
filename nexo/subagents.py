"""Real isolated subagents (GAP-NEXO-009).

Subagents run a scoped task on behalf of a parent job: isolated context (only the
ContextItems the parent hands them, redacted — GAP-NEXO-001), a tool scope derived
from an `AgentProfile` role (GAP — reuses `nexo.agent_profiles`, not a parallel
taxonomy), a budget, and a merge protocol back to the parent. A subagent NEVER
applies a patch itself and cannot use tools outside its scope; mutations are
returned as a *proposed* patch for the parent to gate through its own approval.

The LLM/executor is injected (`execute_fn`), exactly like Nexo's model/remote
providers — so the contract, scope enforcement, context isolation and merge are
real and testable without a live model.
"""

from __future__ import annotations

import threading
import time
from collections.abc import Callable, Mapping
from concurrent.futures import ThreadPoolExecutor
from contextlib import nullcontext
from contextvars import copy_context
from dataclasses import dataclass, field
from typing import Any

from nexo.agent_profiles import AgentProfile, AgentProfileRegistry, default_agent_profile_registry
from nexo.cancellation import OperationCancelled, cancellation_scope, raise_if_cancelled
from nexo.context_items import ContextBundle
from nexo.contracts import JsonDict
from nexo.execution_capabilities import capability_scope
from nexo.jobs import new_job_id, utc_now
from nexo.redaction import redact_sensitive_text
from nexo.subagent_acceptance import (
    RESERVED_CHILD_AUTHORITY_FIELDS,
    DelegationContract,
    DelegationRequirement,
    normalize_subagent_receipt,
    patch_digest,
    sanitize_test_evidence_list,
)

# A subagent executor: receives the task + its isolated context preview + the
# tools it is allowed to use, and returns a raw result dict. Pure contract; the
# real implementation can drive an AgentJob, the model, etc.
SubAgentExecutor = Callable[["SubAgentTask", str, tuple], dict]

_DEFAULT_BUDGET_TOKENS = 8_000


class InvalidSubagentOutputError(ValueError):
    """The executor exhausted its retries without a valid model report."""

    def __init__(self, tools_used: tuple[str, ...]) -> None:
        super().__init__("El subagente no devolvio un informe JSON valido.")
        self.tools_used = tools_used


def _path_escapes_scope(path: str, scope: tuple[str, ...]) -> bool:
    """True if a patched path is absolute, traverses out (..), or falls outside the
    subagent's workspace_scope. Default-deny on traversal even when scope is empty."""
    norm = str(path).replace("\\", "/").strip()
    if not norm or norm.startswith("/") or ".." in norm.split("/"):
        return True
    if scope:
        return not any(norm == s.rstrip("/") or norm.startswith(s.rstrip("/") + "/") for s in scope)
    return False


def _patch_paths(patch: object) -> list[str]:
    """Extract EVERY path referenced by a proposed patch, across formats: top-level
    path/file/new_path and changes[].{path,new_path,file}. Used to enforce scope on
    all of them, not just changes[].path."""
    paths: list[str] = []
    if not isinstance(patch, dict):
        return paths
    for key in ("path", "file", "new_path"):
        value = patch.get(key)
        if isinstance(value, str) and value:
            paths.append(value)
    # Cubre AMBOS contenedores de cambios: changes[] y files[] (formato comun de
    # patch/diff tools), con path/new_path/file en cada entrada.
    for list_key in ("changes", "files"):
        entries = patch.get(list_key)
        if not isinstance(entries, list):
            continue
        for entry in entries:
            if isinstance(entry, dict):
                for key in ("path", "new_path", "file"):
                    value = entry.get(key)
                    if isinstance(value, str) and value:
                        paths.append(value)
            elif isinstance(entry, str) and entry:
                paths.append(entry)
    return paths


@dataclass(frozen=True)
class SubAgentTask:
    task_id: str
    parent_job_id: str
    role: str
    objective: str
    context_item_ids: tuple[str, ...] = ()
    allowed_tools: tuple[str, ...] = ()
    blocked_tools: tuple[str, ...] = ()
    workspace_scope: tuple[str, ...] = ()
    risk_profile: str = "safe_auto"
    budget_tokens: int = _DEFAULT_BUDGET_TOKENS
    output_contract: str = "report"  # report | review | patch
    status: str = "pending"
    created_at: str = field(default_factory=utc_now)
    delegation_contract: DelegationContract | None = None
    depends_on: tuple[str, ...] = ()
    read_only: bool | None = None

    @property
    def is_explorer(self) -> bool:
        return self.output_contract != "patch" or self.read_only is True

    @property
    def delegation_id(self) -> str:
        return self.delegation_contract.delegation_id if self.delegation_contract is not None else ""

    @property
    def contract_id(self) -> str:
        return self.delegation_id

    @property
    def contract_digest(self) -> str:
        if self.delegation_contract is None:
            return ""
        return str(self.delegation_contract.to_dict()["contract_digest"])

    @property
    def base_revision(self) -> int | None:
        return self.delegation_contract.base_revision if self.delegation_contract is not None else None

    @property
    def requirements(self) -> tuple[DelegationRequirement, ...]:
        return self.delegation_contract.requirements if self.delegation_contract is not None else ()

    @classmethod
    def from_profile(
        cls,
        profile: AgentProfile,
        *,
        parent_job_id: str,
        objective: str,
        context_item_ids: tuple[str, ...] = (),
        workspace_scope: tuple[str, ...] = (),
        budget_tokens: int = _DEFAULT_BUDGET_TOKENS,
        delegation_contract: DelegationContract | None = None,
        task_id: str = "",
        depends_on: tuple[str, ...] = (),
        read_only: bool | None = None,
    ) -> SubAgentTask:
        return cls(
            task_id=task_id or new_job_id("sub"),
            parent_job_id=parent_job_id,
            role=profile.name,
            objective=objective,
            context_item_ids=tuple(context_item_ids),
            allowed_tools=profile.allowed_tools,
            blocked_tools=profile.blocked_tools,
            workspace_scope=tuple(workspace_scope),
            risk_profile=profile.risk_profile,
            budget_tokens=budget_tokens,
            output_contract=profile.output_contract,
            delegation_contract=delegation_contract,
            depends_on=tuple(depends_on),
            read_only=read_only,
        )

    def tool_allowed(self, tool_name: str) -> bool:
        if tool_name in self.blocked_tools:
            return False
        if not self.allowed_tools:
            return True
        return tool_name in self.allowed_tools

    def to_dict(self) -> JsonDict:
        return {
            "task_id": self.task_id,
            "parent_job_id": self.parent_job_id,
            "role": self.role,
            "objective": self.objective,
            "context_item_ids": list(self.context_item_ids),
            "allowed_tools": list(self.allowed_tools),
            "blocked_tools": list(self.blocked_tools),
            "workspace_scope": list(self.workspace_scope),
            "risk_profile": self.risk_profile,
            "budget_tokens": self.budget_tokens,
            "output_contract": self.output_contract,
            "status": self.status,
            "created_at": self.created_at,
            **({"delegation_contract": self.delegation_contract.to_dict()} if self.delegation_contract else {}),
            "depends_on": list(self.depends_on),
            "is_explorer": self.is_explorer,
        }


@dataclass(frozen=True)
class SubAgentResult:
    task_id: str
    role: str
    status: str  # completed | blocked | failed | cancelled
    findings: tuple[str, ...] = ()
    proposed_patch: JsonDict | None = None  # NEVER applied here; parent gates it
    artifact_refs: tuple[str, ...] = ()
    tools_used: tuple[str, ...] = ()
    summary: str = ""
    audit_log: tuple[str, ...] = ()
    error_code: str | None = None
    delivery_state: str | None = None
    limits: tuple[str, ...] = ()
    receipt_id: str = ""
    delegation_id: str = ""
    contract_digest: str = ""
    parent_verdict: str = "pending"
    accredited: bool = False
    requirement_verdicts: JsonDict = field(default_factory=dict)
    covered_requirement_ids: tuple[str, ...] = ()
    missing_requirement_ids: tuple[str, ...] = ()
    evidence_refs: tuple[str, ...] = ()
    base_revision: int | None = None
    patch_digest: str = ""
    test_evidence: tuple[JsonDict, ...] = ()
    decided_by: str = ""
    decided_at: str = ""
    legacy: bool = False
    staged_proposal: JsonDict | None = None
    tokens_used: int = 0
    duration_ms: int = 0
    blocked_reason: str = ""

    @property
    def contract_id(self) -> str:
        return self.delegation_id

    def to_dict(self) -> JsonDict:
        output: JsonDict = {
            "task_id": self.task_id,
            "role": self.role,
            "status": self.status,
            "findings": list(self.findings),
            "proposed_patch": self.proposed_patch,
            "artifact_refs": list(self.artifact_refs),
            "tools_used": list(self.tools_used),
            "summary": self.summary,
            "audit_log": list(self.audit_log),
            "staged_proposal": self.staged_proposal,
            "tokens_used": self.tokens_used,
            "duration_ms": self.duration_ms,
            "blocked_reason": self.blocked_reason,
        }
        if self.error_code is not None:
            output["error_code"] = self.error_code
        if self.delivery_state is not None or self.delegation_id or self.receipt_id or self.legacy:
            output["receipt_id"] = self.receipt_id
            output["delegation_id"] = self.delegation_id
            output["contract_id"] = self.delegation_id
            output["contract_digest"] = self.contract_digest
            output["delivery_state"] = self.delivery_state or "not_delivered"
            output["parent_verdict"] = self.parent_verdict
            output["accredited"] = self.accredited
            output["limits"] = list(self.limits)
            output["covered_requirement_ids"] = list(self.covered_requirement_ids)
            output["missing_requirement_ids"] = list(self.missing_requirement_ids)
            output["evidence_refs"] = list(self.evidence_refs)
            output["patch_digest"] = self.patch_digest
            if self.base_revision is not None:
                output["base_revision"] = self.base_revision
            if self.requirement_verdicts:
                output["requirement_verdicts"] = dict(self.requirement_verdicts)
            if self.test_evidence:
                output["test_evidence"] = [dict(item) for item in self.test_evidence]
            if self.decided_by:
                output["decided_by"] = self.decided_by
            if self.decided_at:
                output["decided_at"] = self.decided_at
            if self.legacy:
                output["legacy"] = True
        return output

    @classmethod
    def from_dict(cls, payload: Mapping[str, Any]) -> SubAgentResult:
        normalized = normalize_subagent_receipt(payload)
        raw_patch = payload.get("proposed_patch")
        proposed_patch = dict(raw_patch) if isinstance(raw_patch, dict) else None
        raw_verdicts = payload.get("requirement_verdicts")
        req_verdicts = dict(raw_verdicts) if isinstance(raw_verdicts, dict) else {}
        base_rev = normalized.get("base_revision")
        return cls(
            task_id=str(normalized["task_id"]),
            role=str(normalized["role"]),
            status=str(normalized["status"]),
            findings=tuple(str(item) for item in normalized.get("findings", [])),
            proposed_patch=proposed_patch,
            artifact_refs=tuple(str(item) for item in normalized.get("artifact_refs", [])),
            tools_used=tuple(str(item) for item in (payload.get("tools_used") or ())),
            summary=str(normalized["summary"]),
            audit_log=tuple(str(item) for item in (payload.get("audit_log") or ())),
            error_code=str(normalized["error_code"]) if normalized.get("error_code") else None,
            delivery_state=str(normalized["delivery_state"]),
            limits=tuple(str(item) for item in normalized.get("limits", [])),
            receipt_id=str(normalized.get("receipt_id", "")),
            delegation_id=str(normalized.get("delegation_id", "")),
            contract_digest=str(normalized.get("contract_digest", "")),
            parent_verdict=str(normalized["parent_verdict"]),
            accredited=bool(normalized["accredited"]),
            requirement_verdicts=req_verdicts,
            covered_requirement_ids=tuple(normalized.get("covered_requirement_ids", [])),
            missing_requirement_ids=tuple(normalized.get("missing_requirement_ids", [])),
            evidence_refs=tuple(normalized.get("evidence_refs", [])),
            base_revision=base_rev if type(base_rev) is int else None,
            patch_digest=str(normalized.get("patch_digest") or patch_digest(proposed_patch)),
            test_evidence=tuple(sanitize_test_evidence_list(payload.get("test_evidence"))),
            decided_by=str(normalized.get("decided_by", "")),
            decided_at=str(normalized.get("decided_at", "")),
            legacy=bool(normalized.get("legacy", False)),
        )


class SubAgentRunner:
    """Runs one subagent task with isolated context + scoped tools + merge.

    `context_store` is a ContextItemStore (GAP-001); when present, the subagent's
    context is the redacted render of ONLY its `context_item_ids` — nothing else.
    """

    def __init__(self, *, profile_registry: AgentProfileRegistry | None = None, context_store=None) -> None:
        self._profiles = profile_registry or default_agent_profile_registry()
        self._store = context_store

    def scoped_context(self, task: SubAgentTask) -> ContextBundle:
        items = []
        if self._store is not None:
            for item_id in task.context_item_ids:
                found = self._store.get(item_id)
                if found is not None:
                    items.append(found)
        return ContextBundle.create(tuple(items), subagent=task.task_id, role=task.role)

    def _contract_fields(self, task: SubAgentTask) -> dict[str, Any]:
        contract = task.delegation_contract
        if contract is None:
            return {}
        return {
            "receipt_id": f"{contract.delegation_id}:{task.task_id}",
            "delegation_id": contract.delegation_id,
            "contract_digest": str(contract.to_dict()["contract_digest"]),
            "base_revision": contract.base_revision,
            "missing_requirement_ids": tuple(item.requirement_id for item in contract.requirements),
            "parent_verdict": "pending",
            "accredited": False,
        }

    def run(self, task: SubAgentTask, *, execute_fn: SubAgentExecutor) -> SubAgentResult:
        started_at = time.monotonic()
        bundle = self.scoped_context(task)
        context_preview = bundle.render_context(max_chars=task.budget_tokens * 4)
        audit = [
            f"role={task.role}",
            f"read_only={task.is_explorer}",
            f"allowed_tools={','.join(task.allowed_tools) or 'ANY'}",
        ]
        contract_fields = self._contract_fields(task)
        not_delivered = "not_delivered" if task.delegation_contract is not None else None
        try:
            raise_if_cancelled()
            cap_ctx = capability_scope("explore") if task.is_explorer else nullcontext()
            with cap_ctx:
                raw = execute_fn(task, context_preview, task.allowed_tools) or {}
            raise_if_cancelled()
        except OperationCancelled:
            audit.append("cancelled")
            return SubAgentResult(
                task.task_id,
                task.role,
                "cancelled",
                summary="Subagente cancelado.",
                audit_log=tuple(audit),
                duration_ms=max(0, int((time.monotonic() - started_at) * 1000)),
                blocked_reason="cancelled",
                delivery_state=not_delivered,
                **contract_fields,
            )
        except InvalidSubagentOutputError as exc:
            return SubAgentResult(
                task.task_id,
                task.role,
                "failed",
                tools_used=exc.tools_used,
                summary=str(exc),
                audit_log=tuple(audit),
                error_code="invalid_json_output",
                delivery_state=not_delivered,
                **contract_fields,
            )
        except Exception as exc:  # noqa: BLE001 - aislar fallo del subagente del padre
            return SubAgentResult(
                task.task_id,
                task.role,
                "failed",
                summary=redact_sensitive_text(str(exc)),
                audit_log=tuple(audit),
                duration_ms=max(0, int((time.monotonic() - started_at) * 1000)),
                delivery_state=not_delivered,
                **contract_fields,
            )

        if raw.get("_child_claimed_authority") or any(
            key in raw for key in (RESERVED_CHILD_AUTHORITY_FIELDS - {"_runtime_test_evidence"})
        ):
            audit.append("ignored_child_verdict_claim")

        duration_ms = max(0, int((time.monotonic() - started_at) * 1000))
        tokens_used = int(raw.get("tokens_used") or 0) if isinstance(raw.get("tokens_used"), int) else 0
        tools_used = tuple(str(t) for t in (raw.get("tools_used") or ()))
        out_of_scope = [t for t in tools_used if not task.tool_allowed(t)]
        if out_of_scope:
            audit.append(f"scope_violation:{','.join(out_of_scope)}")
            return SubAgentResult(
                task.task_id,
                task.role,
                "blocked",
                summary=f"tool(s) fuera de scope: {', '.join(out_of_scope)}",
                tools_used=tools_used,
                audit_log=tuple(audit),
                delivery_state=not_delivered,
                **contract_fields,
                tokens_used=tokens_used,
                duration_ms=duration_ms,
                blocked_reason="tool_out_of_scope",
            )

        proposed_patch = raw.get("proposed_patch") if isinstance(raw.get("proposed_patch"), dict) else None
        staged_proposal = raw.get("staged_proposal") if isinstance(raw.get("staged_proposal"), dict) else None
        if (proposed_patch is not None or staged_proposal is not None) and (
            task.is_explorer or task.output_contract not in {"patch"}
        ):
            # Un rol read-only/explorador NO puede proponer cambios: fuera de contrato.
            audit.append("output_contract_violation:proposed_patch")
            return SubAgentResult(
                task.task_id,
                task.role,
                "blocked",
                summary=f"el rol '{task.role}' no puede proponer patches (output={task.output_contract})",
                tools_used=tools_used,
                audit_log=tuple(audit),
                delivery_state=not_delivered,
                **contract_fields,
                tokens_used=tokens_used,
                duration_ms=duration_ms,
                blocked_reason="output_contract_violation",
            )

        if proposed_patch is not None:
            for path in _patch_paths(proposed_patch):
                if _path_escapes_scope(path, task.workspace_scope):
                    audit.append(f"workspace_scope_violation:{path}")
                    return SubAgentResult(
                        task.task_id,
                        task.role,
                        "blocked",
                        summary=f"patch fuera del workspace_scope o con traversal: {path}",
                        tools_used=tools_used,
                        audit_log=tuple(audit),
                        delivery_state=not_delivered,
                        **contract_fields,
                        tokens_used=tokens_used,
                        duration_ms=duration_ms,
                        blocked_reason="workspace_scope_violation",
                    )

        raw_status = str(raw.get("status") or "completed").strip().lower()
        if raw_status not in {"completed", "blocked", "failed", "cancelled"}:
            raw_status = "blocked"
        blocked_reason = redact_sensitive_text(str(raw.get("blocked_reason") or ""))
        findings = tuple(redact_sensitive_text(str(f)) for f in (raw.get("findings") or ()))
        artifact_refs = tuple(redact_sensitive_text(str(a)) for a in (raw.get("artifact_refs") or ()))
        if raw_status == "completed":
            audit.append("merged_into_parent" if proposed_patch is None else "proposed_patch_for_parent_approval")
        else:
            audit.append(f"terminal_status:{raw_status}")
        runtime_test_evidence = tuple(sanitize_test_evidence_list(raw.get("_runtime_test_evidence")))
        return SubAgentResult(
            task.task_id,
            task.role,
            raw_status,
            findings=findings,
            proposed_patch=proposed_patch if raw_status == "completed" else None,
            artifact_refs=artifact_refs,
            tools_used=tools_used,
            summary=redact_sensitive_text(str(raw.get("summary", ""))),
            audit_log=tuple(audit),
            delivery_state=(
                "delivered"
                if raw_status == "completed" and raw.get("delivery_state") == "delivered"
                else "not_delivered"
            )
            if task.delegation_contract
            else None,
            limits=tuple(
                redact_sensitive_text(item, 1000) for item in raw.get("limits", [])[:32] if isinstance(item, str)
            )
            if task.delegation_contract
            else (),
            patch_digest=patch_digest(proposed_patch if raw_status == "completed" else None),
            test_evidence=runtime_test_evidence,
            **contract_fields,
            staged_proposal=staged_proposal if raw_status == "completed" else None,
            tokens_used=tokens_used,
            duration_ms=duration_ms,
            blocked_reason=blocked_reason,
        )


class SubAgentScheduler:
    """Bounded-concurrency runner for sibling subagents (threading, not asyncio)."""

    def __init__(
        self,
        runner: SubAgentRunner,
        *,
        max_concurrency: int = 3,
        cancel_event: threading.Event | None = None,
    ) -> None:
        self._runner = runner
        self._max = max(1, int(max_concurrency))
        self._cancel_event = cancel_event

    def run_all(self, tasks: tuple[SubAgentTask, ...], *, execute_fn: SubAgentExecutor) -> list[SubAgentResult]:
        if not tasks:
            return []
        workers = min(self._max, len(tasks))
        scoped_tasks = [(copy_context(), task) for task in tasks]

        def _exec(item):
            ctx, task = item
            if self._cancel_event is not None:
                return ctx.run(self._run_cancellable, task, execute_fn)
            return ctx.run(self._runner.run, task, execute_fn=execute_fn)

        with ThreadPoolExecutor(max_workers=workers) as pool:
            return list(pool.map(_exec, scoped_tasks))

    def _run_cancellable(self, task: SubAgentTask, execute_fn: SubAgentExecutor) -> SubAgentResult:
        assert self._cancel_event is not None
        try:
            with cancellation_scope(self._cancel_event):
                return self._runner.run(task, execute_fn=execute_fn)
        except OperationCancelled:
            return SubAgentResult(
                task.task_id,
                task.role,
                "cancelled",
                summary="Subagente cancelado.",
                blocked_reason="cancelled",
            )


def build_subagent_delta(results: list[SubAgentResult]) -> JsonDict:
    """Return ONLY key-owned subagent delta artifacts without cloning parent_artifacts."""
    delta: JsonDict = {}
    summaries: list[JsonDict] = []
    proposed: list[JsonDict] = []
    for result in results:
        summary: JsonDict = {
            "task_id": result.task_id,
            "role": result.role,
            "status": result.status,
            "findings": [redact_sensitive_text(str(f)) for f in result.findings],
            "artifact_refs": [redact_sensitive_text(str(a)) for a in result.artifact_refs],
            "summary": redact_sensitive_text(str(result.summary)),
        }
        if result.error_code is not None:
            summary["error_code"] = result.error_code
        if result.delivery_state is not None or result.delegation_id or result.receipt_id:
            summary["delivery_state"] = result.delivery_state or "not_delivered"
            summary["receipt_id"] = result.receipt_id
            summary["delegation_id"] = result.delegation_id
            summary["contract_id"] = result.delegation_id
            summary["contract_digest"] = result.contract_digest
            summary["parent_verdict"] = result.parent_verdict
            summary["accredited"] = result.accredited
            summary["covered_requirement_ids"] = list(result.covered_requirement_ids)
            summary["missing_requirement_ids"] = list(result.missing_requirement_ids)
            summary["evidence_refs"] = list(result.evidence_refs)
            summary["patch_digest"] = result.patch_digest
            summary["limits"] = list(result.limits)
            if result.base_revision is not None:
                summary["base_revision"] = result.base_revision
        summaries.append(summary)
        if result.proposed_patch is not None and result.status == "completed":
            proposed.append(
                {
                    "task_id": result.task_id,
                    "role": result.role,
                    "patch": result.proposed_patch,
                    "patch_digest": result.patch_digest or patch_digest(result.proposed_patch),
                    **({"staged_proposal": result.staged_proposal} if result.staged_proposal is not None else {}),
                }
            )
    if summaries:
        delta["subagent_results"] = summaries
    if proposed:
        delta["subagent_proposed_patches"] = proposed
    return delta


def merge_into_parent(parent_artifacts: JsonDict, results: list[SubAgentResult]) -> JsonDict:
    """Integrate subagent results into the parent's artifacts (refs only).

    Findings/artifacts are summarized; any proposed patch is staged under
    `subagent_proposed_patches` for the parent to gate through approval — it is
    NEVER auto-applied here. Preserves prior non-colliding entries by task_id.
    """
    merged = dict(parent_artifacts)
    delta = build_subagent_delta(results)
    summaries = list(delta.get("subagent_results") or ())
    proposed = list(delta.get("subagent_proposed_patches") or ())
    if summaries:
        seen_ids = {row["task_id"] for row in summaries}
        prev_results = merged.get("subagent_results")
        retained_results = (
            [row for row in prev_results if isinstance(row, dict) and row.get("task_id") not in seen_ids]
            if isinstance(prev_results, list)
            else []
        )
        merged["subagent_results"] = [*summaries, *retained_results]
    if proposed:
        seen_patch_ids = {row["task_id"] for row in proposed}
        prev_patches = merged.get("subagent_proposed_patches")
        retained_patches = (
            [row for row in prev_patches if isinstance(row, dict) and row.get("task_id") not in seen_patch_ids]
            if isinstance(prev_patches, list)
            else []
        )
        merged["subagent_proposed_patches"] = [*proposed, *retained_patches]  # pendiente de approval del padre
    return merged
