"""Pantalla Modelos (S13, F6): model.list, model.set, model.action, esfuerzo y bridge real."""

from __future__ import annotations

import tempfile
from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import patch

from textual.geometry import Region
from textual.widgets import Button, ContentSwitcher, Input, ListView, Static

from nexo.bridge.multiplexer import BridgeMultiplexer
from nexo.bridge.production_services import (
    ConversationCatalogLifecycleAdapter,
    ConversationModelSettingsAdapter,
    DesktopCredentialSettingsAdapter,
)
from nexo.conversation_catalog import ConversationCatalog
from nexo.conversation_scope import CLI_CONVERSATION_ID, ConversationScopeStore
from nexo.credentials import CredentialStore
from nexo.model_inventory import ModelInventoryService
from nexo.model_targets import (
    AUTO_MODEL_TARGET,
    ConversationModelSettingsService,
    ModelTarget,
    ModelTargetBinding,
    ModelTargetOrigin,
    ModelTargetScope,
)
from nexo.terminal.app import TerminalFaceApp
from nexo.terminal.bridge_client import TerminalBridgeClient, _Started
from nexo.terminal.credentials_ui import TypedConfirmationModal
from nexo.terminal.screens.models import (
    ModelsScreen,
    parse_management_status,
    parse_model_catalog,
    summarize_providers,
)
from tests.test_terminal_face_app import _fake_credential_store, _fake_engine, _wait_for_selector, _wait_until
from tests.textual_pilot_utils import PilotTestCase

CONV = "cli-default"


def _rendered_text(widget: Any) -> str:
    width = max(int(getattr(widget.region, "width", 0) or 0), 1)
    height = max(int(getattr(widget.region, "height", 0) or 0), 1)
    region = Region(0, 0, width, height)
    return "\n".join("".join(seg.text for seg in strip.simplify()) for strip in widget.render_lines(region))


class ModelsFakeBridge:
    """Fake correlacionado del ciclo model.list, model.set, model.action y credenciales."""

    def __init__(self) -> None:
        self.active_conversation_id = CONV
        self.engine = _fake_engine()
        self.requests: list[dict[str, Any]] = []
        self.active_model = "auto"
        self.busy_on_set = False
        self.defer_set = False
        self.defer_benchmark = False
        self.cloud_blocked = True
        self.fallback_order = ["local_default", "local_fast"]
        self._sink: Callable[[dict[str, Any]], None] | None = None
        self._next = 0
        self._grants: dict[str, dict[str, Any]] = {}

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
        if self._sink is not None:
            self._sink(event)

    def _models_payload(self) -> list[dict[str, Any]]:
        return [
            {
                "target_id": "auto",
                "provider": "auto",
                "model": "auto",
                "display_name": "Automatico (local primero)",
                "origin": "builtin",
                "scope": "local",
                "ready": True,
                "blocker": "",
                "capabilities": ["local", "fallback"],
                "discovery_verified": True,
            },
            {
                "target_id": "ollama:qwen3:8b",
                "provider": "ollama",
                "model": "qwen3:8b",
                "display_name": "Qwen 3 8B",
                "origin": "configured",
                "scope": "local",
                "ready": True,
                "blocker": "",
                "capabilities": ["tools", "streaming"],
                "discovery_verified": True,
            },
            {
                "target_id": "anthropic:claude-sonnet",
                "provider": "anthropic",
                "model": "claude-sonnet",
                "display_name": "Claude Sonnet",
                "origin": "configured",
                "scope": "cloud",
                "ready": not self.cloud_blocked,
                "blocker": "Politica cloud desactivada en este proyecto" if self.cloud_blocked else "",
                "capabilities": ["cloud", "tools"],
                "discovery_verified": False,
            },
        ]

    def send(self, request_type: str, **fields: Any) -> str:
        self._next += 1
        req_id = f"mdl-{self._next}"
        self.requests.append({"type": request_type, "id": req_id, **fields})
        conv = fields.get("conversation_id", self.active_conversation_id)
        if request_type == "model.list":
            self.emit({"type": "ack", "id": req_id, "conversation_id": conv})
            # El multiplexer real emite model.catalog sin id.
            self.emit(
                {
                    "type": "model.catalog",
                    "conversation_id": conv,
                    "active_model": self.active_model,
                    "selected_model": self.active_model,
                    "models": self._models_payload(),
                }
            )
        elif request_type == "model.set":
            model_id = str(fields.get("model_id", ""))
            self.emit({"type": "ack", "id": req_id, "conversation_id": conv})
            if self.defer_set:
                self.defer_set = False
                return req_id
            if self.busy_on_set:
                self.emit({"type": "busy", "id": req_id, "conversation_id": conv})
                return req_id
            if model_id.startswith("anthropic:") and self.cloud_blocked:
                self.emit(
                    {"type": "error", "conversation_id": conv, "message": "model.set: Politica cloud desactivada"}
                )
                return req_id
            self.active_model = model_id
            chosen = next((m for m in self._models_payload() if m["target_id"] == model_id), self._models_payload()[0])
            self.emit({"type": "model.changed", "conversation_id": conv, "model": chosen})
        elif request_type == "credentials.list":
            self.emit({"type": "ack", "id": req_id, "conversation_id": conv})
            self.emit(
                {
                    "type": "credentials.catalog",
                    "credentials": [
                        {
                            "name": "ANTHROPIC_API_KEY",
                            "hint": "",
                            "storage": "",
                            "source": "missing",
                            "updated_at": "",
                            "profiles": ["anthropic"],
                        }
                    ],
                }
            )
        elif request_type == "model.action":
            self._handle_action(req_id, conv, fields)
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

    def _handle_action(self, req_id: str, conv: Any, fields: dict[str, Any]) -> None:
        op = str(fields.get("operation", ""))
        self.emit({"type": "ack", "id": req_id, "conversation_id": conv})
        if op == "status":
            self.emit(
                {
                    "type": "model.action.result",
                    "id": req_id,
                    "conversation_id": conv,
                    "result": {
                        "operation": "status",
                        "status": "ok",
                        "summary": "Perfiles activos listados.",
                        "details": {
                            "profiles": [
                                {
                                    "alias": "local_default",
                                    "provider": "ollama",
                                    "model": "qwen3:8b",
                                    "scope": "local",
                                    "enabled": True,
                                },
                                {
                                    "alias": "cloud_backup",
                                    "provider": "anthropic",
                                    "model": "claude-sonnet",
                                    "scope": "cloud",
                                    "enabled": True,
                                },
                            ],
                            "fallback_order": list(self.fallback_order),
                        },
                    },
                }
            )
            return

        if op == "benchmark":
            if self.defer_benchmark:
                self.defer_benchmark = False
                return
            self.emit(
                {
                    "type": "model.action.result",
                    "id": req_id,
                    "conversation_id": conv,
                    "result": {
                        "operation": "benchmark",
                        "status": "ok",
                        "summary": "Benchmark local completado.",
                        "details": {
                            "aliases": {
                                "local_default": {"status": "OK", "latency_ms": 42, "tokens_per_second": 31.4},
                            }
                        },
                    },
                }
            )
            return

        if op in {"connection", "download", "fallback"}:
            approval_id = str(fields.get("approval_id", "") or "")
            if not approval_id:
                aid = f"grant-{len(self._grants) + 1}"
                self._grants[aid] = {"operation": op}
                self.emit(
                    {
                        "type": "model.action.result",
                        "id": req_id,
                        "conversation_id": conv,
                        "result": {
                            "operation": op,
                            "status": "approval_required",
                            "summary": f"Confirmacion requerida para {op}.",
                            "approval_id": aid,
                            "confirmation_token": "models",
                        },
                    }
                )
                return
            if fields.get("confirmation_token") != "models" or approval_id not in self._grants:
                self.emit(
                    {
                        "type": "error",
                        "id": req_id,
                        "conversation_id": conv,
                        "message": "Confirmacion invalida para model.action.",
                    }
                )
                return
            self._grants.pop(approval_id, None)
            if op == "fallback":
                self.fallback_order = list(fields.get("fallback_order") or [])
                self.emit(
                    {
                        "type": "model.action.result",
                        "id": req_id,
                        "conversation_id": conv,
                        "result": {
                            "operation": "fallback",
                            "status": "ok",
                            "summary": "Orden de respaldo actualizado.",
                            "details": {"fallback_order": list(self.fallback_order)},
                        },
                    }
                )
                return
            if op == "connection":
                self.emit(
                    {
                        "type": "model.action.result",
                        "id": req_id,
                        "conversation_id": conv,
                        "result": {
                            "operation": "connection",
                            "status": "ok",
                            "summary": "Conexion verificada con Ollama.",
                            "details": {"latency_ms": 19},
                        },
                    }
                )
                return
            self.emit(
                {
                    "type": "model.action.result",
                    "id": req_id,
                    "conversation_id": conv,
                    "result": {
                        "operation": "download",
                        "status": "ok",
                        "summary": f"Modelo {fields.get('model', '')} descargado.",
                        "details": {},
                    },
                }
            )


class ModelsHelpersUnitTests(PilotTestCase):
    def test_parse_y_summarize_respetan_tensiones_del_contrato(self) -> None:
        rows = parse_model_catalog(
            {
                "type": "model.catalog",
                "models": [
                    {"target_id": "", "provider": "ollama"},
                    {
                        "target_id": "ollama:qwen3:8b",
                        "provider": "ollama",
                        "model": "qwen3:8b",
                        "display_name": "Qwen 3 8B",
                        "scope": "local",
                        "ready": True,
                        "capabilities": ["tools"],
                        "discovery_verified": True,
                    },
                    {
                        "target_id": "anthropic:claude",
                        "provider": "anthropic",
                        "model": "claude",
                        "display_name": "Claude",
                        "scope": "cloud",
                        "ready": False,
                        "blocker": "Sin API key",
                    },
                ],
            }
        )
        self.assertEqual(len(rows), 2)
        summaries = {s.provider: s for s in summarize_providers(rows)}
        self.assertEqual(summaries["ollama"].status, "listo")
        self.assertEqual(summaries["anthropic"].status, "bloqueado")
        self.assertEqual(summaries["anthropic"].blockers, ("Sin API key",))
        self.assertEqual(summaries["llamacpp"].status, "sin configurar")

        profiles, order = parse_management_status(
            {
                "profiles": [
                    {
                        "alias": "local_default",
                        "provider": "ollama",
                        "model": "qwen3:8b",
                        "scope": "local",
                        "enabled": True,
                    }
                ],
                "fallback_order": ["local_default", ""],
            }
        )
        self.assertEqual(len(profiles), 1)
        self.assertEqual(order, ("local_default",))


class ModelsPilotTests(PilotTestCase):
    async def test_catalogo_seleccion_por_conversacion_y_fallo_cerrado(self) -> None:
        bridge = ModelsFakeBridge()
        app = TerminalFaceApp(bridge=bridge)
        self.enterContext(patch("nexo.credentials.default_credential_store", return_value=_fake_credential_store()))

        async with app.run_test(size=(120, 36)) as pilot:
            await _wait_until(pilot, lambda: app._engine is not None)
            await pilot.press("f2")
            await _wait_until(pilot, lambda: isinstance(app.screen, ModelsScreen))
            await _wait_for_selector(app, pilot, "#mdl-list")
            screen = app.screen
            assert isinstance(screen, ModelsScreen)

            await _wait_until(
                pilot,
                lambda: (
                    "Qwen 3 8B" in _rendered_text(screen.query_one("#mdl-providers", Static))
                    or "ollama" in _rendered_text(screen.query_one("#mdl-providers", Static))
                ),
            )
            providers_text = _rendered_text(screen.query_one("#mdl-providers", Static))
            self.assertIn("ollama", providers_text)
            self.assertIn("anthropic", providers_text)
            self.assertNotIn("cargado", providers_text.lower())

            # Seleccionar Qwen 3 8B (indice 1) y aplicar en esta conversacion.
            list_view = screen.query_one("#mdl-list", ListView)
            list_view.index = 1
            await pilot.pause()
            self.assertIn("Qwen 3 8B", _rendered_text(screen.query_one("#mdl-detail", Static)))
            screen.query_one("#mdl-use-btn", Button).press()
            await _wait_until(pilot, lambda: bridge.active_model == "ollama:qwen3:8b")
            await _wait_until(
                pilot,
                lambda: "ollama:qwen3:8b" in _rendered_text(screen.query_one("#mdl-scope-note", Static)),
            )

            # Boton auto cambia a auto por conversacion.
            screen.query_one("#mdl-auto-btn", Button).press()
            await _wait_until(pilot, lambda: bridge.active_model == "auto")

            # Modelo cloud bloqueado devuelve error honesto sin id.
            list_view.index = 2
            await pilot.pause()
            self.assertIn("Politica cloud desactivada", _rendered_text(screen.query_one("#mdl-detail", Static)))
            screen.query_one("#mdl-use-btn", Button).press()
            await _wait_until(
                pilot,
                lambda: "Politica cloud desactivada" in _rendered_text(screen.query_one("#mdl-status", Static)),
            )

            # Turno ocupado falla cerrado con aviso.
            bridge.busy_on_set = True
            list_view.index = 1
            await pilot.pause()
            screen.query_one("#mdl-use-btn", Button).press()
            await _wait_until(
                pilot, lambda: "ocupada" in _rendered_text(screen.query_one("#mdl-status", Static)).lower()
            )
            bridge.busy_on_set = False

            # Cambio de conversacion activa invalida acciones hasta reabrir.
            bridge.active_conversation_id = "otra-conv"
            screen.query_one("#mdl-auto-btn", Button).press()
            await _wait_until(
                pilot,
                lambda: "conversacion activa cambio" in _rendered_text(screen.query_one("#mdl-status", Static)).lower(),
            )
            screen.query_one("#mdl-nav-back", Button).press()
            await _wait_until(pilot, lambda: len(app.screen_stack) == 1)

    async def test_gestion_model_action_con_confirmacion_estricta_y_esfuerzo(self) -> None:
        bridge = ModelsFakeBridge()
        app = TerminalFaceApp(bridge=bridge)
        recorded_cmds: list[tuple[str, bool]] = []
        self.enterContext(patch("nexo.credentials.default_credential_store", return_value=_fake_credential_store()))

        async with app.run_test(size=(120, 36)) as pilot:
            await _wait_until(pilot, lambda: app._engine is not None)
            app._run_command = lambda text, show_chat=True: recorded_cmds.append((text, show_chat))  # type: ignore[method-assign]
            app.query_one("#model-btn", Button).press()
            await _wait_until(pilot, lambda: isinstance(app.screen, ModelsScreen))
            await _wait_for_selector(app, pilot, "#mdl-nav-management")
            screen = app.screen
            assert isinstance(screen, ModelsScreen)

            # Esfuerzo lanza /effort sin contaminar chat.
            screen.query_one("#mdl-nav-effort", Button).press()
            await pilot.pause()
            screen.query_one("#mdl-effort-high", Button).press()
            await pilot.pause()
            self.assertIn(("/effort high", False), recorded_cmds)

            # Pestana Gestion: esperar perfiles de status.
            screen.query_one("#mdl-nav-management", Button).press()
            await _wait_until(pilot, lambda: "local_default" in screen.query_one("#mdl-fallback-input", Input).value)

            # 1) Benchmark directo sin modal.
            screen.query_one("#mdl-mgmt-bench-btn", Button).press()
            await _wait_until(
                pilot,
                lambda: "31.4 tok/s" in _rendered_text(screen.query_one("#mdl-mgmt-result", Static)),
            )

            # 2) Probar conexion pide TypedConfirmationModal con token "models" (sin pre-rellenar).
            screen.query_one("#mdl-mgmt-conn-btn", Button).press()
            await _wait_until(pilot, lambda: isinstance(app.screen, TypedConfirmationModal))
            await _wait_for_selector(app, pilot, "#typed-accept-btn")
            modal = app.screen
            confirm_input = modal.query_one("#typed-confirm-input", Input)
            self.assertEqual(confirm_input.value, "")

            # Token erroneo se rechaza sin cerrar modal.
            confirm_input.value = "otro"
            modal.query_one("#typed-accept-btn", Button).press()
            await pilot.pause()
            self.assertIn("no coincide", _rendered_text(modal.query_one("#typed-confirm-error", Static)).lower())
            self.assertIsInstance(app.screen, TypedConfirmationModal)

            # Token exacto confirma y muestra latencia.
            confirm_input.value = "models"
            modal.query_one("#typed-accept-btn", Button).press()
            await _wait_until(pilot, lambda: isinstance(app.screen, ModelsScreen))
            await _wait_until(
                pilot,
                lambda: "19 ms" in _rendered_text(screen.query_one("#mdl-mgmt-result", Static)),
            )

            # 3) Descarga Ollama y fallback orden tambien pasan por grant confirmado.
            screen.query_one("#mdl-download-name", Input).value = "llama3.2:3b"
            screen.query_one("#mdl-mgmt-dl-btn", Button).press()
            await _wait_until(pilot, lambda: isinstance(app.screen, TypedConfirmationModal))
            await _wait_for_selector(app, pilot, "#typed-accept-btn")
            app.screen.query_one("#typed-confirm-input", Input).value = "models"
            app.screen.query_one("#typed-accept-btn", Button).press()
            await _wait_until(pilot, lambda: isinstance(app.screen, ModelsScreen))
            await _wait_until(
                pilot,
                lambda: (
                    "llama3.2:3b descargado" in _rendered_text(screen.query_one("#mdl-mgmt-result", Static)).lower()
                ),
            )

            screen.query_one("#mdl-fallback-input", Input).value = "local_fast, local_default"
            screen.query_one("#mdl-mgmt-fb-btn", Button).press()
            await _wait_until(pilot, lambda: isinstance(app.screen, TypedConfirmationModal))
            await _wait_for_selector(app, pilot, "#typed-cancel-btn")
            app.screen.query_one("#typed-cancel-btn", Button).press()
            await _wait_until(pilot, lambda: isinstance(app.screen, ModelsScreen))
            self.assertEqual(bridge.fallback_order, ["local_default", "local_fast"])

            screen.query_one("#mdl-mgmt-fb-btn", Button).press()
            await _wait_until(pilot, lambda: isinstance(app.screen, TypedConfirmationModal))
            await _wait_for_selector(app, pilot, "#typed-accept-btn")
            app.screen.query_one("#typed-confirm-input", Input).value = "models"
            app.screen.query_one("#typed-accept-btn", Button).press()
            await _wait_until(pilot, lambda: isinstance(app.screen, ModelsScreen))
            await _wait_until(pilot, lambda: bridge.fallback_order == ["local_fast", "local_default"])

    async def test_apertura_desde_ajustes_abre_models_screen(self) -> None:
        bridge = ModelsFakeBridge()
        app = TerminalFaceApp(bridge=bridge)
        self.enterContext(patch("nexo.credentials.default_credential_store", return_value=_fake_credential_store()))

        async with app.run_test(size=(120, 36)) as pilot:
            await _wait_until(pilot, lambda: app._engine is not None)
            app.query_one("#nav-chat").focus()
            await pilot.pause()
            await pilot.press("9")
            await _wait_until(
                pilot,
                lambda: app.query_one("#sections", ContentSwitcher).current == "section-settings",
            )
            app.query_one("#st-models-open-btn", Button).press()
            await _wait_until(pilot, lambda: isinstance(app.screen, ModelsScreen))
            await _wait_for_selector(app, pilot, "#mdl-footer")
            await pilot.pause()

    async def test_reapertura_conserva_modelo_activo_y_errores_sin_id(self) -> None:
        bridge = ModelsFakeBridge()
        app = TerminalFaceApp(bridge=bridge)
        self.enterContext(patch("nexo.credentials.default_credential_store", return_value=_fake_credential_store()))

        async with app.run_test(size=(120, 36)) as pilot:
            await _wait_until(pilot, lambda: app._engine is not None)
            await pilot.press("f2")
            await _wait_until(pilot, lambda: isinstance(app.screen, ModelsScreen))
            await _wait_for_selector(app, pilot, "#mdl-list")
            screen = app.screen
            assert isinstance(screen, ModelsScreen)
            await _wait_until(pilot, lambda: len(screen._models) >= 3)

            list_view = screen.query_one("#mdl-list", ListView)
            list_view.index = 1
            await pilot.pause()
            screen.query_one("#mdl-use-btn", Button).press()
            await _wait_until(pilot, lambda: bridge.active_model == "ollama:qwen3:8b")
            await _wait_until(
                pilot, lambda: "Qwen 3 8B" in str(app.screen_stack[0].query_one("#model-btn", Button).label)
            )

            # Cerrar y reabrir Modelos (F2): debe conservar marcado el target_id elegido.
            await pilot.press("escape")
            await _wait_until(pilot, lambda: len(app.screen_stack) == 1)
            await pilot.press("f2")
            await _wait_until(pilot, lambda: isinstance(app.screen, ModelsScreen))
            await _wait_for_selector(app, pilot, "#mdl-list")
            reopened = app.screen
            assert isinstance(reopened, ModelsScreen)
            await _wait_until(
                pilot,
                lambda: "en esta conversacion" in _list_rows_text_models(reopened.query_one("#mdl-list", ListView)),
            )

            # Aviso binding_sync_pending y error model.action sin req_id.
            reopened.query_one("#mdl-nav-management", Button).press()
            await pilot.pause()
            bridge.defer_benchmark = True
            reopened.query_one("#mdl-mgmt-bench-btn", Button).press()
            await _wait_until(pilot, lambda: "model.action.benchmark" in reopened._pending_ops)
            bridge.emit({"type": "error", "conversation_id": CONV, "message": "model.action: RuntimeError"})
            await _wait_until(pilot, lambda: "model.action.benchmark" not in reopened._pending_ops)
            self.assertIn("RuntimeError", _rendered_text(reopened.query_one("#mdl-mgmt-result", Static)))

            reopened.query_one("#mdl-nav-catalog", Button).press()
            bridge.defer_set = True
            reopened.query_one("#mdl-auto-btn", Button).press()
            await _wait_until(pilot, lambda: "model.set" in reopened._pending_ops)
            pending_id = reopened._pending_ops["model.set"].request_id
            bridge.emit(
                {
                    "type": "error",
                    "id": pending_id,
                    "conversation_id": CONV,
                    "code": "binding_sync_pending",
                    "message": "Setting persistido; se aplicara en el siguiente turno.",
                }
            )
            await _wait_until(pilot, lambda: reopened.query_one("#mdl-status", Static).has_class("mdl-warn"))


def _list_rows_text_models(list_widget: ListView) -> str:
    return "\n".join(_rendered_text(row) for row in list_widget.query(".mdl-row"))


class _StubInventory:
    def __init__(self) -> None:
        self.qwen = ModelTarget(
            target_id="ollama:qwen3:8b",
            provider="ollama",
            model="qwen3:8b",
            display_name="Qwen 3 8B",
            origin=ModelTargetOrigin.CONFIGURED,
            scope=ModelTargetScope.LOCAL,
            ready=True,
            capabilities=("tools",),
            discovery_verified=True,
        )

    def selector_options(self, *, force: bool = False) -> tuple[ModelTarget, ...]:
        del force
        return AUTO_MODEL_TARGET, self.qwen

    def resolve_target(self, target_id: str) -> ModelTargetBinding:
        if target_id == "auto":
            return ModelTargetBinding(AUTO_MODEL_TARGET)
        if target_id == self.qwen.target_id:
            return ModelTargetBinding(self.qwen, "local_default")
        raise ValueError("modelo desconocido")

    def local_fallbacks(self, *, exclude_target_id: str = "") -> tuple[ModelTarget, ...]:
        return () if exclude_target_id == self.qwen.target_id else (self.qwen,)


class ModelsRealBridgeTests(PilotTestCase):
    async def test_model_list_y_set_contra_bridge_multiplexer_real(self) -> None:
        events: list[dict[str, Any]] = []
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            scope_store = ConversationScopeStore(root / "nexo-data")
            scope = scope_store.create(CLI_CONVERSATION_ID, title="Chat Principal")
            inventory = _StubInventory()
            model_settings = ConversationModelSettingsAdapter(
                cast(ModelInventoryService, inventory),
                ConversationModelSettingsService(inventory),
                scope_store,
            )
            lifecycle = ConversationCatalogLifecycleAdapter(ConversationCatalog(scope_store))
            registry = SimpleNamespace(
                iter_profiles=lambda: (),
                selection=SimpleNamespace(allow_runtime_switching=True, fallback_order=("local_default",)),
            )
            credentials = DesktopCredentialSettingsAdapter(registry, store=CredentialStore(root / "creds.json"))
            engine = _fake_engine()
            engine.pending_plan = None
            engine.conversation_scope = scope
            engine.conversation_scope_store = scope_store
            engine.model_registry = registry

            def factory(emit):
                def _capture(ev: dict[str, Any]) -> None:
                    events.append(dict(ev))
                    emit(ev)

                mux = BridgeMultiplexer(
                    lambda _cid: engine,
                    _capture,
                    initial_conversation_id=CLI_CONVERSATION_ID,
                    lifecycle=lifecycle,
                    model_settings=model_settings,
                    credentials=credentials,
                )
                return _Started(mux, engine)

            client = TerminalBridgeClient(factory)
            app = TerminalFaceApp(engine, bridge=client)
            self.enterContext(patch("nexo.credentials.default_credential_store", return_value=_fake_credential_store()))

            async with app.run_test(size=(120, 36)) as pilot:
                await _wait_until(pilot, lambda: bool(client.active_conversation_id))
                await pilot.press("f2")
                await _wait_until(pilot, lambda: isinstance(app.screen, ModelsScreen))
                await _wait_for_selector(app, pilot, "#mdl-list")
                screen = app.screen
                assert isinstance(screen, ModelsScreen)

                await _wait_until(
                    pilot,
                    lambda: (
                        "Qwen 3 8B" in _rendered_text(screen.query_one("#mdl-detail", Static))
                        or any(e.get("type") == "model.catalog" for e in events)
                    ),
                    timeout=20,
                )
                await _wait_until(pilot, lambda: len(screen._models) >= 2)
                screen.query_one("#mdl-list", ListView).index = 1
                await pilot.pause()
                screen.query_one("#mdl-use-btn", Button).press()
                await _wait_until(
                    pilot,
                    lambda: scope_store.load(CLI_CONVERSATION_ID).model_target_id == "ollama:qwen3:8b",
                    timeout=20,
                )
                await _wait_until(
                    pilot,
                    lambda: any(e.get("type") == "model.changed" for e in events),
                    timeout=20,
                )


if __name__ == "__main__":
    import unittest

    unittest.main()
