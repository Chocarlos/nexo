"""Pantalla Revision (S10): flujo de usuario con Pilot, AA en temas y bridge real.

El ``ReviewFakeBridge`` responde encolando eventos correlacionados como el
multiplexer real (mismos tipos de evento y mismas reglas de grant/token que
``nexo/bridge/handlers/review.py``); la prueba E2E final repite el recorrido con
``EngineProbe`` (BridgeMultiplexer y git reales).
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
from collections.abc import Callable
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest
from textual.geometry import Region
from textual.widgets import Button, Input, ListView, Static

from nexo.terminal.app import TerminalFaceApp
from nexo.terminal.screens.review import WorktreeRemoveModal
from nexo.terminal.widgets.composer import Composer
from nexo.terminal.widgets.diff_view import DiffView
from tests.test_terminal_face_app import _fake_credential_store, _fake_engine, _wait_until
from tests.textual_pilot_utils import PilotTestCase

REPO_ROOT = Path(__file__).resolve().parents[1]
CONV = "cli-default"


def _rendered_text(widget: Any) -> str:
    """Texto plano visible del widget (por sus strips renderizados)."""
    region = Region(0, 0, widget.region.width, max(widget.region.height, 1))
    return "\n".join("".join(segment.text for segment in strip.simplify()) for strip in widget.render_lines(region))


def _rows_text(app: Any, list_id: str) -> str:
    """Texto plano de las filas de un grupo (el ListView renderiza virtual)."""
    return "\n".join(_rendered_text(row) for row in app.query(f"#{list_id} .review-row"))


def _squash(text: str) -> str:
    """Colapsa saltos de linea y padding: los mensajes pueden envolver."""
    return " ".join(text.split())


def _snapshot() -> dict[str, Any]:
    return {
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
                "changes": 3,
                "removable": False,
            },
            {
                "path": "/proyectos/demo.worktrees/w-login",
                "head": "def456",
                "branch": "w-login",
                "detached": False,
                "bare": False,
                "current": False,
                "job_id": "job-1",
                "mission": "Arreglar login",
                "job_status": "completed",
                "cleanup": None,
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
                "diff": "@@ -1,2 +1,3 @@\n def login():\n-    return None\n+    raise AuthError()\n+    audit()",
            }
        ],
    }


class ReviewFakeBridge:
    """Responde review.* con la misma secuencia de grant/token del handler real."""

    def __init__(self, snapshot: dict[str, Any] | None = None) -> None:
        self.active_conversation_id = CONV
        self.engine = _fake_engine()
        self.requests: list[dict[str, Any]] = []
        self.removed: list[str] = []
        self.last_grant = ""
        self.fail_review = False
        # Con defer_plan=True el primer review.worktree.remove no responde:
        # la prueba emite la respuesta cuando quiere (seleccion cambiada).
        self.defer_plan = False
        self._deferred: dict[str, dict[str, Any]] = {}
        self._snapshot = snapshot if snapshot is not None else _snapshot()
        self._sink: Callable[[dict[str, Any]], None] | None = None
        self._next = 0
        self._grants: dict[str, str] = {}

    def set_event_sink(self, sink: Callable[[dict[str, Any]], None]) -> None:
        self._sink = sink

    def start(self) -> None:
        self.emit({"type": "ready", "capabilities": {"features": {"approvals": 1}}})

    def wait_ready(self, timeout: float | None = None) -> Any:
        del timeout
        return self.engine

    def emit(self, event: dict[str, Any]) -> None:
        if self._sink is not None:
            self._sink(event)

    def _answer(self, request_id: str, conversation_id: Any, event: dict[str, Any]) -> None:
        self.emit({"id": request_id, "conversation_id": conversation_id or CONV, **event})

    def send(self, request_type: str, **fields: Any) -> str:
        self._next += 1
        request_id = f"rb-{self._next}"
        self.requests.append({"type": request_type, "id": request_id, **fields})
        conversation = fields.get("conversation_id", self.active_conversation_id)
        if request_type == "review.get":
            if self.fail_review:
                self._answer(request_id, conversation, {"type": "error", "message": "revision fuera de servicio"})
            else:
                self._answer(request_id, conversation, {"type": "review.snapshot", "review": self._snapshot})
        elif request_type == "review.worktree.remove":
            self._removal(request_id, conversation, fields)
        elif request_type == "mission.get":
            self._answer(request_id, conversation, {"type": "mission.snapshot", "mission": None})
        elif request_type == "proc.list":
            self._answer(
                request_id,
                conversation,
                {"type": "mission.extras.snapshot", "extras": {"kind": "processes", "available": True, "rows": []}},
            )
        elif request_type == "approval.list":
            self._answer(request_id, conversation, {"type": "approval.list.result", "items": []})
        return request_id

    def _removal(self, request_id: str, conversation: Any, fields: dict[str, Any]) -> None:
        target = str(fields.get("target", ""))
        name = target.replace("\\", "/").rstrip("/").rsplit("/", 1)[-1]
        approval_id = fields.get("approval_id")
        if not approval_id:
            if self.defer_plan:
                # No responder aun: la prueba cambia la seleccion y libera el
                # plan manualmente (regresion del modal vs seleccion vigente).
                self._deferred[request_id] = {"target": target, "name": name, "conversation": conversation}
                return
            self._emit_plan(request_id, conversation, target, name)
            return
        expected = self._grants.get(str(approval_id), "")
        if fields.get("confirmation_token") != expected:
            self._answer(
                request_id,
                conversation,
                {"type": "error", "message": "Confirmacion estricta incorrecta para borrar el worktree"},
            )
            return
        self.removed.append(name)
        kept = [row for row in self._snapshot["worktrees"] if row.get("path") != target]
        self._snapshot = {**self._snapshot, "worktrees": kept}
        self._answer(
            request_id,
            conversation,
            {
                "type": "review.worktree.result",
                "result": {
                    "target": target,
                    "name": name,
                    "path": target,
                    "command": f"git worktree remove {target}",
                    "status": "removed",
                    "approval_id": None,
                    "confirmation_token": None,
                    "expires_at": None,
                    "returncode": 0,
                    "stderr": None,
                },
            },
        )

    def release_deferred_plan(self) -> None:
        """Entrega el plan aplazado (con la seleccion ya cambiada)."""
        for request_id, deferred in self._deferred.items():
            self._emit_plan(request_id, deferred["conversation"], deferred["target"], deferred["name"])
        self._deferred.clear()

    def _emit_plan(self, request_id: str, conversation: Any, target: str, name: str) -> None:
        token = f"remove {name}"
        grant_id = f"grant-{request_id}"
        self._grants[grant_id] = token
        self.last_grant = grant_id
        self._answer(
            request_id,
            conversation,
            {
                "type": "review.worktree.result",
                "result": {
                    "target": target,
                    "name": name,
                    "path": target,
                    "command": f"git worktree remove {target}",
                    "status": "approval_required",
                    "approval_id": grant_id,
                    "confirmation_token": token,
                    "expires_at": "14:09",
                    "returncode": None,
                    "stderr": None,
                },
            },
        )

    def chat(self, text: str) -> str:
        return self.send("chat", conversation_id=self.active_conversation_id, text=text)

    def cancel(self, turn_id: str = "") -> str:
        return self.send("cancel", conversation_id=self.active_conversation_id, turn_id=turn_id)

    def close(self) -> None:
        return None


def _review_app(bridge: ReviewFakeBridge) -> TerminalFaceApp:
    return TerminalFaceApp(bridge=bridge)


def _requests(bridge: ReviewFakeBridge, request_type: str) -> list[dict[str, Any]]:
    return [request for request in bridge.requests if request["type"] == request_type]


async def _open_revision(pilot: Any, bridge: ReviewFakeBridge) -> None:
    pilot.app.query_one("#nav-chat").focus()  # fuera del prompt: los digitos navegan
    await pilot.pause()
    await pilot.press("4")
    await _wait_until(pilot, lambda: any(_requests(bridge, "review.get")))
    await _wait_until(pilot, lambda: "3 archivos" in _rendered_text(pilot.app.query_one("#review-files-state", Static)))


def _status_text(app: TerminalFaceApp) -> str:
    return _rendered_text(app.query_one("#review-status", Static))


class RevisionScreenTests(PilotTestCase):
    async def test_grupos_detalle_y_dif_inerte(self) -> None:
        bridge = ReviewFakeBridge()
        app = _review_app(bridge)
        self.enterContext(patch("nexo.credentials.default_credential_store", return_value=_fake_credential_store()))
        async with app.run_test(size=(120, 36)) as pilot:
            await _open_revision(pilot, bridge)
            files = app.query_one("#review-files")
            self.assertEqual(len(files.children), 3)
            self.assertIn("3 archivos", _rendered_text(app.query_one("#review-files-state", Static)))
            self.assertIn("1 puntos", _rendered_text(app.query_one("#review-points-state", Static)))
            self.assertIn("2 worktrees", _rendered_text(app.query_one("#review-worktrees-state", Static)))
            # Detalle del primer cambio (orden por ruta): titulo, grupos y nota honesta sin diff.
            self.assertIn("docs/auth.md", _rendered_text(app.query_one("#review-detail-title", Static)))
            self.assertIn("modificado", _rendered_text(app.query_one("#review-detail-meta", Static)))
            self.assertIn("sin diff por archivo", _rendered_text(app.query_one("#review-detail-note", Static)))
            # Tab -> puntos: el diff del punto se pinta con conteos en la fila.
            await pilot.press("tab")
            await pilot.pause()
            self.assertIn("p-0042", _rendered_text(app.query_one("#review-detail-title", Static)))
            self.assertIn("+2", _rows_text(app, "review-points"))
            diff = app.query_one("#review-detail-diff", DiffView)
            self.assertTrue(diff.display)
            self.assertIn("raise AuthError()", _rendered_text(diff))
            self.assertIn("restaurable", _rendered_text(app.query_one("#review-detail-meta", Static)))
            # Tab -> worktrees: fila actual y fila limpia; el boton solo si es borrable.
            await pilot.press("tab")
            await pilot.pause()
            worktrees_text = _rows_text(app, "review-worktrees")
            self.assertIn("actual", worktrees_text)
            self.assertIn("limpio", worktrees_text)
            self.assertFalse(app.query_one("#review-remove-btn", Button).display)  # fila 0 = actual

    async def test_borrado_de_worktree_con_token_tecleado(self) -> None:
        bridge = ReviewFakeBridge()
        app = _review_app(bridge)
        self.enterContext(patch("nexo.credentials.default_credential_store", return_value=_fake_credential_store()))
        async with app.run_test(size=(120, 36)) as pilot:
            await _open_revision(pilot, bridge)
            await pilot.press("tab", "tab", "down")  # grupo worktrees, fila w-login
            await _wait_until(pilot, lambda: "w-login" in _rendered_text(app.query_one("#review-detail-title", Static)))
            self.assertTrue(app.query_one("#review-remove-btn", Button).display)
            await pilot.press("d")
            await _wait_until(pilot, lambda: len(app.screen_stack) == 2)
            modal = app.screen
            self.assertIsInstance(modal, WorktreeRemoveModal)
            consequence = _rendered_text(modal.query_one("#review-remove-consequence", Static))
            self.assertIn("Se borrara w-login", _squash(consequence))
            self.assertIn("Se perderan los cambios sin confirmar", _squash(consequence))
            self.assertIn("git worktree remove", _rendered_text(modal.query_one("#review-remove-command", Static)))
            token_text = _rendered_text(modal.query_one("#review-remove-token", Static))
            self.assertIn("remove w-login", token_text)
            # Token equivocado: aviso y nada enviado (el grant sigue intacto).
            answer = modal.query_one("#review-remove-input", Input)
            answer.value = "remove otra-cosa"
            await pilot.press("enter")
            await pilot.pause()
            self.assertIn("no coincide", _squash(_rendered_text(modal.query_one("#review-remove-error", Static))))
            self.assertEqual(len(_requests(bridge, "review.worktree.remove")), 1)
            self.assertEqual(_requests(bridge, "review.worktree.remove")[0].get("approval_id"), None)
            # Token exacto: segunda peticion con grant y token, resultado honesto y refresco.
            answer.value = "remove w-login"
            await pilot.press("enter")
            await _wait_until(pilot, lambda: len(app.screen_stack) == 1)
            await _wait_until(pilot, lambda: "w-login borrado" in _squash(_status_text(app)))
            removals = _requests(bridge, "review.worktree.remove")
            self.assertEqual(len(removals), 2)
            self.assertEqual(removals[1]["approval_id"], bridge.last_grant)
            self.assertEqual(removals[1]["confirmation_token"], "remove w-login")
            self.assertEqual(bridge.removed, ["w-login"])
            await _wait_until(pilot, lambda: len(_requests(bridge, "review.get")) >= 2)

    async def test_borrado_rechazado_por_estado_del_worktree(self) -> None:
        bridge = ReviewFakeBridge()
        app = _review_app(bridge)
        self.enterContext(patch("nexo.credentials.default_credential_store", return_value=_fake_credential_store()))
        async with app.run_test(size=(120, 36)) as pilot:
            await _open_revision(pilot, bridge)
            await pilot.press("tab", "tab")
            await pilot.pause()
            # Fila 0: worktree actual -> bloqueado, sin accion y con motivo.
            await pilot.press("d")
            await _wait_until(pilot, lambda: "no se puede borrar" in _squash(_status_text(app)))
            self.assertFalse(app.query_one("#review-remove-btn", Button).display)
            self.assertEqual(_requests(bridge, "review.worktree.remove"), [])
            # Fila 1 con cambios conocidos -> fail closed con el motivo visible.
            bridge._snapshot["worktrees"][1]["changes"] = 4
            app.shell.sections["review"]._load()  # type: ignore[attr-defined]
            await _wait_until(pilot, lambda: len(_requests(bridge, "review.get")) == 2)
            await pilot.press("down")
            await _wait_until(
                pilot, lambda: "4 cambios sin confirmar" in _rendered_text(app.query_one("#review-detail-note", Static))
            )
            await pilot.press("d")
            await _wait_until(pilot, lambda: "guardalos o descartalos" in _squash(_status_text(app)))
            self.assertEqual(_requests(bridge, "review.worktree.remove"), [])

    async def test_error_de_consulta_y_recuperacion(self) -> None:
        bridge = ReviewFakeBridge()
        bridge.fail_review = True
        app = _review_app(bridge)
        self.enterContext(patch("nexo.credentials.default_credential_store", return_value=_fake_credential_store()))
        async with app.run_test(size=(120, 36)) as pilot:
            app.query_one("#nav-chat").focus()
            await pilot.pause()
            await pilot.press("4")
            await _wait_until(pilot, lambda: "No se pudo consultar la revision" in _squash(_status_text(app)))
            self.assertIn("Error", _rendered_text(app.query_one("#review-files-state", Static)))
            bridge.fail_review = False
            await pilot.press("r")
            await _wait_until(
                pilot, lambda: "3 archivos" in _rendered_text(app.query_one("#review-files-state", Static))
            )
            self.assertGreaterEqual(len(_requests(bridge, "review.get")), 2)

    async def test_cambio_de_conversacion_y_refresco_por_turno(self) -> None:
        bridge = ReviewFakeBridge()
        app = _review_app(bridge)
        self.enterContext(patch("nexo.credentials.default_credential_store", return_value=_fake_credential_store()))
        async with app.run_test(size=(120, 36)) as pilot:
            await _open_revision(pilot, bridge)
            # Un turno terminado refresca el snapshot (debounce).
            bridge.emit({"type": "turn.end", "conversation_id": CONV, "status": "ok"})
            await _wait_until(pilot, lambda: len(_requests(bridge, "review.get")) == 2)
            # Cambiar de conversacion invalida el dato y vuelve a consultar.
            bridge.active_conversation_id = "cli-otra"
            bridge.emit({"type": "runtime.status", "conversation_id": "cli-otra", "status": "idle"})
            await _wait_until(pilot, lambda: len(_requests(bridge, "review.get")) == 3)

    async def test_d_fuera_del_grupo_worktrees_no_pide_nada(self) -> None:
        # Regresion A3: en Cambios o Puntos, la fila con el mismo indice seria
        # OTRO worktree; la tecla d no debe disparar el pedido de borrado.
        bridge = ReviewFakeBridge()
        app = _review_app(bridge)
        self.enterContext(patch("nexo.credentials.default_credential_store", return_value=_fake_credential_store()))
        async with app.run_test(size=(120, 36)) as pilot:
            await _open_revision(pilot, bridge)
            for _ in range(2):  # grupo 0 -> Cambios
                await pilot.press("shift+tab")
                await pilot.pause()
            await pilot.press("d")
            await pilot.pause()
            self.assertIn("grupo Worktrees", _squash(_status_text(app)))
            self.assertEqual(_requests(bridge, "review.worktree.remove"), [])

    async def test_el_modal_describe_la_fila_que_pidio_el_borrado(self) -> None:
        # Regresion A4: si la seleccion cambia mientras llega el plan, el
        # modal conserva los datos de la fila que disparo el pedido.
        bridge = ReviewFakeBridge()
        bridge.defer_plan = True
        app = _review_app(bridge)
        self.enterContext(patch("nexo.credentials.default_credential_store", return_value=_fake_credential_store()))
        async with app.run_test(size=(120, 36)) as pilot:
            await _open_revision(pilot, bridge)
            await pilot.press("tab", "tab", "down")  # w-login (limpio, borrable)
            await _wait_until(pilot, lambda: "w-login" in _rendered_text(app.query_one("#review-detail-title", Static)))
            await pilot.press("d")
            await _wait_until(pilot, lambda: len(_requests(bridge, "review.worktree.remove")) == 1)
            await pilot.press("up")  # seleccion vuelve al worktree actual (3 cambios)
            await pilot.pause()
            bridge.release_deferred_plan()
            await _wait_until(pilot, lambda: len(app.screen_stack) == 2)
            consequence = _squash(_rendered_text(app.screen.query_one("#review-remove-consequence", Static)))
            self.assertIn("Se borrara w-login", consequence)
            self.assertIn("Cambios actuales: 0", consequence)  # no los 3 del actual
            await pilot.press("escape")
            await _wait_until(pilot, lambda: len(app.screen_stack) == 1)

    async def test_error_marca_stale_y_reentrar_reconsulta(self) -> None:
        # Regresiones A6 y A11: el error de consulta deja la vista reintentable
        # al volver, y tras cerrar el modal el foco vuelve a la lista activa.
        bridge = ReviewFakeBridge()
        app = _review_app(bridge)
        self.enterContext(patch("nexo.credentials.default_credential_store", return_value=_fake_credential_store()))
        async with app.run_test(size=(120, 36)) as pilot:
            await _open_revision(pilot, bridge)
            # A11: cancelar el modal devuelve el foco a la lista de worktrees
            # y d vuelve a funcionar sin tocar nada mas.
            await pilot.press("tab", "tab", "down")
            await _wait_until(pilot, lambda: "w-login" in _rendered_text(app.query_one("#review-detail-title", Static)))
            for _ in range(2):
                await pilot.press("d")
                await _wait_until(pilot, lambda: len(app.screen_stack) == 2)
                await pilot.press("escape")
                await _wait_until(pilot, lambda: len(app.screen_stack) == 1)
                await _wait_until(pilot, lambda: isinstance(app.focused, ListView))
            # A6: un error de refresco marca la vista como stale (reintentable);
            # al reentrar, la seccion se recupera sola (on_show o el latido del
            # panel) y el foco vuelve a la lista activa.
            bridge.fail_review = True
            app.shell.sections["review"]._load()  # type: ignore[attr-defined]
            await _wait_until(pilot, lambda: "No se pudo consultar la revision" in _squash(_status_text(app)))
            self.assertTrue(app.shell.sections["review"]._stale)  # type: ignore[attr-defined]
            before = len(_requests(bridge, "review.get"))
            await pilot.press("2")  # salir a Chat
            await _wait_until(pilot, lambda: app.shell.active == "chat")
            await pilot.press("4")  # volver a Revision
            await _wait_until(pilot, lambda: app.shell.active == "review")
            await _wait_until(pilot, lambda: len(_requests(bridge, "review.get")) > before)
            await _wait_until(pilot, lambda: isinstance(app.focused, ListView))

    async def test_el_latido_no_roba_el_foco_del_prompt(self) -> None:
        # Regresion A15b: escribir en el prompt mientras se mira Revision debe
        # seguir siendo posible; el latido solo recupera foco nulo o el del
        # boton de navegacion de la seccion.
        bridge = ReviewFakeBridge()
        app = _review_app(bridge)
        self.enterContext(patch("nexo.credentials.default_credential_store", return_value=_fake_credential_store()))
        async with app.run_test(size=(120, 36)) as pilot:
            await _open_revision(pilot, bridge)
            prompt = app.query_one("#prompt", Composer)
            prompt.focus()
            await _wait_until(pilot, lambda: prompt.has_focus)
            for _ in range(3):
                bridge.emit({"type": "mission.snapshot", "conversation_id": CONV, "mission": None})
                await pilot.pause(0.05)
            self.assertTrue(prompt.has_focus)
            await pilot.press("a")
            await pilot.pause()
            self.assertEqual(prompt.text, "a")


class RevisionContrastProbe(PilotTestCase):
    """Sonda AA de Revision montada; exporta SVG con NEXO_REVIEW_EVIDENCE."""

    async def test_mounted_review_aa(self) -> None:
        from tests.terminal_contrast_utils import measure

        bridge = ReviewFakeBridge()
        app = _review_app(bridge)
        self.enterContext(patch("nexo.credentials.default_credential_store", return_value=_fake_credential_store()))
        report: dict[str, list[dict[str, Any]]] = {}
        failures: list[tuple[str, dict[str, Any]]] = []

        def capture(label: str, widget: Any) -> None:
            samples = measure(widget)
            self.assertTrue(samples, f"Sin texto visible: {label}")
            report.setdefault(label, []).extend(samples)
            failures.extend((label, sample) for sample in samples if sample["ratio"] < sample["threshold"])

        evidence = os.environ.get("NEXO_REVIEW_EVIDENCE", "")
        theme = os.environ.get("NEXO_THEME", "dark")
        async with app.run_test(size=(120, 36)) as pilot:
            await _open_revision(pilot, bridge)
            for selector in (
                "#review-files-state",
                "#review-points-state",
                "#review-worktrees-state",
                "#review-detail-title",
                "#review-detail-meta",
                "#review-detail-note",
                "#review-reload-btn",
            ):
                capture("revision/" + selector, app.query_one(selector))
            # El ListView renderiza virtual: se mide cada fila (estilo propio,
            # incluida la fila resaltada con el foco).
            for row in app.query("#review-files .review-row"):
                capture("revision/file-row", row)
            highlighted = app.query_one("#review-files:focus ListItem.-highlight .review-row")
            capture("revision/file-row-highlight", highlighted)
            await pilot.press("tab")
            await pilot.pause()
            capture("revision/diff", app.query_one("#review-detail-diff", DiffView))
            if evidence:
                Path(evidence).mkdir(parents=True, exist_ok=True)
                Path(evidence, f"revision-{theme}.svg").write_text(app.export_screenshot(), encoding="utf-8")
            await pilot.press("tab", "down")
            await _wait_until(pilot, lambda: app.query_one("#review-remove-btn", Button).display)
            capture("revision/remove-btn", app.query_one("#review-remove-btn", Button))
            for row in app.query("#review-worktrees .review-row"):
                capture("revision/worktree-row", row)
            await pilot.press("d")
            await _wait_until(pilot, lambda: len(app.screen_stack) == 2)
            modal = app.screen
            for selector in (
                "#review-remove-title",
                "#review-remove-consequence",
                "#review-remove-command",
                "#review-remove-token",
                "#review-remove-input",
                "#review-remove-hint",
            ):
                capture("modal/" + selector, modal.query_one(selector))
            modal.query_one("#review-remove-input", Input).value = "remove otra"
            await pilot.press("enter")
            await pilot.pause()
            capture("modal/error", modal.query_one("#review-remove-error", Static))
            if evidence:
                Path(evidence, f"revision-{theme}-modal.svg").write_text(app.export_screenshot(), encoding="utf-8")
            await pilot.press("escape")
            await _wait_until(pilot, lambda: len(app.screen_stack) == 1)
            for size in ((80, 24), (60, 20)):
                await pilot.resize_terminal(*size)
                await _wait_until(pilot, lambda size=size: app.size.width == size[0])
                await pilot.pause()
                from tests.terminal_contrast_utils import visible_region

                visible_rows = [row for row in app.query("#review-files .review-row") if visible_region(row)]
                self.assertTrue(visible_rows, f"Sin filas visibles a {size[0]} columnas")
                for row in visible_rows:
                    capture(f"revision/file-row-{size[0]}", row)
                capture(f"revision/detail-title-{size[0]}", app.query_one("#review-detail-title"))
                capture(f"revision/state-{size[0]}", app.query_one("#review-files-state"))
            if evidence:
                Path(evidence, f"revision-{theme}-estrecho.svg").write_text(app.export_screenshot(), encoding="utf-8")
        self.assertFalse(failures, failures)
        print("REVIEW_REPORT=" + json.dumps({"theme": theme, "samples": report}))


@pytest.fixture(scope="module", params=("dark", "light"))
def mounted_report(request: pytest.FixtureRequest) -> dict[str, Any]:
    """Ejecuta la sonda en proceso limpio por tema (NEXO_THEME se lee al importar)."""
    result = subprocess.run(
        [sys.executable, "-m", "tests.test_terminal_review_screen", "-k", "RevisionContrastProbe"],
        cwd=REPO_ROOT,
        env={
            **{key: value for key, value in os.environ.items() if key not in {"NO_COLOR", "NEXO_REVIEW_EVIDENCE"}},
            "NEXO_THEME": request.param,
            "TERM": "xterm-256color",
            "COLORTERM": "truecolor",
            "FORCE_COLOR": "1",
        },
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=240,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    return json.loads(
        next(line.split("=", 1)[1] for line in result.stdout.splitlines() if line.startswith("REVIEW_REPORT="))
    )


def test_revision_cumple_aa_en_ambos_temas(mounted_report: dict[str, Any]) -> None:
    failures: list[tuple[str, dict[str, Any]]] = []
    for label, samples in mounted_report["samples"].items():
        minimum = min(sample["ratio"] for sample in samples)
        print(f"{mounted_report['theme']} {label}: {minimum:.2f}:1")
        failures.extend((label, sample) for sample in samples if sample["ratio"] < sample["threshold"])
    assert not failures, failures


def _git(cwd: Path, *args: str) -> None:
    subprocess.run(
        [
            "git",
            "-c",
            "user.name=t",
            "-c",
            "user.email=t@t",
            "-c",
            "commit.gpgsign=false",
            "-c",
            "core.autocrlf=false",
            *args,
        ],
        cwd=cwd,
        check=True,
        capture_output=True,
    )


class RevisionRealBridgeTests(PilotTestCase):
    """E2E con BridgeMultiplexer real: git real, grants reales y borrado real."""

    async def test_revision_y_borrado_con_multiplexer_real(self) -> None:
        from nexo.git_workflow import managed_worktree_root
        from tests.terminal_bridge_harness import EngineProbe

        with tempfile.TemporaryDirectory() as tmp:
            with EngineProbe(Path(tmp) / "revision-real") as probe:
                root = probe.project
                (root / "app.py").write_text("x = 1\n", encoding="utf-8")
                _git(root, "init", "-q", "-b", "main")
                _git(root, "add", "app.py")
                _git(root, "commit", "-q", "-m", "inicio")
                (root / "app.py").write_text("x = 2\n", encoding="utf-8")
                (root / "nuevo.py").write_text("y = 1\n", encoding="utf-8")
                managed = managed_worktree_root(root) / "w-login"
                _git(root, "worktree", "add", "-q", "-b", "w-login", str(managed))
                async with probe.app.run_test(size=(120, 36)) as pilot:
                    from nexo.conversation_scope import CLI_CONVERSATION_ID

                    client = probe.client
                    assert client is not None
                    await _wait_until(pilot, lambda: probe.app._engine is not None)
                    # El engine puede existir antes de que el cliente bridge
                    # termine hello: esperar conversacion activa evita enviar
                    # review.get contra un cliente aun no arrancado.
                    await _wait_until(pilot, lambda: client.active_conversation_id == CLI_CONVERSATION_ID)
                    probe.app.query_one("#nav-chat").focus()
                    await pilot.pause()
                    await pilot.press("4")
                    try:
                        await _wait_until(
                            pilot,
                            # calc.py del arnes + app.py modificado + nuevo.py sin seguimiento.
                            lambda: "3 archivos" in _rendered_text(probe.app.query_one("#review-files-state", Static)),
                            timeout=60,
                        )
                    except AssertionError:
                        section = probe.app.shell.sections["review"]
                        snapshot_events = probe.events.of("review.snapshot")
                        last = snapshot_events[-1] if snapshot_events else {}
                        self.fail(
                            "El snapshot real no llego: "
                            f"snapshots={len(snapshot_events)} "
                            f"ultimo(id={last.get('id')!r}, conv={last.get('conversation_id')!r}) "
                            f"pending={list(probe.app.shell.requests.pending)[:4]} "
                            f"errors={[e.get('message') for e in probe.events.of('error')][:3]} "
                            f"section(data={section._data is not None}, loading={section._loading}, "
                            f"stale={section._stale}) eventos={len(probe.events.items)}"
                        )
                    await _wait_until(pilot, lambda: "w-login" in _rows_text(probe.app, "review-worktrees"))
                    worktrees_text = _rows_text(probe.app, "review-worktrees")
                    self.assertIn("limpio", worktrees_text)
                    await pilot.press("tab", "tab", "down")
                    await _wait_until(
                        pilot, lambda: "w-login" in _rendered_text(probe.app.query_one("#review-detail-title", Static))
                    )
                    await pilot.press("d")
                    await _wait_until(pilot, lambda: len(probe.app.screen_stack) == 2, timeout=30)
                    modal = probe.app.screen
                    await _wait_until(
                        pilot, lambda: any(widget.is_mounted for widget in modal.query("#review-remove-token"))
                    )
                    token_text = _rendered_text(modal.query_one("#review-remove-token", Static))
                    token = token_text.rsplit(":", 1)[-1].strip()
                    self.assertTrue(token.startswith("remove "), token)
                    answer = modal.query_one("#review-remove-input", Input)
                    answer.value = token
                    await pilot.press("enter")
                    await _wait_until(pilot, lambda: len(probe.app.screen_stack) == 1, timeout=60)
                    await _wait_until(
                        pilot,
                        lambda: "w-login borrado" in _rendered_text(probe.app.query_one("#review-status", Static)),
                        timeout=60,
                    )
                    self.assertFalse(managed.exists())
                    await _wait_until(
                        pilot,
                        lambda: "w-login" not in _rows_text(probe.app, "review-worktrees"),
                        timeout=30,
                    )


if __name__ == "__main__":
    import unittest

    unittest.main()
