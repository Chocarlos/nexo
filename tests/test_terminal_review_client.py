"""Normalizacion pura del snapshot de Revision (nexo/terminal/review_client)."""

from __future__ import annotations

from typing import Any

from nexo.terminal.review_client import (
    ReviewData,
    diff_line_counts,
    removal_outcome_text,
    removal_plan_from_result,
)


def _snapshot_event(**overrides: Any) -> dict[str, Any]:
    review: dict[str, Any] = {
        "project_root": "/proyectos/demo",
        "git_available": True,
        "reason": None,
        "git": {
            "branch": "pruebas",
            "staged": ["nexo/auth.py"],
            "unstaged": ["nexo/auth.py", "docs/auth.md"],
            "untracked": ["tests/test_auth.py"],
            "truncated": False,
            "commits": ["abc123 inicio"],
        },
        "worktrees": [
            {
                "path": "/proyectos/demo",
                "head": "abc123",
                "branch": "pruebas",
                "detached": False,
                "bare": False,
                "current": True,
                "job_id": None,
                "mission": None,
                "job_status": None,
                "cleanup": None,
                "changes": 2,
                "removable": False,
            },
            {
                "path": "C:/proyectos/demo.worktrees/w-login",
                "head": "def456",
                "branch": "w-login",
                "detached": False,
                "bare": False,
                "current": False,
                "job_id": "job-1",
                "mission": "Arreglar login",
                "job_status": "completed",
                "cleanup": {"status": "done", "reason": "", "command": "git worktree remove ..."},
                "changes": 0,
                "removable": True,
            },
        ],
        "worktrees_truncated": False,
        "conflicts": [],
        "restore_points": [
            {
                "patch_id": "p-0042",
                "turn_id": "t-9",
                "created_at": "14:05",
                "risk_class": "FILE_WRITE",
                "changed_paths": ["nexo/auth.py"],
                "rollback_available": True,
                "rollback_status": "available",
                "diff": "@@ -1,2 +1,3 @@\n contexto\n-vieja\n+nueva\n+extra",
            }
        ],
    }
    review.update(overrides.pop("review", {}))
    return {"type": "review.snapshot", "id": "req-1", "conversation_id": "cli-default", "review": review}


def test_normaliza_grupos_sin_duplicar_rutas() -> None:
    data = ReviewData.from_event(_snapshot_event())
    assert data.branch == "pruebas" and data.git_available
    changes = {change.path: change.groups for change in data.changes}
    assert changes["nexo/auth.py"] == ("staged", "unstaged")
    assert changes["docs/auth.md"] == ("unstaged",)
    assert changes["tests/test_auth.py"] == ("untracked",)
    assert data.changes_count == 3


def test_eliminables_por_estado_fail_closed() -> None:
    data = ReviewData.from_event(_snapshot_event())
    current, limpio = data.worktrees
    assert current.current and current.deletable == "blocked"
    assert current.deletable_blocked_reason  # explica el motivo
    assert limpio.deletable == "ok" and limpio.name == "w-login"
    sucio_event = _snapshot_event()
    sucio_event["review"]["worktrees"][1]["changes"] = 4
    sucio = ReviewData.from_event(sucio_event).worktrees[1]
    assert sucio.deletable == "dirty" and "4 cambios" in sucio.deletable_blocked_reason
    desconocido_event = _snapshot_event()
    desconocido_event["review"]["worktrees"][1]["changes"] = None
    desconocido = ReviewData.from_event(desconocido_event).worktrees[1]
    assert desconocido.deletable == "unknown"


def test_puntos_con_conteos_y_diff_nulo() -> None:
    data = ReviewData.from_event(_snapshot_event())
    point = data.restore_points[0]
    assert point.counts == (2, 1)
    sin_diff_event = _snapshot_event()
    sin_diff_event["review"]["restore_points"][0]["diff"] = None
    sin_diff = ReviewData.from_event(sin_diff_event).restore_points[0]
    assert sin_diff.diff is None and sin_diff.counts is None


def test_contador_de_diff_ignora_cabeceras_y_binarios() -> None:
    diff = "diff --git a/x b/x\nindex 123..456\nBinary files differ\n"
    assert diff_line_counts(diff) is None
    diff = "--- a/x\n+++ b/x\n@@ -1 +1 @@\n-a\n+b\n+c\n"
    assert diff_line_counts(diff) == (2, 1)
    assert diff_line_counts("") is None
    assert diff_line_counts(None) is None


def test_snapshot_degenerado_no_lanza() -> None:
    event = {"type": "review.snapshot", "conversation_id": "cli-default", "review": "roto"}
    data = ReviewData.from_event(event)
    assert not data.git_available and data.changes == () and data.worktrees == ()
    assert data.restore_points == () and data.reason == ""
    vacio = ReviewData.from_event({"type": "review.snapshot"})
    assert vacio.conflicts_count == 0


def test_plan_de_borrado_solo_con_token_y_grant() -> None:
    resultado = {
        "target": "C:/demo.worktrees/w-login",
        "name": "w-login",
        "path": "C:/demo.worktrees/w-login",
        "command": "git worktree remove C:/demo.worktrees/w-login",
        "status": "approval_required",
        "approval_id": "grant-7",
        "confirmation_token": "remove w-login",
        "expires_at": "14:09",
        "returncode": None,
        "stderr": None,
    }
    plan = removal_plan_from_result(resultado)
    assert plan is not None and plan.confirmation_token == "remove w-login"
    assert removal_plan_from_result({**resultado, "confirmation_token": None}) is None
    assert removal_plan_from_result({**resultado, "status": "removed"}) is None
    assert removal_plan_from_result(None) is None
    assert removal_plan_from_result("x") is None


def test_texto_de_resultado_honesto() -> None:
    removed = {"status": "removed", "name": "w-login", "returncode": 0, "stderr": None}
    assert "borrado" in removal_outcome_text(removed)
    failed = {"status": "failed", "name": "w-login", "returncode": 128, "stderr": "dirty"}
    texto = removal_outcome_text(failed)
    assert "No se pudo borrar" in texto and "dirty" in texto
    assert "ilegible" in removal_outcome_text(42)
