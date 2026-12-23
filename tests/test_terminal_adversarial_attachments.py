"""Presupuesto y copia confirmada de adjuntos con Pilot y el bridge real."""

from __future__ import annotations

import tempfile
from pathlib import Path
from unittest.mock import patch

from textual.widgets import Static

from nexo.bridge import protocol
from nexo.terminal.app import TerminalFaceApp
from nexo.terminal.screens.attachments import AttachmentsModal
from tests.terminal_bridge_harness import submit, wait_ready
from tests.test_terminal_attachments_pilot import _AttachmentProbe, _rendered_text
from tests.test_terminal_face_app import _wait_until
from tests.textual_pilot_utils import PilotTestCase


class AdversarialAttachmentsTests(PilotTestCase):
    async def test_presupuesto_rechaza_la_copia_sin_publicar_una_referencia(self) -> None:
        with (
            tempfile.TemporaryDirectory() as directory,
            _AttachmentProbe(Path(directory)) as probe,
            patch("nexo.conversation_attachments.MAX_STAGED_ATTACHMENT_BYTES", 64),
        ):
            path = probe.project / "nota.txt"
            path.write_bytes(b"x" * 65)
            assert probe.client is not None
            app = TerminalFaceApp(bridge=probe.client)
            async with app.run_test(size=(80, 24)) as pilot:
                await wait_ready(app, pilot)
                controls = app.shell.chat.controls
                await _wait_until(pilot, lambda: controls.attachments_available)
                await submit(app, pilot, f"/attach {path.name}")
                await _wait_until(
                    pilot,
                    lambda: (
                        isinstance(app.screen, AttachmentsModal)
                        and any(
                            "AttachmentContentTooLarge" in _rendered_text(widget)
                            for widget in app.screen.query(Static).filter("#attach-error")
                        )
                    ),
                )
                self.assertFalse(controls.attachments.staging)
                self.assertEqual(controls.attachments.attachment_ids(), [])
                self.assertEqual(probe.events_of(protocol.EVT_ATTACHMENT_STAGED), [])
                self.assertEqual(probe.events_of(protocol.EVT_TURN_START), [])

    async def test_el_turno_conserva_la_copia_confirmada_si_cambia_el_original(self) -> None:
        with tempfile.TemporaryDirectory() as directory, _AttachmentProbe(Path(directory)) as probe:
            original = "Contenido confirmado para la reseña."
            replacement = "Contenido posterior de la misma nota."
            path = probe.project / "notas [abril].txt"
            path.write_text(original, encoding="utf-8")
            assert probe.client is not None
            app = TerminalFaceApp(bridge=probe.client)
            async with app.run_test(size=(120, 36)) as pilot:
                await wait_ready(app, pilot)
                controls = app.shell.chat.controls
                await _wait_until(pilot, lambda: controls.attachments_available)
                await submit(app, pilot, f'/attach "{path.name}"')
                await _wait_until(pilot, lambda: controls.attachments.count() == 1)
                path.write_text(replacement, encoding="utf-8")
                await pilot.press("escape")
                await _wait_until(pilot, lambda: not isinstance(app.screen, AttachmentsModal))
                await submit(app, pilot, "Resume la nota adjunta")
                await _wait_until(pilot, lambda: bool(probe.events_of(protocol.EVT_TURN_END)) and not app._busy)
                self.assertEqual(probe.events_of(protocol.EVT_TURN_END)[0]["status"], "ok")
                self.assertEqual(controls.attachments.attachment_ids(), [])
                with probe.lock:
                    self.assertTrue(any(original in prompt for prompt in probe.prompts))
                    self.assertFalse(any(replacement in prompt for prompt in probe.prompts))
