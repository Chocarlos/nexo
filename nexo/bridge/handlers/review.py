"""Revision: worktrees, conflictos, estado git y puntos de restauracion de la conversacion.

``review.get`` es solo lectura. Reutiliza las fuentes reales del runtime: ``GitReader`` (git en modo
read-only endurecido), ``ConflictResolutionManager`` del ``AgentRuntime``, los jobs con
sus artefactos ``worktree``/``worktree_cleanup`` y los parches que esta conversacion
observo (los unicos que ``restore_patch`` acepta via ``tool.run``). Todo texto sale
redactado y acotado; nunca se envia contenido de archivos fuera de los diffs ya
redactados de ``turn.details``.

``review.worktree.remove`` es la unica mutacion: borra un worktree GESTIONADO
(``<repo>.worktrees/``) con ``git worktree remove`` sin ``--force``. Va en dos pasos:
el primero recalcula el plan y emite un grant no adivinable, de un solo uso, con TTL y
ligado a la conversacion y al argv exacto; solo el segundo, con ese grant y el token
escrito ``remove <nombre>``, ejecuta por ``SafeShellRunner`` (que vuelve a validar que la
ruta es gestionada). Se rechaza si la mision duena del worktree sigue activa.
"""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path
from typing import Any

import nexo.bridge.events as events
import nexo.bridge.protocol as protocol
from nexo.bridge.handlers import RequestContext, RequestHandler
from nexo.git_workflow import GitReader, is_managed_worktree_path, managed_worktree_root, plan_managed_worktree_remove
from nexo.http_handlers.http_action_grants import HttpActionGrantStore, http_action_digest
from nexo.jobs import JobStatus
from nexo.patch_record import hash_paths
from nexo.redaction import redact_sensitive_text
from nexo.risk_policy import RiskClass
from nexo.shell_runner import PendingAction

MAX_WORKTREES = 50
MAX_WORKTREE_STATUS = 20
MAX_CONFLICTS = 50
MAX_GIT_PATHS = 50
MAX_COMMITS = 10
MAX_JOBS_SCANNED = 200
PROJECT_NOT_OPEN = "project_not_open"
_TERMINAL_JOB_STATUSES = frozenset({JobStatus.COMPLETED.value, JobStatus.FAILED.value, JobStatus.CANCELLED.value})
_REMOVE_GRANT_KIND = "desktop_review_worktree_remove"
# En memoria del sidecar: reiniciar invalida confirmaciones pendientes (fail-closed).
_REMOVE_GRANTS = HttpActionGrantStore()


def _text(value: object, limit: int = 600) -> str:
    return redact_sensitive_text(str(value or ""), limit)


def _norm(value: object) -> str:
    raw = str(value or "").strip()
    if not raw:
        return ""
    try:
        return str(Path(raw).resolve()).lower()
    except OSError:
        return raw.lower()


def _job_worktrees(runtime: Any, root: Path) -> dict[str, dict[str, Any]]:
    """Indice ruta-normalizada -> datos del job que creo/uso ese worktree."""

    try:
        jobs = tuple(runtime.list_jobs())[:MAX_JOBS_SCANNED] if runtime is not None else ()
    except Exception:  # noqa: BLE001 - un store corrupto no oculta git
        jobs = ()
    try:
        managed = managed_worktree_root(root).resolve()
    except (OSError, ValueError):
        managed = None
    index: dict[str, dict[str, Any]] = {}
    for job in jobs:
        artifacts = job.artifacts if isinstance(getattr(job, "artifacts", None), dict) else {}
        worktree = artifacts.get("worktree")
        if not isinstance(worktree, dict):
            continue
        name = str(worktree.get("name", worktree.get("slug", "")) or "").strip()
        path = str(worktree.get("path", worktree.get("isolated_root", "")) or "").strip()
        if not path and name and managed is not None:
            path = str(managed / name)
        key = _norm(path)
        if not key or key in index:
            continue
        cleanup = artifacts.get("worktree_cleanup")
        index[key] = {
            "job_id": _text(job.job_id, 80),
            "mission": _text(job.objective, 240),
            "job_status": _text(job.status, 40),
            "_cleanup_pending": bool(artifacts.get("cancellation_cleanup_pending")),
            "cleanup": (
                {
                    "status": _text(cleanup.get("status", ""), 80),
                    "reason": _text(cleanup.get("reason", ""), 240),
                    "command": _text(
                        " ".join(str(item) for item in cleanup.get("argv", []) if isinstance(item, str))
                        if isinstance(cleanup.get("argv"), list)
                        else "",
                        600,
                    ),
                }
                if isinstance(cleanup, dict) and cleanup.get("status")
                else None
            ),
        }
    return index


def _worktree_rows(reader: GitReader, root: Path, runtime: Any) -> tuple[list[dict[str, Any]], bool]:
    worktrees = reader.worktrees()
    owners = _job_worktrees(runtime, root)
    rows: list[dict[str, Any]] = []
    for position, item in enumerate(worktrees[:MAX_WORKTREES]):
        row: dict[str, Any] = {
            **item.to_dict(),
            "job_id": None,
            "mission": None,
            "job_status": None,
            "cleanup": None,
            "changes": None,
            "removable": False,
        }
        row.update(owners.get(_norm(item.path), {}))
        row["removable"] = (
            not row.pop("_cleanup_pending", False)
            and not item.current
            and not item.bare
            and is_managed_worktree_path(root, item.path)
            and (row["job_status"] is None or row["job_status"] in _TERMINAL_JOB_STATUSES)
        )
        if not item.bare and position < MAX_WORKTREE_STATUS:
            try:
                status = item_status(item.path)
                row["changes"] = len(status.staged) + len(status.unstaged) + len(status.untracked)
            except Exception:  # noqa: BLE001 - un worktree roto no tumba la lista
                row["changes"] = None
        rows.append(row)
    return rows, len(worktrees) > MAX_WORKTREES


def item_status(path: str) -> Any:
    """Estado git de un worktree concreto (aislado para poder sustituirlo en tests)."""

    return GitReader(path).status()


def _git_summary(reader: GitReader) -> dict[str, Any]:
    status = reader.status()

    def cap(paths: tuple[str, ...]) -> list[str]:
        return [_text(path, 600) for path in paths[:MAX_GIT_PATHS]]

    return {
        "branch": _text(status.branch, 240),
        "staged": cap(status.staged),
        "unstaged": cap(status.unstaged),
        "untracked": cap(status.untracked),
        "truncated": any(len(group) > MAX_GIT_PATHS for group in (status.staged, status.unstaged, status.untracked)),
        "commits": [_text(line, 300) for line in reader.recent_commits(MAX_COMMITS)],
    }


def _conflict_rows(runtime: Any) -> list[dict[str, Any]]:
    manager = getattr(runtime, "conflict_resolution", None)
    if manager is None:
        return []
    rows: list[dict[str, Any]] = []
    for conflict in manager.list_conflicts()[-MAX_CONFLICTS:]:
        rows.append(
            {
                "id": _text(conflict.conflict_id, 120),
                "state": _text(conflict.state, 40),
                "conflict_type": _text(conflict.conflict_type, 80),
                "blocked_job_id": _text(conflict.blocked_job_id, 80),
                "conflicting_job_ids": [_text(item, 80) for item in conflict.conflicting_job_ids[:10]],
                "targets": [_text(item, 600) for item in conflict.affected_targets[:20]],
                "requested_mode": _text(conflict.requested_mode, 20),
                "existing_mode": _text(conflict.existing_mode, 20),
                "strategy": _text(conflict.strategy, 40),
                "created_at": _text(conflict.created_at, 40),
            }
        )
    rows.reverse()
    return rows


def _restore_points(session: Any, engine: Any) -> list[dict[str, Any]]:
    patcher = getattr(engine, "patcher", None)
    store = getattr(patcher, "record_store", None)
    points: list[dict[str, Any]] = []
    for patch_id, turn_id, details in session.observed_patches():
        record = None
        if store is not None:
            try:
                record = store.get(patch_id)
            except Exception:  # noqa: BLE001 - el indice puede estar corrupto
                record = None
        diff = details.get("diff")
        drifted: tuple[str, ...] = ()
        available = bool(details.get("rollback_available")) and (record is None or bool(record.rollback_available))
        if record is not None and patcher is not None:
            try:
                root = patcher.project_context.profile.root_path
                drifted = record.drifted_paths(hash_paths(root, record.affected_paths))
                available = available and not drifted
            except (OSError, RuntimeError, ValueError):
                available = False
        points.append(
            {
                "patch_id": _text(patch_id, 120),
                "turn_id": _text(turn_id, 120),
                "created_at": _text(getattr(record, "timestamp", ""), 40) or None,
                "risk_class": _text(details.get("risk_class") or getattr(record, "risk_class", ""), 80) or None,
                "changed_paths": [_text(path, 600) for path in details.get("changed_paths", [])[:100]],
                "rollback_available": available,
                "rollback_status": _text(getattr(record, "rollback_status", ""), 40) or None,
                "diff": diff if isinstance(diff, str) else None,
                **(
                    {"drifted_paths": [_text(path) for path in drifted[:100]], "subsequent_writer": "unknown"}
                    if drifted
                    else {}
                ),
            }
        )
    points.reverse()
    return points


def build_review_snapshot(context: RequestContext) -> dict[str, Any]:
    session = context.session()
    engine = session.engine
    root = Path(engine.project_context.profile.root_path).resolve()
    primary = context.scope().primary_working_directory
    runtime = getattr(engine, "agent_runtime", None)
    snapshot: dict[str, Any] = {
        "project_root": _text(root, 600),
        "git_available": False,
        "reason": None,
        "git": None,
        "worktrees": [],
        "worktrees_truncated": False,
        "conflicts": _conflict_rows(runtime),
        "restore_points": _restore_points(session, engine),
    }
    if primary is not None and Path(primary).resolve() != root:
        # La carpeta de trabajo aun no esta abierta como proyecto: el engine opera en su scratch
        # (que puede vivir dentro de otro repo) y su git no es el del usuario. Codigo estable.
        snapshot["reason"] = PROJECT_NOT_OPEN
        return snapshot
    reader = GitReader(root)
    try:
        if reader.current_branch() == "":
            raise ValueError("not a git repository")
        snapshot["git"] = _git_summary(reader)
        snapshot["worktrees"], snapshot["worktrees_truncated"] = _worktree_rows(reader, root, runtime)
        snapshot["git_available"] = True
    except Exception as exc:  # noqa: BLE001 - sin git la revision sigue mostrando parches y conflictos
        snapshot["reason"] = _text(f"{type(exc).__name__}: {exc}", 300)
    return snapshot


def _remove_worktree(context: RequestContext, request: Mapping[str, Any]) -> dict[str, Any]:
    if set(request) - {"type", "id", "conversation_id", "target", "approval_id", "confirmation_token"}:
        raise ValueError("Campos de limpieza de worktree no admitidos")
    target = request.get("target")
    if not isinstance(target, str) or not target.strip() or len(target) > 600:
        raise ValueError("target debe ser el nombre o la ruta de un worktree gestionado")
    engine = context.session().engine
    root = Path(engine.project_context.profile.root_path).resolve()
    primary = context.scope().primary_working_directory
    if primary is not None and Path(primary).resolve() != root:
        raise ValueError("La revision no pertenece al proyecto activo de la conversacion")
    plan = plan_managed_worktree_remove(root, target.strip())
    listed = {_norm(item.path): item for item in GitReader(root).worktrees()}
    existing = listed.get(_norm(plan.path))
    if existing is None or existing.current or existing.bare:
        raise ValueError("El worktree no existe o no se puede borrar desde la revision")
    owner = _job_worktrees(getattr(engine, "agent_runtime", None), root).get(_norm(plan.path))
    if owner is not None and (owner["job_status"] not in _TERMINAL_JOB_STATUSES or owner.get("_cleanup_pending")):
        raise ValueError("La mision duena del worktree sigue activa; cancelala o espera a que termine")
    token = f"remove {plan.name}"
    result: dict[str, Any] = {
        "target": _text(target.strip(), 600),
        "name": _text(plan.name, 160),
        "path": _text(plan.path, 600),
        "command": _text(plan.command_text, 600),
        "approval_id": None,
        "confirmation_token": None,
        "expires_at": None,
        "returncode": None,
        "stderr": None,
    }
    digest = http_action_digest(action_kind=_REMOVE_GRANT_KIND, argv=(context.conversation_id, *plan.argv))
    approval_id = request.get("approval_id")
    if approval_id is None:
        issued = _REMOVE_GRANTS.issue(action_kind=_REMOVE_GRANT_KIND, action_digest=digest)
        return {
            **result,
            "status": "approval_required",
            "approval_id": issued["grant_id"],
            "confirmation_token": token,
            "expires_at": issued["expires_at"],
        }
    if not isinstance(approval_id, str) or request.get("confirmation_token") != token:
        raise ValueError("Confirmacion estricta incorrecta para borrar el worktree")
    redeemed, reason = _REMOVE_GRANTS.redeem(grant_id=approval_id, action_kind=_REMOVE_GRANT_KIND, action_digest=digest)
    if not redeemed:
        raise ValueError(f"Aprobacion de borrado invalida ({reason}); vuelve a pedirla")
    pending = PendingAction(
        description=f"Borrar worktree gestionado desde Desktop: {plan.name}",
        argv=list(plan.argv),
        cwd=str(root),
        requires_confirmation=True,
        origin="user",
        risk_class=RiskClass.SHELL_GIT_WRITE.value,
        confirmation_policy="confirm_strict",
        confirmation_token=token,
    )
    executed = engine.shell_runner.execute(pending, strict_approval_ref=approval_id)
    return {
        **result,
        "status": "removed" if executed.returncode == 0 else "failed",
        "returncode": int(executed.returncode),
        "stderr": _text(executed.stderr, 2000),
    }


def handle(context: RequestContext, request: Mapping[str, Any]) -> None:
    def run() -> None:
        try:
            if context.request_type == "review.worktree.remove":
                context.emit(
                    {
                        "type": "review.worktree.result",
                        "id": context.request_id,
                        "conversation_id": context.conversation_id,
                        "result": _remove_worktree(context, request),
                    }
                )
                return
            if set(request) - {"type", "id", "conversation_id"}:
                raise ValueError("Campos de revision no admitidos")
            context.emit(
                {
                    "type": "review.snapshot",
                    "id": context.request_id,
                    "conversation_id": context.conversation_id,
                    "review": build_review_snapshot(context),
                }
            )
        except Exception as exc:  # noqa: BLE001 - frontera de transporte, correlada y redactada
            context.emit(
                events.error(
                    f"{context.request_type}: {type(exc).__name__}: {exc}",
                    conversation_id=context.conversation_id,
                    request_id=context.request_id,
                )
            )

    context.defer(run)


def handlers() -> dict[str, RequestHandler]:
    return dict.fromkeys(protocol.REVIEW_REQUEST_TYPES, handle)


def features(registry: Mapping[str, RequestHandler]) -> dict[str, int]:
    return {"review": 1} if all(registry.get(name) is handle for name in handlers()) else {}
