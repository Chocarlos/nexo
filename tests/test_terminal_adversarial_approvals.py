"""La navegación y el cierre de un diálogo no son una decisión humana."""

from __future__ import annotations

import json
import tempfile
from pathlib import Path
from unittest.mock import patch

from textual.widgets import Button, OptionList, Select, Static

from nexo.bridge import protocol
from nexo.conversation_scope import ConversationScopeStore, PermissionMode
from nexo.llm_providers.base import ToolCall
from nexo.permission_policy import AUTOMATIC_MODE_WARNING
from nexo.terminal.screens.confirmation import ConfirmActionModal
from nexo.terminal.screens.inbox import InboxSection
from nexo.terminal.screens.permissions import PermissionDialog
from tests.terminal_bridge_harness import EngineProbe, submit, wait_ready
from tests.terminal_contrast_utils import visible_region
from tests.test_headless_turn import DIFF, EDIT_OBJECTIVE
from tests.test_terminal_face_app import _wait_until
from tests.textual_pilot_utils import PilotTestCase


class AdversarialPermissionsTests(PilotTestCase):
    async def test_escape_tras_elegir_automatico_no_cambia_el_permiso(self) -> None:
        with tempfile.TemporaryDirectory() as directory, EngineProbe(Path(directory)) as probe:
            app = probe.app
            client = probe.client
            assert client is not None
            with patch.object(client, "send", wraps=client.send) as send:
                async with app.run_test(size=(80, 24)) as pilot:
                    await wait_ready(app, pilot)
                    conversation_id = client.active_conversation_id
                    chips = app.shell.chat.controls.chips
                    chips.select(next(i for i, chip in enumerate(chips.chips) if chip.kind == "permission"))
                    chips.focus()
                    await pilot.press("enter")
                    await _wait_until(
                        pilot, lambda: isinstance(app.screen, PermissionDialog) and bool(app.screen.query(Select))
                    )
                    dialog = app.screen
                    dialog.query_one(Select).value = PermissionMode.AUTOMATIC.value
                    apply = dialog.query_one("#s9-apply", Button)
                    await _wait_until(pilot, lambda: not apply.disabled)
                    warning = dialog.query_one("#s9-consequences", Static).renderable
                    self.assertIn(AUTOMATIC_MODE_WARNING, str(warning))
                    await pilot.press("escape")
                    await _wait_until(pilot, lambda: not isinstance(app.screen, PermissionDialog))
                    self.assertFalse(
                        any(call.args and call.args[0] == protocol.REQ_PERMISSION_SET for call in send.call_args_list)
                    )
                    scope = ConversationScopeStore(probe.data_root).load(conversation_id)
                    self.assertEqual(scope.permission_mode, PermissionMode.ASK)

    async def test_confirmacion_en_bandeja_enfoca_cancelar_y_escape_conserva_el_pendiente(self) -> None:
        edit = ToolCall(id="s18-edit", name="apply_file_diff", arguments=json.dumps({"path": "calc.py", "diff": DIFF}))
        with tempfile.TemporaryDirectory() as directory, EngineProbe(Path(directory), scripts=((edit,), ())) as probe:
            app = probe.app
            client = probe.client
            assert client is not None
            target = probe.project / "calc.py"
            original = target.read_bytes()
            with patch.object(client, "send", wraps=client.send) as send:
                async with app.run_test(size=(120, 36)) as pilot:
                    await wait_ready(app, pilot)
                    await submit(app, pilot, EDIT_OBJECTIVE)
                    await _wait_until(pilot, lambda: bool(probe.turn_events(protocol.EVT_APPROVAL)) and not app._busy)
                    await pilot.press("f3")
                    await _wait_until(pilot, lambda: bool(probe.events.of(protocol.EVT_APPROVAL_GET)))
                    inbox = app.query_one(InboxSection)
                    approve = inbox.query_one("#inbox-approve", Button)
                    await _wait_until(pilot, lambda: not approve.disabled)
                    approve.focus()
                    await pilot.press("enter")
                    await _wait_until(
                        pilot,
                        lambda: (
                            isinstance(app.screen, ConfirmActionModal)
                            and any(visible_region(widget) for widget in app.screen.query("#confirm-accept"))
                        ),
                    )
                    self.assertEqual(getattr(app.screen.focused, "id", None), "confirm-cancel")
                    await pilot.press("escape")
                    await _wait_until(pilot, lambda: not isinstance(app.screen, ConfirmActionModal))
                    self.assertEqual(inbox.query_one(OptionList).option_count, 1)
                    self.assertFalse(
                        any(call.args and call.args[0] == protocol.REQ_APPROVE for call in send.call_args_list)
                    )
                    self.assertEqual(target.read_bytes(), original)
