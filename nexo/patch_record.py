from __future__ import annotations

import hashlib
import json
from collections.abc import Iterable, Mapping
from dataclasses import asdict, dataclass, field, replace
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4

from nexo.filesystem_scope import MutationPathChangedError, open_guarded_parent
from nexo.redaction import redact_sensitive_text
from nexo.storage import JsonlStore, _jsonl_lock_for, atomic_write_json


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def hash_paths(project_root: Path, paths: tuple[str, ...]) -> dict[str, str]:
    """Return a sha256 per path via guarded reads (empty hash if missing)."""
    digests: dict[str, str] = {}
    root = project_root.resolve()
    for rel in paths:
        rel_key = str(rel)
        rel_path = Path(rel_key)
        if rel_path.is_absolute():
            rel_norm = rel_path.relative_to(root).as_posix()
        else:
            rel_norm = rel_key
        try:
            with open_guarded_parent(root, rel_norm, create_parents=False) as guard:
                if guard.leaf_exists():
                    digests[rel] = hashlib.sha256(guard.read_bytes()).hexdigest()
                else:
                    digests[rel] = ""
        except (FileNotFoundError, NotADirectoryError, IsADirectoryError):
            digests[rel] = ""
        except MutationPathChangedError:
            raise
    return digests


def _coerce_str_dict(raw: object) -> dict[str, str]:
    if not isinstance(raw, Mapping):
        return {}
    return {str(key): str(value) for key, value in raw.items()}


def _coerce_str_tuple(raw: object) -> tuple[str, ...]:
    if isinstance(raw, (str, bytes, Mapping)) or not isinstance(raw, Iterable):
        return ()
    return tuple(str(item) for item in raw)


def _coerce_validation_level(raw: object) -> int:
    if isinstance(raw, bool) or raw is None or raw == "":
        return 1
    if isinstance(raw, (int, float, str)):
        return int(raw) or 1
    return 1


@dataclass(frozen=True)
class PatchRecord:
    """Persistent, auditable trace of a single applied patch.

    A PatchRecord is created the moment a patch is applied (with the
    pre-patch hashes captured beforehand) and is updated when verification
    completes or a rollback happens. It never stores file content or secrets.
    """

    patch_id: str
    mission_id: str
    affected_paths: tuple[str, ...]
    pre_patch_hash: dict[str, str]
    post_patch_hash: dict[str, str]
    timestamp: str
    risk_class: str
    applied_by: str
    confirmation_policy: str = ""
    risk_reason: str = ""
    token_hash: str = ""
    risk_profile: str = ""
    patch_digest: str = ""
    action_id: str = ""
    job_id: str = ""
    payload_digest: str = ""
    validation_result: str = "pending"
    validation_level: int = 1
    rollback_available: bool = True
    rollback_status: str = "none"  # none | rolled_back | rollback_failed
    rollback_reason: str = ""
    rollback_timestamp: str = ""
    rollback_report: str = ""
    turn_id: str = ""
    tool_name: str = ""
    rollback_scope: tuple[str, ...] = ()
    restore_head_hash: dict[str, str] = field(default_factory=dict)

    @property
    def expected_current_hash(self) -> dict[str, str]:
        return self.restore_head_hash or self.post_patch_hash

    def drifted_paths(self, current: dict[str, str]) -> tuple[str, ...]:
        expected = self.expected_current_hash
        return tuple(path for path in self.affected_paths if current.get(path) != expected.get(path))

    @classmethod
    def create(
        cls,
        *,
        mission_id: str,
        affected_paths: tuple[str, ...],
        pre_patch_hash: dict[str, str],
        post_patch_hash: dict[str, str],
        risk_class: str,
        applied_by: str = "agent",
        validation_level: int = 1,
        confirmation_policy: str = "",
        risk_reason: str = "",
        token_hash: str = "",
        risk_profile: str = "",
        patch_digest: str = "",
        action_id: str = "",
        job_id: str = "",
        payload_digest: str = "",
        turn_id: str = "",
        tool_name: str = "",
        rollback_scope: tuple[str, ...] = (),
    ) -> PatchRecord:
        return cls(
            patch_id=f"patch_{uuid4().hex[:12]}",
            mission_id=mission_id,
            affected_paths=tuple(affected_paths),
            pre_patch_hash=dict(pre_patch_hash),
            post_patch_hash=dict(post_patch_hash),
            timestamp=_now(),
            risk_class=risk_class,
            applied_by=applied_by,
            confirmation_policy=confirmation_policy,
            risk_reason=redact_sensitive_text(risk_reason, 600),
            token_hash=token_hash,
            risk_profile=risk_profile,
            patch_digest=patch_digest,
            action_id=action_id,
            job_id=job_id,
            payload_digest=payload_digest,
            validation_level=int(validation_level),
            turn_id=turn_id,
            tool_name=tool_name,
            rollback_scope=tuple(rollback_scope),
        )

    def with_validation(self, validation_result: str, *, validation_level: int | None = None) -> PatchRecord:
        return replace(
            self,
            validation_result=validation_result,
            validation_level=int(validation_level) if validation_level is not None else self.validation_level,
        )

    def with_rollback(self, *, status: str, reason: str, report: str = "") -> PatchRecord:
        return replace(
            self,
            rollback_status=status,
            rollback_reason=redact_sensitive_text(reason, 600),
            rollback_report=redact_sensitive_text(report, 2000),
            rollback_timestamp=_now(),
            rollback_available=status != "rolled_back",
        )

    @property
    def changed(self) -> bool:
        """True if any affected path's content actually changed."""
        for path in self.affected_paths:
            if self.pre_patch_hash.get(path, "") != self.post_patch_hash.get(path, ""):
                return True
        return False

    def to_dict(self) -> dict[str, object]:
        data = asdict(self)
        data["affected_paths"] = list(self.affected_paths)
        data["changed"] = self.changed
        data["rollback_scope"] = list(self.rollback_scope)
        return data

    @classmethod
    def from_dict(cls, payload: dict[str, object]) -> PatchRecord:
        raw_scope = payload.get("rollback_scope") or ()
        if not isinstance(raw_scope, (list, tuple)):
            raise ValueError("rollback_scope invalido")
        rollback_scope: list[str] = []
        for path in raw_scope:
            if not isinstance(path, str):
                raise ValueError("rollback_scope contiene una ruta invalida")
            rollback_scope.append(path)
        raw_head = payload.get("restore_head_hash") or {}
        if not isinstance(raw_head, dict):
            raise ValueError("restore_head_hash invalido")
        restore_head_hash: dict[str, str] = {}
        for path, digest in raw_head.items():
            if not isinstance(path, str) or not isinstance(digest, str):
                raise ValueError("restore_head_hash contiene una huella invalida")
            restore_head_hash[path] = digest
        return cls(
            patch_id=str(payload.get("patch_id", "")),
            mission_id=str(payload.get("mission_id", "")),
            affected_paths=_coerce_str_tuple(payload.get("affected_paths")),
            pre_patch_hash=_coerce_str_dict(payload.get("pre_patch_hash")),
            post_patch_hash=_coerce_str_dict(payload.get("post_patch_hash")),
            timestamp=str(payload.get("timestamp", "")),
            risk_class=str(payload.get("risk_class", "")),
            applied_by=str(payload.get("applied_by", "agent")),
            confirmation_policy=str(payload.get("confirmation_policy", "")),
            risk_reason=str(payload.get("risk_reason", "")),
            token_hash=str(payload.get("token_hash", "")),
            risk_profile=str(payload.get("risk_profile", "")),
            patch_digest=str(payload.get("patch_digest", "")),
            action_id=str(payload.get("action_id", "")),
            job_id=str(payload.get("job_id", "")),
            payload_digest=str(payload.get("payload_digest", "")),
            validation_result=str(payload.get("validation_result", "pending")),
            validation_level=_coerce_validation_level(payload.get("validation_level", 1)),
            rollback_available=bool(payload.get("rollback_available", True)),
            rollback_status=str(payload.get("rollback_status", "none")),
            rollback_reason=str(payload.get("rollback_reason", "")),
            rollback_timestamp=str(payload.get("rollback_timestamp", "")),
            rollback_report=str(payload.get("rollback_report", "")),
            turn_id=str(payload.get("turn_id", "")),
            tool_name=str(payload.get("tool_name", "")),
            rollback_scope=tuple(rollback_scope),
            restore_head_hash=restore_head_hash,
        )

    def timeline_summary(self) -> str:
        parts = [
            f"patch={self.patch_id}",
            f"paths={', '.join(self.affected_paths) or 'ninguno'}",
            f"risk={self.risk_class}",
            f"validation={self.validation_result}",
            f"level={self.validation_level}",
        ]
        if self.rollback_status != "none":
            parts.append(f"rollback={self.rollback_status} ({self.rollback_reason or 'sin motivo'})")
        return " | ".join(parts)


class PatchRecordStore:
    """Append-only ledger of patch records under the data dir.

    Two views are kept: a JSONL audit log (immutable history of every state
    transition) and a current-state JSON index keyed by patch_id.
    """

    def __init__(self, data_dir: Path) -> None:
        self.records_dir = data_dir / "patch_records"
        self.records_dir.mkdir(parents=True, exist_ok=True)
        self._log = JsonlStore(self.records_dir / "audit.jsonl")
        self._index_path = self.records_dir / "index.json"
        self._index_lock = _jsonl_lock_for(self._index_path)

    @classmethod
    def for_data_dir(cls, data_dir: Path) -> PatchRecordStore:
        return cls(data_dir)

    def _load_index(self) -> dict[str, dict[str, object]]:
        if not self._index_path.exists():
            return {}
        try:
            payload = json.loads(self._index_path.read_text(encoding="utf-8", errors="replace"))
            return payload if isinstance(payload, dict) else {}
        except (json.JSONDecodeError, ValueError):
            return {}

    def record(self, patch_record: PatchRecord, *, event: str = "applied") -> PatchRecord:
        with self._index_lock:
            index = self._load_index()
            payload = patch_record.to_dict()
            index[patch_record.patch_id] = payload
            atomic_write_json(self._index_path, index)
            self._log.append({"event": event, **payload})
        return patch_record

    def get(self, patch_id: str) -> PatchRecord | None:
        payload = self._load_index().get(patch_id)
        return PatchRecord.from_dict(payload) if isinstance(payload, dict) else None

    def list_for_mission(self, mission_id: str) -> tuple[PatchRecord, ...]:
        records = [
            PatchRecord.from_dict(payload)
            for payload in self._load_index().values()
            if isinstance(payload, dict) and payload.get("mission_id") == mission_id
        ]
        return tuple(sorted(records, key=lambda r: r.timestamp))

    def list_all(self) -> tuple[PatchRecord, ...]:
        records = [
            PatchRecord.from_dict(payload) for payload in self._load_index().values() if isinstance(payload, dict)
        ]
        return tuple(sorted(records, key=lambda r: r.timestamp))

    def audit_log(self, limit: int = 100) -> tuple[dict[str, object], ...]:
        return tuple(self._log.read_all()[-limit:])
