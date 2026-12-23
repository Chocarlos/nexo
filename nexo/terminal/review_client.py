"""Normalizacion del snapshot de Revision: del evento del bridge a datos de vista.

Todo lo que llega del bridge es NO CONFIABLE: aqui solo se coercionan tipos y
se acotan tamanos (nunca se interpreta markup; la vista renderiza inerte con
``terminal_literal``). Las funciones son puras para probarlas sin Textual.

El contrato de ``review.get`` entrega rutas git agrupadas (staged/unstaged/
untracked) SIN diff ni conteos por archivo (docs/contracts/desktop-bridge
.contract.json, ReviewGitSummary): los diffs disponibles son los de los
puntos de restauracion (``ReviewRestorePoint.diff`` nullable). La pantalla no
inventa datos que el contrato no entrega.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

#: Tope de rutas pintadas por grupo; el resto se anuncia con el indicador del contrato.
MAX_PATHS_SHOWN = 50
#: Tope de lineas de un diff aceptadas al normalizar; DiffView acota el render.
MAX_DIFF_LINES = 2000
#: Grupos git del resumen, en el orden de la pantalla.
GIT_GROUPS: tuple[str, ...] = ("staged", "unstaged", "untracked")
GROUP_LABELS: dict[str, str] = {"staged": "confirmado", "unstaged": "modificado", "untracked": "sin seguimiento"}


def _text(value: Any, limit: int = 600) -> str:
    """Cadena acotada; cualquier otra cosa se degrada a su representacion."""
    if not isinstance(value, str):
        return "" if value is None else str(value)[:limit]
    return value[:limit]


def _int_or_none(value: Any) -> int | None:
    if isinstance(value, int) and not isinstance(value, bool):
        return int(value)
    return None


def _paths(value: Any) -> tuple[str, ...]:
    if not isinstance(value, list):
        return ()
    return tuple(_text(item) for item in value[:MAX_PATHS_SHOWN] if isinstance(item, str))


def diff_line_counts(diff: str | None) -> tuple[int, int] | None:
    """(anadidas, borradas) de un diff unificado; None si no hay diff legible.

    Cuenta solo el cuerpo de los bloques: ignora cabeceras de archivo, bloques
    y lineas de modo binario, igual que el parser del kit (widgets.diff_view).
    """

    if not isinstance(diff, str) or not diff.strip():
        return None
    added = deleted = 0
    in_hunk = False
    for line in diff.splitlines()[:MAX_DIFF_LINES]:
        if line.startswith("@@"):
            in_hunk = True
            continue
        if line.startswith(
            (
                "diff ",
                "index ",
                "--- ",
                "+++ ",
                "new file ",
                "deleted file ",
                "rename ",
                "similarity ",
                "Binary files ",
                "GIT binary patch",
                "\\",
            )
        ):
            continue
        if not in_hunk:
            continue
        if line.startswith("+"):
            added += 1
        elif line.startswith("-"):
            deleted += 1
    if not in_hunk:
        return None
    return added, deleted


@dataclass(frozen=True)
class ReviewChange:
    """Un archivo del arbol de trabajo con los grupos git que lo contienen."""

    path: str
    groups: tuple[str, ...]

    @property
    def label(self) -> str:
        return "/".join(GROUP_LABELS[group] for group in self.groups if group in GROUP_LABELS)


@dataclass(frozen=True)
class ReviewRestorePoint:
    """Un punto de restauracion observado por la conversacion."""

    patch_id: str
    turn_id: str
    created_at: str
    risk_class: str
    changed_paths: tuple[str, ...]
    rollback_available: bool
    rollback_status: str
    diff: str | None
    drifted_paths: tuple[str, ...] = ()
    subsequent_writer: str = ""

    @property
    def counts(self) -> tuple[int, int] | None:
        return diff_line_counts(self.diff)

    @property
    def modified_externally_after_patch(self) -> bool:
        """True si el runtime detecto ediciones posteriores externas (I6)."""
        return bool(self.drifted_paths)


@dataclass(frozen=True)
class ReviewRestorePlan:
    """Grant emitido por ``tool.run(restore_patch)`` que exige confirmacion humana."""

    patch_id: str
    approval_id: str
    turn_id: str
    confirmation_token: str
    confirm_strict: bool


@dataclass(frozen=True)
class ReviewWorktreeRow:
    """Un worktree del repositorio con su mision duena y su estado de borrado.

    ``deletable`` cierra el circuito por parte de la vista: el runtime decide
    ``removable``; la vista ademas rehusa ofrecer el borrado cuando el arbol
    tiene cambios conocidos (> 0) o el estado es desconocido (None), porque
    ``git worktree remove`` sin ``--force`` los rechazaria igualmente.
    """

    path: str
    branch: str
    detached: bool
    bare: bool
    current: bool
    job_id: str
    mission: str
    job_status: str
    changes: int | None
    removable: bool
    cleanup_status: str
    cleanup_reason: str
    cleanup_command: str

    @property
    def name(self) -> str:
        return self.path.replace("\\", "/").rstrip("/").rsplit("/", 1)[-1] or self.path

    @property
    def label(self) -> str:
        if self.bare:
            return "bare"
        if self.detached or not self.branch:
            return "detached"
        return self.branch

    @property
    def deletable(self) -> str:
        """``ok`` | ``dirty`` | ``unknown`` | ``blocked``; nunca lanza."""

        if not self.removable:
            return "blocked"
        if self.changes is None:
            return "unknown"
        if self.changes > 0:
            return "dirty"
        return "ok"

    @property
    def deletable_blocked_reason(self) -> str:
        """Texto honesto del motivo por el que no se ofrece el borrado."""

        if self.deletable == "ok":
            return ""
        if self.deletable == "dirty":
            return f"Contiene {self.changes} cambios sin confirmar; guardalos o descartalos antes de borrarlo."
        if self.deletable == "unknown":
            return "El estado de cambios del worktree es desconocido; no se ofrece el borrado."
        if self.current:
            return "Es el worktree actual y no se puede borrar desde aqui."
        return "El runtime no marca este worktree como borrable."


@dataclass(frozen=True)
class ReviewRemovalPlan:
    """Resultado ``approval_required`` de ``review.worktree.remove`` ya validado."""

    target: str
    name: str
    path: str
    command: str
    approval_id: str
    confirmation_token: str
    expires_at: str


@dataclass(frozen=True)
class ReviewData:
    """Snapshot de Revision listo para pintar; todo defaultea a vacio/honesto."""

    conversation_id: str
    project_root: str
    git_available: bool
    reason: str
    branch: str
    changes: tuple[ReviewChange, ...]
    truncated: bool
    commits: tuple[str, ...]
    restore_points: tuple[ReviewRestorePoint, ...]
    worktrees: tuple[ReviewWorktreeRow, ...]
    worktrees_truncated: bool
    conflicts_count: int

    @classmethod
    def from_event(cls, event: Mapping[str, Any]) -> ReviewData:
        """Normaliza ``review.snapshot``; ante campos raros degrada, no lanza."""

        review = event.get("review")
        review = review if isinstance(review, Mapping) else {}
        git = review.get("git")
        git = git if isinstance(git, Mapping) else {}
        grouped: dict[str, list[str]] = {group: [] for group in GIT_GROUPS}
        for group in GIT_GROUPS:
            for path in _paths(git.get(group)):
                if path not in grouped[group]:
                    grouped[group].append(path)
        seen: dict[str, ReviewChange] = {}
        for group in GIT_GROUPS:
            for path in grouped[group]:
                change = seen.get(path)
                seen[path] = ReviewChange(path, (*change.groups, group)) if change else ReviewChange(path, (group,))
        changes = tuple(seen[path] for path in sorted(seen))
        worktrees = tuple(_worktree_row(row) for row in review.get("worktrees", []) if isinstance(row, Mapping))  # type: ignore[union-attr]
        points = tuple(_restore_point(row) for row in review.get("restore_points", []) if isinstance(row, Mapping))  # type: ignore[union-attr]
        conflicts = review.get("conflicts")
        return cls(
            conversation_id=_text(event.get("conversation_id"), 200),
            project_root=_text(review.get("project_root")),
            git_available=bool(review.get("git_available")),
            reason=_text(review.get("reason"), 300),
            branch=_text(git.get("branch"), 240),
            changes=changes,
            truncated=bool(git.get("truncated")),
            commits=_paths(git.get("commits")),
            restore_points=points,
            worktrees=worktrees,
            worktrees_truncated=bool(review.get("worktrees_truncated")),
            conflicts_count=len(conflicts) if isinstance(conflicts, list) else 0,
        )

    @property
    def changes_count(self) -> int:
        return len(self.changes)


def _worktree_row(row: Mapping[str, Any]) -> ReviewWorktreeRow:
    cleanup = row.get("cleanup")
    cleanup = cleanup if isinstance(cleanup, Mapping) else {}
    return ReviewWorktreeRow(
        path=_text(row.get("path")),
        branch=_text(row.get("branch"), 240),
        detached=bool(row.get("detached")),
        bare=bool(row.get("bare")),
        current=bool(row.get("current")),
        job_id=_text(row.get("job_id"), 80),
        mission=_text(row.get("mission"), 240),
        job_status=_text(row.get("job_status"), 40),
        changes=_int_or_none(row.get("changes")),
        removable=bool(row.get("removable")),
        cleanup_status=_text(cleanup.get("status"), 80),
        cleanup_reason=_text(cleanup.get("reason"), 240),
        cleanup_command=_text(cleanup.get("command"), 600),
    )


def _restore_point(row: Mapping[str, Any]) -> ReviewRestorePoint:
    diff = row.get("diff")
    created = row.get("created_at")
    risk = row.get("risk_class")
    status = row.get("rollback_status")
    return ReviewRestorePoint(
        patch_id=_text(row.get("patch_id"), 120),
        turn_id=_text(row.get("turn_id"), 120),
        created_at=_text(created, 40),
        risk_class=_text(risk, 80),
        changed_paths=_paths(row.get("changed_paths")),
        rollback_available=bool(row.get("rollback_available")),
        rollback_status=_text(status, 40),
        diff=diff if isinstance(diff, str) else None,
        drifted_paths=_paths(row.get("drifted_paths")),
        subsequent_writer=_text(row.get("subsequent_writer"), 80),
    )


def removal_plan_from_result(result: Any) -> ReviewRemovalPlan | None:
    """Valida un ``approval_required`` completo; None si el plan es inservible.

    Fail-closed: sin ``approval_id`` o sin token que teclear no hay flujo, y
    la vista muestra el resultado tal cual llego en vez de abrir el modal.
    """

    if not isinstance(result, Mapping) or result.get("status") != "approval_required":
        return None
    approval_id = _text(result.get("approval_id"), 200)
    token = _text(result.get("confirmation_token"), 200)
    if not approval_id or not token:
        return None
    return ReviewRemovalPlan(
        target=_text(result.get("target")),
        name=_text(result.get("name"), 160),
        path=_text(result.get("path")),
        command=_text(result.get("command")),
        approval_id=approval_id,
        confirmation_token=token,
        expires_at=_text(result.get("expires_at"), 40),
    )


def removal_outcome_text(result: Any) -> str:
    """Texto honesto de un resultado terminal de borrado (removed/failed/otro)."""

    if not isinstance(result, Mapping):
        return "Resultado de borrado ilegible."
    name = _text(result.get("name"), 160) or _text(result.get("target"))
    status = _text(result.get("status"), 40)
    if status == "removed":
        return f"Worktree {name} borrado."
    detail = _text(result.get("stderr"), 400) or _text(result.get("returncode"), 40) or "sin detalle"
    if status == "failed":
        return f"No se pudo borrar {name}: {detail}"
    return f"Borrado de {name} termino en estado {status or 'desconocido'}: {detail}"


def restore_plan_from_event(event: Any, *, patch_id: str) -> ReviewRestorePlan | None:
    """Extrae el grant ``requires_approval`` de ``tool.result(restore_patch)``; fail-closed."""

    if not isinstance(event, Mapping):
        return None
    result = event.get("result")
    if not isinstance(result, Mapping) or result.get("requires_approval") is not True:
        return None
    approval_id = _text(result.get("approval_id"), 200)
    turn_id = _text(event.get("turn_id"), 200)
    strict = bool(result.get("confirm_strict"))
    token = _text(result.get("confirmation_token"), 200)
    if not approval_id or not turn_id:
        return None
    if strict and not token:
        return None
    return ReviewRestorePlan(
        patch_id=_text(patch_id, 120),
        approval_id=approval_id,
        turn_id=turn_id,
        confirmation_token=token or f"restore {_text(patch_id, 120)}".strip(),
        confirm_strict=strict,
    )


def restore_outcome_text(result: Any, *, patch_id: str) -> tuple[bool, str]:
    """(ok, texto honesto) para el resultado terminal de ``restore_patch``."""

    if not isinstance(result, Mapping):
        return False, "Resultado de restauracion ilegible."
    status = _text(result.get("status"), 40)
    if status == "ok":
        restored = result.get("restored_paths")
        count = len(restored) if isinstance(restored, list) else 0
        suffix = f" ({count} archivo(s))" if count else ""
        return True, f"Punto {patch_id} restaurado{suffix}."
    reason = _text(result.get("blocked_reason"), 120)
    output = _text(result.get("output"), 300)
    if reason == "hash_mismatch_world_moved":
        return False, (
            f"Restauracion bloqueada para {patch_id} (modified_externally_after_patch): "
            "los archivos cambiaron despues del parche y no se sobreescriben."
        )
    detail = output or reason or "bloqueado por el runtime"
    return False, f"No se pudo restaurar {patch_id}: {detail}"
