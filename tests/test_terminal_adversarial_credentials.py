"""La entrada enmascarada se descarta al cerrar sin guardar."""

from __future__ import annotations

import json
import logging
import tempfile
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

from textual.widgets import Button, Input

from nexo.bridge import protocol
from nexo.terminal.credentials_ui import CredentialSecretModal
from tests.terminal_bridge_harness import EngineProbe, wait_ready
from tests.test_terminal_credentials_ui import _ListHandler, _rendered_text, _secret_modal_ready
from tests.test_terminal_face_app import _wait_until
from tests.textual_pilot_utils import PilotTestCase


class AdversarialCredentialsTests(PilotTestCase):
    async def test_cancelar_credencial_borra_entrada_y_conserva_borrador(self) -> None:
        marker = f"ficticio-{uuid4().hex}"
        log_messages = _ListHandler()
        logger = logging.getLogger("nexo")
        logger.addHandler(log_messages)
        self.addCleanup(logger.removeHandler, log_messages)
        with tempfile.TemporaryDirectory() as directory, EngineProbe(Path(directory)) as probe:
            app = probe.app
            client = probe.client
            assert client is not None
            with patch.object(client, "send", wraps=client.send) as send:
                async with app.run_test(size=(120, 36)) as pilot:
                    await wait_ready(app, pilot)
                    composer = app.shell.chat.controls.editor
                    composer.text = "Borrador de prueba"
                    app.query_one("#nav-chat").focus()
                    await pilot.press("9")
                    await _wait_until(pilot, lambda: app.shell.active == "settings")
                    app.query_one("#st-nav-credentials", Button).press()
                    await _wait_until(pilot, lambda: not app.query_one("#st-cred-set-btn", Button).disabled)
                    app.query_one("#st-cred-set-btn", Button).press()
                    await _wait_until(pilot, lambda: _secret_modal_ready(app))
                    entry = app.screen.query_one("#cred-secret-input", Input)
                    self.assertTrue(entry.password)
                    entry.focus()
                    entry.value = marker
                    await pilot.pause()
                    self.assertFalse(marker in app.export_screenshot(), "Entrada visible en el SVG del diálogo")

                    await pilot.press("escape")
                    await _wait_until(pilot, lambda: not isinstance(app.screen, CredentialSecretModal))
                    self.assertEqual(composer.text, "Borrador de prueba")
                    self.assertFalse(
                        any(call.args and call.args[0] == protocol.REQ_CREDENTIALS_SET for call in send.call_args_list)
                    )
                    app.query_one("#st-cred-set-btn", Button).press()
                    await _wait_until(pilot, lambda: _secret_modal_ready(app))
                    reopened_entry = app.screen.query_one("#cred-secret-input", Input)
                    self.assertFalse(bool(reopened_entry.value), "El diálogo reabrió con la entrada anterior")
                    visible = "\n".join(
                        _rendered_text(widget) for screen in app.screen_stack for widget in screen.query("*")
                    )
                    observed = {
                        "widgets": visible,
                        "historial del compositor": str(composer._history),
                        "eventos": json.dumps(probe.events.items, default=str),
                        "logs": "\n".join(log_messages.messages),
                        "captura de reapertura": app.export_screenshot(),
                    }
                    for surface, value in observed.items():
                        self.assertFalse(marker in value, f"Valor sintético visible en {surface}")
