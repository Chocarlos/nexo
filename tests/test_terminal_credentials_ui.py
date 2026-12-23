"""Credenciales TUI (S13, F6): entrada enmascarada, confirmacion y prueba de no-fuga."""

from __future__ import annotations

import json
import logging
import os
import tempfile
from collections.abc import Callable
from pathlib import Path
from typing import Any
from unittest.mock import patch

from textual.geometry import Region
from textual.widgets import Button, Input, ListView, Static

from nexo.bridge.events import safe_credential_descriptor
from nexo.credentials import CredentialStore
from nexo.terminal.app import TerminalFaceApp
from nexo.terminal.credentials_ui import (
    CredentialSecretModal,
    TypedConfirmationModal,
    credential_status_text,
    parse_credentials_catalog,
    validate_secret_input,
)
from nexo.terminal.screens.confirmation import ConfirmActionModal
from nexo.terminal.screens.models import ModelsScreen
from tests.terminal_contrast_utils import measure, visible_region
from tests.test_terminal_face_app import _fake_credential_store, _fake_engine, _wait_for_selector, _wait_until
from tests.textual_pilot_utils import PilotTestCase

CONV = "cli-default"


def _rendered_text(widget: Any) -> str:
    if isinstance(widget, ListView):
        return "\n".join(_rendered_text(child) for child in widget.query(Static))
    width = max(int(getattr(widget.region, "width", 0) or 0), 1)
    height = max(int(getattr(widget.region, "height", 0) or 0), 1)
    region = Region(0, 0, width, height)
    return "\n".join("".join(seg.text for seg in strip.simplify()) for strip in widget.render_lines(region))


def _list_rows_text(list_widget: ListView, row_class: str) -> str:
    return "\n".join(_rendered_text(row) for row in list_widget.query(f".{row_class}"))


class _ListHandler(logging.Handler):
    def __init__(self) -> None:
        super().__init__()
        self.messages: list[str] = []

    def emit(self, record: logging.LogRecord) -> None:
        self.messages.append(self.format(record))


class CredentialsFakeBridge:
    """Fake correlacionado de credentials.*, model.list y paneles base de Ajustes."""

    def __init__(self, initial_entries: list[dict[str, Any]] | None = None) -> None:
        self.active_conversation_id = CONV
        self.engine = _fake_engine()
        self.requests: list[dict[str, Any]] = []
        self.emitted: list[dict[str, Any]] = []
        self.stored_secrets: dict[str, str] = {}
        self.fail_next_set = False
        self.fail_next_delete = False
        self._entries: dict[str, dict[str, Any]] = {
            entry["name"]: dict(entry)
            for entry in (
                initial_entries
                if initial_entries is not None
                else [
                    {
                        "name": "OPENAI_API_KEY",
                        "hint": "",
                        "storage": "",
                        "source": "missing",
                        "updated_at": "",
                        "profiles": ["gpt-cloud"],
                    },
                    {
                        "name": "ANTHROPIC_API_KEY",
                        "hint": "entorno",
                        "storage": "environment",
                        "source": "environment",
                        "updated_at": "",
                        "profiles": ["claude-cloud"],
                    },
                ]
            )
        }
        self._sink: Callable[[dict[str, Any]], None] | None = None
        self._next = 0

    def set_event_sink(self, sink: Callable[[dict[str, Any]], None]) -> None:
        self._sink = sink

    def start(self) -> None:
        self.emit({"type": "ready", "capabilities": {"features": {"approvals": 1}}})

    def wait_ready(self, timeout: float | None = None) -> Any:
        del timeout
        return self.engine

    def close(self) -> None:
        return None

    def emit(self, event: dict[str, Any]) -> None:
        self.emitted.append(event)
        if self._sink is not None:
            self._sink(event)

    def _catalog_payload(self) -> list[dict[str, Any]]:
        return [dict(item) for item in self._entries.values()]

    def send(self, request_type: str, **fields: Any) -> str:
        self._next += 1
        req_id = f"cred-{self._next}"
        self.requests.append({"type": request_type, "id": req_id, **fields})
        conv = fields.get("conversation_id", self.active_conversation_id)
        if request_type == "credentials.list":
            self.emit({"type": "ack", "id": req_id, "conversation_id": conv})
            # El multiplexer real emite credentials.catalog sin id.
            self.emit({"type": "credentials.catalog", "credentials": self._catalog_payload()})
        elif request_type == "credentials.set":
            name = str(fields.get("credential_name", "")).strip().upper()
            secret = str(fields.get("secret", ""))
            self.emit({"type": "ack", "id": req_id, "conversation_id": conv})
            if self.fail_next_set:
                self.fail_next_set = False
                self.emit(
                    {
                        "type": "error",
                        "id": req_id,
                        "conversation_id": conv,
                        "message": "El llavero rechazo guardar la credencial.",
                    }
                )
                return req_id
            self.stored_secrets[name] = secret
            hint = f"{secret[:4]}...{secret[-4:]}" if len(secret) > 8 else "****"
            profiles = list(self._entries.get(name, {}).get("profiles") or [])
            entry = safe_credential_descriptor(
                {
                    "name": name,
                    "hint": hint,
                    "storage": "dpapi",
                    "source": "store",
                    "updated_at": "2026-11-16T12:00:00Z",
                    "profiles": profiles,
                }
            )
            assert entry is not None
            self._entries[name] = entry
            self.emit({"type": "credential.changed", "action": "set", "name": name, "credential": dict(entry)})
            self.emit({"type": "credentials.catalog", "credentials": self._catalog_payload()})
        elif request_type == "credentials.delete":
            name = str(fields.get("credential_name", "")).strip().upper()
            self.emit({"type": "ack", "id": req_id, "conversation_id": conv})
            if self.fail_next_delete:
                self.fail_next_delete = False
                self.emit(
                    {
                        "type": "error",
                        "id": req_id,
                        "conversation_id": conv,
                        "message": "No se pudo borrar del llavero.",
                    }
                )
                return req_id
            self.stored_secrets.pop(name, None)
            if name in self._entries:
                self._entries[name] = {
                    **self._entries[name],
                    "hint": "",
                    "storage": "",
                    "source": "missing",
                    "updated_at": "",
                }
            self.emit({"type": "credential.changed", "action": "delete", "name": name, "deleted": True})
            self.emit({"type": "credentials.catalog", "credentials": self._catalog_payload()})
        elif request_type == "model.list":
            self.emit(
                {
                    "type": "model.catalog",
                    "conversation_id": conv,
                    "active_model": "auto",
                    "selected_model": "auto",
                    "options": [{"id": "auto", "label": "Auto", "provider": "auto", "scope": "local", "ready": True}],
                }
            )
        elif request_type == "cloud.policy.get":
            self.emit(
                {
                    "type": "cloud.policy.changed",
                    "id": req_id,
                    "conversation_id": conv,
                    "policy": {"available": False, "enabled": False, "reason": "Sin proyecto"},
                }
            )
        elif request_type == "isolation.get":
            self.emit(
                {
                    "type": "isolation.changed",
                    "id": req_id,
                    "conversation_id": conv,
                    "isolation": {
                        "mode": "untrusted_only",
                        "session": "oneshot",
                        "provider": "auto",
                        "active_provider": "docker",
                        "detecting": False,
                        "degraded": False,
                        "host_on_approval": False,
                        "warnings": [],
                        "locked_fields": [],
                    },
                }
            )
        elif request_type == "diagnostics.get":
            self.emit(
                {
                    "type": "diagnostics.snapshot",
                    "id": req_id,
                    "conversation_id": conv,
                    "diagnostics": {"license": {"tier": "free", "active": True}},
                }
            )
        elif request_type == "mission.get":
            self.emit({"type": "mission.snapshot", "id": req_id, "conversation_id": conv, "mission": None})
        elif request_type == "proc.list":
            self.emit(
                {
                    "type": "mission.extras.snapshot",
                    "id": req_id,
                    "conversation_id": conv,
                    "extras": {"kind": "processes", "available": True, "rows": []},
                }
            )
        elif request_type == "approval.list":
            self.emit({"type": "approval.list.result", "id": req_id, "conversation_id": conv, "items": []})
        return req_id


def _assert_secret_never_leaks(
    test_case: PilotTestCase,
    app: TerminalFaceApp,
    *,
    forbidden: tuple[str, ...],
    events: list[dict[str, Any]],
    log_messages: list[str],
    check_svg: bool = True,
) -> None:
    """Audita widgets, compositor, eventos del bridge, logs y captura SVG."""
    widget_dump: list[str] = []
    for screen in app.screen_stack:
        for widget in screen.query("*"):
            widget_dump.append(_rendered_text(widget))
            if hasattr(widget, "value"):
                widget_dump.append(str(getattr(widget, "value", "") or ""))
            if hasattr(widget, "renderable"):
                widget_dump.append(str(getattr(widget, "renderable", "") or ""))
            if hasattr(widget, "label"):
                widget_dump.append(str(getattr(widget, "label", "") or ""))
    joined_widgets = "\n".join(widget_dump)
    composer = app.shell.chat.controls.editor
    composer_history = "\n".join(str(x) for x in composer._history)
    prompt_value = composer.text
    events_json = json.dumps(events, ensure_ascii=False, default=str)
    logs_text = "\n".join(log_messages)
    svg_text = app.export_screenshot() if check_svg else ""

    for needle in forbidden:
        test_case.assertNotIn(needle, joined_widgets, f"Secreto filtrado en widgets DOM ({needle})")
        test_case.assertNotIn(needle, composer_history, f"Secreto filtrado en historial del compositor ({needle})")
        test_case.assertNotIn(needle, prompt_value, f"Secreto filtrado en input prompt ({needle})")
        test_case.assertNotIn(needle, events_json, f"Secreto filtrado en eventos emitidos del bridge ({needle})")
        test_case.assertNotIn(needle, logs_text, f"Secreto filtrado en logs ({needle})")
        if check_svg:
            test_case.assertNotIn(needle, svg_text, f"Secreto filtrado en captura SVG ({needle})")


class CredentialsHelpersUnitTests(PilotTestCase):
    def test_parse_credentials_catalog_filtra_secretos_y_campos_invalidos(self) -> None:
        rows = parse_credentials_catalog(
            {
                "type": "credentials.catalog",
                "credentials": [
                    {
                        "name": "OPENAI_API_KEY",
                        "hint": "sk-1...abcd",
                        "storage": "dpapi",
                        "source": "store",
                        "updated_at": "2026-11-16",
                        "profiles": ["gpt-cloud"],
                        "secret": "PROHIBIDO_NO_ENTRA",
                    },
                    {"name": "nombre-invalido", "hint": "x", "storage": "dpapi", "source": "store"},
                    {"name": "BAD_SOURCE", "hint": "x", "storage": "dpapi", "source": "disk_hack"},
                    {"name": "BAD_STORAGE", "hint": "x", "storage": "plaintext", "source": "store"},
                ],
            }
        )
        self.assertEqual(len(rows), 1)
        row = rows[0]
        self.assertEqual(row.name, "OPENAI_API_KEY")
        self.assertEqual(credential_status_text(row), "guardada (DPAPI)")

    def test_validate_secret_input_rechaza_controles_y_tamano_sin_citar_valor(self) -> None:
        secret_ctrl = "sk-CANARYCTRL\x00xyz"
        err_ctrl = validate_secret_input(secret_ctrl)
        self.assertTrue(err_ctrl)
        self.assertNotIn("CANARYCTRL", err_ctrl)

        secret_esc = "sk-CANARYESC\x1b[31m"
        err_esc = validate_secret_input(secret_esc)
        self.assertTrue(err_esc)
        self.assertNotIn("CANARYESC", err_esc)

        huge = "sk-CANARYHUGE-" + ("X" * 520)
        err_huge = validate_secret_input(huge)
        self.assertTrue(err_huge)
        self.assertNotIn("CANARYHUGE", err_huge)
        self.assertEqual(validate_secret_input(""), "Escribe un valor para la credencial.")


class CredentialsPilotFlowTests(PilotTestCase):
    async def test_flujo_ajustes_enmascarado_confirmacion_y_adversariales(self) -> None:
        bridge = CredentialsFakeBridge()
        app = TerminalFaceApp(bridge=bridge)
        log_handler = _ListHandler()
        logging.getLogger("nexo").addHandler(log_handler)
        self.addCleanup(logging.getLogger("nexo").removeHandler, log_handler)
        self.enterContext(patch("nexo.credentials.default_credential_store", return_value=_fake_credential_store()))

        canary = "sk-CANARY-FAKE-1234567890-Z9Y8"
        canary_mid = "CANARY-FAKE-1234567890"

        async with app.run_test(size=(120, 36)) as pilot:
            await _wait_until(pilot, lambda: app._engine is not None)
            app.query_one("#nav-chat").focus()
            await pilot.pause()
            await pilot.press("9")
            await _wait_until(pilot, lambda: app.shell.active == "settings")
            app.query_one("#st-nav-credentials", Button).press()
            await _wait_until(
                pilot, lambda: "OPENAI_API_KEY" in _rendered_text(app.query_one("#st-cred-list", ListView))
            )

            # La credencial de entorno bloquea el borrado en TUI.
            list_view = app.query_one("#st-cred-list", ListView)
            list_view.index = 1
            await pilot.pause()
            self.assertTrue(app.query_one("#st-cred-del-btn", Button).disabled)
            self.assertIn("entorno", _rendered_text(app.query_one("#st-cred-detail", Static)).lower())

            # Seleccionar OPENAI_API_KEY y abrir el dialogo aislado.
            list_view.index = 0
            await pilot.pause()
            app.query_one("#st-cred-set-btn", Button).press()
            await _wait_until(pilot, lambda: _secret_modal_ready(app))
            modal = app.screen
            secret_input = modal.query_one("#cred-secret-input", Input)
            self.assertTrue(secret_input.password)

            # 1) Adversarial: caracteres de control limpian input y no envian nada.
            secret_input.value = "sk-BADCTRL\n12345"
            modal.query_one("#cred-save-btn", Button).press()
            await pilot.pause()
            self.assertEqual(secret_input.value, "")
            err_msg = _rendered_text(modal.query_one("#cred-modal-error", Static))
            self.assertIn("control", err_msg.lower())
            self.assertNotIn("BADCTRL", err_msg)
            self.assertFalse(any(r["type"] == "credentials.set" for r in bridge.requests))

            # 2) Adversarial: pegado masivo >512 caracteres limpia input y no envia nada.
            secret_input.value = "sk-BADHUGE-" + ("A" * 520)
            modal.query_one("#cred-save-btn", Button).press()
            await pilot.pause()
            self.assertEqual(secret_input.value, "")
            err_msg = _rendered_text(modal.query_one("#cred-modal-error", Static))
            self.assertIn("512", err_msg)
            self.assertNotIn("BADHUGE", err_msg)
            self.assertFalse(any(r["type"] == "credentials.set" for r in bridge.requests))

            # 3) Adversarial: cancelar a mitad limpia la entrada secreta y no filtra nada.
            secret_input.value = "sk-CANCELLED-887766"
            await pilot.press("escape")
            await _wait_until(pilot, lambda: not isinstance(app.screen, CredentialSecretModal))
            _assert_secret_never_leaks(
                self,
                app,
                forbidden=("sk-CANCELLED-887766", "CANCELLED-887766"),
                events=bridge.emitted,
                log_messages=log_handler.messages,
            )

            # 4) Adversarial: error del bridge tras enviar no deja el secreto en pantalla.
            bridge.fail_next_set = True
            app.query_one("#st-cred-set-btn", Button).press()
            await _wait_until(pilot, lambda: _secret_modal_ready(app))
            modal = app.screen
            modal.query_one("#cred-secret-input", Input).value = "sk-ERRBRIDGE-554433"
            modal.query_one("#cred-save-btn", Button).press()
            await _wait_until(pilot, lambda: not isinstance(app.screen, CredentialSecretModal))
            await _wait_until(pilot, lambda: "rechazo" in _rendered_text(app.query_one("#st-status", Static)).lower())
            _assert_secret_never_leaks(
                self,
                app,
                forbidden=("sk-ERRBRIDGE-554433", "ERRBRIDGE-554433"),
                events=bridge.emitted,
                log_messages=log_handler.messages,
            )

            # 5) Guardado correcto: verificar en store, pista enmascarada y 0 fugas.
            app.query_one("#st-cred-set-btn", Button).press()
            await _wait_until(pilot, lambda: _secret_modal_ready(app))
            modal = app.screen
            modal.query_one("#cred-secret-input", Input).value = canary
            modal.query_one("#cred-save-btn", Button).press()
            await _wait_until(pilot, lambda: not isinstance(app.screen, CredentialSecretModal))
            await _wait_until(
                pilot,
                lambda: "guardada (DPAPI)" in _rendered_text(app.query_one("#st-cred-detail", Static)),
            )
            self.assertEqual(bridge.stored_secrets.get("OPENAI_API_KEY"), canary)
            _assert_secret_never_leaks(
                self,
                app,
                forbidden=(canary, canary_mid, canary[-4:]),
                events=bridge.emitted,
                log_messages=log_handler.messages,
            )

            # 6) Eliminar requiere confirmacion explicita; cancelar conserva; confirmar borra.
            app.query_one("#st-cred-del-btn", Button).press()
            await _wait_until(
                pilot,
                lambda: (
                    isinstance(app.screen, ConfirmActionModal)
                    and bool(app.screen.query("#confirm-accept"))
                    and app.screen.query_one("#confirm-accept").is_mounted
                ),
            )
            app.screen.query_one("#confirm-cancel", Button).press()
            await _wait_until(pilot, lambda: not isinstance(app.screen, ConfirmActionModal))
            self.assertIn("OPENAI_API_KEY", bridge.stored_secrets)

            app.query_one("#st-cred-del-btn", Button).press()
            await _wait_until(
                pilot,
                lambda: (
                    isinstance(app.screen, ConfirmActionModal)
                    and bool(app.screen.query("#confirm-accept"))
                    and app.screen.query_one("#confirm-accept").is_mounted
                ),
            )
            app.screen.query_one("#confirm-accept", Button).press()
            await _wait_until(pilot, lambda: not isinstance(app.screen, ConfirmActionModal))
            await _wait_until(pilot, lambda: "OPENAI_API_KEY" not in bridge.stored_secrets)
            await _wait_until(
                pilot,
                lambda: "sin configurar" in _rendered_text(app.query_one("#st-cred-detail", Static)).lower(),
            )


class CredentialsModalLayoutAndSafetyTests(PilotTestCase):
    async def test_modales_60x20_acciones_visibles_token_y_guard_demo(self) -> None:
        bridge = CredentialsFakeBridge()
        app = TerminalFaceApp(bridge=bridge)
        self.enterContext(patch("nexo.credentials.default_credential_store", return_value=_fake_credential_store()))

        async with app.run_test(size=(60, 20)) as pilot:
            await _wait_until(pilot, lambda: app._engine is not None)
            modal = CredentialSecretModal(
                suggested_names=("KEY_ONE", "KEY_TWO", "KEY_THREE", "KEY_FOUR", "KEY_FIVE", "KEY_SIX")
            )
            app.push_screen(modal)
            await _wait_until(pilot, lambda: isinstance(app.screen, CredentialSecretModal))
            await _wait_for_selector(app, pilot, "#cred-save-btn")
            await pilot.pause()
            self.assertTrue(modal.has_class("cred-short"))
            for sel in ("#cred-save-btn", "#cred-cancel-btn", "#cred-secret-input"):
                widget = modal.query_one(sel)
                self.assertGreaterEqual(visible_region(widget).height, 1, f"{sel} recortado en 60x20")
            for sel in ("#cred-save-btn", "#cred-cancel-btn"):
                samples = measure(modal.query_one(sel))
                self.assertTrue(samples)
                self.assertTrue(all(s["ratio"] >= s["threshold"] for s in samples), (sel, samples))
            await pilot.press("escape")
            await _wait_until(pilot, lambda: len(app.screen_stack) == 1)

            typed_results: list[str | None] = []
            confirm = TypedConfirmationModal(
                "Confirmar accion de modelos",
                "Linea 1 de consecuencia\nLinea 2 de consecuencia\nLinea 3 de consecuencia",
                "models",
            )
            app.push_screen(confirm, typed_results.append)
            await _wait_until(pilot, lambda: isinstance(app.screen, TypedConfirmationModal))
            await _wait_for_selector(app, pilot, "#typed-accept-btn")
            await pilot.pause()
            self.assertTrue(confirm.has_class("cred-short"))
            for sel in ("#typed-accept-btn", "#typed-cancel-btn"):
                self.assertGreaterEqual(visible_region(confirm.query_one(sel)).height, 2, f"{sel} recortado en 60x20")
                samples = measure(confirm.query_one(sel))
                self.assertTrue(samples, f"{sel} sin texto visible en 60x20")
                self.assertTrue(all(s["ratio"] >= s["threshold"] for s in samples), (sel, samples))
            confirm.query_one("#typed-confirm-input", Input).value = "  MODELS  "
            confirm.query_one("#typed-accept-btn", Button).press()
            await _wait_until(pilot, lambda: typed_results == ["models"])

        # En modo demo no debe abrir modal para recoger un secreto real.
        with patch.dict(os.environ, {"NEXO_TUI_DEMO": "1"}):
            demo_app = TerminalFaceApp()
        async with demo_app.run_test(size=(120, 36)) as pilot:
            await _wait_until(pilot, lambda: not demo_app._busy)
            demo_app.shell.select("settings")
            demo_app.query_one("#st-nav-credentials", Button).press()
            await pilot.pause()
            demo_app.query_one("#st-cred-set-btn", Button).press()
            await pilot.pause()
            self.assertEqual(len(demo_app.screen_stack), 1)
            self.assertIn("demo", _rendered_text(demo_app.query_one("#st-status", Static)).lower())

            await pilot.press("f2")
            await _wait_until(pilot, lambda: isinstance(demo_app.screen, ModelsScreen))
            await _wait_for_selector(demo_app, pilot, "#mdl-footer")
            mdl = demo_app.screen
            mdl.query_one("#mdl-nav-credentials", Button).press()
            await pilot.pause()
            mdl.query_one("#mdl-cred-set-btn", Button).press()
            await pilot.pause()
            self.assertIs(demo_app.screen, mdl)
            self.assertIn("demo", _rendered_text(mdl.query_one("#mdl-status", Static)).lower())


class CredentialsRealBridgeTests(PilotTestCase):
    """Prueba de no-fuga contra BridgeMultiplexer + CredentialStore reales."""

    async def test_no_fuga_de_secreto_con_bridge_y_store_reales(self) -> None:
        from tests.terminal_bridge_harness import EngineProbe

        log_handler = _ListHandler()
        logging.getLogger("nexo").addHandler(log_handler)
        self.addCleanup(logging.getLogger("nexo").removeHandler, log_handler)

        canary = "sk-REAL-CANARY-7766554433-QWER"
        canary_mid = "REAL-CANARY-7766554433"

        with tempfile.TemporaryDirectory() as tmp:
            tmp_root = Path(tmp)
            with patch.dict(os.environ, {"NEXO_ALLOW_FILE_CREDENTIALS": "1"}):
                real_store = CredentialStore(tmp_root / "credentials.json")
                with EngineProbe(tmp_root / "creds-real") as probe:
                    self.enterContext(patch("nexo.credentials.default_credential_store", return_value=real_store))
                    self.enterContext(
                        patch("nexo.bridge.production_services.default_credential_store", return_value=real_store)
                    )
                    async with probe.app.run_test(size=(120, 36)) as pilot:
                        client = probe.client
                        assert client is not None
                        await _wait_until(pilot, lambda: probe.app._engine is not None)
                        await _wait_until(pilot, lambda: bool(client.active_conversation_id))

                        probe.app.query_one("#nav-chat").focus()
                        await pilot.pause()
                        await pilot.press("9")
                        await _wait_until(pilot, lambda: probe.app.shell.active == "settings")
                        probe.app.query_one("#st-nav-credentials", Button).press()
                        await _wait_until(
                            pilot,
                            lambda: "OPENAI_API_KEY" in _rendered_text(probe.app.query_one("#st-cred-list", ListView)),
                            timeout=30,
                        )

                        probe.app.query_one("#st-cred-set-btn", Button).press()
                        await _wait_until(pilot, lambda: _secret_modal_ready(probe.app))
                        modal = probe.app.screen
                        modal.query_one("#cred-name-input", Input).value = "OPENAI_API_KEY"
                        modal.query_one("#cred-secret-input", Input).value = canary
                        modal.query_one("#cred-save-btn", Button).press()
                        await _wait_until(pilot, lambda: not isinstance(probe.app.screen, CredentialSecretModal))

                        await _wait_until(
                            pilot,
                            lambda: (
                                "guardada" in _rendered_text(probe.app.query_one("#st-cred-detail", Static)).lower()
                            ),
                            timeout=30,
                        )
                        self.assertEqual(real_store.get("OPENAI_API_KEY"), canary)

                        _assert_secret_never_leaks(
                            self,
                            probe.app,
                            forbidden=(canary, canary_mid, canary[-4:]),
                            events=probe.events.items,
                            log_messages=log_handler.messages,
                            check_svg=True,
                        )

                        # Abrir Modelos (F2) -> pestana Credenciales -> borrar con confirmacion real.
                        await pilot.press("f2")
                        await _wait_until(pilot, lambda: isinstance(probe.app.screen, ModelsScreen), timeout=30)
                        models_screen = probe.app.screen
                        models_screen.query_one("#mdl-nav-credentials", Button).press()
                        await _wait_until(
                            pilot,
                            lambda: (
                                "OPENAI_API_KEY" in _rendered_text(models_screen.query_one("#mdl-cred-list", ListView))
                            ),
                            timeout=30,
                        )
                        models_screen.query_one("#mdl-cred-list", ListView).index = 0
                        await pilot.pause()
                        models_screen.query_one("#mdl-cred-del-btn", Button).press()
                        await _wait_until(
                            pilot,
                            lambda: (
                                isinstance(probe.app.screen, ConfirmActionModal)
                                and bool(probe.app.screen.query("#confirm-accept"))
                                and probe.app.screen.query_one("#confirm-accept").is_mounted
                            ),
                        )
                        probe.app.screen.query_one("#confirm-accept", Button).press()
                        await _wait_until(pilot, lambda: isinstance(probe.app.screen, ModelsScreen))
                        await _wait_until(
                            pilot,
                            lambda: real_store.get("OPENAI_API_KEY") == "",
                            timeout=30,
                        )
                        _assert_secret_never_leaks(
                            self,
                            probe.app,
                            forbidden=(canary, canary_mid, canary[-4:]),
                            events=probe.events.items,
                            log_messages=log_handler.messages,
                            check_svg=False,
                        )


def _secret_modal_ready(app: Any) -> bool:
    if not isinstance(app.screen, CredentialSecretModal):
        return False
    controls = list(app.screen.query("#cred-secret-input, #cred-save-btn"))
    return len(controls) == 2 and all(widget.is_mounted for widget in controls)


if __name__ == "__main__":
    import unittest

    unittest.main()
