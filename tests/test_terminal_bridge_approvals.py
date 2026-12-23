"""Aprobaciones inline de la TUI en modo bridge (A2a)."""

from __future__ import annotations

import importlib.util
import os
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from typing import Any
from unittest.mock import patch

from rich.text import Text
from textual.widgets import Static

from nexo.bridge.multiplexer import BridgeMultiplexer
from nexo.jobs import AgentJob
from nexo.terminal.app import TerminalFaceApp
from nexo.terminal.approvals import PendingApproval
from nexo.terminal.bridge_client import TerminalBridgeClient, _Started
from nexo.terminal.screens.modals import ApprovalDiffModal, BridgeApprovalStrictModal
from nexo.terminal.widgets.approval_inline import InlineApprovalCard
from nexo.terminal.widgets.composer import Composer
from nexo.terminal.widgets.diff_view import DiffView
from tests.terminal_contrast_utils import measure, visible_region
from tests.test_bridge_v050 import _Catalog, _Engine
from tests.test_terminal_face_app import _fake_engine, _wait_until
from tests.textual_pilot_utils import PilotTestCase, chat_texts

_HAS_TEXTUAL = importlib.util.find_spec("textual") is not None
CONV = "cli-default"


def _event(**overrides: object) -> dict[str, object]:
    event: dict[str, object] = {
        "type": "approval",
        "conversation_id": CONV,
        "turn_id": "t3",
        "job_id": "job-1",
        "kind": "patch",
        "summary": "Aplicar diff a src/x.py",
        "confirm_strict": False,
        "files": ["src/x.py"],
        "diff": "@@ -1 +1 @@\n-a\n+b",
        "risk_level": "medium",
        "risk_reason": "escritura en el workspace",
        "egress": {"host": "api.example.com"},
    }
    event.update(overrides)
    return event


def _row(**overrides: object) -> dict[str, object]:
    row: dict[str, object] = {
        "id": "jobs:abc",
        "source": "jobs",
        "kind": "patch",
        "summary": "Aplicar diff a src/x.py",
        "risk": "medium",
        "created_at": "2026-11-04T12:00:00+00:00",
        "project_id": "p1",
        "session_id": CONV,
        "job_id": "job-1",
    }
    row.update(overrides)
    return row


class _FakeBridge:
    def __init__(self) -> None:
        self.active_conversation_id = CONV
        self.engine = _fake_engine()
        self.requests: list[dict[str, Any]] = []
        self._sink: Any = None
        self._next_id = 0

    def set_event_sink(self, sink: Any) -> None:
        self._sink = sink

    def start(self) -> None:
        self.emit(
            {
                "type": "ready",
                "capabilities": {"features": {"approvals": 1, "approval_controls": 1}},
            }
        )

    def wait_ready(self, timeout: float | None = None) -> Any:
        del timeout
        return self.engine

    def send(self, request_type: str, **fields: Any) -> str:
        self._next_id += 1
        request_id = f"fake-{self._next_id}"
        self.requests.append({"type": request_type, "id": request_id, **fields})
        return request_id

    def chat(self, text: str) -> str:
        return self.send("chat", conversation_id=self.active_conversation_id, text=text)

    def cancel(self, turn_id: str = "") -> str:
        return self.send("cancel", conversation_id=self.active_conversation_id, turn_id=turn_id)

    def close(self) -> None:
        return None

    def emit(self, event: dict[str, Any]) -> None:
        self._sink(event)


def _requests(bridge: _FakeBridge, request_type: str) -> list[dict[str, Any]]:
    return [request for request in bridge.requests if request["type"] == request_type]


def _card(app: TerminalFaceApp, key: str) -> InlineApprovalCard:
    return next(card for card in app.query(InlineApprovalCard) if card.approval_key == key)


def _pending(app: TerminalFaceApp, key: str) -> PendingApproval:
    item = app._approval_tracker.get(key)
    assert item is not None, key
    return item


def _chat_text(app: TerminalFaceApp) -> str:

    return "\n".join(chat_texts(app))


@unittest.skipUnless(_HAS_TEXTUAL, "requiere el extra [tui] (textual)")
class BridgeApprovalTests(PilotTestCase):
    async def _ready(self, app: TerminalFaceApp, pilot: Any) -> None:
        await _wait_until(pilot, lambda: app._engine is not None and not app._busy)
        await _wait_until(pilot, lambda: len(_requests(app._bridge, "approval.list")) >= 1)

    async def test_evento_muestra_tarjeta_y_aprobar_envia_request_exacto(self) -> None:
        from textual.widgets import Button

        bridge = _FakeBridge()
        app = TerminalFaceApp(bridge=bridge)
        async with app.run_test() as pilot:
            await self._ready(app, pilot)
            bridge.emit(_event(diff="\n".join(f"linea {index}" for index in range(20))))
            key = "jobs:cli-default:job-1"
            await _wait_until(
                pilot,
                lambda: (
                    bool(app.query(InlineApprovalCard))
                    and app.query_one(InlineApprovalCard).is_mounted
                    and bool(app.query_one(InlineApprovalCard).query(".inline-approval-actions"))
                ),
            )
            card = _card(app, key)
            self.assertIn("pendiente 1 de 1", str(card.query_one(".inline-approval-title", Static).renderable))
            diff = card.query_one(".inline-approval-diff", DiffView)
            content = diff.renderable
            assert isinstance(content, Text)
            self.assertIn("8 lineas mas", content.plain)
            self.assertEqual(diff.diff, "\n".join(f"linea {index}" for index in range(20)))
            card.query_one(".inline-approval-approve", Button).press()
            await _wait_until(pilot, lambda: bool(_requests(bridge, "approve")))
            request = _requests(bridge, "approve")[0]
            self.assertEqual(
                request,
                {
                    "type": "approve",
                    "id": request["id"],
                    "conversation_id": CONV,
                    "turn_id": "t3",
                    "job_id": "job-1",
                },
            )
            self.assertEqual(app._approval_tracker._requests[request["id"]], (key, "approve"))
            self.assertTrue(app._busy)

    async def test_rechazar_envia_identidad_original_sin_token(self) -> None:
        bridge = _FakeBridge()
        app = TerminalFaceApp(bridge=bridge)
        async with app.run_test() as pilot:
            await self._ready(app, pilot)
            bridge.emit(_event(confirm_strict=True, confirmation_token="git push"))
            await _wait_until(
                pilot,
                lambda: (
                    bool(app.query(InlineApprovalCard))
                    and app.query_one(InlineApprovalCard).is_mounted
                    and bool(app.query_one(InlineApprovalCard).query(".inline-approval-actions"))
                ),
            )
            card = app.query_one(InlineApprovalCard)
            card.focus()
            await pilot.press("r")
            await _wait_until(pilot, lambda: bool(_requests(bridge, "reject")))
            request = _requests(bridge, "reject")[0]
            self.assertEqual(request["conversation_id"], CONV)
            self.assertEqual((request["turn_id"], request["job_id"]), ("t3", "job-1"))
            self.assertNotIn("token", request)
            self.assertNotIsInstance(app.screen, BridgeApprovalStrictModal)

    async def test_estricta_no_envia_sin_token_ni_con_token_incorrecto(self) -> None:
        from textual.widgets import Button, Input

        bridge = _FakeBridge()
        app = TerminalFaceApp(bridge=bridge)
        async with app.run_test() as pilot:
            await self._ready(app, pilot)
            bridge.emit(_event(confirm_strict=True, confirmation_token="git push"))
            await _wait_until(
                pilot,
                lambda: (
                    bool(app.query(InlineApprovalCard))
                    and app.query_one(InlineApprovalCard).is_mounted
                    and bool(app.query_one(InlineApprovalCard).query(".inline-approval-actions"))
                ),
            )
            app.query_one(InlineApprovalCard).query_one(".inline-approval-approve", Button).press()
            await _wait_until(pilot, lambda: isinstance(app.screen, BridgeApprovalStrictModal))
            self.assertEqual(_requests(bridge, "approve"), [])
            modal = app.screen
            typed = modal.query_one("#strict-input", Input)
            for wrong in ("", "git pull"):
                typed.value = wrong
                await pilot.press("enter")
                await _wait_until(
                    pilot, lambda: "El token no coincide." in str(modal.query_one("#strict-error", Static).renderable)
                )
                self.assertEqual(_requests(bridge, "approve"), [])
                self.assertIs(app.screen, modal)
            typed.value = "  GIT   push "
            await pilot.press("enter")
            await _wait_until(pilot, lambda: bool(_requests(bridge, "approve")))
            self.assertEqual(_requests(bridge, "approve")[0]["token"], "  GIT   push ")
            self.assertEqual(len(app.screen_stack), 1)

    async def test_sending_deshabilita_y_error_correlacionado_permite_reintentar(self) -> None:
        from textual.widgets import Button

        bridge = _FakeBridge()
        app = TerminalFaceApp(bridge=bridge)
        async with app.run_test() as pilot:
            await self._ready(app, pilot)
            bridge.emit(_event())
            await _wait_until(
                pilot,
                lambda: (
                    bool(app.query(InlineApprovalCard))
                    and app.query_one(InlineApprovalCard).is_mounted
                    and bool(app.query_one(InlineApprovalCard).query(".inline-approval-actions"))
                ),
            )
            card = app.query_one(InlineApprovalCard)
            approve = card.query_one(".inline-approval-approve", Button)
            approve.press()
            await _wait_until(pilot, lambda: bool(_requests(bridge, "approve")))
            self.assertTrue(approve.disabled)
            self.assertTrue(card.query_one(".inline-approval-reject", Button).disabled)
            request = _requests(bridge, "approve")[0]
            bridge.emit({"type": "error", "id": request["id"], "message": "La aprobacion esta obsoleta"})
            await _wait_until(pilot, lambda: bool(_pending(app, card.approval_key).error))
            self.assertIn("obsoleta", str(card.query_one(".inline-approval-error", Static).renderable))
            self.assertFalse(approve.disabled)
            self.assertFalse(app._busy)
            self.assertIn("obsoleta", _chat_text(app))
            self.assertEqual(len(app.query(InlineApprovalCard)), 1)

    async def test_replay_sin_request_id_cierra_turno_y_no_anuncia_exito(self) -> None:
        from textual.widgets import Button

        bridge = _FakeBridge()
        app = TerminalFaceApp(bridge=bridge)
        async with app.run_test() as pilot:
            await self._ready(app, pilot)
            bridge.emit(_event())
            await _wait_until(
                pilot,
                lambda: (
                    bool(app.query(InlineApprovalCard))
                    and app.query_one(InlineApprovalCard).is_mounted
                    and bool(app.query_one(InlineApprovalCard).query(".inline-approval-approve"))
                ),
            )
            card = app.query_one(InlineApprovalCard)
            card.query_one(".inline-approval-approve", Button).press()
            await _wait_until(pilot, lambda: bool(_requests(bridge, "approve")))
            bridge.emit(
                {
                    "type": "error",
                    "conversation_id": CONV,
                    "turn_id": "t3",
                    "message": "Aprobacion rechazada: turn_id obsoleto",
                }
            )
            await _wait_until(pilot, lambda: not app._busy and bool(_pending(app, card.approval_key).error))
            self.assertIn("turn_id obsoleto", str(card.query_one(".inline-approval-error", Static).renderable))
            self.assertIn("turn_id obsoleto", _chat_text(app))
            self.assertNotIn("nexo > aprobado", _chat_text(app))
            self.assertEqual(len(app.query(InlineApprovalCard)), 1)

    async def test_lista_recupera_jobs_y_mcp_con_auto_open_serializado(self) -> None:
        bridge = _FakeBridge()
        app = TerminalFaceApp(bridge=bridge)
        async with app.run_test() as pilot:
            await self._ready(app, pilot)
            list_request = _requests(bridge, "approval.list")[-1]
            bridge.emit(
                {
                    "type": "approval.list.result",
                    "id": list_request["id"],
                    "conversation_id": CONV,
                    "items": [
                        _row(),
                        _row(
                            id="mcp-1", source="mcp", kind="tool", summary="Llamar git_push", job_id="", session_id=""
                        ),
                    ],
                }
            )
            await _wait_until(pilot, lambda: len(_requests(bridge, "approval.action")) == 1)
            job_open = _requests(bridge, "approval.action")[0]
            self.assertEqual(
                job_open,
                {
                    "type": "approval.action",
                    "id": job_open["id"],
                    "conversation_id": CONV,
                    "operation": "open",
                    "approval_id": "jobs:abc",
                },
            )
            bridge.emit(_event(turn_id="recovery:abc"))
            bridge.emit(
                {
                    "type": "approval.action.result",
                    "id": job_open["id"],
                    "conversation_id": CONV,
                    "result": {"status": "opened"},
                }
            )
            await _wait_until(pilot, lambda: len(_requests(bridge, "approval.action")) == 2)
            mcp_open = _requests(bridge, "approval.action")[1]
            self.assertEqual(mcp_open["approval_id"], "mcp-1")
            bridge.emit(
                {
                    "type": "approval.action.result",
                    "id": mcp_open["id"],
                    "conversation_id": CONV,
                    "result": {
                        "status": "approval_required",
                        "approval_id": "grant-1",
                        "confirmation_token": "mcp git_push",
                        "expires_at": "2026-11-04T12:05:00Z",
                        "details": {"tool": "git_push"},
                    },
                }
            )
            await _wait_until(
                pilot,
                lambda: (
                    all(item.decidable for item in app._approval_tracker.pending())
                    and len(app._approval_tracker.pending()) == 2
                ),
            )
            self.assertEqual(len(app.query(InlineApprovalCard)), 2)
            self.assertEqual(_pending(app, "mcp:mcp-1").grant_id, "grant-1")

    async def test_mcp_se_retira_solo_tras_resultado_aprobado(self) -> None:
        from textual.widgets import Button, Input

        bridge = _FakeBridge()
        app = TerminalFaceApp(bridge=bridge)
        async with app.run_test() as pilot:
            await self._ready(app, pilot)
            request = _requests(bridge, "approval.list")[-1]
            bridge.emit(
                {
                    "type": "approval.list.result",
                    "id": request["id"],
                    "conversation_id": CONV,
                    "items": [
                        _row(id="mcp-1", source="mcp", kind="tool", summary="Llamar git_push", job_id="", session_id="")
                    ],
                }
            )
            await _wait_until(pilot, lambda: bool(_requests(bridge, "approval.action")))
            opened = _requests(bridge, "approval.action")[0]
            bridge.emit(
                {
                    "type": "approval.action.result",
                    "id": opened["id"],
                    "conversation_id": CONV,
                    "result": {
                        "status": "approval_required",
                        "approval_id": "grant-1",
                        "confirmation_token": "mcp git_push",
                        "details": {"tool": "git_push"},
                    },
                }
            )
            await _wait_until(
                pilot,
                lambda: (
                    bool(app.query(InlineApprovalCard))
                    and app.query_one(InlineApprovalCard).is_mounted
                    and bool(app.query_one(InlineApprovalCard).query(".inline-approval-approve"))
                ),
            )
            card = app.query_one(InlineApprovalCard)
            card.query_one(".inline-approval-approve", Button).press()
            await _wait_until(pilot, lambda: isinstance(app.screen, BridgeApprovalStrictModal))
            app.screen.query_one("#strict-input", Input).value = "mcp git_push"
            await pilot.press("enter")
            await _wait_until(pilot, lambda: len(_requests(bridge, "approval.action")) == 2)
            decision = _requests(bridge, "approval.action")[1]
            self.assertEqual(decision["operation"], "approve")
            self.assertEqual(decision["approval_id"], "mcp-1")
            self.assertEqual(decision["grant_id"], "grant-1")
            self.assertEqual(decision["confirmation_token"], "mcp git_push")
            self.assertEqual(len(app.query(InlineApprovalCard)), 1)
            bridge.emit(
                {
                    "type": "approval.action.result",
                    "id": decision["id"],
                    "conversation_id": CONV,
                    "result": {"status": "approved"},
                }
            )
            await _wait_until(pilot, lambda: not app.query(InlineApprovalCard))
            self.assertIn("aprobado", _chat_text(app))

    async def test_tools_y_fuente_desconocida_no_ofrecen_decision(self) -> None:
        bridge = _FakeBridge()
        app = TerminalFaceApp(bridge=bridge)
        async with app.run_test() as pilot:
            await self._ready(app, pilot)
            request = _requests(bridge, "approval.list")[-1]
            bridge.emit(
                {
                    "type": "approval.list.result",
                    "id": request["id"],
                    "conversation_id": CONV,
                    "items": [
                        _row(id="tools-1", source="tools", kind="tool", job_id=""),
                        _row(id="rara-1", source="rara", kind="otro", job_id=""),
                    ],
                }
            )
            await _wait_until(pilot, lambda: len(app.query(InlineApprovalCard)) == 2)
            for card in app.query(InlineApprovalCard):
                # El mount de la tarjeta pinta sus botones tras el compose: se espera el estado final.
                await _wait_until(
                    pilot,
                    lambda card=card: (
                        not card.query_one(".inline-approval-actions").display
                        and bool(str(card.query_one(".inline-approval-note", Static).renderable))
                    ),
                )
                self.assertFalse(card.query_one(".inline-approval-actions").display)
                self.assertTrue(str(card.query_one(".inline-approval-note", Static).renderable))
            self.assertEqual(_requests(bridge, "approval.action"), [])

    async def test_runtime_status_en_espera_refresca_bandeja(self) -> None:
        bridge = _FakeBridge()
        app = TerminalFaceApp(bridge=bridge)
        async with app.run_test() as pilot:
            await self._ready(app, pilot)
            before = len(_requests(bridge, "approval.list"))
            bridge.emit({"type": "runtime.status", "conversation_id": CONV, "status": "awaiting_approval"})
            await _wait_until(pilot, lambda: len(_requests(bridge, "approval.list")) == before + 1)

    async def test_turn_end_no_retira_job_hasta_confirmacion_de_lista(self) -> None:
        from textual.widgets import Button

        bridge = _FakeBridge()
        app = TerminalFaceApp(bridge=bridge)
        async with app.run_test() as pilot:
            await self._ready(app, pilot)
            bridge.emit(_event())
            await _wait_until(
                pilot,
                lambda: (
                    bool(app.query(InlineApprovalCard))
                    and app.query_one(InlineApprovalCard).is_mounted
                    and bool(app.query_one(InlineApprovalCard).query(".inline-approval-actions"))
                ),
            )
            app.query_one(InlineApprovalCard).query_one(".inline-approval-approve", Button).press()
            await _wait_until(pilot, lambda: bool(_requests(bridge, "approve")))
            bridge.emit({"type": "turn.start", "conversation_id": CONV, "turn_id": "t4"})
            bridge.emit({"type": "message", "conversation_id": CONV, "turn_id": "t4", "text": "Hecho"})
            bridge.emit({"type": "turn.end", "conversation_id": CONV, "turn_id": "t4", "status": "ok"})
            await _wait_until(pilot, lambda: not app._busy)
            self.assertEqual(len(app.query(InlineApprovalCard)), 1)
            request = _requests(bridge, "approval.list")[-1]
            bridge.emit({"type": "approval.list.result", "id": request["id"], "conversation_id": CONV, "items": []})
            await _wait_until(pilot, lambda: not app.query(InlineApprovalCard))
            self.assertIn("aprobado", _chat_text(app))

    async def test_cancel_sigue_funcionando_con_aprobacion_pendiente(self) -> None:

        bridge = _FakeBridge()
        app = TerminalFaceApp(bridge=bridge)
        async with app.run_test() as pilot:
            await self._ready(app, pilot)
            bridge.emit(_event())
            await _wait_until(
                pilot,
                lambda: (
                    bool(app.query(InlineApprovalCard))
                    and app.query_one(InlineApprovalCard).is_mounted
                    and bool(app.query_one(InlineApprovalCard).query(".inline-approval-actions"))
                ),
            )
            prompt = app.query_one("#prompt", Composer)
            prompt.text = "trabaja"
            prompt.focus()
            await pilot.press("enter")
            await _wait_until(pilot, lambda: app._busy)
            prompt.text = "/cancel"
            await pilot.press("enter")
            await _wait_until(pilot, lambda: bool(_requests(bridge, "cancel")))
            self.assertEqual(len(app.query(InlineApprovalCard)), 1)
            self.assertIsNone(app._queued_turn)

    async def test_tarjeta_y_botones_visibles_en_los_tres_anchos(self) -> None:
        from textual.widgets import Button

        bridge = _FakeBridge()
        app = TerminalFaceApp(bridge=bridge)
        async with app.run_test(size=(120, 36)) as pilot:
            await self._ready(app, pilot)
            bridge.emit(_event())
            await _wait_until(
                pilot,
                lambda: (
                    bool(app.query(InlineApprovalCard))
                    and app.query_one(InlineApprovalCard).is_mounted
                    and bool(app.query_one(InlineApprovalCard).query(".inline-approval-actions"))
                ),
            )
            card = app.query_one(InlineApprovalCard)
            for size in ((120, 36), (80, 24), (60, 20)):
                await pilot.resize_terminal(*size)
                await _wait_until(pilot, lambda size=size: app.size.width == size[0])
                card.scroll_visible(animate=False, force=True)
                await _wait_until(pilot, lambda card=card: bool(visible_region(card)))
                for selector in (".inline-approval-approve", ".inline-approval-reject"):
                    button = card.query_one(selector, Button)
                    button.scroll_visible(animate=False, force=True)
                    await _wait_until(pilot, lambda button=button: bool(visible_region(button)))
                    self.assertFalse(button.disabled)
            card.query_one(".inline-approval-approve", Button).press()
            await _wait_until(pilot, lambda: bool(_requests(bridge, "approve")))

    async def test_dock_resiste_historial_largo_y_varios_pendientes_con_aa(self) -> None:

        self.enterContext(patch.dict(os.environ, TERM="xterm-256color", COLORTERM="truecolor", FORCE_COLOR="1"))
        os.environ.pop("NO_COLOR", None)
        bridge = _FakeBridge()
        app = TerminalFaceApp(bridge=bridge)
        async with app.run_test(size=(120, 36)) as pilot:
            await self._ready(app, pilot)
            for index in range(20):
                app._append_assistant(f"historial {index}\n" * 5)
            for index in range(4):
                bridge.emit(
                    _event(
                        job_id=f"job-{index}",
                        summary="resumen " * 100,
                        files=["ruta.py"] * 100,
                        diff="@@ -40,30 +40,30 @@\n" + "-antes\n+despues\n" * 30,
                    )
                )
            await _wait_until(pilot, lambda: len(app.query(InlineApprovalCard)) == 4)
            for size in ((120, 36), (80, 24), (60, 20)):
                await pilot.resize_terminal(*size)
                card = app._approval_cards[app._approval_dock_key]
                await _wait_until(pilot, lambda card=card: bool(visible_region(card)))
                chat = app.query_one("#chat")
                chat.scroll_home(animate=False)
                for selector in (".inline-approval-approve", ".inline-approval-reject", ".inline-approval-view"):
                    button = card.query_one(selector)
                    await _wait_until(
                        pilot,
                        lambda button=button: visible_region(button) == button.region and button.region.height > 0,
                    )
                    self.assertLessEqual(button.region.bottom, app.query_one("#inputbar").region.y)
                    samples = measure(button)
                    self.assertTrue(samples, (size, selector))
                    for sample in samples:
                        self.assertGreaterEqual(sample["ratio"], sample["threshold"], (size, selector, sample))
                for widget in card.query(Static):
                    for sample in measure(widget):
                        self.assertGreaterEqual(sample["ratio"], sample["threshold"], (size, sample))
                if size == (120, 36):
                    self.assertTrue(any("40" in sample["text"] for sample in measure(card.query_one(DiffView))))
                prompt = app.query_one("#prompt", Composer)
                self.assertEqual(visible_region(prompt), prompt.region)
                self.assertEqual(sum(card.display for card in app._approval_cards.values()), 1)
                card.focus()
                before = app._approval_dock_key
                await pilot.press("n")
                await _wait_until(pilot, lambda before=before: app._approval_dock_key != before)
            self.assertEqual(_requests(bridge, "approve"), [])

    async def test_atajos_respetan_foco_y_no_reenvian_mientras_envia(self) -> None:

        bridge = _FakeBridge()
        app = TerminalFaceApp(bridge=bridge)
        async with app.run_test(size=(60, 20)) as pilot:
            await self._ready(app, pilot)
            bridge.emit(_event())
            await _wait_until(pilot, lambda: bool(app.query(InlineApprovalCard)))
            prompt = app.query_one("#prompt", Composer)
            prompt.focus()
            await pilot.press("a", "r", "d")
            self.assertEqual(prompt.text, "ard")
            self.assertEqual(_requests(bridge, "approve") + _requests(bridge, "reject"), [])
            self.assertNotIsInstance(app.screen, ApprovalDiffModal)
            card = app.query_one(InlineApprovalCard)
            card.query_one(".inline-approval-reject").focus()
            await pilot.press("a", "a", "r")
            await _wait_until(pilot, lambda: bool(_requests(bridge, "approve")))
            self.assertEqual(len(_requests(bridge, "approve")), 1)
            self.assertEqual(_requests(bridge, "reject"), [])
            self.assertEqual(len(app.query(InlineApprovalCard)), 1)

    async def test_diff_completo_numerado_inerte_y_token_humano_con_atajos(self) -> None:
        from textual.widgets import Input

        self.enterContext(patch.dict(os.environ, TERM="xterm-256color", COLORTERM="truecolor", FORCE_COLOR="1"))
        os.environ.pop("NO_COLOR", None)
        bridge = _FakeBridge()
        app = TerminalFaceApp(bridge=bridge)
        async with app.run_test(size=(60, 20)) as pilot:
            await self._ready(app, pilot)
            diff = "@@ -40,20 +40,20 @@\n" + "-[bold]antes[/bold]\n+[link=x]despues[/link]\n" * 20
            bridge.emit(_event(diff=diff, confirm_strict=True, confirmation_token="git push"))
            await _wait_until(pilot, lambda: bool(app.query(InlineApprovalCard)))
            card = app.query_one(InlineApprovalCard)
            card.focus()
            await pilot.press("d")
            await _wait_until(pilot, lambda: isinstance(app.screen, ApprovalDiffModal))
            view = app.screen.query_one(DiffView)
            self.assertIsNone(view.max_lines)
            content = view.renderable
            assert isinstance(content, Text)
            self.assertIn("40 - [bold]antes[/bold]", content.plain)
            self.assertIn("59 + [link=x]despues[/link]", content.plain)
            self.assertEqual(view.diff, diff)
            for size in ((120, 36), (80, 24), (60, 20)):
                await pilot.resize_terminal(*size)
                close = app.screen.query_one("#approval-diff-close")
                await _wait_until(
                    pilot, lambda close=close: bool(close.region) and visible_region(close) == close.region
                )
                samples = measure(view)
                self.assertTrue(samples, size)
                for sample in samples:
                    self.assertGreaterEqual(sample["ratio"], sample["threshold"], (size, sample))
            await pilot.press("a", "r")
            self.assertEqual(_requests(bridge, "approve") + _requests(bridge, "reject"), [])
            await pilot.press("escape")
            card.focus()
            await pilot.press("a")
            await _wait_until(pilot, lambda: isinstance(app.screen, BridgeApprovalStrictModal))
            token_input = app.screen.query_one("#strict-input", Input)
            self.assertEqual(token_input.value, "")
            await pilot.press("enter")
            self.assertEqual(_requests(bridge, "approve"), [])
            token_input.value = "git push"
            await pilot.press("enter")
            await _wait_until(pilot, lambda: bool(_requests(bridge, "approve")))
            self.assertEqual(_requests(bridge, "approve")[0]["token"], "git push")

    async def test_kind_desconocido_con_identidad_falla_cerrado(self) -> None:
        bridge = _FakeBridge()
        app = TerminalFaceApp(bridge=bridge)
        async with app.run_test() as pilot:
            await self._ready(app, pilot)
            bridge.emit(_event(kind="nuevo_desconocido"))
            await _wait_until(pilot, lambda: bool(app.query(InlineApprovalCard)))
            card = app.query_one(InlineApprovalCard)
            await _wait_until(pilot, lambda: not card.query_one(".inline-approval-actions").display)
            card.focus()
            await pilot.press("a", "r")
            app._send_approval_decision(card.approval_key, True, "")
            self.assertEqual(_requests(bridge, "approve") + _requests(bridge, "reject"), [])

    async def test_lista_parcialmente_invalida_conserva_pendientes_y_bloquea_decision(self) -> None:
        bridge = _FakeBridge()
        app = TerminalFaceApp(bridge=bridge)
        async with app.run_test() as pilot:
            await self._ready(app, pilot)
            first_list = _requests(bridge, "approval.list")[-1]
            bridge.emit(
                {
                    "type": "approval.list.result",
                    "id": first_list["id"],
                    "conversation_id": CONV,
                    "items": [_row()],
                }
            )
            bridge.emit(_event())
            await _wait_until(pilot, lambda: len(app.query(InlineApprovalCard)) == 1)
            card = app.query_one(InlineApprovalCard)

            app._refresh_approvals()
            await _wait_until(pilot, lambda: len(_requests(bridge, "approval.list")) >= 2)
            bad_list = _requests(bridge, "approval.list")[-1]
            bridge.emit(
                {
                    "type": "approval.list.result",
                    "id": bad_list["id"],
                    "conversation_id": CONV,
                    "items": [_row(), {"source": "jobs"}],
                }
            )
            await _wait_until(pilot, lambda: app._approval_inventory_invalid)
            self.assertEqual(len(app.query(InlineApprovalCard)), 1)
            self.assertTrue(card.disabled)
            app._send_approval_decision(card.approval_key, True, "")
            self.assertEqual(_requests(bridge, "approve"), [])

            app._refresh_approvals()
            await _wait_until(pilot, lambda: len(_requests(bridge, "approval.list")) >= 3)
            good_list = _requests(bridge, "approval.list")[-1]
            bridge.emit(
                {
                    "type": "approval.list.result",
                    "id": good_list["id"],
                    "conversation_id": CONV,
                    "items": [_row()],
                }
            )
            await _wait_until(pilot, lambda: not app._approval_inventory_invalid)
            self.assertFalse(card.disabled)


class _Runtime:
    def __init__(self, job: AgentJob) -> None:
        self.job = job
        self.active_job_id = job.job_id

    def pending_approvals(self) -> tuple[AgentJob, ...]:
        return (self.job,) if self.job.status == "awaiting_approval" else ()

    def list_jobs(self) -> tuple[AgentJob, ...]:
        return (self.job,)


class _ApprovalPort:
    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []

    def resolve(self, engine: Any, scope: Any, **fields: Any) -> str:
        self.calls.append(fields)
        runtime = engine.agent_runtime
        runtime.job = replace(
            runtime.job,
            status="completed",
            requires_approval=False,
            pending_patch=None,
            final_result="Job aprobado por bridge",
        )
        return "Job aprobado por bridge"


class _ApprovalEngine(_Engine):
    def __init__(self, scope: Any, *, initially_pending: bool) -> None:
        super().__init__(scope)
        job = AgentJob.create(kind="turn", objective="Aplicar cambio", input_query="aplica")
        job = replace(
            job,
            status="awaiting_approval" if initially_pending else "queued",
            requires_approval=True,
            pending_patch={
                "changes": [{"path": "app.py", "content": "nuevo = 1\n", "operation": "replace"}],
                "confirmation_policy": "confirm",
            },
            affected_paths=("app.py",),
            artifacts={"conversation_id": scope.conversation_id},
        )
        self.agent_runtime = _Runtime(job)
        self.initially_pending = initially_pending

    def process(
        self, text: str, progress_callback: Any = None, stream_callback: Any = None, attachment_ids: Any = ()
    ) -> str:
        response = super().process(text, progress_callback, stream_callback, attachment_ids)
        if text == "aplica":
            self.agent_runtime.job = replace(self.agent_runtime.job, status="awaiting_approval")
        return response


class _RealHarness:
    def __init__(self, root: Path, *, initially_pending: bool) -> None:
        self.catalog = _Catalog(root, ids=("a",))
        self.port = _ApprovalPort()
        self.initially_pending = initially_pending
        self.engine: _ApprovalEngine | None = None
        self.multiplexer: BridgeMultiplexer | None = None

    def factory(self, emit: Any) -> _Started:
        def engine_factory(conversation_id: str) -> _ApprovalEngine:
            self.engine = _ApprovalEngine(
                self.catalog.scope_for(conversation_id),
                initially_pending=self.initially_pending,
            )
            return self.engine

        self.multiplexer = BridgeMultiplexer(
            engine_factory,
            emit,
            initial_conversation_id="a",
            lifecycle=self.catalog,
            runtime_approvals=self.port,
        )
        return _Started(self.multiplexer, _fake_engine())


@unittest.skipUnless(_HAS_TEXTUAL, "requiere el extra [tui] (textual)")
class RealBridgeApprovalTests(PilotTestCase):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)

    async def asyncTearDown(self) -> None:
        self._tmp.cleanup()
        await super().asyncTearDown()

    def _app(self, *, initially_pending: bool) -> tuple[TerminalFaceApp, _RealHarness]:
        harness = _RealHarness(self.root, initially_pending=initially_pending)
        return TerminalFaceApp(bridge=TerminalBridgeClient(harness.factory)), harness

    async def test_real_evento_aprobar_y_turn_end_confirman_por_lista(self) -> None:
        from textual.widgets import Button

        app, harness = self._app(initially_pending=False)
        async with app.run_test() as pilot:
            await _wait_until(pilot, lambda: app._engine is not None and not app._busy)
            prompt = app.query_one("#prompt", Composer)
            prompt.text = "aplica"
            prompt.focus()
            await pilot.press("enter")
            await _wait_until(
                pilot,
                lambda: (
                    any(item.decidable for item in app._approval_tracker.pending())
                    and bool(app.query(InlineApprovalCard))
                    and app.query_one(InlineApprovalCard).is_mounted
                    and bool(app.query_one(InlineApprovalCard).query(".inline-approval-approve"))
                ),
                timeout=20,
            )
            card = app.query_one(InlineApprovalCard)
            item = _pending(app, card.approval_key)
            card.query_one(".inline-approval-approve", Button).press()
            await _wait_until(pilot, lambda: bool(harness.port.calls) and not app._busy, timeout=20)
            await _wait_until(pilot, lambda: not app.query(InlineApprovalCard), timeout=20)
            self.assertEqual(harness.port.calls[0]["decision"], "approve")
            self.assertEqual(harness.port.calls[0]["job_id"], item.job_id)
            self.assertEqual(harness.port.calls[0]["turn_id"], item.turn_id)
            assert harness.engine is not None
            self.assertEqual(harness.engine.agent_runtime.job.status, "completed")
            self.assertIn("Job aprobado por bridge", _chat_text(app))
            self.assertIn("aprobado", _chat_text(app))

    async def test_real_lista_open_evento_recupera_tarjeta_decidible(self) -> None:
        app, harness = self._app(initially_pending=True)
        async with app.run_test() as pilot:
            await _wait_until(pilot, lambda: app._engine is not None and not app._busy)
            await _wait_until(pilot, lambda: bool(app.query(InlineApprovalCard)), timeout=20)
            await _wait_until(
                pilot,
                lambda: any(item.decidable for item in app._approval_tracker.pending()),
                timeout=20,
            )
            item = app._approval_tracker.pending()[0]
            self.assertTrue(item.turn_id.startswith("recovery:"))
            assert harness.engine is not None
            self.assertEqual(item.job_id, harness.engine.agent_runtime.job.job_id)
            self.assertIsNotNone(harness.multiplexer)


if __name__ == "__main__":
    unittest.main()
