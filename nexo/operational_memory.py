from __future__ import annotations

import json
import threading
from _thread import RLock
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from hashlib import sha256
from pathlib import Path

from nexo.jobs import AgentJob
from nexo.redaction import redact_sensitive_text
from nexo.storage import atomic_write_text

_MEMORY_LOCKS: dict[str, RLock] = {}
_MEMORY_LOCKS_GUARD = threading.Lock()


def _memory_lock(path: Path) -> RLock:
    with _MEMORY_LOCKS_GUARD:
        return _MEMORY_LOCKS.setdefault(str(path.resolve()), RLock())


def _pattern_id(kind: str, pattern: FailurePattern | RepairPattern) -> str:
    raw = json.dumps([kind, pattern.to_dict()], sort_keys=True, separators=(",", ":"))
    return sha256(raw.encode("utf-8")).hexdigest()


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


@dataclass(frozen=True)
class FailurePattern:
    module_path: str
    error_signature: str
    frequency: int = 1
    last_seen: str = field(default_factory=_now)
    successful_fix_summary: str = ""
    failed_fix_count: int = 0
    source: str = "runtime"
    confidence: float = 0.35
    observed_count: int = 1
    expires_after_days: int = 90
    evidence_pointers: tuple[str, ...] = ()
    status: str = "active"

    @property
    def stable(self) -> bool:
        return (
            self.status == "active" and (self.frequency >= 2 or self.failed_fix_count >= 2) and self.confidence >= 0.45
        )

    def to_dict(self) -> dict[str, object]:
        return {
            "module_path": self.module_path,
            "error_signature": self.error_signature,
            "frequency": self.frequency,
            "last_seen": self.last_seen,
            "successful_fix_summary": self.successful_fix_summary,
            "failed_fix_count": self.failed_fix_count,
            "source": self.source,
            "confidence": self.confidence,
            "observed_count": self.observed_count,
            "expires_after_days": self.expires_after_days,
            "evidence_pointers": list(self.evidence_pointers),
            "status": self.status,
        }

    @classmethod
    def from_dict(cls, payload: dict[str, object]) -> FailurePattern:
        return cls(
            module_path=str(payload.get("module_path", "")),
            error_signature=str(payload.get("error_signature", "")),
            frequency=_safe_int(payload.get("frequency", 1), default=1, minimum=1),
            last_seen=str(payload.get("last_seen", "")) or _now(),
            successful_fix_summary=str(payload.get("successful_fix_summary", "")),
            failed_fix_count=_safe_int(payload.get("failed_fix_count", 0), default=0, minimum=0),
            source=str(payload.get("source", "runtime") or "runtime"),
            confidence=_clamp_float(payload.get("confidence", 0.35)),
            observed_count=_safe_int(payload.get("observed_count", payload.get("frequency", 1)), default=1, minimum=1),
            expires_after_days=_safe_int(payload.get("expires_after_days", 90), default=90, minimum=1),
            evidence_pointers=tuple(str(item) for item in payload.get("evidence_pointers", []) or ()),
            status=str(payload.get("status", "active") or "active"),
        )


@dataclass(frozen=True)
class RepairPattern:
    module_path: str
    change_type: str
    tests_passed: bool
    attempts: int = 1
    confidence: float = 0.0
    source: str = "runtime"
    observed_count: int = 1
    last_seen: str = field(default_factory=_now)
    expires_after_days: int = 90
    evidence_pointers: tuple[str, ...] = ()
    status: str = "active"

    def to_dict(self) -> dict[str, object]:
        return {
            "module_path": self.module_path,
            "change_type": self.change_type,
            "tests_passed": self.tests_passed,
            "attempts": self.attempts,
            "confidence": self.confidence,
            "source": self.source,
            "observed_count": self.observed_count,
            "last_seen": self.last_seen,
            "expires_after_days": self.expires_after_days,
            "evidence_pointers": list(self.evidence_pointers),
            "status": self.status,
        }

    @classmethod
    def from_dict(cls, payload: dict[str, object]) -> RepairPattern:
        return cls(
            module_path=str(payload.get("module_path", "")),
            change_type=str(payload.get("change_type", "")),
            tests_passed=bool(payload.get("tests_passed", False)),
            attempts=_safe_int(payload.get("attempts", 1), default=1, minimum=1),
            confidence=_clamp_float(payload.get("confidence", 0.0)),
            source=str(payload.get("source", "runtime") or "runtime"),
            observed_count=_safe_int(payload.get("observed_count", 1), default=1, minimum=1),
            last_seen=str(payload.get("last_seen", "")) or _now(),
            expires_after_days=_safe_int(payload.get("expires_after_days", 90), default=90, minimum=1),
            evidence_pointers=tuple(str(item) for item in payload.get("evidence_pointers", []) or ()),
            status=str(payload.get("status", "active") or "active"),
        )


@dataclass(frozen=True)
class OperationalPreference:
    preferred_effort: str = ""
    preferred_model_alias: str = ""
    preferred_validation_depth: str = ""
    preferred_context_windows: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, object]:
        return {
            "preferred_effort": self.preferred_effort,
            "preferred_model_alias": self.preferred_model_alias,
            "preferred_validation_depth": self.preferred_validation_depth,
            "preferred_context_windows": list(self.preferred_context_windows),
        }

    @classmethod
    def from_dict(cls, payload: dict[str, object]) -> OperationalPreference:
        return cls(
            preferred_effort=str(payload.get("preferred_effort", "")),
            preferred_model_alias=str(payload.get("preferred_model_alias", "")),
            preferred_validation_depth=str(payload.get("preferred_validation_depth", "")),
            preferred_context_windows=tuple(str(item) for item in payload.get("preferred_context_windows", []) or []),
        )


@dataclass(frozen=True)
class OperationalMemorySnapshot:
    failure_patterns: tuple[FailurePattern, ...] = ()
    repair_patterns: tuple[RepairPattern, ...] = ()
    preferences: OperationalPreference = field(default_factory=OperationalPreference)

    def to_dict(self) -> dict[str, object]:
        return {
            "failure_patterns": [item.to_dict() for item in self.failure_patterns],
            "repair_patterns": [item.to_dict() for item in self.repair_patterns],
            "preferences": self.preferences.to_dict(),
        }

    @classmethod
    def from_dict(cls, payload: dict[str, object]) -> OperationalMemorySnapshot:
        return cls(
            failure_patterns=tuple(
                FailurePattern.from_dict(item)
                for item in payload.get("failure_patterns", []) or []
                if isinstance(item, dict)
            ),
            repair_patterns=tuple(
                RepairPattern.from_dict(item)
                for item in payload.get("repair_patterns", []) or []
                if isinstance(item, dict)
            ),
            preferences=OperationalPreference.from_dict(
                payload.get("preferences", {}) if isinstance(payload.get("preferences"), dict) else {}
            ),
        )


class OperationalMemory:
    def __init__(self, file_path: Path) -> None:
        self.file_path = file_path
        self.file_path.parent.mkdir(parents=True, exist_ok=True)
        # RLock (reentrante): los mutadores llaman a _replace_snapshot y
        # stable_failures llama a expire_old_patterns en el mismo hilo, asi que
        # un Lock plano causaria deadlock. Serializa el read-modify-write entre
        # el hilo del daemon (record_*/expire) y el hilo de turno/comando
        # (set_preferred_effort) para evitar lost updates.
        self._lock = _memory_lock(file_path)
        self._snapshot = self._load()

    @classmethod
    def for_data_dir(cls, data_dir: Path) -> OperationalMemory:
        return cls(data_dir / "operational_memory.json")

    def snapshot(self) -> OperationalMemorySnapshot:
        with self._lock:
            self._snapshot = self._load()
            return self._snapshot

    def record_failure(
        self,
        *,
        module_path: str,
        error_signature: str,
        successful_fix_summary: str = "",
        rollback: bool = False,
        source: str = "runtime",
    ) -> FailurePattern:
        normalized_path = self._normalize_path(module_path)
        # Seguridad: error_signature arrastra stdout/stderr crudo de tests fallidos
        # (post_patch -> repair_loop -> lifecycle) y este store persiste con
        # atomic_write_text (sin redacción). Redactar AQUÍ antes de truncar evita
        # filtrar secretos a operational_memory.json (secreto-en-reposo).
        normalized_error = redact_sensitive_text(" ".join(error_signature.strip().split()))[:240]
        successful_fix_summary = (
            redact_sensitive_text(successful_fix_summary) if successful_fix_summary else successful_fix_summary
        )
        with self._lock:
            self._snapshot = self._load()
            patterns = list(self._snapshot.failure_patterns)
            for index, pattern in enumerate(patterns):
                if pattern.module_path == normalized_path and pattern.error_signature == normalized_error:
                    updated = FailurePattern(
                        module_path=pattern.module_path,
                        error_signature=pattern.error_signature,
                        frequency=pattern.frequency + 1,
                        last_seen=_now(),
                        successful_fix_summary=successful_fix_summary or pattern.successful_fix_summary,
                        failed_fix_count=pattern.failed_fix_count + (1 if rollback else 0),
                        source=pattern.source,
                        confidence=round(min(1.0, pattern.confidence + (0.15 if rollback else 0.08)), 4),
                        observed_count=pattern.observed_count + 1,
                        expires_after_days=pattern.expires_after_days,
                        evidence_pointers=pattern.evidence_pointers,
                        status="active",
                    )
                    patterns[index] = updated
                    self._replace_snapshot(failure_patterns=tuple(patterns))
                    return updated
            created = FailurePattern(
                module_path=normalized_path,
                error_signature=normalized_error,
                successful_fix_summary=successful_fix_summary,
                failed_fix_count=1 if rollback else 0,
                source=source or "runtime",
                confidence=0.5 if rollback else 0.35,
            )
            patterns.append(created)
            self._replace_snapshot(failure_patterns=tuple(patterns))
            return created

    def record_repair(
        self,
        *,
        module_path: str,
        change_type: str,
        tests_passed: bool,
        attempts: int,
        source: str = "runtime",
    ) -> RepairPattern:
        normalized_path = self._normalize_path(module_path)
        with self._lock:
            self._snapshot = self._load()
            patterns = list(self._snapshot.repair_patterns)
            for index, pattern in enumerate(patterns):
                if pattern.module_path == normalized_path and pattern.change_type == change_type:
                    total_attempts = pattern.attempts + max(1, attempts)
                    confidence = min(1.0, pattern.confidence + (0.25 if tests_passed else -0.1))
                    updated = RepairPattern(
                        module_path=pattern.module_path,
                        change_type=pattern.change_type,
                        tests_passed=tests_passed,
                        attempts=total_attempts,
                        confidence=round(max(0.0, confidence), 4),
                        source=pattern.source,
                        observed_count=pattern.observed_count + 1,
                        last_seen=_now(),
                        expires_after_days=pattern.expires_after_days,
                        evidence_pointers=pattern.evidence_pointers,
                        status=self._repair_status(pattern, tests_passed),
                    )
                    patterns[index] = updated
                    self._replace_snapshot(repair_patterns=tuple(patterns))
                    return updated
            created = RepairPattern(
                module_path=normalized_path,
                change_type=change_type,
                tests_passed=tests_passed,
                attempts=max(1, attempts),
                confidence=0.35 if tests_passed else 0.05,
                source=source or "runtime",
                status="active" if tests_passed else "contradicted",
            )
            patterns.append(created)
            self._replace_snapshot(repair_patterns=tuple(patterns))
            return created

    def stable_failures(self) -> tuple[FailurePattern, ...]:
        with self._lock:
            self.expire_old_patterns()
            return tuple(pattern for pattern in self._snapshot.failure_patterns if pattern.stable)

    def risk_score_for_path(self, module_path: str) -> float:
        normalized = self._normalize_path(module_path)
        score = 0.0
        for pattern in self._snapshot.failure_patterns:
            if pattern.status != "active":
                continue
            if pattern.module_path == normalized or normalized.endswith("/" + pattern.module_path):
                score += pattern.frequency * 0.25 + pattern.failed_fix_count * 0.25
        return round(min(1.0, score), 4)

    def priority_adjustment_for_job(self, job: AgentJob) -> int:
        paths = tuple(job.affected_paths or ())
        if not paths:
            lowered_objective = job.objective.lower()
            paths = tuple(
                pattern.module_path
                for pattern in self.stable_failures()
                if pattern.module_path.lower() in lowered_objective
            )
        score = sum(self.risk_score_for_path(path) for path in paths)
        return int(score * 10)

    def render_failures(self, limit: int = 8) -> str:
        patterns = sorted(
            [pattern for pattern in self._snapshot.failure_patterns if pattern.status == "active"],
            key=lambda item: (-item.frequency, -item.failed_fix_count, item.module_path),
        )[:limit]
        if not patterns:
            return "No hay fallos operativos registrados."
        lines = ["Fallos operativos recientes:"]
        for pattern in patterns:
            stable = "estable" if pattern.stable else "observado"
            lines.append(
                f"- {pattern.module_path}: {pattern.error_signature} "
                f"({pattern.frequency}x, rollback={pattern.failed_fix_count}, {stable})"
            )
        return "\n".join(lines)

    def pattern_catalog(self) -> tuple[dict[str, str], ...]:
        with self._lock:
            self._snapshot = self._load()
            return tuple(
                {
                    "id": _pattern_id(kind, pattern),
                    "kind": kind,
                    "module": pattern.module_path,
                    "summary": pattern.error_signature if isinstance(pattern, FailurePattern) else pattern.change_type,
                }
                for kind, patterns in (
                    ("failure", self._snapshot.failure_patterns),
                    ("repair", self._snapshot.repair_patterns),
                )
                for pattern in patterns
            )

    def forget_pattern(self, pattern_id: str) -> bool:
        """Olvida solo el snapshot exacto que la persona confirmo; no memorias nuevas."""
        with self._lock:
            self._snapshot = self._load()
            failures = tuple(p for p in self._snapshot.failure_patterns if _pattern_id("failure", p) != pattern_id)
            repairs = tuple(p for p in self._snapshot.repair_patterns if _pattern_id("repair", p) != pattern_id)
            if failures == self._snapshot.failure_patterns and repairs == self._snapshot.repair_patterns:
                return False
            self._replace_snapshot(failure_patterns=failures, repair_patterns=repairs)
            return True

    def set_preferred_effort(self, effort: str) -> OperationalPreference:
        normalized = str(effort or "").strip().lower()
        with self._lock:
            self._snapshot = self._load()
            preferences = OperationalPreference(
                preferred_effort=normalized,
                preferred_model_alias=self._snapshot.preferences.preferred_model_alias,
                preferred_validation_depth=self._snapshot.preferences.preferred_validation_depth,
                preferred_context_windows=self._snapshot.preferences.preferred_context_windows,
            )
            self._replace_snapshot(preferences=preferences)
            return preferences

    def expire_old_patterns(self) -> OperationalMemorySnapshot:
        now = datetime.now(timezone.utc)
        with self._lock:
            self._snapshot = self._load()
            failures = tuple(self._expire_failure(pattern, now) for pattern in self._snapshot.failure_patterns)
            repairs = tuple(self._expire_repair(pattern, now) for pattern in self._snapshot.repair_patterns)
            if failures != self._snapshot.failure_patterns or repairs != self._snapshot.repair_patterns:
                self._replace_snapshot(failure_patterns=failures, repair_patterns=repairs)
            return self._snapshot

    @staticmethod
    def _repair_status(pattern: RepairPattern, tests_passed: bool) -> str:
        if pattern.tests_passed and not tests_passed:
            return "contradicted"
        return "active" if tests_passed else pattern.status

    @staticmethod
    def _expire_failure(pattern: FailurePattern, now: datetime) -> FailurePattern:
        if pattern.status != "active":
            return pattern
        if _is_expired(pattern.last_seen, pattern.expires_after_days, now):
            return FailurePattern(
                **{**pattern.to_dict(), "status": "expired", "confidence": round(pattern.confidence * 0.5, 4)}
            )
        return pattern

    @staticmethod
    def _expire_repair(pattern: RepairPattern, now: datetime) -> RepairPattern:
        if pattern.status != "active":
            return pattern
        if _is_expired(pattern.last_seen, pattern.expires_after_days, now):
            return RepairPattern(
                **{**pattern.to_dict(), "status": "expired", "confidence": round(pattern.confidence * 0.5, 4)}
            )
        return pattern

    def _replace_snapshot(
        self,
        *,
        failure_patterns: tuple[FailurePattern, ...] | None = None,
        repair_patterns: tuple[RepairPattern, ...] | None = None,
        preferences: OperationalPreference | None = None,
    ) -> None:
        with self._lock:
            self._snapshot = OperationalMemorySnapshot(
                failure_patterns=failure_patterns if failure_patterns is not None else self._snapshot.failure_patterns,
                repair_patterns=repair_patterns if repair_patterns is not None else self._snapshot.repair_patterns,
                preferences=preferences if preferences is not None else self._snapshot.preferences,
            )
            self._save()

    def _load(self) -> OperationalMemorySnapshot:
        if not self.file_path.exists():
            return OperationalMemorySnapshot()
        try:
            payload = json.loads(self.file_path.read_text(encoding="utf-8", errors="replace"))
            return OperationalMemorySnapshot.from_dict(payload if isinstance(payload, dict) else {})
        except (OSError, json.JSONDecodeError, TypeError, ValueError):
            return OperationalMemorySnapshot()

    def _save(self) -> None:
        atomic_write_text(
            self.file_path,
            json.dumps(self._snapshot.to_dict(), ensure_ascii=False, indent=2),
            retries=3,
        )

    @staticmethod
    def _normalize_path(raw_path: str) -> str:
        return raw_path.replace("\\", "/").strip().strip("/")


def _clamp_float(value: object) -> float:
    try:
        parsed = float(value)
    except (TypeError, ValueError):
        return 0.0
    return max(0.0, min(1.0, parsed))


def _safe_int(value: object, *, default: int, minimum: int = 0) -> int:
    try:
        parsed = int(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return default
    return max(minimum, parsed)


def _is_expired(raw_last_seen: str, expires_after_days: int, now: datetime) -> bool:
    try:
        last_seen = datetime.fromisoformat(str(raw_last_seen).replace("Z", "+00:00"))
    except ValueError:
        return False
    if last_seen.tzinfo is None:
        last_seen = last_seen.replace(tzinfo=timezone.utc)
    return now - last_seen > timedelta(days=_safe_int(expires_after_days, default=90, minimum=1))
