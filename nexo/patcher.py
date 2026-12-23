from __future__ import annotations

import hashlib
import json
import logging
import os
import re
from collections.abc import Mapping
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass, field, replace
from difflib import unified_diff
from enum import Enum
from pathlib import Path
from typing import TYPE_CHECKING, Any

from nexo import patcher_paths, surgical_edits
from nexo.code_graph_contracts import ImpactReport, RiskLevel
from nexo.filesystem_scope import GuardedParent, MutationPathChangedError, open_guarded_parent
from nexo.patch_restore import HunkRestoreError, restore_hunk
from nexo.project_context import ProjectContextManager
from nexo.redaction import redact_sensitive_text
from nexo.risk_policy import _POLICY_STRICTNESS, ProjectRiskPolicy, RiskClass, RiskDecision
from nexo.structured_outputs import StructuredOutputParser

try:  # optional collaborator; patcher works fully without it
    from nexo.patch_record import PatchRecord, PatchRecordStore, hash_paths
except ImportError:  # pragma: no cover
    PatchRecord = None  # type: ignore[assignment]
    PatchRecordStore = None  # type: ignore[assignment]
    hash_paths = None  # type: ignore[assignment]

if TYPE_CHECKING:
    from nexo.code_graph import CodeKnowledgeGraph
    from nexo.patch_record import PatchRecord as PatchRecordModel
    from nexo.patch_record import PatchRecordStore as PatchRecordStoreModel
else:
    PatchRecordModel = Any
    PatchRecordStoreModel = Any


CODE_BLOCK_RE = re.compile(r"```(?P<info>[^\n`]*)\n(?P<code>.*?)```", re.DOTALL)
INFO_PATH_RE = patcher_paths.INFO_PATH_RE
PRECEDING_PATH_RE = patcher_paths.PRECEDING_PATH_RE
INLINE_PATH_RE = patcher_paths.INLINE_PATH_RE
LOGGER = logging.getLogger(__name__)
MAX_SURGICAL_FILE_BYTES = 5_000_000


class PatchOperation(str, Enum):
    CREATE = "create"
    REPLACE = "replace"
    DELETE = "delete"
    RENAME = "rename"


_PATCH_OPERATION_VALUES = {operation.value: operation for operation in PatchOperation}
_MISSING = object()


class WorkspaceLockConflict(RuntimeError):
    """Otro owner mantiene un write-lock sobre un fichero del patch.

    La escritura se rechaza ANTES de tocar el disco (sin snapshot/rollback). Las
    rutas de operador (/apply, /repair, AgentToolRegistry) la convierten en un
    resultado 'blocked'; el ActionExecutor pasa owner_job_id y nunca la dispara
    para su propio job (ya validó su fence con validate_write_access).
    """


def _check_patch_base(guard: GuardedParent, path: str, expected: Mapping[str, str] | None) -> str:
    digest = hashlib.sha256(guard.read_bytes()).hexdigest() if guard.leaf_exists() else ""
    if expected is not None and digest != expected.get(path):
        raise MutationPathChangedError("El estado base del patch cambió.")
    return digest


def _written_digest(content: str, newline: str | None) -> str:
    rendered = content.replace("\n", os.linesep) if newline is None else content
    return hashlib.sha256(rendered.encode("utf-8")).hexdigest()


def _sha256_text(value: object) -> str:
    return hashlib.sha256(str(value or "").encode("utf-8")).hexdigest()


def _patch_digest(pending_patch: PendingPatch) -> str:
    payload = pending_patch.to_dict()
    payload.pop("confirmation_token", None)
    rendered = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False, default=str)
    return _sha256_text(rendered)


def normalize_patch_operation(value: object = _MISSING, *, field: str = "operation") -> PatchOperation:
    if value is _MISSING:
        return PatchOperation.REPLACE
    if isinstance(value, PatchOperation):
        return value
    if type(value) is not str:
        raise ValueError(f"{field} debe ser string")
    normalized = value.strip().lower()
    try:
        return _PATCH_OPERATION_VALUES[normalized]
    except KeyError as exc:
        raise ValueError(f"Operacion de patch no soportada: {value}") from exc


def _require_str(value: object, *, field: str) -> str:
    if type(value) is not str:
        raise ValueError(f"{field} debe ser string")
    return value


@dataclass(frozen=True)
class ProposedFileChange:
    path: str
    content: str
    language: str = "text"
    operation: PatchOperation = PatchOperation.REPLACE
    new_path: str = ""
    reason: str = ""

    def __post_init__(self) -> None:
        object.__setattr__(self, "path", _require_str(self.path, field="path"))
        object.__setattr__(self, "content", _require_str(self.content, field="content"))
        object.__setattr__(self, "language", _require_str(self.language, field="language"))
        object.__setattr__(self, "operation", normalize_patch_operation(self.operation))
        object.__setattr__(self, "new_path", _require_str(self.new_path, field="new_path"))
        object.__setattr__(self, "reason", _require_str(self.reason, field="reason"))

    def to_dict(self) -> dict[str, str]:
        return {
            "path": self.path,
            "content": self.content,
            "language": self.language,
            "operation": self.operation.value,
            "new_path": self.new_path,
            "reason": self.reason,
        }

    @classmethod
    def from_dict(cls, payload: dict[str, object]) -> ProposedFileChange:
        operation = normalize_patch_operation(payload.get("operation", _MISSING))
        return cls(
            path=_require_str(payload.get("path", ""), field="path"),
            content=_require_str(payload.get("content", ""), field="content"),
            language=_require_str(payload.get("language", "text"), field="language"),
            operation=operation,
            new_path=_require_str(payload.get("new_path", ""), field="new_path"),
            reason=_require_str(payload.get("reason", ""), field="reason"),
        )


@dataclass(frozen=True)
class PendingPatch:
    changes: tuple[ProposedFileChange, ...]
    source_excerpt: str = ""
    origin_request: str = ""
    risk_class: str = ""
    confirmation_policy: str = ""
    confirmation_token: str = ""
    safety_reasons: tuple[str, ...] = ()
    origin_mode: str = ""

    def __post_init__(self) -> None:
        from nexo.execution_capabilities import current_capabilities

        cap = current_capabilities()
        if cap.read_only:
            object.__setattr__(self, "origin_mode", cap.mode or "PLAN")

    def to_dict(self) -> dict[str, object]:
        return {
            "changes": [change.to_dict() for change in self.changes],
            "source_excerpt": self.source_excerpt,
            "origin_request": self.origin_request,
            "risk_class": self.risk_class,
            "confirmation_policy": self.confirmation_policy,
            "confirmation_token": self.confirmation_token,
            "safety_reasons": list(self.safety_reasons),
            **({"origin_mode": self.origin_mode} if self.origin_mode else {}),
        }

    @classmethod
    def from_dict(cls, payload: dict[str, object] | None) -> PendingPatch | None:
        if not payload:
            return None
        raw_changes = payload.get("changes", [])
        if not isinstance(raw_changes, list):
            raise ValueError("changes debe ser una lista")
        changes: list[ProposedFileChange] = []
        for item in raw_changes:
            if not isinstance(item, dict):
                raise ValueError("cada cambio de patch debe ser un objeto")
            changes.append(ProposedFileChange.from_dict(item))
        if not changes:
            return None
        raw_safety_reasons = payload.get("safety_reasons", [])
        safety_reasons = tuple(str(item) for item in raw_safety_reasons) if isinstance(raw_safety_reasons, list) else ()
        return cls(
            changes=tuple(changes),
            source_excerpt=str(payload.get("source_excerpt", "")),
            origin_request=str(payload.get("origin_request", "")),
            risk_class=str(payload.get("risk_class", "")),
            confirmation_policy=str(payload.get("confirmation_policy", "")),
            confirmation_token=str(payload.get("confirmation_token", "")),
            safety_reasons=safety_reasons,
            origin_mode=_require_str(payload.get("origin_mode", ""), field="origin_mode"),
        )

    @property
    def paths(self) -> tuple[str, ...]:
        ordered: list[str] = []
        for change in self.changes:
            for candidate in (change.path, change.new_path):
                value = candidate.strip()
                if value and value not in ordered:
                    ordered.append(value)
        return tuple(ordered)

    def with_confirmation(
        self,
        *,
        risk_class: str,
        confirmation_policy: str,
        confirmation_token: str = "",
        safety_reasons: tuple[str, ...] = (),
    ) -> PendingPatch:
        return PendingPatch(
            changes=self.changes,
            source_excerpt=self.source_excerpt,
            origin_request=self.origin_request,
            origin_mode=self.origin_mode,
            risk_class=risk_class,
            confirmation_policy=confirmation_policy,
            confirmation_token=confirmation_token,
            safety_reasons=safety_reasons,
        )


@dataclass(frozen=True)
class PatchApplyResult:
    applied_paths: tuple[str, ...]
    created_paths: tuple[str, ...]
    updated_paths: tuple[str, ...]
    pre_hashes: dict[str, str] = field(default_factory=dict, compare=False)
    post_hashes: dict[str, str] = field(default_factory=dict, compare=False)
    snapshot: PatchSnapshot | None = field(default=None, repr=False, compare=False)


@dataclass(frozen=True)
class SnapshotEntry:
    path: str
    existed: bool
    content: str


def _snapshot_entry_hash(entry: SnapshotEntry) -> str:
    return hashlib.sha256(entry.content.encode("utf-8")).hexdigest() if entry.existed else ""


@dataclass(frozen=True)
class PatchSnapshot:
    entries: tuple[SnapshotEntry, ...]
    preserve_line_endings: bool = False

    @property
    def paths(self) -> tuple[str, ...]:
        return tuple(entry.path for entry in self.entries)


@dataclass(frozen=True)
class PatchExtraction:
    """Resultado de `RepoPatcher.extract_detailed`: el patch (o None) y por que no se pudo aplicar.

    `errors` lleva mensajes ricos (p.ej. SEARCH que no coincide, con las lineas reales mas
    parecidas) pensados para devolverse al modelo y que se autocorrija.
    """

    pending_patch: PendingPatch | None
    errors: tuple[str, ...] = ()


def patch_extraction_errors(patcher: object, response_text: str) -> tuple[str, ...]:
    """Por que una respuesta SIN patch no se pudo aplicar (SEARCH que no coincide, etc.).

    Devuelve () si no hay detalle. Tolera dobles de prueba sin `extract_detailed`.
    """
    detail = getattr(patcher, "extract_detailed", None)
    if detail is None:
        return ()
    errors = getattr(detail(response_text), "errors", ())
    return errors if isinstance(errors, tuple) else ()


class RepoPatcher:
    def __init__(
        self,
        project_context: ProjectContextManager,
        *,
        record_store: PatchRecordStoreModel | None = None,
        risk_profile: str = "",
        code_graph: CodeKnowledgeGraph | None = None,
        snapshot_store: Any | None = None,
    ) -> None:
        self.project_context = project_context
        self.risk_policy = ProjectRiskPolicy.load(project_context.profile.root_path, risk_profile=risk_profile)
        self.structured_parser = StructuredOutputParser()
        self.record_store = record_store
        # GAP-NEXO-004: store opt-in de snapshots reversibles para restore gated.
        # None (default) -> restore persistente no disponible (rollback in-memory sigue).
        self.snapshot_store = snapshot_store
        self._active_mission_id = ""
        self._last_record: PatchRecordModel | None = None
        # Graph layer opcional (vista C). None o no construido -> sin impacto calculado;
        # el patcher aplica con su politica de riesgo actual (sin cambio de comportamiento).
        self.code_graph = code_graph
        self._case_sensitive_paths = os.name != "nt"
        # Colaborador opcional (como code_graph). Se cablea post-construcción en
        # agent_runtime. None -> sin verja de lock ajeno (comportamiento previo).
        # Como apply() es el chokepoint ÚNICO de escritura, cablearlo aquí cubre
        # TODAS las rutas (ActionExecutor, /apply, /repair, AgentToolRegistry).
        self.workspace_locks: Any | None = None

    def impact_for(self, pending_patch: PendingPatch) -> ImpactReport | None:
        """Superficie de impacto del patch via el code graph, si esta listo y completo.

        NO bloquea ni escribe: produce el ImpactReport para alimentar la revision
        (ReviewAgent) y el escalado de riesgo existente. Sin grafo (o truncado/fallo)
        devuelve None y el flujo aplica con la politica de riesgo actual. El grafo es
        un acelerador y un guardia, nunca un bloqueante.
        """
        graph = self.code_graph
        # Truncado: un grafo incompleto no es base fiable para decidir impacto.
        if graph is None or not graph.is_ready() or graph.truncated:
            return None
        try:
            paths = [change.path for change in pending_patch.changes]
            return graph.impact_surface(paths)
        except Exception:  # noqa: BLE001 - el grafo nunca rompe el flujo de patch
            LOGGER.warning("Graph layer fallo al calcular impacto del patch; se omite (no bloquea).")
            return None

    @property
    def last_record(self) -> PatchRecordModel | None:
        return self._last_record

    def bind_mission(self, mission_id: str) -> None:
        """Associate subsequent apply/restore calls with a mission for audit."""
        self._active_mission_id = str(mission_id or "")

    def record_apply(
        self,
        pending_patch: PendingPatch,
        applied: PatchApplyResult,
        *,
        pre_hashes: dict[str, str] | None = None,
        applied_by: str = "agent",
        validation_level: int = 1,
        risk_decision: RiskDecision | None = None,
        action_id: str = "",
        job_id: str = "",
        payload_digest: str = "",
        turn_id: str = "",
        tool_name: str = "apply_patch",
    ) -> PatchRecordModel | None:
        if self.record_store is None or PatchRecord is None or hash_paths is None:
            return None
        root = self.project_context.profile.root_path
        paths = tuple(applied.applied_paths)
        decision = risk_decision
        risk_class = decision.risk_class.value if decision is not None else (pending_patch.risk_class or "FILE_WRITE")
        confirmation_policy = (
            decision.confirmation_policy if decision is not None else pending_patch.confirmation_policy
        )
        confirmation_token = decision.confirmation_token if decision is not None else pending_patch.confirmation_token
        previous = applied.pre_hashes or (pre_hashes if pre_hashes is not None else dict.fromkeys(paths, ""))
        snapshot = applied.snapshot
        rollback_scope = (
            tuple(
                entry.path
                for entry in snapshot.entries
                if entry.path in previous and _snapshot_entry_hash(entry) == previous[entry.path]
            )
            if snapshot is not None
            else ()
        )
        record = PatchRecord.create(
            mission_id=self._active_mission_id,
            affected_paths=paths,
            pre_patch_hash=previous,
            post_patch_hash=applied.post_hashes or hash_paths(root, paths),
            risk_class=risk_class,
            applied_by=applied_by,
            validation_level=validation_level,
            confirmation_policy=confirmation_policy,
            risk_reason=decision.reason if decision is not None else "",
            token_hash=_sha256_text(confirmation_token) if confirmation_token else "",
            risk_profile=self.risk_policy.risk_profile,
            patch_digest=_patch_digest(pending_patch),
            action_id=action_id,
            job_id=job_id,
            payload_digest=payload_digest,
            turn_id=turn_id or job_id,
            tool_name=tool_name,
            rollback_scope=rollback_scope,
        )
        if set(rollback_scope) != set(paths):
            record = replace(record, rollback_available=False, rollback_scope=())
        persisted = self.record_store.record(record, event="applied")
        self._last_record = persisted
        if record.rollback_available:
            self._persist_apply_snapshot(persisted.patch_id, snapshot)
        return persisted

    def _persist_apply_snapshot(self, patch_id: str, snapshot: PatchSnapshot | None) -> None:
        """Persiste (opt-in) el pre-image ligado al patch_id de esa aplicación.

        Nunca rompe apply/record_apply: un fallo del store se loguea y se ignora.
        """
        store = self.snapshot_store
        if store is None or snapshot is None or not patch_id:
            return
        try:
            store.put(patch_id, snapshot)
        except Exception:  # noqa: BLE001 - el store de snapshots nunca rompe el apply
            LOGGER.warning("PatchSnapshotStore: no se pudo persistir el snapshot del patch.")

    def restore_patch_by_id(
        self,
        patch_id: str,
        *,
        owner_job_id: str = "",
        path: str = "",
        hunk_index: int | None = None,
        hunk_fingerprint: str = "",
    ) -> tuple[PatchApplyResult | None, str]:
        """Restore gated de un patch aplicado, desde el snapshot persistido.

        Devuelve (resultado, "") en exito o (None, motivo) si no procede. Verifica
        que el mundo no haya cambiado (hashes actuales == post-patch del record); si
        cambio, BLOQUEA (restaurar clobbearia ediciones nuevas). El fence lo da
        restore()->_absolute_path->resolve_path. El gate de APROBACION lo aplica el
        tool/superficie ANTES de llamar aqui; este metodo no auto-aprueba nada.
        """
        store = self.snapshot_store
        if store is None:
            return None, "snapshot_store_disabled"
        patch_id = str(patch_id or "").strip()
        if not patch_id:
            return None, "patch_id_required"
        snapshot = store.get(patch_id)
        if snapshot is None:
            return None, "snapshot_unavailable"
        record = self.record_store.get(patch_id) if self.record_store is not None else None
        if record is not None and hash_paths is not None:
            root = self.project_context.profile.root_path
            current = hash_paths(root, tuple(record.affected_paths))
            if current != record.expected_current_hash:
                return None, "hash_mismatch_world_moved"
        if self.workspace_locks is not None:
            try:
                conflicts = self.workspace_locks.conflicting_write_locks(snapshot.paths, exclude_job_id=owner_job_id)
            except Exception:  # noqa: BLE001 - fail closed antes de tocar disco
                return None, "lock_check_failed"
            if conflicts:
                return None, "workspace_locked"
        if path or hunk_index is not None:
            entry = next((entry for entry in snapshot.entries if entry.path == path), None)
            if entry is None or record is None:
                return None, "path_not_in_snapshot"
            if hunk_index is None:
                snapshot = replace(snapshot, entries=(entry,))
            else:
                after = self._guarded_read_text(path) or ""
                try:
                    content = restore_hunk(entry.content, after, hunk_index, hunk_fingerprint)
                except HunkRestoreError as exc:
                    return None, exc.code
                snapshot = replace(snapshot, entries=(SnapshotEntry(path, entry.existed or bool(content), content),))
        if record is None:
            return None, "patch_record_unavailable"
        try:
            result = self.restore(
                snapshot,
                expected_hashes=record.expected_current_hash,
                owner_job_id=owner_job_id,
            )
        except MutationPathChangedError:
            return None, "hash_mismatch_world_moved"
        except WorkspaceLockConflict:
            return None, "workspace_locked"
        if self.record_store is not None and record is not None and hash_paths is not None:
            try:
                updated = replace(
                    record,
                    restore_head_hash={**record.expected_current_hash, **result.post_hashes},
                )
                if path:
                    complete = updated.expected_current_hash == updated.pre_patch_hash
                    updated = updated.with_rollback(
                        status="rolled_back" if complete else "none", reason="partial_restore"
                    )
                else:
                    updated = updated.with_rollback(status="rolled_back", reason="restore_from_checkpoint")
                self.record_store.record(
                    updated,
                    event="rolled_back" if updated.rollback_status == "rolled_back" else "partial_restore",
                )
            except Exception:  # noqa: BLE001 - el ledger no rompe el restore aplicado
                LOGGER.warning("No se pudo registrar el rollback del record tras restore.")
        return result, ""

    def pre_hashes_for(self, pending_patch: PendingPatch) -> dict[str, str]:
        if hash_paths is None:
            return {}
        pending_patch = self._canonicalize_patch(pending_patch)
        root = self.project_context.profile.root_path
        return hash_paths(root, pending_patch.paths)

    def mark_record_validation(self, validation_result: str, *, validation_level: int | None = None) -> None:
        if self.record_store is None or self._last_record is None:
            return
        updated = self._last_record.with_validation(validation_result, validation_level=validation_level)
        self._last_record = self.record_store.record(updated, event="validated")

    def mark_record_rollback(self, *, status: str, reason: str, report: str = "") -> None:
        if self.record_store is None or self._last_record is None:
            return
        updated = self._last_record.with_rollback(status=status, reason=reason, report=report)
        if status == "rolled_back":
            updated = replace(updated, restore_head_hash=dict(updated.pre_patch_hash))
        self._last_record = self.record_store.record(updated, event="rolled_back")

    def extract(self, response_text: str) -> PendingPatch | None:
        return self.extract_detailed(response_text).pending_patch

    def extract_detailed(self, response_text: str) -> PatchExtraction:
        """Orden: JSON estructurado -> bloques SEARCH/REPLACE -> markdown `path=`.

        Los SEARCH/REPLACE (y los `edits` del JSON) se MATERIALIZAN aqui a contenido completo
        contra el disco, de modo que el resto del pipeline (snapshot, gate AST, preview,
        aprobacion, rollback, bridge) sigue viendo ProposedFileChange con contenido completo.
        Si algun bloque no se puede aplicar, NO se devuelve patch parcial: se devuelven los
        errores para que el modelo los corrija.
        """
        errors: list[str] = []
        structured = self.structured_parser.parse_patch_output(response_text)
        if structured:
            changes = self._changes_from_structured(structured, errors)
        elif surgical_edits.has_surgical_markers(response_text):
            changes = self._extract_surgical_and_markdown(response_text, errors)
        else:
            changes = self._extract_markdown_changes(response_text)
        if errors or not changes:
            return PatchExtraction(None, tuple(errors))
        return PatchExtraction(
            PendingPatch(
                changes=tuple(changes),
                source_excerpt=response_text[:1200],
                origin_request="",
            )
        )

    def _canonicalize_patch(self, pending_patch: PendingPatch) -> PendingPatch:
        canonical_changes: list[ProposedFileChange] = []
        touched_by: dict[str, int] = {}
        produced_by: dict[str, int] = {}
        rename_sources: dict[str, int] = {}
        rename_destinations: dict[str, int] = {}

        for index, change in enumerate(pending_patch.changes):
            path = self._canonical_relative_path(change.path)
            new_path = self._canonical_relative_path(change.new_path) if change.new_path else ""

            if change.operation == PatchOperation.RENAME:
                if not new_path:
                    raise ValueError(f"Falta new_path para rename: {change.path}")
                source_key = self._path_key(path)
                destination_key = self._path_key(new_path)
                if source_key == destination_key:
                    raise ValueError(f"rename sin cambio canonico: {change.path}")
                rename_sources[source_key] = index
                rename_destinations[destination_key] = index
                touched_keys: tuple[str, ...] = (source_key, destination_key)
                produced_key = destination_key
            else:
                if new_path:
                    raise ValueError("new_path solo es valido para rename")
                source_key = self._path_key(path)
                touched_keys = (source_key,)
                produced_key = "" if change.operation == PatchOperation.DELETE else source_key

            for key in touched_keys:
                previous = touched_by.get(key)
                if previous is not None and previous != index:
                    raise ValueError(f"patch ambiguo: multiples cambios afectan la misma ruta canonica: {path}")
                touched_by[key] = index
            if produced_key:
                previous = produced_by.get(produced_key)
                if previous is not None and previous != index:
                    raise ValueError(
                        f"patch ambiguo: multiples cambios escriben la misma ruta canonica: {new_path or path}"
                    )
                produced_by[produced_key] = index

            canonical_changes.append(replace(change, path=path, new_path=new_path))

        chained = sorted(set(rename_destinations).intersection(rename_sources))
        if chained:
            raise ValueError("renames encadenados o ciclos no soportados")

        return PendingPatch(
            changes=tuple(canonical_changes),
            source_excerpt=pending_patch.source_excerpt,
            origin_request=pending_patch.origin_request,
            origin_mode=pending_patch.origin_mode,
            risk_class=pending_patch.risk_class,
            confirmation_policy=pending_patch.confirmation_policy,
            confirmation_token=pending_patch.confirmation_token,
            safety_reasons=pending_patch.safety_reasons,
        )

    def _canonical_relative_path(self, raw_path: str) -> str:
        return patcher_paths.canonical_relative_path(self.project_context, raw_path)

    def _path_key(self, relative_path: str) -> str:
        return patcher_paths.path_key(relative_path, case_sensitive_paths=self._case_sensitive_paths)

    @staticmethod
    def _security_clean_path(raw_path: str) -> str:
        return patcher_paths.security_clean_path(raw_path)

    def assess(self, pending_patch: PendingPatch) -> RiskDecision:
        if not pending_patch.changes:
            return self.risk_policy.decision_for_class(RiskClass.FILE_WRITE)
        try:
            pending_patch = self._canonicalize_patch(pending_patch)
        except ValueError as exc:
            return RiskDecision(
                risk_class=RiskClass.FILE_WRITE,
                confirmation_policy="deny",
                confirmation_token="",
                reason=f"patch invalido: {exc}",
            )
        decisions: list[RiskDecision] = []
        for change in pending_patch.changes:
            if change.operation == PatchOperation.DELETE:
                decisions.append(
                    self.risk_policy.classify_patch_change(
                        self._absolute_path(change.path),
                        exists_after=False,
                    )
                )
                continue
            if change.operation == PatchOperation.RENAME:
                decisions.append(
                    self.risk_policy.classify_patch_change(
                        self._absolute_path(change.path),
                        exists_after=False,
                    )
                )
                decisions.append(
                    self.risk_policy.classify_patch_change(
                        self._absolute_path(change.new_path),
                        exists_after=True,
                    )
                )
                continue
            target_path = change.new_path or change.path
            decisions.append(self.risk_policy.classify_patch(self._absolute_path(target_path)))
        # La politica mas estricta entre todos los cambios manda. Es clave que
        # 'deny' (4) domine: un cambio denegado nunca puede quedar oculto tras
        # uno mas laxo y aplicarse sin verja. Reutilizamos el mapa canonico de
        # estrictez de risk_policy en vez de un orden ad-hoc.
        ranked = sorted(
            decisions,
            key=lambda item: (
                -_POLICY_STRICTNESS.get(item.confirmation_policy, 0),
                item.risk_class.value,
            ),
        )
        strict_token = ranked[0].confirmation_token if ranked else ""
        decision = RiskDecision(
            risk_class=ranked[0].risk_class if ranked else RiskClass.FILE_WRITE,
            confirmation_policy=ranked[0].confirmation_policy if ranked else "confirm",
            confirmation_token=strict_token,
        )
        return self._elevate_for_impact(decision, pending_patch)

    def _elevate_for_impact(self, decision: RiskDecision, pending_patch: PendingPatch) -> RiskDecision:
        """Eleva el riesgo si el code graph reporta impacto CRITICAL.

        Este es el GUARD PRE-WRITE de la vista C: vive aqui porque el patcher es el
        chokepoint de escritura. NO inventa un bloqueo nuevo: solo sube la politica de
        confirmacion existente ('confirm_strict' como piso) para que un cambio de alto
        impacto pase por el flujo awaiting_approval ya existente. Jamas rebaja una politica
        mas estricta (p.ej. 'deny'), y sin grafo listo no cambia nada (impacto = None).

        Contraparte: ``MissionValidationGate`` adjunta el impacto POST-PATCH como evidencia
        no bloqueante (auditoria de mision), nunca como freno. Las dos mitades son
        deliberadas y no se solapan.
        """
        impact = self.impact_for(pending_patch)
        if impact is None or impact.risk_level != RiskLevel.CRITICAL:
            return decision
        # 'confirm_strict' (no 'confirm') es el piso: es la unica politica no-deny que
        # _safe_auto_patch_allowed() y RepairLoop tratan como NO auto-aplicable -> fuerza
        # awaiting_approval en TODAS las rutas. 'confirm' a secas se auto-aplicaria.
        floor = "confirm_strict"
        if _POLICY_STRICTNESS.get(decision.confirmation_policy, 0) >= _POLICY_STRICTNESS.get(floor, 0):
            return decision  # la politica vigente ya es igual o mas estricta (p.ej. deny)
        # Token no vacio para que el flujo de confirmacion estricta funcione (convencion
        # del repo: la ruta como token_hint; ver http_handlers/payloads.py).
        token = decision.confirmation_token or (impact.changed_paths[0] if impact.changed_paths else "impacto_critical")
        LOGGER.info(
            "Patch elevado a confirm_strict por impacto estructural CRITICAL (%d dependiente(s)).",
            len(impact.direct_dependents),
        )
        return RiskDecision(
            risk_class=decision.risk_class,
            confirmation_policy=floor,
            confirmation_token=token,
            reason=f"impacto estructural critico: {impact.recommendation}",
        )

    def preview(self, pending_patch: PendingPatch, *, max_chars: int = 5000) -> str:
        pending_patch = self._canonicalize_patch(pending_patch)
        sections = ["Cambios propuestos para aplicar:"]
        for change in pending_patch.changes:
            sections.append(f"- {self._preview_label(change)}")
            sections.append("```diff")
            sections.append(self._diff_for(change))
            sections.append("```")
        rendered = "\n".join(sections).strip()
        if len(rendered) > max_chars:
            rendered = f"{rendered[:max_chars]}\n\n[diff truncado]"
        return rendered

    def apply(
        self,
        pending_patch: PendingPatch,
        *,
        owner_job_id: str = "",
        expected_base_hashes: Mapping[str, str] | None = None,
    ) -> PatchApplyResult:
        from nexo.execution_capabilities import require_effects

        require_effects(origin_mode=pending_patch.origin_mode)
        pending_patch = self._canonicalize_patch(pending_patch)
        self._guard_workspace_locks(pending_patch, owner_job_id=owner_job_id)
        if expected_base_hashes is not None and (
            hash_paths is None
            or hash_paths(self.project_context.profile.root_path, pending_patch.paths) != expected_base_hashes
        ):
            raise MutationPathChangedError("El estado base del patch cambió.")
        snapshot = self.snapshot(pending_patch)
        if expected_base_hashes is not None and any(
            _snapshot_entry_hash(entry) != expected_base_hashes.get(entry.path) for entry in snapshot.entries
        ):
            raise MutationPathChangedError("El snapshot no coincide con la base autorizada.")
        applied: list[str] = []
        created: list[str] = []
        updated: list[str] = []
        pre_hashes: dict[str, str] = {}
        post_hashes: dict[str, str] = {}
        try:
            for change in pending_patch.changes:
                touched = (
                    self._apply_change(change)
                    if expected_base_hashes is None
                    else self._apply_change(change, expected_base_hashes=expected_base_hashes)
                )
                applied.extend(path for path in touched.applied_paths if path not in applied)
                created.extend(path for path in touched.created_paths if path not in created)
                updated.extend(path for path in touched.updated_paths if path not in updated)
                for path, digest in touched.pre_hashes.items():
                    pre_hashes.setdefault(path, digest)
                post_hashes.update(touched.post_hashes)
        except Exception as exc:
            applied_set = set(applied)
            rollback_entries = tuple(entry for entry in snapshot.entries if entry.path in applied_set)
            try:
                if rollback_entries:
                    self.restore(replace(snapshot, entries=rollback_entries))
            except Exception as rollback_exc:
                LOGGER.exception("Rollback de patch fallo tras error de apply.")
                raise RuntimeError(f"Patch fallo y el rollback no pudo completarse: {rollback_exc}") from exc
            raise
        result = PatchApplyResult(
            applied_paths=tuple(applied),
            created_paths=tuple(created),
            updated_paths=tuple(updated),
            pre_hashes=pre_hashes,
            post_hashes=post_hashes,
            snapshot=snapshot,
        )
        # Sync incremental del grafo en el chokepoint UNICO de escritura: cubre TODAS
        # las rutas de patch (asistida y de job), no solo las que emiten 'patch_applied'.
        # update_file es idempotente y no-op si el grafo no esta listo; nunca rompe apply.
        self._refresh_graph(result.applied_paths)
        return result

    def _guard_workspace_locks(self, pending_patch: PendingPatch, *, owner_job_id: str) -> None:
        """Rechaza la escritura si OTRO owner mantiene un write-lock sobre algún target.

        apply() es el chokepoint único de escritura (asistida y de job), así que esta
        verja cubre todas las rutas. Dormante si no hay lock manager cableado (tests
        que construyen el patcher aislado) -> sin cambio de comportamiento. Si el lock
        manager no puede dar una lectura confiable, la escritura falla cerrada.
        """
        locks = self.workspace_locks
        if locks is None:
            return
        try:
            conflicts = locks.conflicting_write_locks(pending_patch.paths, exclude_job_id=owner_job_id)
        except Exception as exc:  # noqa: BLE001 - fail closed before touching disk
            LOGGER.warning("conflicting_write_locks fallo; se bloquea el patch por seguridad.")
            raise WorkspaceLockConflict(
                "Escritura bloqueada: no se pudo verificar el estado de locks del workspace."
            ) from exc
        if conflicts:
            owners = ", ".join(sorted({lock.owner_job_id for lock in conflicts if lock.owner_job_id}))
            raise WorkspaceLockConflict(
                f"Escritura bloqueada: otro job mantiene un write-lock sobre {list(pending_patch.paths)} "
                f"(owner(s): {owners or 'desconocido'})."
            )

    def _refresh_graph(self, paths: tuple[str, ...]) -> None:
        graph = self.code_graph
        if graph is None or not paths:
            return
        try:
            # Batch: un patch multiarchivo se procesa junto para resolver aristas cruzadas.
            graph.update_files(list(paths))
        except Exception:  # noqa: BLE001 - el grafo nunca rompe el flujo de patch
            LOGGER.warning("Graph layer: update_files fallo tras apply (no critico).")

    def snapshot(self, pending_patch: PendingPatch, *, preserve_line_endings: bool = True) -> PatchSnapshot:
        pending_patch = self._canonicalize_patch(pending_patch)
        entries: list[SnapshotEntry] = []
        seen: set[str] = set()
        for change in pending_patch.changes:
            for relative in self._snapshot_paths_for_change(change):
                if relative in seen:
                    continue
                seen.add(relative)
                if preserve_line_endings:
                    try:
                        with self._guarded_parent(relative) as guard:
                            content_opt = (
                                guard.read_bytes().decode("utf-8", errors="replace") if guard.leaf_exists() else None
                            )
                    except (FileNotFoundError, NotADirectoryError):
                        content_opt = None
                else:
                    content_opt = self._guarded_read_text(relative, errors="replace")
                existed = content_opt is not None
                content = content_opt if content_opt is not None else ""
                entries.append(
                    SnapshotEntry(
                        path=relative,
                        existed=existed,
                        content=content,
                    )
                )
        return PatchSnapshot(entries=tuple(entries), preserve_line_endings=preserve_line_endings)

    def restore(
        self,
        snapshot: PatchSnapshot,
        *,
        expected_hashes: Mapping[str, str] | None = None,
        owner_job_id: str = "",
    ) -> PatchApplyResult:
        from nexo.execution_capabilities import require_effects

        require_effects()
        if expected_hashes is not None:
            if not set(snapshot.paths).issubset(expected_hashes):
                raise MutationPathChangedError("El snapshot contiene destinos fuera de la base autorizada.")
            changes = tuple(
                ProposedFileChange(
                    path=entry.path,
                    content=entry.content
                    if snapshot.preserve_line_endings
                    else entry.content.replace("\n", os.linesep),
                    operation=PatchOperation.REPLACE if entry.existed else PatchOperation.DELETE,
                )
                for entry in snapshot.entries
                if entry.existed or expected_hashes[entry.path]
            )
            if not changes:
                return PatchApplyResult((), (), ())
            expected = {change.path: expected_hashes[change.path] for change in changes}
            return self.apply(
                PendingPatch(changes=changes),
                owner_job_id=owner_job_id,
                expected_base_hashes=expected,
            )
        restored: list[str] = []
        recreated: list[str] = []
        reverted: list[str] = []
        for entry in snapshot.entries:
            rel_path = self._security_clean_path(entry.path)
            if entry.existed:
                with self._guarded_parent(rel_path, create_parents=True) as guard:
                    guard.atomic_write_text(
                        entry.content,
                        encoding="utf-8",
                        exist_ok=True,
                        newline="" if snapshot.preserve_line_endings else None,
                    )
                restored.append(entry.path)
                reverted.append(entry.path)
                continue
            try:
                with self._guarded_parent(rel_path, create_parents=False) as guard:
                    if guard.leaf_exists():
                        guard.unlink_leaf()
            except (FileNotFoundError, NotADirectoryError):
                pass
            restored.append(entry.path)
            recreated.append(entry.path)
        return PatchApplyResult(
            applied_paths=tuple(restored),
            created_paths=tuple(recreated),
            updated_paths=tuple(reverted),
        )

    @contextmanager
    def _guarded_parent(self, relative_path: str, *, create_parents: bool = False):
        root = self.project_context.profile.root_path.resolve()
        with open_guarded_parent(root, relative_path, create_parents=create_parents) as guard:
            yield guard

    def _path_exists(self, relative_path: str) -> bool:
        try:
            with self._guarded_parent(relative_path, create_parents=False) as guard:
                return guard.leaf_exists()
        except (FileNotFoundError, NotADirectoryError):
            return False

    def _guarded_read_text(
        self,
        relative_path: str,
        *,
        errors: str = "strict",
        max_bytes: int | None = None,
    ) -> str | None:
        try:
            with self._guarded_parent(relative_path, create_parents=False) as guard:
                if not guard.leaf_exists():
                    return None
                return guard.read_text(encoding="utf-8", errors=errors, max_bytes=max_bytes)
        except (FileNotFoundError, NotADirectoryError):
            return None

    def _absolute_path(self, relative_path: str) -> Path:
        return self.project_context.resolve_path(relative_path)

    def _diff_for(self, change: ProposedFileChange) -> str:
        before_text = self._guarded_read_text(change.path, errors="replace")
        before = before_text.splitlines() if before_text is not None else []
        after = change.content.splitlines()
        from_path = change.path
        to_path = change.new_path or change.path
        if change.operation == PatchOperation.DELETE:
            after = []
        elif change.operation == PatchOperation.RENAME and not change.content.strip():
            after = before
        diff_lines = list(
            unified_diff(
                before,
                after,
                fromfile=f"a/{from_path}",
                tofile=f"b/{to_path}",
                lineterm="",
            )
        )
        rendered = "\n".join(diff_lines)
        if change.operation == PatchOperation.RENAME:
            note = f"rename {change.path} -> {change.new_path}"
            if rendered:
                return f"{note}\n{rendered}"
            return note
        return rendered or f"--- a/{from_path}\n+++ b/{to_path}\n@@\n+ [sin cambios detectables]"

    def _changes_from_structured(self, structured, errors: list[str] | None = None) -> list[ProposedFileChange]:
        errors = errors if errors is not None else []
        changes: list[ProposedFileChange] = []
        seen: set[tuple[str, str, str]] = set()
        seen_paths: set[str] = set()
        for item in structured.changes:
            path = self._relative_or_raw(item.path)
            new_path = self._relative_or_raw(item.new_path) if item.new_path else ""
            key = (item.operation, path, new_path)
            if not path:
                continue
            if path in seen_paths:
                return []
            seen_paths.add(path)
            if new_path:
                if new_path in seen_paths:
                    return []
                seen_paths.add(new_path)
            if key in seen:
                continue
            seen.add(key)
            if item.edits_error:
                errors.append(f"{path}: {item.edits_error}")
                return []
            if item.edits:
                materialized = self._materialize_json_edits(item, path, new_path, errors)
                if not materialized:
                    return []
                changes.extend(materialized)
                continue
            changes.append(
                ProposedFileChange(
                    path=path,
                    content=item.content,
                    language=Path(new_path or path).suffix.lower().lstrip(".") or "text",
                    operation=normalize_patch_operation(item.operation or "replace"),
                    new_path=new_path,
                    reason=item.reason,
                )
            )
        return changes

    def _materialize_json_edits(self, item, path: str, new_path: str, errors: list[str]) -> list[ProposedFileChange]:
        operation = item.operation if item.operation in {"create", "delete", "rename"} else ""
        blocks = [
            surgical_edits.SurgicalBlock(
                path=path, search=search, replace=replace, operation=operation, new_path=new_path
            )
            for search, replace in item.edits
        ]
        return self._materialize_blocks(blocks, errors)

    def materialize_proposed_patch(
        self, proposed_patch: dict[str, object]
    ) -> tuple[dict[str, object], tuple[str, ...]]:
        """Convierte los `edits` {search, replace} de un proposed_patch JSON (subagentes) a `content` completo.

        Devuelve (patch_materializado, errores). Con errores se devuelve el patch original y NO debe
        usarse: un cambio con `edits` y sin `content` equivaldria a vaciar el archivo.
        """
        changes = proposed_patch.get("changes")
        if not isinstance(changes, list):
            return proposed_patch, ()
        errors: list[str] = []
        materialized_changes: list[object] = []
        for entry in changes:
            if not isinstance(entry, dict) or entry.get("edits") is None:
                materialized_changes.append(entry)
                continue
            item = self.structured_parser.parse_file_change(entry)
            path = self._relative_or_raw(item.path)
            new_path = self._relative_or_raw(item.new_path) if item.new_path else ""
            if not path or (item.new_path and not new_path):
                errors.append(f"Ruta fuera del proyecto o invalida en edits: {item.new_path or item.path}")
                continue
            if item.edits_error:
                errors.append(f"{path}: {item.edits_error}")
                continue
            produced = self._materialize_json_edits(item, path, new_path, errors)
            materialized_changes.extend(change.to_dict() for change in produced)
        if errors:
            return proposed_patch, tuple(errors)
        return {**proposed_patch, "changes": materialized_changes}, ()

    def _extract_surgical_and_markdown(self, response_text: str, errors: list[str]) -> list[ProposedFileChange]:
        """Bloques SEARCH/REPLACE + (si los hay) bloques `path=` de archivo completo en la misma respuesta."""
        parsed = surgical_edits.parse_surgical_blocks(response_text)
        errors.extend(parsed.errors)
        if parsed.errors:
            return []
        blocks: list[surgical_edits.SurgicalBlock] = []
        for block in parsed.blocks:
            relative = self._relative_or_raw(block.path)
            new_relative = self._relative_or_raw(block.new_path) if block.new_path else ""
            if not relative or (block.new_path and not new_relative):
                errors.append(f"Ruta fuera del proyecto o invalida en SEARCH/REPLACE: {block.new_path or block.path}")
                continue
            blocks.append(replace(block, path=relative, new_path=new_relative))
        if errors:
            return []
        surgical = self._materialize_blocks(blocks, errors)
        if errors or not surgical:
            return []
        full_files = self._extract_markdown_changes(response_text)
        touched = {change.path for change in surgical} | {change.new_path for change in surgical if change.new_path}
        clashes = sorted({change.path for change in full_files if change.path in touched})
        if clashes:
            errors.append(
                f"{', '.join(clashes)}: aparece a la vez en bloques SEARCH/REPLACE y en un bloque de archivo completo; "
                "usa solo uno por archivo."
            )
            return []
        return [*surgical, *full_files]

    def _materialize_blocks(
        self, blocks: list[surgical_edits.SurgicalBlock], errors: list[str]
    ) -> list[ProposedFileChange]:
        outcome = surgical_edits.materialize_blocks(
            blocks,
            read_text=self._read_text_for_edit,
            redact=redact_sensitive_text,
            show_snippet=lambda path: not ProjectRiskPolicy.is_sensitive_path(path),
        )
        if outcome.errors:
            errors.extend(outcome.errors)
            return []
        return [
            ProposedFileChange(
                path=file.path,
                content=file.content,
                language=Path(file.new_path or file.path).suffix.lower().lstrip(".") or "text",
                operation=normalize_patch_operation(file.operation),
                new_path=file.new_path,
                reason="; ".join(file.notes),
            )
            for file in outcome.files
        ]

    def _read_text_for_edit(self, relative_path: str) -> str | None:
        """Texto actual del archivo para materializar un SEARCH/REPLACE (None si no existe)."""
        return self._guarded_read_text(relative_path, max_bytes=MAX_SURGICAL_FILE_BYTES)

    def _extract_markdown_changes(self, response_text: str) -> list[ProposedFileChange]:
        changes: list[ProposedFileChange] = []
        seen_paths: set[str] = set()
        for match in CODE_BLOCK_RE.finditer(response_text):
            info = (match.group("info") or "").strip()
            code = match.group("code") or ""
            if surgical_edits.has_surgical_markers(code):
                continue  # el fence contiene SEARCH/REPLACE: no es un archivo completo
            path = self._path_from_block(match, response_text, info, code)
            if not path:
                continue
            relative = self._relative_or_raw(path)
            if not relative:
                continue
            if relative in seen_paths:
                return []
            seen_paths.add(relative)
            content = self._clean_code(code)
            if not content.strip():
                continue
            changes.append(
                ProposedFileChange(
                    path=relative,
                    content=content,
                    language=self._language_from_info(info),
                )
            )
        return changes

    def _apply_change(
        self,
        change: ProposedFileChange,
        *,
        expected_base_hashes: Mapping[str, str] | None = None,
    ) -> PatchApplyResult:
        newline = None if expected_base_hashes is None else ""
        if change.operation == PatchOperation.CREATE:
            with self._guarded_parent(change.path, create_parents=True) as guard:
                try:
                    guard.atomic_write_text(change.content, encoding="utf-8", exist_ok=False, newline=newline)
                except FileExistsError as exc:
                    raise FileExistsError(f"El archivo ya existe: {change.path}") from exc
            return PatchApplyResult(
                (change.path,),
                (change.path,),
                (),
                {change.path: ""},
                {change.path: _written_digest(change.content, newline)},
            )
        if change.operation == PatchOperation.REPLACE:
            with self._guarded_parent(change.path, create_parents=True) as guard:
                before = ""

                def before_replace() -> None:
                    nonlocal before
                    before = _check_patch_base(guard, change.path, expected_base_hashes)

                existed = guard.atomic_write_text(
                    change.content,
                    encoding="utf-8",
                    exist_ok=True,
                    newline=newline,
                    before_replace=before_replace,
                )
            return PatchApplyResult(
                applied_paths=(change.path,),
                created_paths=() if existed else (change.path,),
                updated_paths=(change.path,) if existed else (),
                pre_hashes={change.path: before},
                post_hashes={change.path: _written_digest(change.content, newline)},
            )
        if change.operation == PatchOperation.DELETE:
            try:
                with self._guarded_parent(change.path, create_parents=False) as guard:
                    before = _check_patch_base(guard, change.path, expected_base_hashes)
                    guard.unlink_leaf()
            except FileNotFoundError as exc:
                raise FileNotFoundError(f"No existe el archivo a borrar: {change.path}") from exc
            return PatchApplyResult((change.path,), (), (change.path,), {change.path: before}, {change.path: ""})
        if change.operation == PatchOperation.RENAME:
            if not change.new_path:
                raise ValueError(f"Falta new_path para rename: {change.path}")
            with ExitStack() as stack:
                try:
                    src_guard: GuardedParent = stack.enter_context(
                        self._guarded_parent(change.path, create_parents=False)
                    )
                    src_guard.stat_leaf(allow_missing=False)
                except FileNotFoundError as exc:
                    raise FileNotFoundError(f"No existe el archivo a renombrar: {change.path}") from exc
                dst_guard: GuardedParent = stack.enter_context(
                    self._guarded_parent(change.new_path, create_parents=True)
                )
                try:
                    source_digest = _check_patch_base(src_guard, change.path, expected_base_hashes)
                    destination_digest = _check_patch_base(dst_guard, change.new_path, expected_base_hashes)
                    src_guard.rename_to(dst_guard, content=change.content, overwrite=False)
                except FileExistsError as exc:
                    raise FileExistsError(f"El destino del rename ya existe: {change.new_path}") from exc
            return PatchApplyResult(
                applied_paths=tuple(dict.fromkeys((change.path, change.new_path))),
                created_paths=(change.new_path,),
                updated_paths=(change.path,),
                pre_hashes={change.path: source_digest, change.new_path: destination_digest},
                post_hashes={
                    change.path: "",
                    change.new_path: _written_digest(change.content, None) if change.content.strip() else source_digest,
                },
            )
        raise ValueError(f"Operacion de patch no soportada: {change.operation}")

    def _snapshot_paths_for_change(self, change: ProposedFileChange) -> tuple[str, ...]:
        if change.operation == PatchOperation.RENAME and change.new_path:
            return tuple(dict.fromkeys((change.path, change.new_path)))
        return (change.path,)

    def _preview_label(self, change: ProposedFileChange) -> str:
        if change.operation == PatchOperation.CREATE:
            return f"crear: {change.path}"
        if change.operation == PatchOperation.DELETE:
            return f"borrar: {change.path}"
        if change.operation == PatchOperation.RENAME:
            return f"renombrar: {change.path} -> {change.new_path}"
        action = "crear" if not self._path_exists(change.path) else "actualizar"
        return f"{action}: {change.path}"

    def _relative_or_raw(self, path: str) -> str:
        return patcher_paths.relative_or_raw(self.project_context, path)

    def _path_from_block(self, match, response_text: str, info: str, code: str) -> str:
        return patcher_paths.path_from_block(match, response_text, info, code)

    @staticmethod
    def _clean_path(raw_path: str) -> str:
        return patcher_paths.clean_path(raw_path)

    @staticmethod
    def _language_from_info(info: str) -> str:
        tokens = [token for token in info.split() if token]
        for token in tokens:
            if token.startswith(("path=", "file=", "target=")):
                continue
            return token.strip()
        return "text"

    @staticmethod
    def _clean_code(code: str) -> str:
        lines = code.splitlines(keepends=True)
        if lines and INLINE_PATH_RE.match(lines[0]):
            code = "".join(lines[1:])
        return code if code.endswith("\n") else f"{code}\n"
