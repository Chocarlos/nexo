"""Proyeccion visual de las misiones autonomas de una conversacion (feature ``missions_view``).

En Desktop una mision es un turno de chat en modo AUTONOMOUS: ``MissionController.run``
crea y persiste un ``AgentMission`` (fases, plan, aprobaciones, resumen final) y delega en
un job de turno enlazado por ``artifacts.mission_id`` (todos, observaciones y estado fino).
Este modulo es el unico escritor de ``mission.snapshot``: proyecta esos dos registros
reales en un DTO acotado y redactado. ``MissionTracker`` lo emite en vivo durante el turno
(cada guardado de la mision y cada evento del worker del turno, coalescidos) y guarda en el
directorio de la conversacion que misiones le pertenecen, para que ``mission.get`` las
recupere tras reiniciar el sidecar. No inventa datos: lo que el runtime no registra (envios
cloud o aprobaciones automaticas por mision) viaja como ``null``.
"""

from __future__ import annotations

import json
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from nexo.redaction import redact_sensitive_text
from nexo.run_tree import build_run_tree_from_jobs
from nexo.storage import atomic_write_json

TERMINAL_MISSION_STATUSES = frozenset({"completed", "partially_completed", "blocked", "failed", "cancelled"})
# Fases que solo existen mientras el turno trabaja: si el turno ya no corre, la mision quedo a medias.
RUNNING_MISSION_STATUSES = frozenset(
    {"created", "understanding", "planning", "gathering_context", "executing", "patching", "validating", "repairing"}
)
MAX_STEPS = 50
MAX_TREE_NODES = 200
MAX_PATHS = 50
MAX_INDEX = 50
INDEX_FILE = "missions.json"
_MIN_INTERVAL_SECONDS = 0.25


def _text(value: object, limit: int = 300) -> str:
    return redact_sensitive_text(str(value or ""), limit)


def _step_state(status: str) -> str:
    return {"done": "done", "skipped": "done", "running": "running", "failed": "failed", "blocked": "failed"}.get(
        status, "pending"
    )


def _tree_state(status: str) -> str:
    lowered = str(status or "").lower()
    if lowered in {"done", "completed", "ok", "success", "skipped"}:
        return "done"
    if lowered in {"failed", "error", "blocked", "cancelled", "rejected"}:
        return "failed"
    if lowered in {"running", "planning", "validating", "repairing", "in_progress", "executing"}:
        return "running"
    return "pending"


def _flatten(node: dict[str, Any], depth: int, out: list[dict[str, Any]]) -> None:
    if len(out) >= MAX_TREE_NODES:
        return
    out.append(
        {
            "title": _text(node.get("label") or node.get("objective") or node.get("id"), 220),
            "detail": _text(node.get("type"), 40) or None,
            "state": _tree_state(str(node.get("status", ""))),
            "depth": min(depth, 8),
        }
    )
    for child in node.get("children", ()) or ():
        if isinstance(child, dict):
            _flatten(child, depth + 1, out)


def linked_job(runtime: Any, mission_id: str, hint: str = "") -> Any:
    """Job del turno enlazado a la mision (``artifacts.mission_id``), o None."""

    if runtime is None:
        return None
    if hint:
        try:
            job = runtime.get_job(hint)
            if isinstance(job.artifacts, dict) and job.artifacts.get("mission_id") == mission_id:
                return job
        except Exception:  # noqa: BLE001 - el job pudo purgarse
            pass
    try:
        jobs = runtime.list_jobs()
    except Exception:  # noqa: BLE001 - store corrupto: la mision se proyecta sin job
        return None
    linked = [job for job in jobs if isinstance(job.artifacts, dict) and job.artifacts.get("mission_id") == mission_id]
    return max(linked, key=lambda job: job.updated_at) if linked else None


def project_mission(mission: Any, job: Any, *, turn_id: str, active: bool) -> dict[str, Any]:
    """DTO ``MissionProjection`` desde el ``AgentMission`` persistido y su job de turno."""

    artifacts = job.artifacts if job is not None and isinstance(job.artifacts, dict) else {}
    todos: list[Any] = []
    if job is not None:
        from nexo.mission_todo import update_todos_for_job

        todos = list(update_todos_for_job(job))
    steps = [
        {
            "title": _text(todo.title, 220),
            "detail": _text(todo.evidence, 200) or None,
            "state": _step_state(todo.status),
        }
        for todo in todos[:MAX_STEPS]
    ]
    tree: list[dict[str, Any]] = []
    if job is not None:
        for node in build_run_tree_from_jobs((job,), limit=1)["jobs"]:
            _flatten(node, 0, tree)
    limit = artifacts.get("max_decision_steps")
    pending_approvals = sum(1 for approval in mission.approvals_required if str(approval.status) == "pending")
    if job is not None and (job.status == "awaiting_approval" or job.requires_approval):
        pending_approvals = max(pending_approvals, 1)
    worktree = artifacts.get("worktree") if isinstance(artifacts.get("worktree"), dict) else None
    status = str(mission.status)
    # Un job cancelado o detenido en una frontera humana no sigue ejecutando
    # la mision persistida. El controlador puede haber terminado su turno antes
    # del conductor, asi que su registro anterior no es autoridad sobre el job.
    if job is not None and job.status in {
        "cancelled",
        "failed",
        "blocked",
        "awaiting_approval",
        "awaiting_user_decision",
    }:
        status = "blocked" if job.status == "awaiting_user_decision" else job.status
    return {
        "mission_id": _text(mission.mission_id, 64),
        "turn_id": _text(turn_id, 120),
        "job_id": _text(job.job_id, 64) if job is not None else None,
        "goal": _text(mission.objective, 500),
        "status": _text(status, 40),
        "phase": _text(status if status != mission.status else mission.current_phase or status, 40),
        "mode": _text(mission.mission_mode, 40) or None,
        "active": bool(active) and status in RUNNING_MISSION_STATUSES,
        "started_at": _text(mission.created_at, 40),
        "updated_at": _text(max(mission.updated_at, job.updated_at) if job is not None else mission.updated_at, 40),
        "steps": steps,
        "steps_done": sum(1 for step in steps if step["state"] == "done"),
        "step_limit": limit if type(limit) is int and limit > 0 else None,
        "tree": tree,
        "approvals_pending": pending_approvals,
        "approvals_auto": None,
        "cloud_sends": None,
        "files_modified": [_text(path, 600) for path in mission.files_modified[:MAX_PATHS]],
        "tests_run": [_text(item, 300) for item in mission.tests_run[:20]],
        "worktree": _text(worktree.get("name") or worktree.get("path"), 300) or None if worktree else None,
        "summary": _text(mission.final_summary, 1200) or None,
        "blocked_reason": _text(mission.blocked_reason or (job.blocked_reason if job is not None else ""), 300) or None,
    }


def _index_path(engine: Any, conversation_id: str) -> Path | None:
    store = getattr(engine, "conversation_scope_store", None)
    if store is None:
        return None
    try:
        return Path(store.conversation_dir(conversation_id)) / INDEX_FILE
    except Exception:  # noqa: BLE001 - id invalido: sin persistencia
        return None


def read_index(engine: Any, conversation_id: str) -> list[dict[str, str]]:
    path = _index_path(engine, conversation_id)
    if path is None or not path.is_file():
        return []
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return []
    rows = payload.get("missions", []) if isinstance(payload, dict) else []
    return [
        {
            "mission_id": str(row["mission_id"]),
            "turn_id": str(row.get("turn_id", "")),
            "missions_dir": str(row["missions_dir"]),
        }
        for row in rows
        if isinstance(row, dict) and isinstance(row.get("mission_id"), str) and isinstance(row.get("missions_dir"), str)
    ][-MAX_INDEX:]


def remember(engine: Any, conversation_id: str, mission_id: str, turn_id: str, missions_dir: Path) -> None:
    path = _index_path(engine, conversation_id)
    if path is None:
        return
    rows = [row for row in read_index(engine, conversation_id) if row["mission_id"] != mission_id]
    rows.append({"mission_id": mission_id, "turn_id": turn_id, "missions_dir": str(missions_dir)})
    atomic_write_json(path, {"version": 1, "missions": rows[-MAX_INDEX:]})


def latest_projection(engine: Any, conversation_id: str, *, active_turn: str = "") -> dict[str, Any] | None:
    """Ultima mision de la conversacion, leida de disco (sirve tras reiniciar el sidecar)."""

    from nexo.autonomy import load_mission

    data_root = getattr(getattr(engine, "conversation_scope_store", None), "data_root", None)
    for row in reversed(read_index(engine, conversation_id)):
        directory = Path(row["missions_dir"]).resolve()
        # El indice es privado, pero solo se leen misiones dentro del data root de Nexo.
        if data_root is None or not directory.is_relative_to(Path(data_root).resolve()):
            continue
        mission = load_mission(directory, row["mission_id"])
        if mission is None:
            continue
        job = linked_job(getattr(engine, "agent_runtime", None), mission.mission_id)
        return _settled(project_mission(mission, job, turn_id=row["turn_id"], active=row["turn_id"] == active_turn))
    return None


def _settled(projection: dict[str, Any]) -> dict[str, Any]:
    """Una mision que ya no avanza pero quedo en fase de trabajo se presenta como interrumpida."""
    if not projection["active"] and projection["status"] in RUNNING_MISSION_STATUSES:
        projection["status"] = "interrupted"
    return projection


class MissionTracker:
    """Emite ``mission.snapshot`` en vivo durante un turno y registra la mision en la conversacion.

    Solo observa: se engancha a ``MissionController.listeners`` del engine de ESTA conversacion y
    a los eventos del ``EventBus`` emitidos por el hilo del turno. Las emisiones se coalescen
    (como mucho una cada 250 ms salvo cambios de fase); lo que llega dentro de la ventana sale al
    cerrarla y la ultima emision siempre es la de ``finish``. Calcular y emitir van bajo el mismo
    lock, asi que ninguna emision diferida puede adelantar a la final.
    """

    def __init__(self, engine: Any, conversation_id: str, turn_id: str, emit: Callable[[dict[str, Any]], None]) -> None:
        self.engine = engine
        self.conversation_id = conversation_id
        self.turn_id = turn_id
        self.emit = emit
        self.thread = threading.get_ident()
        self.lock = threading.RLock()
        self.mission: Any = None
        self.job_hint = ""
        self.last_payload: dict[str, Any] | None = None
        self.last_emit = 0.0
        self.finished = False
        self.trailing: threading.Timer | None = None
        self.controller = getattr(engine, "mission_controller", None)
        self.bus = getattr(engine, "event_bus", None)
        if self.controller is not None and hasattr(self.controller, "listeners"):
            self.controller.listeners.append(self.on_mission)
        if self.bus is not None:
            self.bus.subscribe("*", self.on_event)

    def on_mission(self, mission: Any) -> None:
        if threading.get_ident() != self.thread:
            return
        with self.lock:
            previous = self.mission
            first = previous is None or previous.mission_id != mission.mission_id
            phase_changed = previous is None or first or previous.current_phase != mission.current_phase
            self.mission = mission
        if first and self.controller is not None:
            remember(
                self.engine, self.conversation_id, mission.mission_id, self.turn_id, Path(self.controller.missions_dir)
            )
        self.publish(force=phase_changed)

    def on_event(self, event: Any) -> None:
        if threading.get_ident() != self.thread or self.mission is None:
            return
        job_id = str(getattr(event, "job_id", "") or "")
        if job_id and not self.job_hint:
            self.job_hint = job_id
        self.publish(force=False)

    def publish(self, *, force: bool, active: bool = True) -> None:
        with self.lock:
            mission = self.mission
            if mission is None or (self.finished and active):
                return
            now = time.monotonic()
            wait = _MIN_INTERVAL_SECONDS - (now - self.last_emit)
            if not force and wait > 0:
                if self.trailing is None:
                    self.trailing = threading.Timer(wait, self._flush)
                    self.trailing.daemon = True
                    self.trailing.start()
                return
            try:
                job = linked_job(getattr(self.engine, "agent_runtime", None), mission.mission_id, self.job_hint)
                if job is not None:
                    self.job_hint = job.job_id
                payload = _settled(project_mission(mission, job, turn_id=self.turn_id, active=active))
            except Exception:  # noqa: BLE001 - la proyeccion nunca tumba el turno
                return
            if payload == self.last_payload:
                return
            self.last_payload = payload
            self.last_emit = now
            self.emit({"type": "mission.snapshot", "conversation_id": self.conversation_id, "mission": payload})

    def _flush(self) -> None:
        with self.lock:
            self.trailing = None
        self.publish(force=True)

    def snapshot(self) -> dict[str, Any] | None:
        with self.lock:
            return dict(self.last_payload) if self.last_payload is not None else None

    def finish(self) -> None:
        with self.lock:
            self.finished = True
            if self.trailing is not None:
                self.trailing.cancel()
                self.trailing = None
        if self.controller is not None and hasattr(self.controller, "listeners"):
            try:
                self.controller.listeners.remove(self.on_mission)
            except ValueError:
                pass
        if self.bus is not None:
            self.bus.unsubscribe("*", self.on_event)
        self.publish(force=True, active=False)
