"""Observaciones del turno: datos reales, acotados y sin contenido de archivos."""

from __future__ import annotations

import logging
import threading
import time
from collections.abc import Callable
from dataclasses import replace
from typing import Any, TypedDict

import nexo.bridge.events as events
from nexo.bridge.recovery import bind_checkpoint
from nexo.bridge.restore_points import save_restore_points
from nexo.event_bus import AgentEvent
from nexo.mission_mode import MissionMode
from nexo.patch_hunks import DIFF_CHAR_LIMIT, render_unified
from nexo.patch_record import PatchRecord, hash_paths
from nexo.patcher import PatchSnapshot, RepoPatcher, SnapshotEntry
from nexo.redaction import redact_sensitive_text
from nexo.turn_history import MAX_TRACE_PHASES, MAX_TRACE_TOOLS

LOGGER = logging.getLogger(__name__)


class _TurnLayerRequired(TypedDict):
    id: str
    summary: str
    facts: list[str]


class TurnLayer(_TurnLayerRequired, total=False):
    # Texto fijo como codigo estable (el renderer lo traduce); count acompana a tool_results.
    code: str
    count: int


class ToolCallDetails(TypedDict, total=False):
    args: dict[str, object]
    duration_ms: int | None


class ContextUsageDetails(TypedDict, total=False):
    context_used_tokens: int | None
    context_limit_tokens: int | None


class TurnDetails(ContextUsageDetails):
    mission_mode: str | None
    context_paths: list[str]
    risk_class: str | None
    risk_reason: str | None
    patch_id: str | None
    changed_paths: list[str]
    rollback_available: bool
    diff: str | None
    layers: list[TurnLayer]


def _text(value: object, limit: int = 1000) -> str:
    return redact_sensitive_text(value, limit) if isinstance(value, str) else ""


def snapshot_belongs(request: dict[str, Any], patches: dict[str, Any], lock: Any) -> bool:
    args = request.get("args", {})
    patch_id = args.get("patch_id") if isinstance(args, dict) else None
    with lock:
        return isinstance(patch_id, str) and patch_id in patches


def turn_details_event(observer: TurnObserver, patches: dict[str, Any], lock: Any) -> dict[str, Any]:
    try:
        details = observer.finish()
        if details["patch_id"]:
            with lock:
                patches[details["patch_id"]] = {"turn_id": observer.turn_id, "details": details}
                while len(patches) > 64:
                    patches.pop(next(iter(patches)))
                saved_points = dict(patches)
            save_restore_points(observer.engine, observer.conversation_id, saved_points)
        return {
            "type": "turn.details",
            "conversation_id": observer.conversation_id,
            "turn_id": observer.turn_id,
            "details": details,
        }
    except Exception:  # noqa: BLE001 - observability cannot prevent pool cleanup
        return events.error("No se pudo obtener el detalle del turno", conversation_id=observer.conversation_id)


def refresh_turn_details(
    engine: Any, patches: dict[str, Any], patch_id: object, conversation_id: str, emit: Callable
) -> None:
    """Actualiza el diff y el restore disponible tras una reversion parcial."""
    if not isinstance(patch_id, str):
        return
    prior = patches.get(patch_id)
    patcher = getattr(engine, "patcher", None)
    if not prior or not isinstance(patcher, RepoPatcher) or patcher.record_store is None:
        return
    record = patcher.record_store.get(patch_id)
    snapshot = patcher.snapshot_store.get(patch_id) if patcher.snapshot_store else None
    if record is None or snapshot is None:
        return
    updated = dict(prior["details"])
    updated["rollback_available"] = record.rollback_available
    current_head = record.expected_current_hash
    updated["diff"] = _patch_diff(patcher, snapshot, current_head)
    updated["changed_paths"] = [
        path for path in record.affected_paths if record.pre_patch_hash.get(path) != current_head.get(path)
    ]
    prior["details"] = updated
    save_restore_points(engine, conversation_id, patches)
    emit({"type": "turn.details", "conversation_id": conversation_id, "turn_id": prior["turn_id"], "details": updated})


class SessionSnapshots:
    """Snapshots en RAM, acotados; nunca activa la persistencia opt-in."""

    def __init__(self) -> None:
        self.snapshots: dict[str, PatchSnapshot] = {}
        self.lock = threading.RLock()

    def put(self, patch_id: str, snapshot: PatchSnapshot) -> None:
        with self.lock:
            self.snapshots[patch_id] = snapshot
            while (
                len(self.snapshots) > 64
                or sum(len(entry.content) for item in self.snapshots.values() for entry in item.entries)
                > 16 * 1024 * 1024
            ):
                self.snapshots.pop(next(iter(self.snapshots)))

    def get(self, patch_id: str) -> PatchSnapshot | None:
        with self.lock:
            return self.snapshots.get(patch_id)


class TurnSnapshots:
    """Delegado temporal que captura los parches de este worker, sin monkeypatch."""

    def __init__(self, delegate: Any, observer: TurnObserver) -> None:
        self.delegate = delegate
        self.observer = observer
        self.records: list[PatchRecord] = []
        self.overflow = False

    def put(self, patch_id: str, snapshot: PatchSnapshot) -> None:
        self.delegate.put(patch_id, snapshot)
        patcher = self.observer.engine.patcher
        record = patcher.record_store.get(patch_id) if patcher.record_store else None
        if record and self.observer.accepts_worker(record.job_id):
            if len(self.records) < 64:
                record = replace(record, turn_id=self.observer.turn_id)
                if patcher.record_store is not None:
                    patcher.record_store.record(record, event="turn_linked")
                self.records.append(record)
            else:
                self.overflow = True

    def get(self, patch_id: str) -> PatchSnapshot | None:
        return self.delegate.get(patch_id)

    def consolidate(self, patcher: RepoPatcher) -> PatchRecord | None:
        if not self.records:
            return None
        if len(self.records) == 1 and not self.overflow:
            return patcher.record_store.get(self.records[0].patch_id) if patcher.record_store else self.records[0]
        entries: dict[str, SnapshotEntry] = {}
        pre: dict[str, str] = {}
        post: dict[str, str] = {}
        complete = not self.overflow
        preserve_line_endings = True
        for record in self.records:
            snapshot = self.delegate.get(record.patch_id)
            complete = complete and snapshot is not None
            preserve_line_endings = preserve_line_endings and bool(snapshot and snapshot.preserve_line_endings)
            for path, digest in record.pre_patch_hash.items():
                if path in post and digest != post[path]:
                    complete = False
                pre.setdefault(path, digest)
            post.update(record.post_patch_hash)
            for entry in snapshot.entries if snapshot else ():
                entries.setdefault(entry.path, entry)
        paths = tuple(post)
        complete = (
            complete and len(paths) <= 100 and hash_paths(patcher.project_context.profile.root_path, paths) == post
        )
        merged = PatchRecord.create(
            mission_id=self.records[-1].mission_id,
            affected_paths=paths,
            pre_patch_hash=pre,
            post_patch_hash=post,
            risk_class=" / ".join(dict.fromkeys(record.risk_class for record in self.records)),
            risk_reason="; ".join(dict.fromkeys(record.risk_reason for record in self.records if record.risk_reason)),
            applied_by="desktop_turn",
            job_id=self.records[-1].job_id,
            turn_id=self.observer.turn_id,
            tool_name="turn_aggregate",
            rollback_scope=paths if complete else (),
        )
        if not complete:
            merged = replace(merged, rollback_available=False)
        if patcher.record_store:
            patcher.record_store.record(merged, event="turn_aggregate")
        if complete:
            self.delegate.put(
                merged.patch_id,
                PatchSnapshot(tuple(entries.values()), preserve_line_endings=preserve_line_endings),
            )
        return merged


def _patch_diff(patcher: RepoPatcher, snapshot: PatchSnapshot, post_hashes: dict[str, str]) -> str | None:
    root = patcher.project_context.profile.root_path
    if hash_paths(root, snapshot.paths) != post_hashes:
        return None
    sections: list[str] = []
    for entry in snapshot.entries[:100]:
        target = patcher._absolute_path(entry.path)
        after = target.read_text(encoding="utf-8") if target.exists() else ""
        sections.extend(render_unified(entry.content, after, fromfile=f"a/{entry.path}", tofile=f"b/{entry.path}"))
    return _text("\n".join(sections), DIFF_CHAR_LIMIT) or None


class TurnObserver:
    """Solo acepta eventos sincronos del worker de esta conversacion.

    El bus puede ser compartido entre engines. Nunca se atribuyen lecturas de
    otro worker ni se reutilizan snapshots del turno anterior.
    """

    def __init__(self, engine: Any, conversation_id: str, turn_id: str, emit: Callable[[dict[str, Any]], None]) -> None:
        self.engine = engine
        self.conversation_id = conversation_id
        self.turn_id = turn_id
        self.emit = emit
        self.thread = threading.get_ident()
        self.lock = threading.RLock()
        self.active = True
        self.bus = getattr(engine, "event_bus", None)
        self.old_pipeline = getattr(engine, "last_pipeline_run", None)
        self.old_patch = getattr(getattr(engine, "patcher", None), "last_record", None)
        patcher = getattr(engine, "patcher", None)
        if isinstance(patcher, RepoPatcher) and patcher.snapshot_store is None:
            patcher.snapshot_store = SessionSnapshots()
        self.snapshots = TurnSnapshots(patcher.snapshot_store, self) if isinstance(patcher, RepoPatcher) else None
        if self.snapshots is not None and isinstance(patcher, RepoPatcher):
            patcher.snapshot_store = self.snapshots
        self.old_job = getattr(getattr(engine, "response_cycle", None), "current_job_id", "")
        self.paths: list[str] = []
        self.tool_count = 0
        self._history_start = time.time_ns() // 1_000_000
        self._history_phases: list[dict[str, object]] = []
        self._history_tools: list[dict[str, object]] = []
        if self.bus is not None:
            self.bus.subscribe("tool_evidence_recorded", self.on_evidence)

    def accepts_worker(self, job_id: str) -> bool:
        current_job = getattr(getattr(self.engine, "response_cycle", None), "current_job_id", "")
        return self.active and (
            threading.get_ident() == self.thread
            or bool(job_id and current_job != self.old_job and job_id == current_job)
        )

    def checkpoint_shutdown(self) -> None:
        # El puntero global del runtime puede referirse a una mision de fondo.
        job_id = getattr(getattr(self.engine, "response_cycle", None), "current_job_id", "")
        if not isinstance(job_id, str) or not job_id or job_id == self.old_job:
            return
        runtime = getattr(self.engine, "agent_runtime", None)
        checkpoint = getattr(runtime, "checkpoint_interrupted_job", None)
        if not callable(checkpoint):
            return
        try:
            job = checkpoint(job_id=job_id)
            scope = getattr(self.engine, "conversation_scope", None)
            store = getattr(self.engine, "conversation_scope_store", None)
            if job is not None and scope is not None and store is not None:
                bind_checkpoint(self.engine, job)
                self.engine.conversation_scope = store.update(
                    self.conversation_id, lambda current: replace(current, interrupted_job_id=job_id)
                )
        except Exception as exc:  # noqa: BLE001 - el cierre debe soltar el engine aun con storage caido
            LOGGER.error("No se pudo guardar la interrupcion al cerrar: %s", type(exc).__name__)

    def on_evidence(self, event: AgentEvent) -> None:
        with self.lock:
            if self.accepts_worker(event.job_id):
                self._on_evidence(event)

    def remember_phase(self, stage: str, message: str, iteration: int) -> None:
        with self.lock:
            if self.active:
                self._history_phases.append(
                    {
                        "stage": _text(stage, 64),
                        "message": _text(message, 240),
                        "iteration": iteration,
                        "at": time.time_ns() // 1_000_000,
                    }
                )
                del self._history_phases[:-MAX_TRACE_PHASES]

    def history_trace(self, status: str) -> dict[str, object]:
        with self.lock:
            return {
                "turn_id": self.turn_id,
                "status": status,
                "started_at": self._history_start,
                "ended_at": time.time_ns() // 1_000_000,
                "phases": list(self._history_phases),
                "tools": list(self._history_tools),
            }

    def _on_evidence(self, event: AgentEvent) -> None:
        if not self.active:
            return
        name = _text(event.payload.get("tool_name"), 128)
        if not name or name == "response_guard":
            return
        self.tool_count += 1
        path = _text(event.payload.get("path"))
        if path and name in {
            "read_file",
            "read_many_files",
            "retrieve_context",
            "search_repo",
            "search_files",
            "inspect_project",
        }:
            self.paths.append(path)
        evidence = event.ephemeral_payload.get("evidence", {})
        output = _text(evidence.get("output_excerpt"), 900) if isinstance(evidence, dict) else ""
        args = evidence.get("sanitized_input", {}) if isinstance(evidence, dict) else {}
        duration = evidence.get("duration_ms") if isinstance(evidence, dict) else None
        self._history_tools.append(
            {
                "name": name,
                "status": _text(event.payload.get("status"), 64),
                "output": output[:480],
                "target": _text(args.get("path"), 180) if isinstance(args, dict) else "",
                "duration_ms": duration,
                "at": time.time_ns() // 1_000_000,
            }
        )
        del self._history_tools[:-MAX_TRACE_TOOLS]
        self.emit(
            events.tool_result(
                self.conversation_id,
                None,
                name,
                {
                    "status": _text(event.payload.get("status"), 64),
                    "ok": event.payload.get("ok") is True,
                    "output": output,
                    "args": args,
                    "duration_ms": duration,
                    "artifacts": {"evidence_id": _text(event.payload.get("evidence_id"), 128)},
                },
                turn_id=self.turn_id,
            )
        )

    def finish(self) -> TurnDetails:
        with self.lock:
            self.active = False
        if self.bus is not None:
            self.bus.unsubscribe("tool_evidence_recorded", self.on_evidence)
        patcher = getattr(self.engine, "patcher", None)
        if isinstance(patcher, RepoPatcher) and self.snapshots is not None and patcher.snapshot_store is self.snapshots:
            patcher.snapshot_store = self.snapshots.delegate
        layers: list[TurnLayer] = []
        pipeline = getattr(self.engine, "last_pipeline_run", None)
        if pipeline is not None and pipeline is not self.old_pipeline:
            self.paths.extend(_text(path) for path in getattr(pipeline, "executed_read_targets", ()))
            plan = getattr(pipeline, "plan", None)
            steps = [_text(step) for step in getattr(plan, "steps", ())][:100]
            if steps:
                layers.append({"id": "turn", "summary": "Plan del runtime", "code": "plan", "facts": steps})
        mode = None
        risk = None
        reason = None
        used = limit = None
        job_id = getattr(getattr(self.engine, "response_cycle", None), "current_job_id", "")
        runtime = getattr(self.engine, "agent_runtime", None)
        if isinstance(job_id, str) and job_id and job_id != self.old_job and runtime is not None:
            job = runtime.get_job(job_id)
            artifacts = getattr(job, "artifacts", {})
            if isinstance(artifacts, dict):
                used_raw, limit_raw = artifacts.get("context_used_tokens"), artifacts.get("context_limit_tokens")
                used = used_raw if type(used_raw) is int and 0 <= used_raw <= 10**9 else None
                limit = limit_raw if type(limit_raw) is int and 0 < limit_raw <= 10**9 else None
                value = artifacts.get("mission_mode")
                mode = value if isinstance(value, str) and value in {item.value for item in MissionMode} else None
                risk = _text(artifacts.get("risk_hint"), 128) or None
                reason = _text(getattr(job, "blocked_reason", "")) or None
                for key, layer in (("model_name", "model"), ("validation_status", "validation")):
                    value = _text(artifacts.get(key))
                    if value:
                        layers.append({"id": layer, "summary": value, "facts": []})
                bridge = artifacts.get("persistent_job_bridge")
                if isinstance(bridge, dict):
                    adapter = _text(bridge.get("prepass_action_adapter"))
                    if adapter:
                        layers.append({"id": "prepass", "summary": adapter, "facts": []})
                instruction = _text(artifacts.get("project_instruction_path"))
                if instruction:
                    layers.append(
                        {
                            "id": "memory",
                            "summary": "Instrucciones del proyecto",
                            "code": "instructions",
                            "facts": [instruction],
                        }
                    )
        patch = (
            self.snapshots.consolidate(patcher)
            if self.snapshots is not None and isinstance(patcher, RepoPatcher)
            else None
        )
        patch_id = None
        changed: list[str] = []
        rollback = False
        diff = None
        if patch is not None and getattr(patch, "patch_id", None) != getattr(self.old_patch, "patch_id", None):
            patch_id = _text(getattr(patch, "patch_id", ""), 128) or None
            changed = [_text(path) for path in getattr(patch, "affected_paths", ())][:100]
            patcher = getattr(self.engine, "patcher", None)
            store = getattr(patcher, "snapshot_store", None)
            snapshot = store.get(patch_id) if patch_id and store is not None else None
            rollback = getattr(patch, "rollback_available", False) is True and snapshot is not None
            if isinstance(patcher, RepoPatcher) and snapshot is not None:
                try:
                    diff = _patch_diff(patcher, snapshot, dict(patch.post_patch_hash))
                except (OSError, UnicodeError):
                    diff = None
            risk = _text(getattr(patch, "risk_class", ""), 128) or risk
            reason = _text(getattr(patch, "risk_reason", "")) or reason
            layers.append({"id": "changes", "summary": "Cambios aplicados", "code": "applied", "facts": changed})
        paths = list(dict.fromkeys(path for path in self.paths if path))[:100]
        if paths:
            layers.append({"id": "context", "summary": "Contexto usado", "code": "used", "facts": paths})
        if risk:
            layers.append({"id": "security", "summary": risk, "facts": [reason] if reason else []})
        if self.tool_count:
            layers.append(
                {
                    "id": "evidence",
                    "summary": f"{self.tool_count} resultados de herramientas",
                    "code": "tool_results",
                    "count": self.tool_count,
                    "facts": [],
                }
            )
        return {
            "context_used_tokens": used,
            "context_limit_tokens": limit,
            "mission_mode": mode,
            "context_paths": paths,
            "risk_class": risk,
            "risk_reason": reason,
            "patch_id": patch_id,
            "changed_paths": changed,
            "rollback_available": rollback,
            "diff": diff,
            "layers": layers,
        }
