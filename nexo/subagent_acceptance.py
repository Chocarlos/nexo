"""Frozen delegation contracts, test evidence records, and parent/child receipt identities."""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from nexo.jobs import new_job_id, utc_now
from nexo.patch_record import hash_paths
from nexo.redaction import SENSITIVE_PAYLOAD_KEYS, redact_before_persist, redact_known_secrets, redact_sensitive_text

JsonDict = dict[str, Any]
REQUIREMENT_ID = re.compile(r"[A-Za-z][A-Za-z0-9_-]{0,63}\Z")
PERSONAL_PATH_RE = re.compile(r'(?:[A-Za-z]:[\\/]|/(?:home|Users|root)/)[^\r\n"<>]*')
_STRUCTURAL_SURFACE_KEYS = frozenset(
    {
        "delegation_id",
        "contract_id",
        "receipt_id",
        "evidence_id",
        "task_id",
        "job_id",
        "base_revision",
        "validation_revision",
        "patch_digest",
        "files_digest",
        "target_files_digest",
    }
)
EVIDENCE_TYPES = frozenset({"review", "patch", "test", "ambiguous"})
_DECISIONS = frozenset({"accepted", "rejected", "pending"})
AUTHORIZED_TEST_EXECUTORS = frozenset({"test_writer", "debugger", "refactor_agent", "performance_profiler", "parent"})
RESERVED_CHILD_AUTHORITY_FIELDS = frozenset(
    {
        "parent_verdict",
        "accredited",
        "requirement_verdicts",
        "decided_by",
        "decided_at",
        "covered_requirement_ids",
        "missing_requirement_ids",
        "receipt_id",
        "delegation_id",
        "contract_id",
        "contract_digest",
        "test_evidence",
        "_runtime_test_evidence",
    }
)
_PATH_REF_RE = re.compile(r"(?:[/\\]|\.[A-Za-z0-9]{1,8}$)")


def content_digest(payload: object) -> str:
    canonical = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _parse_references(raw: object) -> tuple[str, ...]:
    if raw is None:
        return ()
    if not isinstance(raw, (list, tuple)) or len(raw) > 16:
        raise ValueError("references debe ser una lista de hasta 16 elementos.")
    refs: list[str] = []
    for item in raw:
        if not isinstance(item, str) or not item.strip() or len(item) > 500:
            raise ValueError("Cada referencia debe ser un texto no vacio de hasta 500 caracteres.")
        normalized = item.replace("\\", "/").strip()
        if normalized.startswith("/") or re.match(r"^[A-Za-z]:/", normalized) or ".." in normalized.split("/"):
            raise ValueError(f"Referencia fuera de ambito: {item}")
        refs.append(redact_sensitive_text(normalized, 500))
    return tuple(dict.fromkeys(refs))


def validate_checkable_references(
    requirements: tuple[DelegationRequirement, ...],
    *,
    project_root: Path | None = None,
    workspace_scope: tuple[str, ...] = (),
) -> None:
    """Validate that requirement references are well-scoped and checkable."""
    normalized_scope = tuple(s.replace("\\", "/").strip().rstrip("/") for s in workspace_scope if str(s).strip())
    root = Path(project_root).resolve() if project_root is not None else None
    for req in requirements:
        for ref in req.references:
            norm = ref.replace("\\", "/").strip()
            if norm.startswith("/") or re.match(r"^[A-Za-z]:/", norm) or ".." in norm.split("/"):
                raise ValueError(f"Referencia invalida o con traversal: {ref}")
            if _PATH_REF_RE.search(norm):
                if normalized_scope and not any(
                    norm == scope or norm.startswith(scope + "/") for scope in normalized_scope
                ):
                    raise ValueError(f"Referencia fuera del workspace_scope: {ref}")
                if root is not None and root.is_dir():
                    candidate = (root / norm).resolve()
                    if not candidate.is_relative_to(root) or not candidate.exists():
                        raise ValueError(f"Referencia no comprobable en el proyecto: {ref}")


@dataclass(frozen=True)
class DelegationRequirement:
    requirement_id: str
    description: str
    required_evidence: str
    references: tuple[str, ...] = ()

    @classmethod
    def parse(cls, payload: object) -> DelegationRequirement:
        if not isinstance(payload, dict):
            raise ValueError("Cada requisito debe ser un objeto JSON.")
        allowed = {"id", "description", "required_evidence", "references"}
        required = {"id", "description", "required_evidence"}
        if not required <= set(payload) or not set(payload) <= allowed:
            raise ValueError("Cada requisito necesita id, description y required_evidence.")
        name, description, evidence = (payload[key] for key in ("id", "description", "required_evidence"))
        if not isinstance(name, str) or not REQUIREMENT_ID.fullmatch(name):
            raise ValueError("ID de requisito invalido.")
        if not isinstance(description, str) or not description.strip() or len(description) > 2000:
            raise ValueError("La descripcion del requisito debe tener entre 1 y 2000 caracteres.")
        if not isinstance(evidence, str) or evidence not in EVIDENCE_TYPES:
            raise ValueError("Tipo de evidencia invalido (review, patch, test o ambiguous).")
        refs = _parse_references(payload.get("references"))
        return cls(name, redact_sensitive_text(description, 2000), evidence, refs)

    def to_dict(self) -> JsonDict:
        data: JsonDict = {
            "id": self.requirement_id,
            "description": self.description,
            "required_evidence": self.required_evidence,
        }
        if self.references:
            data["references"] = list(self.references)
        return data


def parse_requirements(payload: object) -> tuple[DelegationRequirement, ...]:
    if not isinstance(payload, list) or not 1 <= len(payload) <= 32:
        raise ValueError("Se requiere una lista de 1 a 32 requisitos.")
    requirements = tuple(DelegationRequirement.parse(item) for item in payload)
    if len({item.requirement_id for item in requirements}) != len(requirements):
        raise ValueError("Los IDs de requisito deben ser unicos.")
    return requirements


def compute_files_digest(project_root: Path | None, paths: tuple[str, ...]) -> str:
    if project_root is None or not paths:
        return ""
    root = Path(project_root).resolve()
    if not root.is_dir():
        return ""
    clean = tuple(dict.fromkeys(str(p).replace("\\", "/").strip() for p in paths if str(p).strip()))
    if not clean:
        return ""
    return content_digest(hash_paths(root, clean))


@dataclass(frozen=True)
class DelegationContract:
    delegation_id: str
    job_id: str
    objective: str
    base_revision: int
    requirements: tuple[DelegationRequirement, ...]
    created_at: str
    decomposition_source: str = "deterministic"
    target_paths: tuple[str, ...] = ()
    target_files_digest: str = ""

    @classmethod
    def freeze(
        cls,
        job_id: str,
        objective: str,
        base_revision: int,
        requirements: tuple[DelegationRequirement, ...],
        *,
        decomposition_source: str = "deterministic",
        project_root: Path | None = None,
        target_paths: tuple[str, ...] = (),
    ) -> DelegationContract:
        if not objective.strip() or len(objective) > 16000:
            raise ValueError("El encargo debe tener entre 1 y 16000 caracteres.")
        if type(base_revision) is not int or base_revision < 0:
            raise ValueError("base_revision invalido.")
        clean_requirements = parse_requirements([item.to_dict() for item in requirements])
        all_paths = tuple(
            dict.fromkeys(
                [
                    *(str(p).replace("\\", "/").strip() for p in target_paths if str(p).strip()),
                    *(ref for item in clean_requirements for ref in item.references if _PATH_REF_RE.search(ref)),
                ]
            )
        )
        files_digest = compute_files_digest(project_root, all_paths)
        return cls(
            new_job_id("dlg"),
            job_id,
            redact_sensitive_text(objective, 16000),
            base_revision,
            clean_requirements,
            utc_now(),
            decomposition_source=decomposition_source,
            target_paths=all_paths,
            target_files_digest=files_digest,
        )

    def to_dict(self) -> JsonDict:
        payload: JsonDict = {
            "delegation_id": self.delegation_id,
            "job_id": self.job_id,
            "objective": self.objective,
            "base_revision": self.base_revision,
            "requirements": [item.to_dict() for item in self.requirements],
            "created_at": self.created_at,
        }
        if self.decomposition_source != "deterministic":
            payload["decomposition_source"] = self.decomposition_source
        if self.target_paths:
            payload["target_paths"] = list(self.target_paths)
            payload["target_files_digest"] = self.target_files_digest
        return {**payload, "contract_digest": content_digest(payload)}


def checked_contract(record: JsonDict, *, job_id: str, delegation_id: str) -> JsonDict:
    raw = record.get("contract")
    if not isinstance(raw, dict) or raw.get("job_id") != job_id or raw.get("delegation_id") != delegation_id:
        raise ValueError("El contrato no pertenece a este trabajo.")
    base_rev = raw.get("base_revision")
    if type(base_rev) is not int or base_rev < 0:
        raise ValueError("El contrato tiene base_revision invalida.")
    digest = raw.get("contract_digest")
    if digest != content_digest({name: value for name, value in raw.items() if name != "contract_digest"}):
        raise ValueError("La huella del contrato no coincide.")
    parse_requirements(raw.get("requirements"))
    return raw


def patch_digest(patch: object) -> str:
    # Use the exact persistable representation. Content removed by the redactor
    # must never lend its hash to a different patch that would be read back.
    return content_digest(redact_before_persist(patch)) if isinstance(patch, dict) and patch else ""


def build_test_evidence_record(
    *,
    executor_role: str,
    command: str,
    output: str,
    passed: bool,
    base_revision: int,
    validation_revision: int,
    tested_patch_digest: str = "",
    target_paths: tuple[str, ...] = (),
    files_digest: str = "",
    base_files_digest: str = "",
    fence_valid: bool = True,
    evidence_id: str = "",
    ledger_evidence_id: str = "",
    task_id: str = "",
    delegation_id: str = "",
) -> JsonDict:
    role = str(executor_role or "").strip()
    if role not in AUTHORIZED_TEST_EXECUTORS:
        raise PermissionError(f"Rol sin autoridad para certificar pruebas: {role or 'desconocido'}.")
    clean_cmd = redact_sensitive_text(str(command or "").strip(), 600)
    clean_out = redact_sensitive_text(str(output or "").strip(), 900)
    if not clean_cmd or not clean_out:
        raise ValueError("La evidencia de pruebas requiere command y output no vacios.")
    if type(base_revision) is not int or base_revision < 0:
        raise ValueError("base_revision invalido para evidencia de pruebas.")
    if type(validation_revision) is not int or validation_revision < 0:
        raise ValueError("validation_revision invalido para evidencia de pruebas.")
    clean_paths = [str(p).replace("\\", "/").strip() for p in target_paths if str(p).strip()]
    digest = str(tested_patch_digest or "")
    return {
        "evidence_id": evidence_id or new_job_id("tevi"),
        "ledger_evidence_id": str(ledger_evidence_id or ""),
        "executor_role": role,
        "command": clean_cmd,
        "output": clean_out,
        "passed": bool(passed),
        "base_revision": base_revision,
        "validation_revision": validation_revision,
        "patch_digest": digest,
        "content_digest": digest or files_digest,
        "target_paths": clean_paths,
        "files_digest": str(files_digest or ""),
        "base_files_digest": str(base_files_digest or ""),
        "fence_valid": bool(fence_valid),
        "task_id": str(task_id or ""),
        "delegation_id": str(delegation_id or ""),
        "recorded_at": utc_now(),
    }


def sanitize_test_evidence_list(raw: object) -> list[JsonDict]:
    if not isinstance(raw, (list, tuple)):
        return []
    cleaned: list[JsonDict] = []
    for item in raw[:32]:
        if not isinstance(item, Mapping):
            continue
        role = str(item.get("executor_role") or "").strip()
        cmd = redact_sensitive_text(str(item.get("command") or "").strip(), 600)
        out = redact_sensitive_text(str(item.get("output") or item.get("output_excerpt") or "").strip(), 900)
        base_rev = item.get("base_revision")
        val_rev = item.get("validation_revision", base_rev)
        if type(base_rev) is not int or base_rev < 0 or type(val_rev) is not int or val_rev < 0:
            continue
        cleaned.append(
            {
                "evidence_id": str(item.get("evidence_id") or new_job_id("tevi")),
                "ledger_evidence_id": str(item.get("ledger_evidence_id") or ""),
                "executor_role": role,
                "command": cmd,
                "output": out,
                "passed": item.get("passed") is True,
                "base_revision": base_rev,
                "validation_revision": val_rev,
                "patch_digest": str(item.get("patch_digest") or ""),
                "content_digest": str(item.get("content_digest") or item.get("patch_digest") or ""),
                "target_paths": [str(p) for p in (item.get("target_paths") or ()) if isinstance(p, str)],
                "files_digest": str(item.get("files_digest") or ""),
                "base_files_digest": str(item.get("base_files_digest") or ""),
                "fence_valid": item.get("fence_valid", True) is True,
                "task_id": str(item.get("task_id") or ""),
                "delegation_id": str(item.get("delegation_id") or ""),
                "recorded_at": str(item.get("recorded_at") or ""),
            }
        )
    return cleaned


def new_receipt(contract: DelegationContract, tasks: tuple[tuple[str, str], ...]) -> JsonDict:
    contract_dict = contract.to_dict()
    contract_digest = str(contract_dict["contract_digest"])
    missing = [item.requirement_id for item in contract.requirements]
    return {
        "contract": contract_dict,
        "tasks": [
            {
                "task_id": task_id,
                "role": role,
                "receipt_id": f"{contract.delegation_id}:{task_id}",
                "delegation_id": contract.delegation_id,
                "contract_id": contract.delegation_id,
                "contract_digest": contract_digest,
                "base_revision": contract.base_revision,
                "status": "pending",
                "delivery_state": "not_delivered",
                "parent_verdict": "pending",
                "accredited": False,
                "requirement_verdicts": {},
                "covered_requirement_ids": [],
                "missing_requirement_ids": list(missing),
                "evidence_refs": [],
                "patch_digest": "",
                "test_evidence": [],
                "decided_by": "",
                "decided_at": "",
            }
            for task_id, role in tasks
        ],
    }


def result_receipt(initial: JsonDict, result: JsonDict) -> JsonDict:
    copied = {
        key: result[key]
        for key in (
            "status",
            "delivery_state",
            "summary",
            "findings",
            "limits",
            "artifact_refs",
            "tools_used",
            "error_code",
        )
        if key in result
    }
    test_ev = sanitize_test_evidence_list(result.get("test_evidence"))
    return {
        **initial,
        **copied,
        "parent_verdict": "pending",
        "accredited": False,
        "decided_by": "",
        "decided_at": "",
        "patch_digest": patch_digest(result.get("proposed_patch")),
        "test_evidence": test_ev,
    }


def normalize_subagent_receipt(item: object) -> JsonDict:
    """Normalize either an I1.3 receipt or a legacy subagent_results record safely."""
    if not isinstance(item, Mapping):
        return {
            "task_id": "",
            "role": "",
            "status": "unknown",
            "delivery_state": "not_delivered",
            "parent_verdict": "legacy_unaccredited",
            "accredited": False,
            "legacy": True,
            "summary": "",
            "findings": [],
            "artifact_refs": [],
            "covered_requirement_ids": [],
            "missing_requirement_ids": [],
            "evidence_refs": [],
        }
    status = str(item.get("status") or "unknown")
    delegation_id = str(item.get("delegation_id") or item.get("contract_id") or "")
    has_contract_fields = bool(
        delegation_id or "delivery_state" in item or "parent_verdict" in item or "receipt_id" in item
    )
    if not has_contract_fields:
        delivery_state = "delivered" if status == "completed" else "not_delivered"
        return {
            "task_id": redact_sensitive_text(str(item.get("task_id") or ""), 128),
            "role": redact_sensitive_text(str(item.get("role") or ""), 80),
            "status": status,
            "delivery_state": delivery_state,
            "parent_verdict": "legacy_unaccredited",
            "accredited": False,
            "legacy": True,
            "summary": redact_sensitive_text(str(item.get("summary") or ""), 600),
            "findings": [redact_sensitive_text(str(f), 500) for f in (item.get("findings") or [])[:32]],
            "artifact_refs": [redact_sensitive_text(str(a), 500) for a in (item.get("artifact_refs") or [])[:32]],
            "covered_requirement_ids": [],
            "missing_requirement_ids": [],
            "evidence_refs": [],
        }
    raw_verdict = str(item.get("parent_verdict") or "pending")
    if raw_verdict not in {"pending", "accepted", "rejected", "legacy_unaccredited"}:
        raw_verdict = "pending"
    decided_by = str(item.get("decided_by") or "")
    missing = [str(x) for x in (item.get("missing_requirement_ids") or []) if isinstance(x, str)]
    accredited = bool(
        item.get("accredited") is True
        and raw_verdict == "accepted"
        and delegation_id
        and decided_by == "parent"
        and not missing
    )
    if raw_verdict == "accepted" and not accredited:
        raw_verdict = "pending"
    delivery_state = str(item.get("delivery_state") or ("delivered" if status == "completed" else "not_delivered"))
    return {
        "task_id": redact_sensitive_text(str(item.get("task_id") or ""), 128),
        "role": redact_sensitive_text(str(item.get("role") or ""), 80),
        "receipt_id": str(item.get("receipt_id") or ""),
        "delegation_id": delegation_id,
        "contract_id": delegation_id,
        "contract_digest": str(item.get("contract_digest") or ""),
        "status": status,
        "delivery_state": delivery_state,
        "parent_verdict": raw_verdict,
        "accredited": accredited,
        "legacy": False,
        "summary": redact_sensitive_text(str(item.get("summary") or ""), 600),
        "findings": [redact_sensitive_text(str(f), 500) for f in (item.get("findings") or [])[:32]],
        "artifact_refs": [redact_sensitive_text(str(a), 500) for a in (item.get("artifact_refs") or [])[:32]],
        "limits": [redact_sensitive_text(str(lim), 500) for lim in (item.get("limits") or [])[:32]],
        "covered_requirement_ids": [str(x) for x in (item.get("covered_requirement_ids") or []) if isinstance(x, str)],
        "missing_requirement_ids": missing,
        "evidence_refs": [redact_sensitive_text(str(e), 300) for e in (item.get("evidence_refs") or [])[:64]],
        "base_revision": item.get("base_revision"),
        "patch_digest": str(item.get("patch_digest") or ""),
        "decided_by": decided_by,
        "decided_at": str(item.get("decided_at") or ""),
        **({"error_code": str(item["error_code"])} if item.get("error_code") else {}),
    }


def merge_projection(artifacts: JsonDict, delta: JsonDict) -> JsonDict:
    updates: JsonDict = {}
    for key in ("subagent_results", "subagent_proposed_patches"):
        rows = delta.get(key)
        if not isinstance(rows, list) or not rows:
            continue
        task_ids = {row["task_id"] for row in rows if isinstance(row, dict) and "task_id" in row}
        previous = artifacts.get(key)
        retained = (
            [row for row in previous if isinstance(row, dict) and row.get("task_id") not in task_ids]
            if isinstance(previous, list)
            else []
        )
        # Current bridge clients display the first page only.
        updates[key] = [*rows, *retained]
    contracts = delta.get("subagent_contracts")
    if isinstance(contracts, dict) and contracts:
        existing_contracts = artifacts.get("subagent_contracts")
        merged_contracts = dict(existing_contracts) if isinstance(existing_contracts, dict) else {}
        merged_contracts.update(contracts)
        updates["subagent_contracts"] = merged_contracts
    test_ev = delta.get("subagent_test_evidence")
    if isinstance(test_ev, list) and test_ev:
        existing_ev = artifacts.get("subagent_test_evidence")
        ev_ids = {item.get("evidence_id") for item in test_ev if isinstance(item, dict) and item.get("evidence_id")}
        retained_ev = (
            [item for item in existing_ev if isinstance(item, dict) and item.get("evidence_id") not in ev_ids]
            if isinstance(existing_ev, list)
            else []
        )
        updates["subagent_test_evidence"] = [*test_ev, *retained_ev]
    return updates


def decision_payload(payload: object, requirement_ids: set[str]) -> dict[str, tuple[str, str]]:
    if not isinstance(payload, dict) or not payload or not payload.keys() <= requirement_ids:
        raise ValueError("La decision debe referirse a IDs del contrato congelado.")
    decisions: dict[str, tuple[str, str]] = {}
    for requirement_id, value in payload.items():
        if not isinstance(value, dict) or set(value) != {"verdict", "reason"}:
            raise ValueError("Cada decision necesita verdict y reason.")
        verdict, reason = value["verdict"], value["reason"]
        if not isinstance(verdict, str) or verdict not in _DECISIONS:
            raise ValueError("Veredicto invalido (accepted, rejected o pending).")
        if not isinstance(reason, str) or not reason.strip() or len(reason) > 1000:
            raise ValueError("El motivo debe tener entre 1 y 1000 caracteres.")
        decisions[requirement_id] = (verdict, redact_sensitive_text(reason, 1000))
    return decisions


def redact_surface_text(value: object, limit: int | None = None) -> str:
    """Redact secrets and personal filesystem paths for C3-safe CLI/report display."""
    text = redact_sensitive_text(str(value or ""))
    masked = PERSONAL_PATH_RE.sub("[ruta local]", text)
    return masked[:limit] if limit is not None else masked


def redact_surface_value(value: object, *, field: str = "", limit: int | None = None) -> Any:
    """Recursively redact secrets and personal paths while keeping structural hashes/IDs intact."""
    if isinstance(value, Mapping):
        out: dict[str, Any] = {}
        for key, item in value.items():
            key_text = str(key)
            if key_text.lower() in SENSITIVE_PAYLOAD_KEYS:
                out[key_text] = "[REDACTED]"
            else:
                out[key_text] = redact_surface_value(item, field=key_text, limit=limit)
        return out
    if isinstance(value, (list, tuple)):
        return [redact_surface_value(item, field=field, limit=limit) for item in value]
    if isinstance(value, str):
        text = (
            redact_known_secrets(value)
            if field.strip().lower() in _STRUCTURAL_SURFACE_KEYS
            or (field == "proposal_digest" and re.fullmatch(r"[0-9a-f]{64}", value))
            else redact_sensitive_text(value)
        )
        masked = PERSONAL_PATH_RE.sub("[ruta local]", text)
        return masked[:limit] if limit is not None else masked
    return value
