from __future__ import annotations

import json
from dataclasses import dataclass, field, replace
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from uuid import uuid4

from nexo.redaction import redact_payload_tree, redact_sensitive_text
from nexo.storage import atomic_write_json
from nexo.workspace_locks import (
    READ,
    WRITE,
    LockAcquireResult,
    WorkspaceLock,
    WorkspaceLockManager,
    _modes_conflict,
    _targets_overlap,
)

CONFLICT_STATES = {
    "pending",
    "waiting",
    "plan_without_write",
    "cancelled",
    "merge_planned",
    "resolved",
    "expired",
    "owner_released",
    "failed",
}
CONFLICT_STRATEGIES = {
    "wait",
    "plan_without_write",
    "cancel_blocked",
    "merge_plan",
    "retry_after_release",
    "manual_required",
}
_ACTIVE_LOCK_STATES = {"locked_read", "locked_write", "conflict_pending"}
_RESOLVED_AT_STATES = {"plan_without_write", "cancelled", "merge_planned", "resolved", "failed"}
JsonDict = dict[str, Any]


class ConflictStateError(RuntimeError):
    """Raised when the conflict ledger cannot be trusted for scheduling decisions."""


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def _clean_mode(value: object) -> str:
    return READ if str(value or "").strip().lower() == READ else WRITE


def _clean_state(value: object) -> str:
    state = str(value or "pending").strip().lower()
    return state if state in CONFLICT_STATES else "pending"


def _clean_strategy(value: object) -> str:
    strategy = str(value or "").strip().lower()
    return strategy if strategy in CONFLICT_STRATEGIES else ""


def _safe_text(value: object, *, max_chars: int = 600) -> str:
    return redact_sensitive_text(value, max_chars)


def _stable_conflict_type(requested_mode: str, conflicts: tuple[WorkspaceLock, ...]) -> str:
    existing_modes = {lock.mode for lock in conflicts}
    if requested_mode == WRITE and WRITE in existing_modes:
        return "write_write"
    if requested_mode == READ and WRITE in existing_modes:
        return "read_write"
    if requested_mode == WRITE and READ in existing_modes:
        return "write_read"
    return "workspace_lock"


def _event_payload(
    *,
    event_type: str,
    state: str,
    strategy: str,
    reason: str,
    metadata: JsonDict | None = None,
) -> JsonDict:
    return {
        "event_type": event_type,
        "at": _now(),
        "state": state,
        "strategy": strategy,
        "reason": _safe_text(reason, max_chars=500),
        "metadata": _redact_payload(metadata or {}),
    }


def _redact_payload(value: object) -> object:
    # NX-11: wrapper del traversal canonico; las claves censuradas viven en
    # redaction.SENSITIVE_PAYLOAD_KEYS (una fuente de verdad para todos los sinks).
    return redact_payload_tree(value, max_list_items=50, max_chars=600)


@dataclass(frozen=True)
class MergePlan:
    conflict_id: str
    blocked_job_id: str
    conflicting_job_ids: tuple[str, ...]
    affected_targets: tuple[str, ...]
    current_owner_locks: tuple[JsonDict, ...]
    blocked_intent: str
    recommended_steps: tuple[str, ...]
    required_approvals: tuple[str, ...]
    risk_class: str
    can_auto_apply: bool = False
    reason: str = ""

    def to_dict(self) -> JsonDict:
        return {
            "conflict_id": self.conflict_id,
            "blocked_job_id": self.blocked_job_id,
            "conflicting_job_ids": list(self.conflicting_job_ids),
            "affected_targets": list(self.affected_targets),
            "current_owner_locks": [dict(item) for item in self.current_owner_locks],
            "blocked_intent": self.blocked_intent,
            "recommended_steps": list(self.recommended_steps),
            "required_approvals": list(self.required_approvals),
            "risk_class": self.risk_class,
            "can_auto_apply": self.can_auto_apply,
            "reason": self.reason,
        }

    @classmethod
    def from_dict(cls, payload: JsonDict) -> MergePlan:
        return cls(
            conflict_id=str(payload.get("conflict_id", "")),
            blocked_job_id=str(payload.get("blocked_job_id", "")),
            conflicting_job_ids=tuple(
                str(item) for item in payload.get("conflicting_job_ids", []) or () if str(item).strip()
            ),
            affected_targets=tuple(
                str(item) for item in payload.get("affected_targets", []) or () if str(item).strip()
            ),
            current_owner_locks=tuple(
                dict(item) for item in payload.get("current_owner_locks", []) or () if isinstance(item, dict)
            ),
            blocked_intent=_safe_text(payload.get("blocked_intent", ""), max_chars=400),
            recommended_steps=tuple(
                _safe_text(item, max_chars=300)
                for item in payload.get("recommended_steps", []) or ()
                if str(item).strip()
            ),
            required_approvals=tuple(
                _safe_text(item, max_chars=160)
                for item in payload.get("required_approvals", []) or ()
                if str(item).strip()
            ),
            risk_class=_safe_text(payload.get("risk_class", ""), max_chars=80),
            can_auto_apply=bool(payload.get("can_auto_apply", False)),
            reason=_safe_text(payload.get("reason", ""), max_chars=600),
        )


@dataclass(frozen=True)
class WorkspaceConflict:
    conflict_id: str
    blocked_job_id: str
    conflicting_job_ids: tuple[str, ...]
    affected_targets: tuple[str, ...]
    conflict_type: str
    requested_mode: str
    existing_mode: str
    risk_class: str = ""
    action_type: str = ""
    state: str = "pending"
    strategy: str = ""
    created_at: str = field(default_factory=_now)
    updated_at: str = field(default_factory=_now)
    resolved_at: str = ""
    decision_source: str = ""
    resolution_reason: str = ""
    merge_plan: MergePlan | None = None
    events: tuple[JsonDict, ...] = ()
    conflicting_locks: tuple[JsonDict, ...] = ()

    def __post_init__(self) -> None:
        object.__setattr__(self, "requested_mode", _clean_mode(self.requested_mode))
        object.__setattr__(self, "existing_mode", _clean_mode(self.existing_mode))
        object.__setattr__(self, "state", _clean_state(self.state))
        object.__setattr__(self, "strategy", _clean_strategy(self.strategy))
        object.__setattr__(self, "risk_class", _safe_text(self.risk_class, max_chars=80))
        object.__setattr__(self, "action_type", _safe_text(self.action_type, max_chars=120))
        object.__setattr__(self, "decision_source", _safe_text(self.decision_source, max_chars=120))
        object.__setattr__(self, "resolution_reason", _safe_text(self.resolution_reason, max_chars=600))

    @property
    def is_terminal(self) -> bool:
        return self.state in {"cancelled", "resolved", "expired", "failed"}

    def to_dict(self) -> JsonDict:
        return {
            "conflict_id": self.conflict_id,
            "blocked_job_id": self.blocked_job_id,
            "conflicting_job_ids": list(self.conflicting_job_ids),
            "affected_targets": list(self.affected_targets),
            "conflict_type": self.conflict_type,
            "requested_mode": self.requested_mode,
            "existing_mode": self.existing_mode,
            "risk_class": self.risk_class,
            "action_type": self.action_type,
            "state": self.state,
            "strategy": self.strategy,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
            "resolved_at": self.resolved_at,
            "decision_source": self.decision_source,
            "resolution_reason": self.resolution_reason,
            "merge_plan": self.merge_plan.to_dict() if self.merge_plan else None,
            "events": [dict(item) for item in self.events],
            "conflicting_locks": [dict(item) for item in self.conflicting_locks],
        }

    @classmethod
    def from_dict(cls, payload: JsonDict) -> WorkspaceConflict:
        merge_plan_payload = payload.get("merge_plan")
        merge_plan = MergePlan.from_dict(merge_plan_payload) if isinstance(merge_plan_payload, dict) else None
        return cls(
            conflict_id=str(payload.get("conflict_id", "")),
            blocked_job_id=str(payload.get("blocked_job_id", "")),
            conflicting_job_ids=tuple(
                str(item) for item in payload.get("conflicting_job_ids", []) or () if str(item).strip()
            ),
            affected_targets=tuple(
                str(item) for item in payload.get("affected_targets", []) or () if str(item).strip()
            ),
            conflict_type=_safe_text(payload.get("conflict_type", "workspace_lock"), max_chars=80),
            requested_mode=payload.get("requested_mode", WRITE),
            existing_mode=payload.get("existing_mode", WRITE),
            risk_class=payload.get("risk_class", ""),
            action_type=payload.get("action_type", ""),
            state=payload.get("state", "pending"),
            strategy=payload.get("strategy", ""),
            created_at=str(payload.get("created_at", "")) or _now(),
            updated_at=str(payload.get("updated_at", "")) or _now(),
            resolved_at=str(payload.get("resolved_at", "")),
            decision_source=payload.get("decision_source", ""),
            resolution_reason=payload.get("resolution_reason", ""),
            merge_plan=merge_plan,
            events=tuple(dict(item) for item in payload.get("events", []) or () if isinstance(item, dict)),
            conflicting_locks=tuple(
                dict(item) for item in payload.get("conflicting_locks", []) or () if isinstance(item, dict)
            ),
        )


class ConflictResolutionManager:
    def __init__(
        self,
        conflict_file: Path,
        *,
        workspace_locks: WorkspaceLockManager | None = None,
    ) -> None:
        self.conflict_file = conflict_file
        self.workspace_locks = workspace_locks
        self.conflict_file.parent.mkdir(parents=True, exist_ok=True)

    @classmethod
    def for_data_dir(
        cls,
        data_dir: Path,
        *,
        workspace_locks: WorkspaceLockManager | None = None,
    ) -> ConflictResolutionManager:
        return cls(data_dir / "workspace_conflicts.json", workspace_locks=workspace_locks)

    def register_conflict(
        self,
        *,
        job_id: str,
        targets: tuple[str, ...],
        requested_mode: str,
        action_type: str,
        risk_class: str,
        lock_result: LockAcquireResult,
    ) -> WorkspaceConflict:
        if lock_result.ok or not lock_result.conflicts:
            raise ValueError("lock_result no contiene conflicto")
        conflicts = tuple(lock_result.conflicts)
        current = list(self.list_conflicts())
        owners = tuple(dict.fromkeys(lock.owner_job_id for lock in conflicts if lock.owner_job_id != job_id))
        requested_mode = _clean_mode(requested_mode)
        existing_mode = WRITE if any(lock.mode == WRITE for lock in conflicts) else READ
        existing = self._find_existing(current, job_id=job_id, targets=targets, owners=owners)
        snapshot = tuple(self._lock_to_payload(lock) for lock in conflicts)
        if existing is not None:
            refreshed = replace(
                existing,
                updated_at=_now(),
                requested_mode=requested_mode,
                existing_mode=existing_mode,
                risk_class=risk_class,
                action_type=action_type,
                conflicting_job_ids=owners,
                affected_targets=tuple(targets),
                conflicting_locks=snapshot,
            )
            self._replace_and_save(current, refreshed)
            return refreshed
        created = WorkspaceConflict(
            conflict_id=f"conflict_{uuid4().hex[:12]}",
            blocked_job_id=job_id,
            conflicting_job_ids=owners,
            affected_targets=tuple(targets),
            conflict_type=_stable_conflict_type(requested_mode, conflicts),
            requested_mode=requested_mode,
            existing_mode=existing_mode,
            risk_class=risk_class,
            action_type=action_type,
            state="pending",
            events=(
                _event_payload(
                    event_type="workspace_conflict_created",
                    state="pending",
                    strategy="",
                    reason="workspace lock conflict detected",
                    metadata={
                        "blocked_job_id": job_id,
                        "conflicting_job_ids": list(owners),
                        "affected_targets": list(targets),
                    },
                ),
            ),
            conflicting_locks=snapshot,
        )
        current.append(created)
        self._save(current)
        return created

    def list_conflicts(
        self,
        *,
        job_id: str | None = None,
        state: str | None = None,
    ) -> tuple[WorkspaceConflict, ...]:
        conflicts = tuple(self._read_raw())
        if job_id:
            conflicts = tuple(item for item in conflicts if item.blocked_job_id == job_id)
        if state:
            wanted = _clean_state(state)
            conflicts = tuple(item for item in conflicts if item.state == wanted)
        return conflicts

    def get_conflict(self, conflict_id: str) -> WorkspaceConflict:
        for item in self._read_raw():
            if item.conflict_id == conflict_id:
                return item
        raise FileNotFoundError(f"No existe el conflicto: {conflict_id}")

    def resolve(
        self,
        conflict_id: str,
        *,
        strategy: str,
        reason: str = "",
        decision_source: str = "runtime",
    ) -> WorkspaceConflict:
        strategy = _clean_strategy(strategy)
        if not strategy:
            raise ValueError("strategy invalida")
        current = list(self._read_raw())
        conflict = next((item for item in current if item.conflict_id == conflict_id), None)
        if conflict is None:
            raise FileNotFoundError(f"No existe el conflicto: {conflict_id}")
        merge_plan = conflict.merge_plan
        if strategy == "merge_plan":
            merge_plan = self.build_merge_plan(conflict)
        state = {
            "wait": "waiting",
            "plan_without_write": "plan_without_write",
            "cancel_blocked": "cancelled",
            "merge_plan": "merge_planned",
            "retry_after_release": "resolved",
            "manual_required": "pending",
        }[strategy]
        updated = replace(
            conflict,
            strategy=strategy,
            state=state,
            updated_at=_now(),
            resolved_at=_now() if state in _RESOLVED_AT_STATES else "",
            decision_source=decision_source,
            resolution_reason=reason,
            merge_plan=merge_plan,
            events=conflict.events
            + (
                _event_payload(
                    event_type={
                        "wait": "workspace_conflict_waiting",
                        "plan_without_write": "workspace_conflict_resolved",
                        "cancel_blocked": "workspace_conflict_cancelled",
                        "merge_plan": "workspace_conflict_merge_planned",
                        "retry_after_release": "workspace_conflict_resolved",
                        "manual_required": "workspace_conflict_created",
                    }[strategy],
                    state=state,
                    strategy=strategy,
                    reason=reason or strategy,
                ),
            ),
        )
        self._replace_and_save(current, updated)
        return updated

    def build_merge_plan(self, conflict: WorkspaceConflict) -> MergePlan:
        locks = self._current_conflicting_locks(conflict)
        required_approvals = ["operator_approval"]
        if str(conflict.risk_class or "").upper() in {
            "FILE_WRITE",
            "FILE_DELETE",
            "SHELL_UNSAFE",
            "SENSITIVE",
        }:
            required_approvals.append("valid_write_lock")
        return MergePlan(
            conflict_id=conflict.conflict_id,
            blocked_job_id=conflict.blocked_job_id,
            conflicting_job_ids=conflict.conflicting_job_ids,
            affected_targets=conflict.affected_targets,
            current_owner_locks=locks or conflict.conflicting_locks,
            blocked_intent=f"{conflict.action_type or 'mission'} wants {conflict.requested_mode} access",
            recommended_steps=(
                "Esperar o cancelar los owners que mantienen el lock actual.",
                "Revisar diferencias potenciales entre objetivos y artefactos de ambas misiones.",
                "Adquirir un write lock valido antes de cualquier escritura real.",
                "Aplicar reconciliacion manual o aprobada; no auto-aplicar cambios.",
            ),
            required_approvals=tuple(dict.fromkeys(required_approvals)),
            risk_class=conflict.risk_class,
            can_auto_apply=False,
            reason="Merge plan preparado sin escritura automatica por seguridad.",
        )

    def mark_owner_released(self, owner_job_id: str) -> tuple[WorkspaceConflict, ...]:
        updated_conflicts: list[WorkspaceConflict] = []
        current = list(self._read_raw())
        touched = False
        for index, conflict in enumerate(current):
            if owner_job_id not in conflict.conflicting_job_ids or conflict.state not in {"pending", "waiting"}:
                continue
            active = self._current_conflicting_locks(conflict)
            if active:
                continue
            touched = True
            updated = replace(
                conflict,
                state="owner_released",
                updated_at=_now(),
                conflicting_job_ids=(),
                conflicting_locks=(),
                events=conflict.events
                + (
                    _event_payload(
                        event_type="workspace_conflict_owner_released",
                        state="owner_released",
                        strategy=conflict.strategy,
                        reason=f"owner {owner_job_id} released workspace locks",
                    ),
                ),
            )
            current[index] = updated
            updated_conflicts.append(updated)
        if touched:
            self._save(current)
        return tuple(updated_conflicts)

    def _read_raw(self) -> list[WorkspaceConflict]:
        if not self.conflict_file.exists():
            return []
        try:
            payload = json.loads(self.conflict_file.read_text(encoding="utf-8", errors="replace"))
        except json.JSONDecodeError as exc:
            raise ConflictStateError(
                "workspace_conflicts.json corrupto; no se puede decidir scheduling/conflictos con seguridad."
            ) from exc
        raw_conflicts = payload.get("conflicts", []) if isinstance(payload, dict) else []
        if not isinstance(raw_conflicts, list):
            raise ConflictStateError("workspace_conflicts.json no contiene una lista de conflictos valida.")
        return [
            WorkspaceConflict.from_dict(item)
            for item in raw_conflicts
            if isinstance(item, dict)
            and str(item.get("conflict_id", "")).strip()
            and str(item.get("blocked_job_id", "")).strip()
        ]

    def _save(self, conflicts: list[WorkspaceConflict]) -> None:
        atomic_write_json(
            self.conflict_file,
            {
                "version": 1,
                "updated_at": _now(),
                "conflicts": [item.to_dict() for item in conflicts],
            },
        )

    def _replace_and_save(self, current: list[WorkspaceConflict], updated: WorkspaceConflict) -> None:
        for index, item in enumerate(current):
            if item.conflict_id == updated.conflict_id:
                current[index] = updated
                self._save(current)
                return
        current.append(updated)
        self._save(current)

    @staticmethod
    def _find_existing(
        conflicts: list[WorkspaceConflict],
        *,
        job_id: str,
        targets: tuple[str, ...],
        owners: tuple[str, ...],
    ) -> WorkspaceConflict | None:
        wanted_targets = tuple(targets)
        for item in conflicts:
            if item.blocked_job_id != job_id or item.is_terminal:
                continue
            if item.affected_targets == wanted_targets and item.conflicting_job_ids == owners:
                return item
        return None

    @staticmethod
    def _lock_to_payload(lock: WorkspaceLock) -> JsonDict:
        payload = _redact_payload(lock.to_dict())
        return payload if isinstance(payload, dict) else {}

    def _current_conflicting_locks(self, conflict: WorkspaceConflict) -> tuple[JsonDict, ...]:
        if self.workspace_locks is None:
            return conflict.conflicting_locks
        live: list[JsonDict] = []
        for lock in self.workspace_locks.list_locks():
            if lock.owner_job_id == conflict.blocked_job_id:
                continue
            if lock.state not in _ACTIVE_LOCK_STATES:
                continue
            if not _targets_overlap(lock.target, conflict.affected_targets):
                continue
            if not _modes_conflict(lock.mode, conflict.requested_mode):
                continue
            live.append(self._lock_to_payload(lock))
        return tuple(live)
