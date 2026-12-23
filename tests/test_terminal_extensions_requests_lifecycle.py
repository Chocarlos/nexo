"""Pruebas P9.3: ciclo de vida de BridgeRequests (close, boot_failed, cambios de foco, 0 NoMatches)."""

from __future__ import annotations

import pytest
from textual.widgets import Static

from nexo.terminal.app import TerminalFaceApp
from tests.test_terminal_bridge_approvals import _FakeBridge
from tests.test_terminal_face_app import _wait_until
from tests.textual_pilot_utils import PilotTestCase


class BridgeRequestsLifecycleTests(PilotTestCase):
    async def test_close_cancela_pendientes_e_ignora_tardios_y_nuevos_submits(self) -> None:
        bridge = _FakeBridge()
        app = TerminalFaceApp(bridge=bridge)
        async with app.run_test(size=(120, 36)) as pilot:
            await _wait_until(pilot, lambda: not app._busy)
            received: list[dict] = []
            req_id = app.shell.requests.submit(
                lambda: bridge.send("mission.get", conversation_id=bridge.active_conversation_id),
                received.append,
                responses=("mission.snapshot",),
                timeout=0.05,
            )
            assert req_id in app.shell.requests.pending

            app.shell.requests.close()
            assert not app.shell.requests.pending
            assert req_id in app.shell.requests.retired_ids

            # Timer expirado y eventos tardios tras close() nunca disparan callbacks.
            await pilot.pause(0.1)
            app.shell.requests.receive(
                {"type": "mission.snapshot", "id": req_id, "conversation_id": bridge.active_conversation_id}
            )
            assert received == []

            # Nuevos submits tras close() fallan cerrado sin colgar timers.
            with pytest.raises(RuntimeError, match="cerradas"):
                app.shell.requests.submit(
                    lambda: bridge.send("mission.get", conversation_id=bridge.active_conversation_id),
                    received.append,
                    responses=("mission.snapshot",),
                )

    async def test_boot_failed_y_cambios_rapidos_de_conversacion_sin_nomatches(self) -> None:
        bridge = _FakeBridge()
        app = TerminalFaceApp(bridge=bridge)
        async with app.run_test(size=(120, 36)) as pilot:
            await _wait_until(pilot, lambda: not app._busy)
            stale_results: list[dict] = []
            req_old = app.shell.requests.submit(
                lambda: bridge.send("review.get", conversation_id=bridge.active_conversation_id),
                stale_results.append,
                responses=("review.snapshot",),
                timeout=10.0,
            )

            # Cambio rapido de conversacion retira pendientes del alcance previo sin lanzar NoMatches.
            bridge.active_conversation_id = "conv-otra-1"
            bridge.emit({"type": "runtime.status", "conversation_id": "conv-otra-1", "status": "idle"})
            bridge.emit({"type": "review.snapshot", "id": req_old, "conversation_id": "conv-otra-1"})
            bridge.active_conversation_id = "conv-otra-2"
            bridge.emit(
                {
                    "type": "conversation.catalog",
                    "conversations": [{"conversation_id": "conv-otra-2", "title": "Dos", "runtime_status": "idle"}],
                }
            )
            await pilot.pause()
            assert stale_results == []
            assert req_old in app.shell.requests.retired_ids

            # boot_failed cierra solicitudes y deja indicadores limpios.
            app.shell.boot_failed()
            assert app.shell.closed is True
            assert app.shell.runtime == "no disponible"
            assert not app.shell.requests.pending
            assert "No se pudo conectar" in str(app.query_one("#context-mission", Static).renderable)
            # Eventos posteriores a boot_failed se descartan limpiamente sin NoMatches.
            bridge.emit({"type": "runtime.status", "conversation_id": "conv-otra-2", "status": "idle"})
            bridge.emit({"type": "error", "conversation_id": "conv-otra-2", "message": "tardio"})
            await pilot.pause()
