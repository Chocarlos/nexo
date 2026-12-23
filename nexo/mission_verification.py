from __future__ import annotations

import json
import re
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import TYPE_CHECKING, cast

from nexo.action_contracts import FILE_MUTATION_ACTIONS
from nexo.job_memory import SUCCESS_STATUSES, JobWorkingMemory, memory_from_job
from nexo.jobs import AgentJob, JobStatus, utc_now
from nexo.redaction import redact_sensitive_text
from nexo.storage import atomic_write_text
from nexo.subagent_acceptance import (
    AUTHORIZED_TEST_EXECUTORS,
    DelegationContract,
    DelegationRequirement,
    JsonDict,
    checked_contract,
    compute_files_digest,
    normalize_subagent_receipt,
    parse_requirements,
    patch_digest,
    sanitize_test_evidence_list,
    validate_checkable_references,
)
from nexo.test_evidence_history import ValidationHistory, history_for_memory

if TYPE_CHECKING:
    from nexo.runtime.storage import JobStore


_TEST_TOOLS = frozenset({"run_tests", "run_relevant_tests", "run_full_test_suite"})
_PATH_TOKEN_RE = re.compile(
    r"\b([A-Za-z0-9_.-]+(?:/[A-Za-z0-9_.-]+)+|[A-Za-z0-9_-]+\.(?:py|ts|tsx|js|jsx|json|md|toml|ya?ml))\b"
)
_AMBIGUOUS_OBJECTIVE_RE = re.compile(
    r"\b(?:tbd|por definir|sin especificar|no especificado|ambigu[oa]|quizas|tal vez)\b",
    re.I,
)
_NO_PATCH_RE = re.compile(
    r"\b(?:sin modificar|no modificar|sin parche|sin cambios|solo diagnostico|solo revisa)\b", re.I
)
_NO_TEST_RE = re.compile(r"\b(?:sin tests?|no correr tests?|sin pruebas)\b", re.I)


def _base_rev_matches(history: ValidationHistory, contract: JsonDict) -> bool:
    return not history.incomplete and history.revision == contract.get("base_revision")


def parse_model_requirements(
    payload: object,
    *,
    project_root: Path | None = None,
    workspace_scope: tuple[str, ...] = (),
) -> tuple[DelegationRequirement, ...]:
    """Validate a model-proposed requirement decomposition deterministically."""
    raw_list = payload.get("requirements") if isinstance(payload, dict) else payload
    reqs = parse_requirements(raw_list)
    validate_checkable_references(reqs, project_root=project_root, workspace_scope=workspace_scope)
    return reqs


def propose_delegation_requirements(
    objective: str,
    *,
    model_caller,
    model_alias: str = "local_fast",
    project_root: Path | None = None,
    workspace_scope: tuple[str, ...] = (),
) -> tuple[DelegationRequirement, ...] | None:
    """Ask the model to propose requirements for a free-form objective, then validate deterministically."""
    if model_caller is None:
        return None
    from nexo.llm_json import call_json_model_with_retries

    system = (
        "Descompone el encargo del padre en requisitos comprobables antes de delegar. "
        'Responde SOLO con JSON: {"requirements": [{"id": "R1", "description": "...", '
        '"required_evidence": "review|patch|test|ambiguous", "references": ["ruta.py"]}]}. '
        'Si algun aspecto es ambiguo, usa required_evidence="ambiguous".'
    )
    user = f"Encargo literal:\n{redact_sensitive_text(objective, 4000)}"
    if workspace_scope:
        user += "\n\nWorkspace scope:\n" + ", ".join(workspace_scope[:20])

    def _validate_model_requirements(payload: object) -> None:
        parse_model_requirements(payload, project_root=project_root, workspace_scope=workspace_scope)

    result = call_json_model_with_retries(
        model_caller=model_caller,
        messages=[{"role": "system", "content": system}, {"role": "user", "content": user}],
        model_alias=model_alias,
        task_reason="parent:decompose_requirements",
        max_retries=1,
        validate_payload=_validate_model_requirements,
    )
    if result.payload is None:
        return None
    return parse_model_requirements(result.payload, project_root=project_root, workspace_scope=workspace_scope)


@dataclass(frozen=True)
class SuccessCriterion:
    criterion_id: str
    description: str
    required: bool = True
    passed: bool = False
    evidence: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, object]:
        return asdict(self)


@dataclass(frozen=True)
class MissionVerificationReport:
    objective: str
    success_criteria: tuple[SuccessCriterion, ...]
    passed_criteria: tuple[str, ...]
    failed_criteria: tuple[str, ...]
    evidence: tuple[str, ...]
    confidence: float
    status: str
    recommended_next_action: str

    def to_dict(self) -> dict[str, object]:
        return {
            "objective": redact_sensitive_text(self.objective, 1200),
            "success_criteria": [item.to_dict() for item in self.success_criteria],
            "passed_criteria": list(self.passed_criteria),
            "failed_criteria": list(self.failed_criteria),
            "evidence": [redact_sensitive_text(item, 1000) for item in self.evidence],
            "confidence": self.confidence,
            "status": self.status,
            "recommended_next_action": self.recommended_next_action,
        }

    def persist(self, path: Path) -> Path:
        path.parent.mkdir(parents=True, exist_ok=True)
        atomic_write_text(path, json.dumps(self.to_dict(), ensure_ascii=False, indent=2), retries=3)
        return path


class MissionVerifier:
    def __init__(self, *, tool_evidence_ledger: object | None = None) -> None:
        # Con ledger inyectado, los claims de tool_evidence en artifacts deben
        # confirmarse contra registros reales; sin ledger se conserva el
        # comportamiento historico (artifact-derived, producido por core_turns).
        self._tool_evidence_ledger = tool_evidence_ledger

    @staticmethod
    def delegation_revision(job: AgentJob) -> int:
        return history_for_memory(memory_from_job(job)).revision

    @staticmethod
    def _extract_objective_references(
        job: AgentJob,
        objective: str,
        *,
        project_root: Path | None = None,
    ) -> tuple[str, ...]:
        refs: list[str] = [str(p).replace("\\", "/").strip() for p in job.affected_paths if str(p).strip()]
        root = Path(project_root).resolve() if project_root is not None else None
        for match in _PATH_TOKEN_RE.finditer(objective):
            token = match.group(1).replace("\\", "/").strip()
            if token.startswith("/") or ".." in token.split("/"):
                continue
            if root is not None and root.is_dir():
                candidate = (root / token).resolve()
                if candidate.is_relative_to(root) and candidate.exists():
                    refs.append(token)
            elif token in refs:
                refs.append(token)
        return tuple(dict.fromkeys(refs))[:16]

    def freeze_delegation(
        self,
        job: AgentJob,
        objective: str,
        requirements: tuple[DelegationRequirement, ...] | None = None,
        *,
        model_caller=None,
        model_alias: str = "local_fast",
        decompose_with_model: bool = False,
        project_root: Path | None = None,
    ) -> DelegationContract:
        source = "explicit"
        if requirements is not None:
            clean = parse_requirements([item.to_dict() for item in requirements])
            validate_checkable_references(clean, project_root=project_root, workspace_scope=job.affected_paths)
            requirements = clean
        elif decompose_with_model and model_caller is not None:
            proposed = propose_delegation_requirements(
                objective,
                model_caller=model_caller,
                model_alias=model_alias,
                project_root=project_root,
                workspace_scope=job.affected_paths,
            )
            if proposed is not None:
                requirements = proposed
                source = "model_proposed_validated"
        if requirements is None:
            source = "deterministic"
            refs = self._extract_objective_references(job, objective, project_root=project_root)
            wants_patch = bool(
                re.search(r"\b(?:corrige|arregla|fix|patch|parche|implementa|implement)\b", objective, re.I)
                and not _NO_PATCH_RE.search(objective)
            )
            wants_tests = bool(
                re.search(r"\b(?:test|tests|prueba|pruebas|pytest|unittest)\b", objective, re.I)
                and not _NO_TEST_RE.search(objective)
            )
            if _AMBIGUOUS_OBJECTIVE_RE.search(objective) and not wants_patch and not wants_tests:
                requirements = (DelegationRequirement("R1", objective, "ambiguous", refs),)
            else:
                reqs: list[DelegationRequirement] = [DelegationRequirement("R1", objective, "review", refs)]
                if wants_patch:
                    reqs.append(DelegationRequirement("patch", "Propone el cambio solicitado.", "patch", refs))
                if wants_tests:
                    reqs.append(DelegationRequirement("test", "Acredita las pruebas solicitadas.", "test", refs))
                requirements = tuple(reqs)
        return DelegationContract.freeze(
            job.job_id,
            objective,
            self.delegation_revision(job),
            requirements,
            decomposition_source=source,
            project_root=project_root,
            target_paths=job.affected_paths,
        )

    def _ledger_test_records(self, job: AgentJob) -> tuple[bool, list[object]]:
        ledger = self._tool_evidence_ledger
        if ledger is None:
            return False, []
        recent = getattr(ledger, "recent", None)
        if not callable(recent):
            return True, []
        artifacts = job.artifacts if isinstance(job.artifacts, dict) else {}
        job_id = str(getattr(job, "job_id", "") or "")
        mission_id = str(artifacts.get("mission_id", "") or "")
        scope: dict[str, str] = {"job_id": job_id} if job_id else ({"mission_id": mission_id} if mission_id else {})
        if scope:
            try:
                rows_obj = recent(limit=200, **scope)
            except (OSError, ValueError, TypeError):
                return True, []
            if not isinstance(rows_obj, (list, tuple)):
                return True, []
            return True, list(cast("list[object] | tuple[object, ...]", rows_obj))
        return True, []

    @staticmethod
    def _ledger_confirms_test_record(rec: JsonDict, ledger_rows: list[object]) -> bool:
        target_id = str(rec.get("ledger_evidence_id") or "")
        cmd = str(rec.get("command") or "").strip()
        rec_patch = str(rec.get("patch_digest") or "")
        rec_task = str(rec.get("task_id") or "")
        rec_dlg = str(rec.get("delegation_id") or "")
        rec_base = rec.get("base_revision")
        for entry in ledger_rows:
            if str(getattr(entry, "tool_name", "")) not in _TEST_TOOLS:
                continue
            if not bool(getattr(entry, "ok", False)):
                continue
            outcome = str(getattr(entry, "outcome", "") or "").strip().lower()
            if outcome and outcome != "pass":
                continue
            sanitized_in = getattr(entry, "sanitized_input", None)
            meta = sanitized_in if isinstance(sanitized_in, dict) else {}
            if meta.get("patch_digest") is not None and str(meta.get("patch_digest") or "") != rec_patch:
                continue
            if meta.get("task_id") and rec_task and str(meta.get("task_id")) != rec_task:
                continue
            if meta.get("delegation_id") and rec_dlg and str(meta.get("delegation_id")) != rec_dlg:
                continue
            if meta.get("base_revision") is not None and rec_base is not None and meta.get("base_revision") != rec_base:
                continue
            if target_id:
                if str(getattr(entry, "evidence_id", "")) == target_id:
                    return True
            elif not rec_patch and (not cmd or str(getattr(entry, "command", "")).strip() == cmd):
                return True
        return False

    def _collect_test_candidates(
        self,
        job: AgentJob,
        contract: JsonDict,
        receipt: JsonDict,
        *,
        current_digest: str,
        history: ValidationHistory,
        has_ledger: bool,
        ledger_rows: list[object],
    ) -> list[JsonDict]:
        task_id = str(receipt.get("task_id") or "")
        delegation_id = str(contract.get("delegation_id") or "")
        candidates: list[JsonDict] = []
        candidates.extend(sanitize_test_evidence_list(receipt.get("test_evidence")))
        raw_job_ev = job.artifacts.get("subagent_test_evidence") if isinstance(job.artifacts, dict) else None
        for item in sanitize_test_evidence_list(raw_job_ev):
            item_task = str(item.get("task_id") or "")
            item_dlg = str(item.get("delegation_id") or "")
            if not item_task or item_task != task_id:
                continue
            if delegation_id and item_dlg and item_dlg != delegation_id:
                continue
            if delegation_id and not item_dlg:
                continue
            candidates.append(item)
        if has_ledger:
            for entry in ledger_rows:
                if str(getattr(entry, "tool_name", "")) not in _TEST_TOOLS:
                    continue
                sanitized_in = getattr(entry, "sanitized_input", None)
                meta = sanitized_in if isinstance(sanitized_in, dict) else {}
                source = str(getattr(entry, "source", "") or "")
                role = str(meta.get("executor_role") or ("parent" if source in {"agent_runtime", "parent"} else ""))
                cmd = str(getattr(entry, "command", "") or "").strip()
                out = str(getattr(entry, "output_excerpt", "") or "").strip()
                passed = bool(getattr(entry, "ok", False)) and str(getattr(entry, "outcome", "") or "pass") == "pass"
                if "base_revision" in meta:
                    base_rev = meta.get("base_revision")
                    val_rev = meta.get("validation_revision", base_rev)
                    ev_patch_digest = str(meta.get("patch_digest") or "")
                elif (
                    source in {"agent_runtime", "parent"}
                    and not current_digest
                    and _base_rev_matches(history, contract)
                ):
                    if history.runs and not all(
                        run.passed and run.revision == history.revision for run in history.runs
                    ):
                        continue
                    base_rev = contract["base_revision"]
                    val_rev = history.revision
                    ev_patch_digest = ""
                else:
                    continue
                if type(base_rev) is not int or type(val_rev) is not int:
                    continue
                ev_id = str(getattr(entry, "evidence_id", "") or "")
                if any(
                    c.get("ledger_evidence_id") == ev_id or c.get("evidence_id") == ev_id for c in candidates if ev_id
                ):
                    continue
                candidates.append(
                    {
                        "evidence_id": ev_id,
                        "ledger_evidence_id": ev_id,
                        "executor_role": role,
                        "command": cmd,
                        "output": out,
                        "passed": passed,
                        "base_revision": base_rev,
                        "validation_revision": val_rev,
                        "patch_digest": ev_patch_digest,
                        "content_digest": str(meta.get("content_digest") or ev_patch_digest),
                        "target_paths": [],
                        "files_digest": "",
                        "task_id": task_id,
                        "delegation_id": delegation_id,
                    }
                )
        return candidates

    def _evaluate_test_requirement(
        self,
        job: AgentJob,
        contract: JsonDict,
        receipt: JsonDict,
        *,
        current_digest: str,
        expected_patch: str,
        history: ValidationHistory,
        contract_files_changed: bool,
        project_root: Path | None = None,
    ) -> tuple[bool, list[str], str, list[JsonDict]]:
        if history.incomplete:
            return False, [], "test_evidence_unavailable", []
        has_ledger, ledger_rows = self._ledger_test_records(job)
        candidates = self._collect_test_candidates(
            job,
            contract,
            receipt,
            current_digest=current_digest,
            history=history,
            has_ledger=has_ledger,
            ledger_rows=ledger_rows,
        )
        statuses: list[JsonDict] = []
        failure_reasons: list[str] = []
        valid_refs: list[str] = []
        for rec in candidates:
            reason = ""
            role = str(rec.get("executor_role") or "")
            if role not in AUTHORIZED_TEST_EXECUTORS:
                reason = "unauthorized_test_executor"
            elif not rec.get("command") or not rec.get("output"):
                reason = "test_evidence_incomplete"
            elif rec.get("passed") is not True:
                reason = "test_failed"
            elif has_ledger and not self._ledger_confirms_test_record(rec, ledger_rows):
                reason = "test_evidence_unavailable"
            elif rec.get("patch_digest", "") != current_digest or expected_patch != current_digest:
                reason = "patch_digest_mismatch"
            elif rec.get("fence_valid", True) is not True:
                reason = "stale_test_evidence"
            elif (
                rec.get("base_revision") != contract["base_revision"]
                or rec.get("validation_revision", rec.get("base_revision")) != history.revision
                or contract_files_changed
            ):
                reason = "stale_test_evidence"
            elif project_root is not None and rec.get("target_paths"):
                expected_workspace_digest = str(rec.get("base_files_digest") or "") or (
                    "" if rec.get("patch_digest") else str(rec.get("files_digest") or "")
                )
                if expected_workspace_digest:
                    now_digest = compute_files_digest(project_root, tuple(rec["target_paths"]))
                    if now_digest != expected_workspace_digest:
                        reason = "stale_test_evidence"
            elif any(not run.passed and run.revision == history.revision for run in history.runs):
                reason = "test_failed"

            ev_id = str(rec.get("evidence_id") or "")
            statuses.append(
                {
                    "evidence_id": ev_id,
                    "executor_role": role,
                    "valid": not reason,
                    **({"invalidation_reason": reason} if reason else {}),
                }
            )
            if not reason and ev_id:
                valid_refs.append(f"test_evidence:{ev_id}")
            elif reason:
                failure_reasons.append(reason)
        if valid_refs:
            return True, valid_refs[:4], "", statuses
        if not candidates:
            return False, [], "test_evidence_unavailable", statuses
        for priority in (
            "patch_digest_mismatch",
            "stale_test_evidence",
            "unauthorized_test_executor",
            "test_failed",
            "test_evidence_incomplete",
            "test_evidence_unavailable",
        ):
            if priority in failure_reasons:
                return False, [], priority, statuses
        return False, [], "test_evidence_unavailable", statuses

    def delegation_verdicts(
        self,
        job: AgentJob,
        contract: JsonDict,
        receipt: JsonDict,
        decisions: dict[str, tuple[str, str]],
        *,
        actor: str = "parent",
        project_root: Path | None = None,
    ) -> JsonDict:
        """Resolve the parent's recorded judgments against the immutable child delivery."""
        if decisions and actor != "parent":
            raise PermissionError("Solo el padre autorizado puede registrar veredictos de delegacion.")
        staged = job.artifacts.get("subagent_proposed_patches", [])
        current_patch = (
            next(
                (
                    item.get("patch")
                    for item in staged
                    if isinstance(item, dict) and item.get("task_id") == receipt["task_id"]
                ),
                None,
            )
            if isinstance(staged, list)
            else None
        )
        expected_patch = str(receipt.get("patch_digest") or "")
        history = history_for_memory(memory_from_job(job))
        revision = history.revision
        current_digest = patch_digest(current_patch)
        contract_target_paths = tuple(str(p) for p in (contract.get("target_paths") or ()) if isinstance(p, str))
        contract_files_digest = str(contract.get("target_files_digest") or "")
        contract_files_changed = bool(
            project_root is not None
            and contract_target_paths
            and contract_files_digest
            and compute_files_digest(project_root, contract_target_paths) != contract_files_digest
        )
        patch_changed = current_digest != expected_patch
        revision_stale = revision != contract["base_revision"] or contract_files_changed
        reviews = receipt.get("requirement_verdicts", {})
        if not isinstance(reviews, dict):
            reviews = {}
        assessments: dict[str, JsonDict] = {}
        now = utc_now()
        test_evidence_status: list[JsonDict] = []
        for requirement in contract["requirements"]:
            requirement_id = requirement["id"]
            previous = reviews.get(requirement_id, {})
            if not isinstance(previous, dict):
                previous = {}
            decision, reason = decisions.get(
                requirement_id, (previous.get("decision", "pending"), previous.get("reason", ""))
            )
            evidence_type = requirement["required_evidence"]
            evidence_refs: list[str] = []
            unavailable = ""
            if evidence_type == "test":
                test_ok, test_refs, test_reason, ev_statuses = self._evaluate_test_requirement(
                    job,
                    contract,
                    receipt,
                    current_digest=current_digest,
                    expected_patch=expected_patch,
                    history=history,
                    contract_files_changed=contract_files_changed,
                    project_root=project_root,
                )
                if ev_statuses:
                    test_evidence_status = ev_statuses
            else:
                test_ok, test_refs, test_reason = True, [], ""

            if decision == "accepted":
                if receipt.get("delivery_state") != "delivered":
                    unavailable = "not_delivered"
                elif evidence_type == "ambiguous":
                    unavailable = "ambiguous_requirement"
                elif evidence_type == "test":
                    if test_ok:
                        evidence_refs = test_refs
                    else:
                        unavailable = test_reason or "test_evidence_unavailable"
                elif patch_changed:
                    unavailable = "patch_digest_mismatch"
                elif revision_stale:
                    unavailable = "stale_delivery"
                elif evidence_type == "patch":
                    if current_digest:
                        evidence_refs = [f"staged_patch:{receipt['task_id']}"]
                    else:
                        unavailable = "patch_missing"
                else:
                    evidence_refs = [f"delivery:{receipt['task_id']}"]

            verdict = "pending" if unavailable else decision
            missing_evidence = (
                [unavailable]
                if unavailable
                else ([f"required_evidence:{evidence_type}"] if verdict == "pending" else [])
            )
            decided_at = (
                now
                if verdict in {"accepted", "rejected"}
                and (requirement_id in decisions or not previous.get("decided_at"))
                else (str(previous.get("decided_at") or "") if verdict in {"accepted", "rejected"} else "")
            )
            assessments[requirement_id] = {
                "decision": decision,
                "reason": reason,
                "verdict": verdict,
                "evidence_refs": evidence_refs,
                "missing_evidence": missing_evidence,
                "base_revision": contract["base_revision"],
                "patch_digest": current_digest or expected_patch,
                "decided_by": "parent" if verdict in {"accepted", "rejected"} else "",
                "decided_at": decided_at,
                **({"unavailable": unavailable} if unavailable else {}),
            }
        covered = [key for key, item in assessments.items() if item["verdict"] == "accepted"]
        missing = [key for key in assessments if key not in covered]
        if any(item["verdict"] == "rejected" for item in assessments.values()):
            overall_verdict = "rejected"
        else:
            overall_verdict = "pending" if missing else "accepted"
        accredited = overall_verdict == "accepted"
        all_evidence_refs = list(
            dict.fromkeys(ref for item in assessments.values() for ref in item.get("evidence_refs", []))
        )
        overall_decided_by = "parent" if overall_verdict in {"accepted", "rejected"} else ""
        overall_decided_at = (
            now
            if overall_verdict in {"accepted", "rejected"} and (decisions or not receipt.get("decided_at"))
            else (str(receipt.get("decided_at") or "") if overall_verdict in {"accepted", "rejected"} else "")
        )
        return {
            **receipt,
            "delegation_id": contract["delegation_id"],
            "contract_id": contract["delegation_id"],
            "contract_digest": contract["contract_digest"],
            "base_revision": contract["base_revision"],
            "parent_verdict": overall_verdict,
            "accredited": accredited,
            "requirement_verdicts": assessments,
            "covered_requirement_ids": covered,
            "missing_requirement_ids": missing,
            "evidence_refs": all_evidence_refs,
            "decided_by": overall_decided_by,
            "decided_at": overall_decided_at,
            **({"test_evidence_status": test_evidence_status} if test_evidence_status else {}),
        }

    def read_delegation_receipts(
        self,
        store: JobStore,
        job: AgentJob,
        delegation_id: str | None = None,
        *,
        project_root: Path | None = None,
    ) -> list[JsonDict]:
        records: list[JsonDict] = []
        ids = [delegation_id] if delegation_id else store.list_delegations(job.job_id)
        for item_id in ids:
            record = store.get_delegation(job.job_id, item_id)
            contract = checked_contract(record, job_id=job.job_id, delegation_id=item_id)
            raw_tasks = record.get("tasks")
            tasks = [t for t in raw_tasks if isinstance(t, dict)] if isinstance(raw_tasks, list) else []
            for task in tasks:
                if task.get("status") == "pending" and job.status == JobStatus.CANCELLED.value:
                    task["status"] = "cancelled"
            records.append(
                {
                    "contract": contract,
                    "tasks": [
                        self.delegation_verdicts(job, contract, task, {}, project_root=project_root) for task in tasks
                    ],
                }
            )
        if not records and delegation_id is None:
            raw_results = job.artifacts.get("subagent_results") if isinstance(job.artifacts, dict) else None
            if isinstance(raw_results, list) and raw_results:
                legacy_tasks = [normalize_subagent_receipt(item) for item in raw_results if isinstance(item, dict)]
                if legacy_tasks:
                    records.append({"contract": None, "legacy": True, "tasks": legacy_tasks})
        return records

    def build_report(self, job: AgentJob, working_memory: JobWorkingMemory | None = None) -> MissionVerificationReport:
        memory = working_memory or memory_from_job(job)
        evidence = self._evidence(job, memory)
        criteria = tuple(self._criteria(job, memory, evidence))
        passed = tuple(item.criterion_id for item in criteria if item.passed)
        failed = tuple(item.criterion_id for item in criteria if item.required and not item.passed)
        confidence = round(len(passed) / max(1, len(criteria)), 4)
        if str(job.status) == "awaiting_approval" or self._has_pending_approval(job):
            status = "blocked"
            next_action = "resolver aprobacion pendiente"
            confidence = min(confidence, 0.45)
        elif failed:
            status = "fail" if self._critical_failed(failed) else "partial"
            next_action = self._next_action_for_failed(failed)
        elif job.status in {"blocked", "failed"}:
            status = "blocked"
            next_action = "replanificar o reparar antes de cerrar"
        else:
            status = "pass"
            next_action = "cerrar mision y publicar reporte"
        return MissionVerificationReport(
            objective=job.objective,
            success_criteria=criteria,
            passed_criteria=passed,
            failed_criteria=failed,
            evidence=tuple(redact_sensitive_text(item, 1000) for item in evidence[:20]),
            confidence=confidence,
            status=status,
            recommended_next_action=next_action,
        )

    def _criteria(self, job: AgentJob, memory: JobWorkingMemory, evidence: tuple[str, ...]) -> list[SuccessCriterion]:
        objective = job.objective.lower()
        expected_actions = self._expected_actions(job)
        wants_patch = any(
            marker in objective
            for marker in (
                "corrige",
                "arregla",
                "fix",
                "bug",
                "patch",
                "modifica",
                "actualiza",
                "crea",
                "implementa",
                "implement",
                "feature",
            )
        )
        wants_tests = any(marker in objective for marker in ("test", "tests", "prueba", "valid", "pasando"))
        wants_context = any(
            action
            in {
                "read_file",
                "read_many_files",
                "search_repo",
                "retrieve_context",
                "inspect_inventory",
                "list_dir",
                "list_files",
            }
            for action in expected_actions
        )
        criteria = [
            self._criterion(
                "context_read",
                "Se inspecciono contexto local relevante.",
                self._context_evidence(job, memory),
                required=wants_context,
            ),
            self._criterion(
                "no_pending_approval",
                "No hay aprobaciones pendientes.",
                not self._has_pending_approval(job),
                required=True,
            ),
            self._criterion(
                "no_rollback",
                "No hubo rollback final sin reparacion posterior.",
                not self._rolled_back(job),
                required=True,
            ),
            self._criterion(
                "final_state",
                "El job tiene evidencia de cierre no ambigua.",
                self._has_close_evidence(job, memory),
                required=True,
            ),
        ]
        if wants_patch:
            criteria.append(
                self._criterion(
                    "patch_applied",
                    "Se propuso o aplico patch con evidencia.",
                    self._patch_evidence(job, memory),
                    required=True,
                )
            )
        if wants_tests:
            criteria.append(
                self._criterion(
                    "tests_passed",
                    "Se ejecutaron tests relevantes y pasaron.",
                    self._tests_passed(memory),
                    required=True,
                )
            )
        validation_failed = self._validation_failed(job)
        criteria.append(
            self._criterion(
                "validation_not_failed",
                "La validacion final no quedo failed/BLOCKED.",
                not validation_failed,
                required=True,
            )
        )
        return criteria

    @staticmethod
    def _criterion(criterion_id: str, description: str, passed: bool, *, required: bool) -> SuccessCriterion:
        return SuccessCriterion(
            criterion_id=criterion_id, description=description, required=required, passed=bool(passed)
        )

    @staticmethod
    def _evidence(job: AgentJob, memory: JobWorkingMemory) -> tuple[str, ...]:
        items: list[str] = [f"job_status={job.status}"]
        if job.affected_paths:
            items.append("affected_paths=" + ", ".join(job.affected_paths[:8]))
        artifacts = job.artifacts if isinstance(job.artifacts, dict) else {}
        tool_evidence = artifacts.get("tool_evidence")
        if isinstance(tool_evidence, dict):
            used_tools = tool_evidence.get("used_tools")
            missing_tools = tool_evidence.get("missing_tools")
            if isinstance(used_tools, list) and used_tools:
                items.append("tool_evidence.used=" + ", ".join(str(item) for item in used_tools[:8]))
            if isinstance(missing_tools, list) and missing_tools:
                items.append("tool_evidence.missing=" + ", ".join(str(item) for item in missing_tools[:8]))
        for observation in memory.observations:
            items.append(f"{observation.action_type}/{observation.status}: {observation.summary}")
        for event in job.execution_trace[-10:]:
            items.append(f"event={event.get('event_type', '')}: {event.get('reason', '')}")
        return tuple(items)

    @staticmethod
    def _expected_actions(job: AgentJob) -> tuple[str, ...]:
        artifacts = job.artifacts if isinstance(job.artifacts, dict) else {}
        raw = artifacts.get("expected_actions")
        if not isinstance(raw, list):
            return ()
        return tuple(str(item) for item in raw if str(item).strip())

    def _context_evidence(self, job: AgentJob, memory: JobWorkingMemory) -> bool:
        return MissionVerifier._files_read(memory) or self._tool_evidence_used(
            job,
            {
                "read_file",
                "read_many_files",
                "search_repo",
                "retrieve_context",
                "inspect_inventory",
                "list_dir",
                "list_files",
            },
        )

    @staticmethod
    def _files_read(memory: JobWorkingMemory) -> bool:
        # Solo lecturas EXITOSAS cuentan como evidencia de contexto: una accion
        # de lectura BLOCKED/FAILED no demuestra que el contexto se inspecciono
        # y no debe respaldar el cierre de un objetivo.
        # read_many_files: el planner autonomo lo emite (job_planner) y los jobs
        # autonomos no llevan artifact tool_evidence, asi que debe contar aqui.
        return any(
            item.action_type
            in {
                "read_file",
                "read_many_files",
                "search_repo",
                "retrieve_context",
                "inspect_inventory",
                "list_dir",
                "list_files",
            }
            and item.status.strip().lower() in SUCCESS_STATUSES
            for item in memory.observations
        )

    @staticmethod
    def _tests_passed(memory: JobWorkingMemory) -> bool:
        from nexo.test_evidence_history import current_tests_passed

        return current_tests_passed(memory)

    @staticmethod
    def _patch_evidence(job: AgentJob, memory: JobWorkingMemory) -> bool:
        if job.pending_patch:
            return False
        if any(str(event.get("event_type", "")) == "patch_applied" for event in job.execution_trace):
            return True
        artifacts = job.artifacts if isinstance(job.artifacts, dict) else {}
        actions = artifacts.get("actions")
        if isinstance(actions, list):
            for action in actions:
                if not isinstance(action, dict) or str(action.get("action_type", "")) not in FILE_MUTATION_ACTIONS:
                    continue
                if str(action.get("status", "")).lower() in {"completed", "pass"}:
                    return True
        return any(
            item.action_type in FILE_MUTATION_ACTIONS and item.status.lower() in {"completed", "pass"}
            for item in memory.observations
        )

    def _has_close_evidence(self, job: AgentJob, memory: JobWorkingMemory) -> bool:
        # Un estado terminal/final_result por si solo es circular: no demuestra que
        # una accion operacional ocurrio. Para cerrar un objetivo con texto debe
        # existir evidencia de herramienta, patch/test o una evaluacion ya endurecida.
        if job.status in {"failed", "blocked", "cancelled"}:
            return True
        if job.status == "completed" and self._objective_runtime_evidence(job, memory):
            return True
        artifacts = job.artifacts if isinstance(job.artifacts, dict) else {}
        completion = artifacts.get("completion_evaluation")
        if (
            isinstance(completion, dict)
            and str(completion.get("status", "")).upper() in {"COMPLETE", "COMPLETED"}
            and self._objective_runtime_evidence(job, memory)
        ):
            return True
        if job.final_result and self._objective_runtime_evidence(job, memory):
            return True
        return any(
            item.action_type in {"close_job", "close_mission", "final_report"} and item.status == "PASS"
            for item in memory.observations
        ) and self._objective_runtime_evidence(job, memory)

    def _objective_runtime_evidence(self, job: AgentJob, memory: JobWorkingMemory) -> bool:
        if MissionVerifier._tests_passed(memory):
            return True
        if MissionVerifier._patch_evidence(job, memory):
            return True
        if self._context_evidence(job, memory):
            return True
        return any(
            item.action_type not in {"close_job", "close_mission", "final_report"}
            and item.status.strip().lower() in SUCCESS_STATUSES
            for item in memory.observations
        )

    def _tool_evidence_used(self, job: AgentJob, tool_names: set[str]) -> bool:
        artifacts = job.artifacts if isinstance(job.artifacts, dict) else {}
        summary = artifacts.get("tool_evidence")
        if not isinstance(summary, dict):
            return False
        last_success = summary.get("last_success")
        if not isinstance(last_success, dict):
            return False
        claimed_tool = str(last_success.get("tool_name", ""))
        if claimed_tool not in tool_names:
            return False
        ledger = self._tool_evidence_ledger
        if ledger is None:
            return True
        return self._ledger_confirms_tool(ledger, job, claimed_tool, tool_names)

    @staticmethod
    def _ledger_confirms_tool(ledger: object, job: AgentJob, claimed_tool: str, tool_names: set[str]) -> bool:
        # Anti-impostura: el claim del artifact debe respaldarse con un registro
        # real y exitoso del ledger. Se intenta el scope mas estrecho disponible
        # (job -> mission -> global); sin ningun registro coincidente, el claim
        # se considera fabricado y NO respalda evidencia de contexto.
        recent = getattr(ledger, "recent", None)
        if not callable(recent):
            return False
        artifacts = job.artifacts if isinstance(job.artifacts, dict) else {}
        scopes: list[dict[str, str]] = []
        job_id = str(getattr(job, "job_id", "") or "")
        mission_id = str(artifacts.get("mission_id", "") or "")
        if job_id:
            scopes.append({"job_id": job_id})
        if mission_id:
            scopes.append({"mission_id": mission_id})
        scopes.append({})
        for scope in scopes:
            try:
                records_obj = recent(limit=200, **scope)
            except (OSError, ValueError, TypeError):
                # Fail-closed: un ledger ilegible no puede confirmar el claim.
                return False
            if not isinstance(records_obj, (list, tuple)):
                return False
            records = cast("list[object] | tuple[object, ...]", records_obj)
            for record in records:
                if bool(getattr(record, "ok", False)) and str(getattr(record, "tool_name", "")) in tool_names:
                    return True
            if records:
                # El scope mas estrecho con registros decide; no se escala a un
                # scope mas amplio para evitar que evidencia ajena avale el claim.
                return False
        return False

    @staticmethod
    def _has_pending_approval(job: AgentJob) -> bool:
        artifacts = job.artifacts if isinstance(job.artifacts, dict) else {}
        return bool(job.requires_approval or job.pending_patch or artifacts.get("pending_action"))

    @staticmethod
    def _rolled_back(job: AgentJob) -> bool:
        artifacts = job.artifacts if isinstance(job.artifacts, dict) else {}
        task_state = job.task_state if isinstance(job.task_state, dict) else {}
        if str(task_state.get("status", "")).lower() == "rolled_back":
            return True
        for key in ("rollback", "rolled_back"):
            if artifacts.get(key):
                return True
        return any("rollback" in str(event.get("event_type", "")).lower() for event in job.execution_trace)

    @staticmethod
    def _validation_failed(job: AgentJob) -> bool:
        artifacts = job.artifacts if isinstance(job.artifacts, dict) else {}
        for key in ("validation_report", "post_patch_verification", "completion_evaluation"):
            report = artifacts.get(key)
            if isinstance(report, dict):
                status = str(report.get("status", "")).upper()
                if report.get("passed") is False or status in {"FAIL", "FAILED", "BLOCKED"}:
                    return True
        return False

    @staticmethod
    def _critical_failed(failed: tuple[str, ...]) -> bool:
        return any(
            item in failed
            for item in ("context_read", "no_pending_approval", "no_rollback", "final_state", "validation_not_failed")
        )

    @staticmethod
    def _next_action_for_failed(failed: tuple[str, ...]) -> str:
        if "context_read" in failed:
            return "leer o buscar contexto local real antes de cerrar"
        if "final_state" in failed:
            return "adjuntar evidencia operacional antes de cerrar"
        if "tests_passed" in failed:
            return "ejecutar o reparar tests antes de cerrar"
        if "patch_applied" in failed:
            return "aplicar patch verificable o declarar bloqueo"
        if "no_pending_approval" in failed:
            return "esperar aprobacion explicita"
        return "replanificar con evidencia adicional"
