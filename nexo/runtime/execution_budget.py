"""Helpers para presupuesto y contabilidad de consumo LLM de AgentJob (NX-09 + I2)."""

from __future__ import annotations

from uuid import uuid4

from nexo.jobs import AgentJob
from nexo.runtime.budget_ledger import (
    DEFAULT_VIEW_ENTRIES_LIMIT,
    BudgetLedger,
    classify_usage_result,
)


def record_subagent_call(
    ledger: BudgetLedger,
    *,
    job_id: str,
    delegation_id: str,
    task_id: str,
    call_number: int,
    phase: str,
    result: object,
    fallback_estimate: int,
    budget_limit: int,
) -> None:
    tokens, attempts, origin = classify_usage_result(result)
    if tokens == 0 and fallback_estimate > 0:
        tokens, origin = fallback_estimate, "estimated"
    ledger.record_usage(
        job_id,
        f"subagent:{delegation_id}:{task_id}:{call_number}",
        component=f"subagent:{phase}",
        delta_tokens=tokens,
        attempts=attempts,
        origin=origin,
        budget_limit=budget_limit,
        metadata={"delegation_id": delegation_id, "task_id": task_id, "call_number": call_number},
    )


def llm_budget_limit(job: AgentJob, *, default_llm_token_budget: int) -> int:
    artifacts = job.artifacts if isinstance(job.artifacts, dict) else {}
    raw = artifacts.get("llm_token_budget", default_llm_token_budget)
    try:
        return max(0, int(raw or 0))
    except (TypeError, ValueError):
        return max(0, int(default_llm_token_budget))


def llm_budget_used(job: AgentJob, *, ledger: BudgetLedger | None = None) -> int:
    if ledger is not None:
        artifacts = job.artifacts if isinstance(job.artifacts, dict) else {}
        legacy_usage = artifacts.get("llm_usage") if isinstance(artifacts.get("llm_usage"), dict) else None
        if legacy_usage and not ledger.get_projection(job.job_id).legacy_migrated_version:
            ledger.import_legacy_if_needed(
                job.job_id,
                legacy_usage,
                budget_limit=llm_budget_limit(job, default_llm_token_budget=0),
            )
        proj = ledger.get_projection(job.job_id)
        if proj.entry_count > 0 or proj.version > 0:
            return max(0, int(proj.total_tokens))
    usage = job.artifacts.get("llm_usage")
    if isinstance(usage, dict):
        try:
            total = usage.get("total_tokens")
            if total is None:
                total = usage.get("estimated_tokens", 0)
            return max(0, int(total or 0))
        except (TypeError, ValueError):
            return 0
    return 0


def record_llm_usage(
    job: AgentJob,
    component: str,
    result: object,
    *,
    budget_limit: int,
    ledger: BudgetLedger | None = None,
    op_id: str = "",
) -> AgentJob:
    tokens, attempts, origin = classify_usage_result(result)
    if ledger is not None:
        existing_artifacts = job.artifacts if isinstance(job.artifacts, dict) else {}
        legacy_usage = (
            existing_artifacts.get("llm_usage") if isinstance(existing_artifacts.get("llm_usage"), dict) else None
        )
        ledger.import_legacy_if_needed(job.job_id, legacy_usage, budget_limit=budget_limit)
        effective_op = (
            str(op_id or "").strip() or f"{component}:{job.revision}:{len(job.execution_trace)}:{uuid4().hex[:12]}"
        )
        ledger.record_usage(
            job.job_id,
            effective_op,
            component=component,
            delta_tokens=tokens,
            attempts=attempts,
            budget_limit=budget_limit,
            origin=origin,
        )
        usage_projection = ledger.artifact_projection(job.job_id, max_view_entries=DEFAULT_VIEW_ENTRIES_LIMIT)
        return job.with_runtime_payload(artifacts={"llm_usage": usage_projection})

    artifacts = dict(job.artifacts) if isinstance(job.artifacts, dict) else {}
    usage = dict(artifacts.get("llm_usage", {}) if isinstance(artifacts.get("llm_usage"), dict) else {})
    entries = list(usage.get("entries", [])) if isinstance(usage.get("entries"), list) else []
    entries.append(
        {
            "component": component,
            "origin": origin,
            "estimated_tokens": tokens,
            "attempts": attempts,
        }
    )
    prev_total = int(usage.get("total_tokens", usage.get("estimated_tokens", 0)) or 0)
    new_total = prev_total + tokens
    measured = int(usage.get("measured_tokens", 0) or 0) + (tokens if origin == "measured" else 0)
    estimated_only = int(usage.get("estimated_only_tokens", 0) or 0) + (tokens if origin == "estimated" else 0)
    unknown_toks = int(usage.get("unknown_tokens", 0) or 0) + (tokens if origin == "unknown" else 0)
    unknown_cnt = int(usage.get("unknown_count", 0) or 0) + (1 if origin == "unknown" else 0)
    total_entries = int(usage.get("total_entries", len(entries) - 1) or 0) + 1
    comp_totals = dict(usage.get("component_totals", {}) if isinstance(usage.get("component_totals"), dict) else {})
    comp_totals[component] = int(comp_totals.get(component, 0) or 0) + tokens
    usage.update(
        {
            "estimated_tokens": new_total,
            "total_tokens": new_total,
            "measured_tokens": measured,
            "estimated_only_tokens": estimated_only,
            "unknown_tokens": unknown_toks,
            "unknown_count": unknown_cnt,
            "origin": origin,
            "origin_breakdown": {
                "measured": measured,
                "estimated": estimated_only,
                "unknown": unknown_toks,
                "unknown_count": unknown_cnt,
            },
            "budget_limit": budget_limit,
            "total_entries": total_entries,
            "history_truncated": total_entries > DEFAULT_VIEW_ENTRIES_LIMIT,
            "component_totals": comp_totals,
            "entries": entries[-DEFAULT_VIEW_ENTRIES_LIMIT:],
        }
    )
    return job.with_runtime_payload(artifacts={"llm_usage": usage})
