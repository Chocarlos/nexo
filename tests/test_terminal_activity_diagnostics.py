"""Pantallas Actividad y Diagnostico (S12): flujo Pilot, AA en temas y bridge real.

El ``ActivityFakeBridge`` responde encolando eventos correlacionados como el
multiplexer real: ``observability.get``/``diagnostics.get``/``diagnostics.action``
con una sola respuesta, ``diagnostics.run`` con la secuencia de varios
``diagnostics.progress`` y un ``diagnostics.report`` con el mismo id, y las
mismas reglas de grant/token que ``nexo/bridge/diagnostics_actions.py``. La
prueba E2E final repite el recorrido con ``EngineProbe`` (BridgeMultiplexer,
DoctorRunner y licencia aislada reales).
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
from nexo.terminal.screens.diagnostics import (
    DiagnosticsConfirmModal,
    DiagnosticsScreen,
    LicenseImportModal,
    open_diagnostics,
)
from tests.test_terminal_face_app import _fake_credential_store, _fake_engine, _wait_until
from tests.textual_pilot_utils import PilotTestCase

REPO_ROOT = Path(__file__).resolve().parents[1]
CONV = "cli-default"


async def _wait_widget(pilot: Any, screen: Any, selector: str, widget_type: type) -> Any:
    """Espera a que un hijo de una pantalla recien montada exista y lo devuelve."""
    import time as _time

    deadline = _time.monotonic() + 10.0
    while _time.monotonic() < deadline:
        try:
            widget = screen.query_one(selector, widget_type)
            if widget is not None:
                return widget
        except Exception:  # noqa: BLE001 - los hijos pueden montar despues
            pass
        await pilot.pause(0.02)
    raise AssertionError(f"El widget {selector} no aparecio en {screen}")


#: Tokens literales del runtime (nexo/bridge/diagnostics_actions.py).
CLEAR_TOKEN = "CONFIRM-CLEAR-LICENSE"
IMPORT_TOKEN = "IMPORT-LICENSE"
APPLY_TOKEN = "APPLY-RUNTIME-UPDATE"


def _rendered_text(widget: Any) -> str:
    """Texto plano visible del widget (por sus strips renderizados)."""
    region = Region(0, 0, widget.region.width, max(widget.region.height, 1))
    return "\n".join("".join(segment.text for segment in strip.simplify()) for strip in widget.render_lines(region))


def _squash(text: str) -> str:
    """Colapsa saltos de linea y padding: los mensajes pueden envolver."""
    return " ".join(text.split())


def _observability_snapshot() -> dict[str, Any]:
    return {
        "data_dir": "/datos/demo",
        "activity_log": {
            "available": True,
            "truncated": True,
            "lines": [
                {"at": "2026-11-16 14:05:13", "level": "ERROR", "message": "Fallo la validacion del turno [demo]"},
                {"at": "2026-11-16 14:05:01", "level": "INFO", "message": "Comenzo la validacion"},
                {"at": "2026-11-16 14:04:40", "level": "WARNING", "message": "Reintento del proveedor"},
            ],
        },
        "egress": [
            {"kind": "provider", "at": None, "target": "ollama local", "event": "dispatch", "detail": "12 llamadas"},
            {
                "kind": "web",
                "at": "2026-11-16 14:02",
                "target": "https://ejemplo.invalid/docs",
                "event": "web_fetch",
                "detail": "documentacion",
            },
        ],
        "provider_egress_scope": "persistent",
        "locks": [
            {
                "target": "/proyectos/demo",
                "owner_job_id": "job-7",
                "mode": "write",
                "state": "held",
                "expires_at": "14:40",
                "expired": False,
            }
        ],
        "runs": [
            {
                "job_id": "job-9",
                "kind": "mission",
                "objective": "Arreglar login",
                "status": "completed",
                "model": "qwen2.5:7b",
                "tokens": 1200,
                "created_at": "14:00",
                "updated_at": "14:05",
            },
            {
                "job_id": "job-8",
                "kind": "mission",
                "objective": "Documentar la API publica",
                "status": "failed",
                "model": None,
                "tokens": 0,
                "created_at": "13:40",
                "updated_at": "13:59",
            },
        ],
        "metrics": {
            "missions_total": 12,
            "missions_completed": 9,
            "missions_failed": 2,
            "missions_blocked": 1,
            "security_blocks": 0,
            "estimated_tokens": 34500,
            "success_rate": 0.75,
            "average_duration_seconds": 90.5,
            "models": [
                {"model": "qwen2.5:7b", "jobs": 8},
                {"model": "qwen3:4b", "jobs": 4},
            ],
        },
    }


def _diagnostics_snapshot() -> dict[str, Any]:
    return {
        "nexo_version": "0.9.0",
        "protocol_version": "5",
        "project_root": "/proyectos/demo",
        "data_dir": "/datos/demo",
        "license": {
            "edition": "free",
            "status": "valid",
            "source": "bundled",
            "expires_at": None,
            "degraded_to_free": False,
            "enforcement": "advisory",
        },
        "isolation": {
            "available": True,
            "kind": "none",
            "provider": "none",
            "real": False,
            "reason": "sin sandbox",
            "risk_profile": "medium",
        },
        "api": {"host": "127.0.0.1", "port": 7654, "listening": False},
        "updates": {"current_version": "0.9.0", "check_available": False},
    }


_DOCTOR_CHECKS = [
    {"name": "Aislamiento", "status": "ok", "message": "proveedor disponible", "detail": None, "optional": False},
    {
        "name": "Modelo local",
        "status": "warn",
        "message": "Ollama no responde",
        "detail": "127.0.0.1:9",
        "optional": True,
    },
]
_PRODUCT_CHECKS = [
    {"name": "Contratos", "status": "ok", "message": "sin deriva", "detail": None, "optional": False},
    {"name": "Evidencia", "status": "fail", "message": "falta captura", "detail": "seccion 3", "optional": False},
]


class ActivityFakeBridge:
    """Responde observability/diagnostics con las mismas reglas del handler real."""

    def __init__(self) -> None:
        self.active_conversation_id = CONV
        self.engine = _fake_engine()
        self.requests: list[dict[str, Any]] = []
        self.fail_observability = False
        self.fail_diagnostics = False
        self.defer_run = False
        self.cleared_license = False
        self.applied_packages: list[str] = []
        self.license_imported: str | None = None
        self.checked_packages: list[str] = []
        self._sink: Callable[[dict[str, Any]], None] | None = None
        self._next = 0
        self._grants: dict[str, str] = {}
        self._deferred_run: list[dict[str, Any]] = []
        self._catalog = {
            "packages": [
                {"id": "nexo-0.9.1-qa", "version": "0.9.1", "channel": "qa", "signature_status": "valid"},
                {"id": "nexo-0.9.1-bad", "version": "0.9.1", "channel": "qa", "signature_status": "invalid"},
            ],
            "rollback_versions": ["0.8.7"],
            "apply_available": True,
        }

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
        request_id = f"ab-{self._next}"
        self.requests.append({"type": request_type, "id": request_id, **fields})
        conversation = fields.get("conversation_id", self.active_conversation_id)
        if request_type == "observability.get":
            if self.fail_observability:
                self._answer(request_id, conversation, {"type": "error", "message": "observabilidad fuera de servicio"})
            else:
                self._answer(
                    request_id,
                    conversation,
                    {"type": "observability.snapshot", "observability": _observability_snapshot()},
                )
        elif request_type == "diagnostics.get":
            if self.fail_diagnostics:
                self._answer(request_id, conversation, {"type": "error", "message": "diagnostico fuera de servicio"})
            else:
                self._answer(
                    request_id, conversation, {"type": "diagnostics.snapshot", "diagnostics": _diagnostics_snapshot()}
                )
        elif request_type == "diagnostics.run":
            self._run(request_id, conversation, str(fields.get("check", "")))
        elif request_type == "diagnostics.action":
            self._action(request_id, conversation, fields)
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

    # -- diagnostico: run con progreso multiple y mismo id de request ----------

    def _run(self, request_id: str, conversation: Any, check: str) -> None:
        checks = _DOCTOR_CHECKS if check == "doctor" else _PRODUCT_CHECKS
        events = [{"type": "diagnostics.progress", "check": row} for row in checks]
        report = {
            "type": "diagnostics.report",
            "report": {
                "kind": check,
                "status": "ok" if check == "doctor" else "fail",
                "checks": checks,
                "json_path": "/datos/demo/product-check/informe.json" if check == "product" else None,
                "markdown_path": "/datos/demo/product-check/informe.md" if check == "product" else None,
            },
        }
        events.append(report)
        if self.defer_run:
            self._deferred_run.extend({"id": request_id, "conversation_id": conversation, **event} for event in events)
            return
        for event in events:
            self._answer(request_id, conversation, event)

    def release_run(self) -> None:
        """Entrega el run aplazado (la prueba cancela la espera antes)."""
        for event in self._deferred_run:
            self.emit(event)
        self._deferred_run.clear()

    # -- acciones gobernadas: grant de un uso y token exacto --------------------

    def _action(self, request_id: str, conversation: Any, fields: dict[str, Any]) -> None:
        operation = str(fields.get("operation", ""))
        token = {
            "license.clear": CLEAR_TOKEN,
            "license.import": IMPORT_TOKEN,
            "update.apply": APPLY_TOKEN,
        }.get(operation)
        base: dict[str, Any] = {
            "operation": operation,
            "status": "ok",
            "reason": None,
            "approval_id": None,
            "confirmation_token": None,
            "expires_at": None,
            "update": None,
            "packages": [],
            "rollback_versions": [],
            "apply_available": True,
            "inbox": "/datos/demo/update-inbox",
        }
        if operation == "update.list":
            self._answer(
                request_id,
                conversation,
                {"type": "diagnostics.action.result", "result": {**base, **self._catalog}},
            )
            return
        if operation == "update.check":
            package_id = str(fields.get("package_id", ""))
            self.checked_packages.append(package_id)
            self._answer(
                request_id,
                conversation,
                {
                    "type": "diagnostics.action.result",
                    "result": {
                        **base,
                        "status": "verified",
                        "update": {"version": "0.9.1", "channel": "qa", "signature_status": "valid"},
                    },
                },
            )
            return
        approval_id = fields.get("approval_id")
        if not approval_id:
            grant_id = f"grant-{request_id}"
            self._grants[grant_id] = str(token)
            self._answer(
                request_id,
                conversation,
                {
                    "type": "diagnostics.action.result",
                    "result": {
                        **base,
                        "status": "approval_required",
                        "approval_id": grant_id,
                        "confirmation_token": token,
                        "expires_at": "14:30",
                    },
                },
            )
            return
        if fields.get("confirmation_token") != self._grants.get(str(approval_id)):
            self._answer(
                request_id,
                conversation,
                {"type": "error", "message": "diagnostics.action: ValueError: maintenance_confirmation_incorrect"},
            )
            return
        if operation == "license.clear":
            self.cleared_license = True
            final = "cleared"
        elif operation == "license.import":
            self.license_imported = str(fields.get("license", ""))
            final = "imported"
        elif operation == "update.apply":
            self.applied_packages.append(str(fields.get("package_id", "")))
            final = "applied"
        else:
            self._answer(request_id, conversation, {"type": "error", "message": "diagnostics.action: ValueError"})
            return
        self._answer(
            request_id,
            conversation,
            {"type": "diagnostics.action.result", "result": {**base, "status": final}},
        )

    def chat(self, text: str) -> str:
        return self.send("chat", conversation_id=self.active_conversation_id, text=text)

    def cancel(self, turn_id: str = "") -> str:
        return self.send("cancel", conversation_id=self.active_conversation_id, turn_id=turn_id)

    def close(self) -> None:
        return None


def _app(bridge: ActivityFakeBridge) -> TerminalFaceApp:
    return TerminalFaceApp(bridge=bridge)


def _requests(bridge: ActivityFakeBridge, request_type: str) -> list[dict[str, Any]]:
    return [request for request in bridge.requests if request["type"] == request_type]


async def _open_activity(pilot: Any, bridge: ActivityFakeBridge) -> None:
    pilot.app.query_one("#nav-chat").focus()  # fuera del prompt: los digitos navegan
    await pilot.pause()
    await pilot.press("8")
    await _wait_until(pilot, lambda: any(_requests(bridge, "observability.get")))
    await _wait_until(
        pilot, lambda: "3 eventos" in _rendered_text(pilot.app.query_one("#activity-table-state", Static))
    )
    try:
        await _wait_until(
            pilot,
            lambda: (
                len(pilot.app.query("#activity-table .activity-row")) == 3
                and all(row.region.area for row in pilot.app.query("#activity-table .activity-row"))
                and bool(pilot.app.query("#activity-table ListItem.-highlight"))
            ),
        )
    except AssertionError as exc:
        table = pilot.app.query_one("#activity-table", ListView)
        raise AssertionError(
            f"Actividad: index={table.index}, focus={table.has_focus}, "
            f"section={pilot.app.shell.active}, rows={[(str(row.region), row.is_mounted) for row in table.query('.activity-row')]}, "
            f"classes={[str(row.classes) for row in table.children]}"
        ) from exc


async def _open_diagnostics(pilot: Any, bridge: ActivityFakeBridge) -> DiagnosticsScreen:
    screen = DiagnosticsScreen()
    pilot.app.push_screen(screen)
    await _wait_until(pilot, lambda: any(_requests(bridge, "diagnostics.get")))
    await _wait_until(pilot, lambda: "Nexo 0.9.0" in _rendered_text(screen.query_one("#dg-env-rows", Static)))
    return screen


def _table_rows_text(app: Any) -> str:
    return "\n".join(_rendered_text(row) for row in app.query("#activity-table .activity-row"))


class ActivityScreenTests(PilotTestCase):
    async def test_registro_filas_detalle_y_aviso_de_truncado(self) -> None:
        bridge = ActivityFakeBridge()
        app = _app(bridge)
        self.enterContext(patch("nexo.credentials.default_credential_store", return_value=_fake_credential_store()))
        async with app.run_test(size=(120, 36)) as pilot:
            await _open_activity(pilot, bridge)
            # Orden mas reciente primero, nivel coloreado y mensaje inerte
            # (las filas pueden envolver: se compara colapsando el padding).
            rows = _squash(_table_rows_text(app))
            self.assertIn("Fallo la validacion del turno [demo]", rows)
            self.assertLess(rows.index("ERROR"), rows.index("INFO"))
            state = _rendered_text(app.query_one("#activity-table-state", Static))
            self.assertIn("3 eventos", state)
            self.assertIn("registro truncado por el runtime", state)
            # Detalle de la primera fila (la mas reciente).
            detail = _squash(_rendered_text(app.query_one("#activity-detail-body", Static)))
            self.assertIn("14:05:13", detail)
            self.assertIn("Fallo la validacion", detail)

    async def test_categorias_ejecuciones_red_bloqueos_y_metricas(self) -> None:
        bridge = ActivityFakeBridge()
        app = _app(bridge)
        self.enterContext(patch("nexo.credentials.default_credential_store", return_value=_fake_credential_store()))
        async with app.run_test(size=(120, 36)) as pilot:
            await _open_activity(pilot, bridge)
            table = app.query_one("#activity-table", ListView)
            # Ejecuciones: estados coloreados y modelo.
            app.shell.sections["activity"]._category = 1  # type: ignore[attr-defined]
            app.shell.sections["activity"]._render_category()  # type: ignore[attr-defined]
            await pilot.pause()
            rows = _table_rows_text(app)
            self.assertIn("Arreglar login", rows)
            self.assertIn("qwen2.5:7b", rows)
            title = _rendered_text(app.query_one("#activity-table-title", Static))
            self.assertIn("Ejecuciones", title)
            # Salidas de red: alcance de egress visible.
            app.shell.sections["activity"]._category = 2  # type: ignore[attr-defined]
            app.shell.sections["activity"]._render_category()  # type: ignore[attr-defined]
            await pilot.pause()
            self.assertIn("ejemplo.invalid", _table_rows_text(app))
            self.assertIn(
                "alcance del egreso a proveedores: persistent",
                _squash(_rendered_text(app.query_one("#activity-table-state", Static))),
            )
            # Bloqueos.
            app.shell.sections["activity"]._category = 3  # type: ignore[attr-defined]
            app.shell.sections["activity"]._render_category()  # type: ignore[attr-defined]
            await pilot.pause()
            self.assertIn("job-7", _squash(_rendered_text(app.query_one("#activity-detail-body", Static))))
            # Metricas: barras de texto y contadores.
            app.shell.sections["activity"]._category = 4  # type: ignore[attr-defined]
            app.shell.sections["activity"]._render_category()  # type: ignore[attr-defined]
            await pilot.pause()
            rows = _table_rows_text(app)
            self.assertIn("Misiones completadas", rows)
            self.assertIn("9/12", rows)
            self.assertIn("qwen2.5:7b", rows)
            self.assertIn("8 jobs", rows)

    async def test_error_de_consulta_y_recuperacion_con_r(self) -> None:
        bridge = ActivityFakeBridge()
        bridge.fail_observability = True
        app = _app(bridge)
        self.enterContext(patch("nexo.credentials.default_credential_store", return_value=_fake_credential_store()))
        async with app.run_test(size=(120, 36)) as pilot:
            app.query_one("#nav-chat").focus()
            await pilot.pause()
            await pilot.press("8")
            await _wait_until(
                pilot,
                lambda: (
                    "No se pudo consultar la actividad"
                    in _squash(_rendered_text(app.query_one("#activity-status", Static)))
                ),
            )
            bridge.fail_observability = False
            await pilot.press("r")
            await _wait_until(
                pilot, lambda: "3 eventos" in _rendered_text(app.query_one("#activity-table-state", Static))
            )

    async def test_refresco_por_evento_y_cambio_de_conversacion(self) -> None:
        bridge = ActivityFakeBridge()
        app = _app(bridge)
        self.enterContext(patch("nexo.credentials.default_credential_store", return_value=_fake_credential_store()))
        async with app.run_test(size=(120, 36)) as pilot:
            await _open_activity(pilot, bridge)
            # Un turno terminado refresca el snapshot (debounce), sin sondeo.
            bridge.emit({"type": "turn.end", "conversation_id": CONV, "status": "ok"})
            await _wait_until(pilot, lambda: len(_requests(bridge, "observability.get")) == 2)
            # Cambiar de conversacion invalida el dato y vuelve a consultar.
            bridge.active_conversation_id = "cli-otra"
            bridge.emit({"type": "runtime.status", "conversation_id": "cli-otra", "status": "idle"})
            await _wait_until(pilot, lambda: len(_requests(bridge, "observability.get")) == 3)

    async def test_f5_desde_actividad_abre_diagnostico(self) -> None:
        bridge = ActivityFakeBridge()
        app = _app(bridge)
        self.enterContext(patch("nexo.credentials.default_credential_store", return_value=_fake_credential_store()))
        async with app.run_test(size=(120, 36)) as pilot:
            await _open_activity(pilot, bridge)
            await pilot.press("f5")
            await _wait_until(pilot, lambda: len(app.screen_stack) == 2)
            await _wait_until(pilot, lambda: any(_requests(bridge, "diagnostics.get")))


class DiagnosticsScreenTests(PilotTestCase):
    async def test_cerrar_retira_request_y_respuesta_tardia_no_reabre(self) -> None:
        bridge = ActivityFakeBridge()
        app = _app(bridge)
        self.enterContext(patch("nexo.credentials.default_credential_store", return_value=_fake_credential_store()))
        delayed: list[tuple[str, Any, dict[str, Any]]] = []
        answer = bridge._answer

        def hold(request_id: str, conversation: Any, event: dict[str, Any]) -> None:
            if event.get("type") == "diagnostics.snapshot":
                delayed.append((request_id, conversation, event))
            else:
                answer(request_id, conversation, event)

        with patch.object(bridge, "_answer", side_effect=hold):
            async with app.run_test(size=(120, 36)) as pilot:
                open_diagnostics(app)
                await _wait_until(pilot, lambda: bool(delayed))
                screen = app.screen
                assert isinstance(screen, DiagnosticsScreen)
                request_id = delayed[0][0]
                self.assertIn(request_id, app.shell.requests.pending)
                await pilot.press("escape")
                await _wait_until(pilot, lambda: len(app.screen_stack) == 1 and screen._closing)
                self.assertNotIn(request_id, app.shell.requests.pending)
                self.assertIn(request_id, app.shell.requests.retired_ids)
                answer(*delayed[0])
                await pilot.pause()
                self.assertEqual(len(app.screen_stack), 1)
                from nexo.terminal.screens.diagnostics import _OPEN_SCREENS

                self.assertNotIn(screen, _OPEN_SCREENS)

    async def test_secretos_scope_y_respuestas_tras_cerrar(self) -> None:
        bridge = ActivityFakeBridge()
        app = _app(bridge)
        self.enterContext(patch("nexo.credentials.default_credential_store", return_value=_fake_credential_store()))
        async with app.run_test(size=(120, 36)) as pilot:
            screen = await _open_diagnostics(pilot, bridge)
            screen.query_one("#dg-rail-list", ListView).index = 2
            await pilot.pause()
            screen.query_one("#dg-import-btn", Button).press()
            await _wait_until(pilot, lambda: isinstance(app.screen, LicenseImportModal))
            entry = await _wait_widget(pilot, app.screen, "#dg-import-input", Input)
            entry.value = "synthetic-private-license"
            self.assertTrue(entry.password)
            await pilot.pause()
            self.assertNotIn("synthetic-private-license", app.export_screenshot())
            await pilot.press("escape")
            await _wait_until(pilot, lambda: app.screen is screen)
            screen.query_one("#dg-clear-btn", Button).press()
            await _wait_until(pilot, lambda: isinstance(app.screen, DiagnosticsConfirmModal))
            count = len(_requests(bridge, "diagnostics.action"))
            screen._maintenance_action("license.clear")
            self.assertEqual(len(_requests(bridge, "diagnostics.action")), count)
            bridge.active_conversation_id = "other-conversation"
            answer = await _wait_widget(pilot, app.screen, "#dg-confirm-input", Input)
            answer.value = CLEAR_TOKEN
            await pilot.press("enter")
            await _wait_until(pilot, lambda: app.screen is screen)
            self.assertEqual(len(_requests(bridge, "diagnostics.action")), count)
            self.assertFalse(bridge.cleared_license)
            self.assertFalse(screen._pending_fields)
            await pilot.press("escape")
            await _wait_until(pilot, lambda: len(app.screen_stack) == 1)
            await _wait_until(pilot, lambda: screen._closing)
            screen._on_env({"type": "error", "message": "late"})
            screen._on_action_first({"type": "diagnostics.action.result", "result": {"status": "approval_required"}})
            screen._on_action_done({"type": "error", "message": "late"})
            self.assertEqual(len(app.screen_stack), 1)

    async def test_informe_final_timeout_y_acciones_desconocidas(self) -> None:
        bridge = ActivityFakeBridge()
        bridge.defer_run = True
        app = _app(bridge)
        self.enterContext(patch("nexo.credentials.default_credential_store", return_value=_fake_credential_store()))
        async with app.run_test(size=(120, 36)) as pilot:
            screen = await _open_diagnostics(pilot, bridge)
            await pilot.press("d")
            await _wait_until(pilot, lambda: screen._run_id is not None)
            run_id = screen._run_id
            screen.receive_event(
                {
                    "type": "diagnostics.report",
                    "id": run_id,
                    "conversation_id": CONV,
                    "report": {"kind": "doctor", "status": "fail", "checks": _DOCTOR_CHECKS},
                }
            )
            await pilot.pause()
            self.assertEqual(screen._checks, _DOCTOR_CHECKS)
            self.assertIsNone(screen._run_id)
            self.assertIsNone(screen._run_timer)
            await pilot.press("p")
            await _wait_until(pilot, lambda: screen._run_id is not None)
            screen._run_lost()
            self.assertIsNone(screen._run_id)
            self.assertIsNone(screen._run_total_timer)
            bridge.release_run()
            await pilot.pause()
            self.assertIn("No hay informe final", _squash(_rendered_text(screen.query_one("#dg-report-state", Static))))
            screen._pending_operation = "license.clear"
            screen._on_action_first(
                {
                    "type": "diagnostics.action.result",
                    "result": {
                        "operation": "unknown",
                        "status": "approval_required",
                        "approval_id": "bad",
                        "confirmation_token": "bad",
                    },
                }
            )
            self.assertEqual(len(app.screen_stack), 2)
            await pilot.pause()
            self.assertIn("Respuesta de accion desconocida", _rendered_text(screen.query_one("#dg-status", Static)))
            screen._render_catalog(
                {
                    "packages": [{"id": "valid", "signature_status": "valid"}],
                    "rollback_versions": ["0.8"],
                    "apply_available": False,
                }
            )
            await pilot.pause()
            screen.query_one("#dg-packages", ListView).index = 0
            screen.query_one("#dg-rollbacks", ListView).index = 0
            screen._render_package_note()
            self.assertTrue(screen.query_one("#dg-apply-btn", Button).disabled)
            self.assertTrue(screen.query_one("#dg-rollback-btn", Button).disabled)

    async def test_entorno_doctor_con_progreso_e_informe(self) -> None:
        bridge = ActivityFakeBridge()
        app = _app(bridge)
        self.enterContext(patch("nexo.credentials.default_credential_store", return_value=_fake_credential_store()))
        async with app.run_test(size=(120, 36)) as pilot:
            screen = await _open_diagnostics(pilot, bridge)
            env = _rendered_text(screen.query_one("#dg-env-rows", Static))
            self.assertIn("Nexo 0.9.0", env)
            self.assertIn("Protocolo", env)
            self.assertIn("127.0.0.1:7654", env)
            self.assertIn("no escucha", env)
            self.assertIn("riesgo medium", env)
            # d ejecuta el doctor: panel Informe con progreso e informe final.
            await pilot.press("d")
            await _wait_until(
                pilot, lambda: "Informe doctor" in _rendered_text(screen.query_one("#dg-report-state", Static))
            )
            rows = "\n".join(_rendered_text(row) for row in screen.query("#dg-checks .dg-check-row"))
            self.assertIn("Aislamiento", rows)
            self.assertIn("Modelo local", rows)
            self.assertIn("Ollama no responde", rows)
            self.assertFalse(screen.query_one("#dg-env").display)  # el panel activo es Informe

    async def test_producto_informe_con_fallo_y_rutas(self) -> None:
        bridge = ActivityFakeBridge()
        app = _app(bridge)
        self.enterContext(patch("nexo.credentials.default_credential_store", return_value=_fake_credential_store()))
        async with app.run_test(size=(120, 36)) as pilot:
            screen = await _open_diagnostics(pilot, bridge)
            await pilot.press("p")
            await _wait_until(
                pilot, lambda: "Informe product" in _rendered_text(screen.query_one("#dg-report-state", Static))
            )
            meta = _rendered_text(screen.query_one("#dg-report-meta", Static))
            self.assertIn("product-check/informe.json", meta)
            self.assertIn("product-check/informe.md", meta)
            rows = "\n".join(_rendered_text(row) for row in screen.query("#dg-checks .dg-check-row"))
            self.assertIn("falta captura", rows)

    async def test_cancelar_la_espera_es_honesta_y_los_eventos_tardios_se_ignoran(self) -> None:
        bridge = ActivityFakeBridge()
        bridge.defer_run = True
        app = _app(bridge)
        self.enterContext(patch("nexo.credentials.default_credential_store", return_value=_fake_credential_store()))
        async with app.run_test(size=(120, 36)) as pilot:
            screen = await _open_diagnostics(pilot, bridge)
            await pilot.press("d")
            await _wait_until(pilot, lambda: screen._run_id is not None)  # type: ignore[attr-defined]
            await pilot.press("c")
            state = _squash(_rendered_text(screen.query_one("#dg-report-state", Static)))
            self.assertIn("Cancelada la espera", state)
            self.assertIn("Sin informe final", state)
            # Los eventos tardios del run abandonado no pintan ningun informe.
            bridge.release_run()
            await pilot.pause(0.2)
            self.assertIn("Cancelada la espera", _squash(_rendered_text(screen.query_one("#dg-report-state", Static))))

    async def test_mantenimiento_catalogo_verificacion_y_fallo_de_firma(self) -> None:
        bridge = ActivityFakeBridge()
        app = _app(bridge)
        self.enterContext(patch("nexo.credentials.default_credential_store", return_value=_fake_credential_store()))
        async with app.run_test(size=(120, 36)) as pilot:
            screen = await _open_diagnostics(pilot, bridge)
            rail = screen.query_one("#dg-rail-list", ListView)
            rail.index = 2  # Mantenimiento
            await pilot.pause()
            screen.query_one("#dg-list-btn", Button).press()
            await _wait_until(pilot, lambda: len(_requests(bridge, "diagnostics.action")) == 1)
            await _wait_until(
                pilot, lambda: "2 paquetes" in _rendered_text(screen.query_one("#dg-packages-state", Static))
            )
            packages = screen.query_one("#dg-packages", ListView)
            packages.index = 0  # firma valida
            await pilot.pause()
            self.assertFalse(screen.query_one("#dg-apply-btn", Button).disabled)
            packages.index = 1  # firma invalida: aplicar no se ofrece
            await pilot.pause()
            self.assertTrue(screen.query_one("#dg-apply-btn", Button).disabled)
            self.assertIn("aplicar no se ofrece", _rendered_text(screen.query_one("#dg-package-note", Static)))
            # Verificar no cambia nada y no pide confirmacion.
            packages.index = 0
            await pilot.pause()
            screen.query_one("#dg-check-btn", Button).press()
            await _wait_until(pilot, lambda: bridge.checked_packages == ["nexo-0.9.1-qa"])
            await _wait_until(
                pilot, lambda: "Paquete verificado" in _rendered_text(screen.query_one("#dg-action-result", Static))
            )
            self.assertEqual(len(app.screen_stack), 2)  # ningun modal aparecio

    async def test_aplicar_paquete_exige_token_tecleado_exacto(self) -> None:
        bridge = ActivityFakeBridge()
        app = _app(bridge)
        self.enterContext(patch("nexo.credentials.default_credential_store", return_value=_fake_credential_store()))
        async with app.run_test(size=(120, 36)) as pilot:
            screen = await _open_diagnostics(pilot, bridge)
            screen.query_one("#dg-rail-list", ListView).index = 2
            await pilot.pause()
            screen.query_one("#dg-list-btn", Button).press()
            await _wait_until(pilot, lambda: len(_requests(bridge, "diagnostics.action")) == 1)
            await _wait_until(
                pilot, lambda: "2 paquetes" in _rendered_text(screen.query_one("#dg-packages-state", Static))
            )
            screen.query_one("#dg-packages", ListView).index = 0
            await pilot.pause()
            screen.query_one("#dg-apply-btn", Button).press()
            await _wait_until(pilot, lambda: len(app.screen_stack) == 3)
            await pilot.pause()  # el modal necesita un ciclo de layout antes de renderizar
            modal = app.screen
            self.assertIsInstance(modal, DiagnosticsConfirmModal)
            consequence = _squash(_rendered_text(modal.query_one("#dg-confirm-consequence", Static)))
            self.assertIn("Se aplicara el paquete seleccionado", consequence)
            self.assertIn("runtime quedara en la version del paquete", consequence)
            token_text = _rendered_text(modal.query_one("#dg-confirm-token", Static))
            self.assertIn(APPLY_TOKEN, token_text)
            # Token equivocado: aviso y nada enviado (el grant sigue intacto).
            answer = modal.query_one("#dg-confirm-input", Input)
            answer.value = "APPLY-OTRA-COSA"
            await pilot.press("enter")
            await pilot.pause()
            self.assertIn("no coincide", _squash(_rendered_text(modal.query_one("#dg-confirm-error", Static))))
            applies = _requests(bridge, "diagnostics.action")
            self.assertEqual(len(applies), 2)
            self.assertIsNone(applies[1].get("approval_id"))
            # Token exacto: segunda peticion con grant y token, resultado honesto.
            answer.value = APPLY_TOKEN
            await pilot.press("enter")
            await _wait_until(pilot, lambda: len(app.screen_stack) == 2)
            await _wait_until(
                pilot, lambda: "Paquete aplicado" in _rendered_text(screen.query_one("#dg-action-result", Static))
            )
            applies = _requests(bridge, "diagnostics.action")
            self.assertEqual(len(applies), 3)
            self.assertEqual(applies[2].get("confirmation_token"), APPLY_TOKEN)
            self.assertTrue(applies[2].get("approval_id"))
            self.assertEqual(bridge.applied_packages, ["nexo-0.9.1-qa"])

    async def test_borrar_licencia_e_importar_con_confirmacion(self) -> None:
        bridge = ActivityFakeBridge()
        app = _app(bridge)
        self.enterContext(patch("nexo.credentials.default_credential_store", return_value=_fake_credential_store()))
        async with app.run_test(size=(120, 36)) as pilot:
            screen = await _open_diagnostics(pilot, bridge)
            screen.query_one("#dg-rail-list", ListView).index = 2
            await pilot.pause()
            # Borrar: consequence dice que se pierde y exige CONFIRM-CLEAR-LICENSE.
            screen.query_one("#dg-clear-btn", Button).press()
            await _wait_until(pilot, lambda: len(app.screen_stack) == 3)
            await pilot.pause()  # el modal necesita un ciclo de layout antes de renderizar
            modal = app.screen
            self.assertIsInstance(modal, DiagnosticsConfirmModal)
            consequence = _squash(_rendered_text(modal.query_one("#dg-confirm-consequence", Static)))
            self.assertIn("Se borrara la licencia instalada", consequence)
            self.assertIn("vuelve a la edicion free", consequence)
            modal.query_one("#dg-confirm-input", Input).value = CLEAR_TOKEN
            await pilot.press("enter")
            await _wait_until(pilot, lambda: len(app.screen_stack) == 2)
            await _wait_until(
                pilot, lambda: "Licencia borrada" in _rendered_text(screen.query_one("#dg-action-result", Static))
            )
            self.assertTrue(bridge.cleared_license)
            # Tras el cambio, el entorno se reconsulta.
            await _wait_until(pilot, lambda: len(_requests(bridge, "diagnostics.get")) >= 2)
            # Importar: pide el documento pegado y luego la confirmacion estricta.
            screen.query_one("#dg-import-btn", Button).press()
            await _wait_until(pilot, lambda: len(app.screen_stack) == 3)
            self.assertIsInstance(app.screen, LicenseImportModal)
            import_modal = app.screen
            import_input = await _wait_widget(pilot, import_modal, "#dg-import-input", Input)
            import_input.value = '{"edition": "pro"}'
            await pilot.press("enter")
            await _wait_until(pilot, lambda: isinstance(app.screen, DiagnosticsConfirmModal))
            confirm_input = await _wait_widget(pilot, app.screen, "#dg-confirm-input", Input)
            confirm_input.value = IMPORT_TOKEN
            await pilot.press("enter")
            await _wait_until(pilot, lambda: len(app.screen_stack) == 2)
            await _wait_until(
                pilot, lambda: "Licencia importada" in _rendered_text(screen.query_one("#dg-action-result", Static))
            )
            self.assertEqual(bridge.license_imported, '{"edition": "pro"}')

    async def test_escape_cancela_el_modo_confirmacion_sin_enviar(self) -> None:
        bridge = ActivityFakeBridge()
        app = _app(bridge)
        self.enterContext(patch("nexo.credentials.default_credential_store", return_value=_fake_credential_store()))
        async with app.run_test(size=(120, 36)) as pilot:
            screen = await _open_diagnostics(pilot, bridge)
            screen.query_one("#dg-rail-list", ListView).index = 2
            await pilot.pause()
            screen.query_one("#dg-clear-btn", Button).press()
            await _wait_until(pilot, lambda: len(app.screen_stack) == 3)
            await pilot.press("escape")
            await _wait_until(pilot, lambda: len(app.screen_stack) == 2)
            await _wait_until(
                pilot, lambda: "Accion cancelada" in _rendered_text(screen.query_one("#dg-action-result", Static))
            )
            actions = _requests(bridge, "diagnostics.action")
            self.assertEqual(len(actions), 1)
            self.assertIsNone(actions[0].get("approval_id"))
            self.assertFalse(bridge.cleared_license)

    async def test_error_de_entorno_y_volver_a_ajustes(self) -> None:
        bridge = ActivityFakeBridge()
        bridge.fail_diagnostics = True
        app = _app(bridge)
        self.enterContext(patch("nexo.credentials.default_credential_store", return_value=_fake_credential_store()))
        async with app.run_test(size=(120, 36)) as pilot:
            open_diagnostics(app)
            await _wait_until(
                pilot,
                lambda: (
                    "No se pudo consultar el entorno"
                    in _squash(_rendered_text(app.screen.query_one("#dg-status", Static)))
                ),
            )
            app.screen.query_one("#dg-rail-list", ListView).index = 3  # Volver a Ajustes
            await pilot.pause()
            await pilot.press("enter")
            await _wait_until(pilot, lambda: len(app.screen_stack) == 1)
            await _wait_until(pilot, lambda: app.shell.active == "settings")


class ActivityContrastProbe(PilotTestCase):
    """Sonda AA de Actividad y Diagnostico montadas; exporta SVG con NEXO_ACTIVITY_EVIDENCE."""

    __test__ = False  # pytest la ejecuta mediante los dos subprocesos con color negociado.

    async def test_mounted_activity_aa(self) -> None:
        from tests.terminal_contrast_utils import measure, visible_region

        bridge = ActivityFakeBridge()
        app = _app(bridge)
        self.enterContext(patch("nexo.credentials.default_credential_store", return_value=_fake_credential_store()))
        report: dict[str, list[dict[str, Any]]] = {}
        failures: list[tuple[str, dict[str, Any]]] = []

        def capture(label: str, widget: Any) -> None:
            samples = measure(widget)
            self.assertTrue(samples, f"Sin texto visible: {label}")
            report.setdefault(label, []).extend(samples)
            failures.extend((label, sample) for sample in samples if sample["ratio"] < sample["threshold"])

        evidence = os.environ.get("NEXO_ACTIVITY_EVIDENCE", "")
        theme = os.environ.get("NEXO_THEME", "dark")
        async with app.run_test(size=(120, 36)) as pilot:
            await _open_activity(pilot, bridge)
            for selector in (
                # activity-status queda vacio (y oculto) tras una carga exitosa:
                # no se mide; el estado visible vive en table-state.
                "#activity-table-title",
                "#activity-table-header",
                "#activity-table-state",
                "#activity-detail-title",
                "#activity-detail-body",
            ):
                capture("actividad/" + selector, app.query_one(selector))
            for row in app.query("#activity-table .activity-row"):
                capture("actividad/registro-row", row)
            app.query_one("#activity-table", ListView).focus()
            await _wait_until(pilot, lambda: bool(app.query("#activity-table:focus ListItem.-highlight .activity-row")))
            highlighted = app.query_one("#activity-table:focus ListItem.-highlight .activity-row")
            capture("actividad/registro-row-highlight", highlighted)
            for row in app.query("#activity-rail-list .activity-rail-row"):
                capture("actividad/rail-row", row)
            # Metricas con barras.
            app.shell.sections["activity"]._category = 4  # type: ignore[attr-defined]
            app.query_one("#activity-rail-list", ListView).index = 4
            app.shell.sections["activity"]._render_category()  # type: ignore[attr-defined]
            await pilot.pause()
            for row in app.query("#activity-table .activity-row"):
                capture("actividad/metrica-row", row)
            if evidence:
                Path(evidence).mkdir(parents=True, exist_ok=True)
                Path(evidence, f"actividad-{theme}.svg").write_text(app.export_screenshot(), encoding="utf-8")
            # Diagnostico: entorno, informe y mantenimiento.
            screen = DiagnosticsScreen()
            app.push_screen(screen)
            await _wait_until(pilot, lambda: "Nexo 0.9.0" in _rendered_text(screen.query_one("#dg-env-rows", Static)))
            capture("diagnostico/env-rows", screen.query_one("#dg-env-rows"))
            await pilot.press("d")
            await _wait_until(
                pilot, lambda: "Informe doctor" in _rendered_text(screen.query_one("#dg-report-state", Static))
            )
            # dg-status queda vacio tras cargar el entorno: se mide despues del
            # doctor, cuando informa el resultado del chequeo.
            capture("diagnostico/status", screen.query_one("#dg-status"))
            capture("diagnostico/report-state", screen.query_one("#dg-report-state"))
            for row in screen.query("#dg-checks .dg-check-row"):
                capture("diagnostico/check-row", row)
            screen.query_one("#dg-rail-list", ListView).index = 2
            await pilot.pause()
            screen.query_one("#dg-list-btn", Button).press()
            await _wait_until(
                pilot, lambda: "2 paquetes" in _rendered_text(screen.query_one("#dg-packages-state", Static))
            )
            # El panel Mantenimiento desborda el alto: se desplaza cada control
            # a la vista (como la sonda maestra) antes de medirlo.
            for selector in ("#dg-license-line", "#dg-packages-state", "#dg-package-note", "#dg-action-result"):
                widget = screen.query_one(selector)
                widget.scroll_visible(animate=False, force=True)
                await _wait_until(pilot, lambda widget=widget: bool(visible_region(widget)))
                capture("diagnostico/" + selector, widget)
            for row in screen.query("#dg-packages .dg-pkg-row"):
                row.scroll_visible(animate=False, force=True)
                await _wait_until(pilot, lambda row=row: bool(visible_region(row)))
                capture("diagnostico/package-row", row)
            for row in screen.query("#dg-rail-list .dg-rail-row"):
                capture("diagnostico/rail-row", row)
            if evidence:
                Path(evidence, f"diagnostico-{theme}.svg").write_text(app.export_screenshot(), encoding="utf-8")
            # Modal de confirmacion estricta.
            screen.query_one("#dg-clear-btn", Button).press()
            await _wait_until(pilot, lambda: len(app.screen_stack) == 3)
            modal = app.screen
            await _wait_until(pilot, lambda: bool(visible_region(modal.query_one("#dg-confirm-title"))))
            for selector in (
                "#dg-confirm-title",
                "#dg-confirm-consequence",
                "#dg-confirm-token",
                "#dg-confirm-input",
                "#dg-confirm-hint",
            ):
                capture("modal/" + selector, modal.query_one(selector))
            if evidence:
                Path(evidence, f"diagnostico-{theme}-modal.svg").write_text(app.export_screenshot(), encoding="utf-8")
            await pilot.press("escape")
            await _wait_until(pilot, lambda: len(app.screen_stack) == 2)
            await pilot.press("escape")
            await _wait_until(pilot, lambda: len(app.screen_stack) == 1)
            # Anchos estrechos.
            for size in ((80, 24), (60, 20)):
                await pilot.resize_terminal(*size)
                await _wait_until(pilot, lambda size=size: app.size.width == size[0])
                await pilot.pause()
                from tests.terminal_contrast_utils import visible_region

                visible_rows = [row for row in app.query("#activity-table .activity-row") if visible_region(row)]
                self.assertTrue(visible_rows, f"Sin filas visibles a {size[0]} columnas")
                for row in visible_rows:
                    capture(f"actividad/row-{size[0]}", row)
                capture(f"actividad/state-{size[0]}", app.query_one("#activity-table-state"))
                if evidence:
                    Path(evidence, f"actividad-{theme}-{size[0]}.svg").write_text(
                        app.export_screenshot(), encoding="utf-8"
                    )
                open_diagnostics(app)
                await _wait_until(pilot, lambda: isinstance(app.screen, DiagnosticsScreen))
                narrow = app.screen
                env = await _wait_widget(pilot, narrow, "#dg-env-rows", Static)
                await _wait_until(pilot, lambda env=env: "Nexo" in _rendered_text(env))
                capture(f"diagnostico/env-{size[0]}", env)
                doctor = narrow.query_one("#dg-doctor-btn", Button)
                doctor.scroll_visible(animate=False, force=True)
                await _wait_until(pilot, lambda doctor=doctor: bool(visible_region(doctor)))
                await pilot.click(doctor)
                await _wait_until(
                    pilot,
                    lambda narrow=narrow: (
                        "Informe doctor" in _rendered_text(narrow.query_one("#dg-report-state", Static))
                    ),
                )
                capture(f"diagnostico/informe-{size[0]}", narrow.query_one("#dg-report-state"))
                visible_checks = [row for row in narrow.query(".dg-check-row") if visible_region(row)]
                self.assertTrue(visible_checks, f"Sin chequeos visibles a {size[0]}")
                for row in visible_checks:
                    capture(f"diagnostico/check-{size[0]}", row)
                if evidence:
                    Path(evidence, f"diagnostico-{theme}-{size[0]}.svg").write_text(
                        app.export_screenshot(), encoding="utf-8"
                    )
                narrow.query_one("#dg-rail-list", ListView).index = 2
                await pilot.pause()
                button = narrow.query_one("#dg-clear-btn", Button)
                button.scroll_visible(animate=False, force=True)
                await _wait_until(pilot, lambda button=button: bool(visible_region(button)))
                await pilot.click(button)
                await _wait_until(pilot, lambda: isinstance(app.screen, DiagnosticsConfirmModal))
                answer = await _wait_widget(pilot, app.screen, "#dg-confirm-input", Input)
                await _wait_until(pilot, lambda answer=answer: bool(visible_region(answer)))
                capture(f"modal/input-{size[0]}", answer)
                for selector in (
                    "#dg-confirm-title",
                    "#dg-confirm-consequence",
                    "#dg-confirm-token",
                    "#dg-confirm-hint",
                ):
                    capture(f"modal/{selector}-{size[0]}", app.screen.query_one(selector))
                if evidence:
                    Path(evidence, f"diagnostico-{theme}-modal-{size[0]}.svg").write_text(
                        app.export_screenshot(), encoding="utf-8"
                    )
                await pilot.press("escape")
                await _wait_until(pilot, lambda narrow=narrow: app.screen is narrow)
                await pilot.press("escape")
                await _wait_until(pilot, lambda: len(app.screen_stack) == 1)
            if evidence:
                Path(evidence, f"actividad-{theme}-estrecho.svg").write_text(app.export_screenshot(), encoding="utf-8")
        self.assertFalse(failures, failures)
        print("ACTIVITY_REPORT=" + json.dumps({"theme": theme, "samples": report}))


@pytest.fixture(scope="module", params=("dark", "light"))
def mounted_report(request: pytest.FixtureRequest) -> dict[str, Any]:
    """Ejecuta la sonda en proceso limpio por tema (NEXO_THEME se lee al importar)."""
    result = subprocess.run(
        [sys.executable, "-m", "tests.test_terminal_activity_diagnostics", "-k", "ActivityContrastProbe"],
        cwd=REPO_ROOT,
        env={
            **{key: value for key, value in os.environ.items() if key not in {"NO_COLOR", "NEXO_ACTIVITY_EVIDENCE"}},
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
        next(line.split("=", 1)[1] for line in result.stdout.splitlines() if line.startswith("ACTIVITY_REPORT="))
    )


def test_activity_y_diagnostico_cumplen_aa_en_ambos_temas(mounted_report: dict[str, Any]) -> None:
    failures: list[tuple[str, dict[str, Any]]] = []
    for label, samples in mounted_report["samples"].items():
        minimum = min(sample["ratio"] for sample in samples)
        print(f"{mounted_report['theme']} {label}: {minimum:.2f}:1")
        failures.extend((label, sample) for sample in samples if sample["ratio"] < sample["threshold"])
    assert not failures, failures


class ActivityRealBridgeTests(PilotTestCase):
    """E2E con BridgeMultiplexer real: observabilidad, doctor y licencia aislada reales."""

    async def test_actividad_diagnostico_y_licencia_con_multiplexer_real(self) -> None:
        from tests.terminal_bridge_harness import EngineProbe

        with tempfile.TemporaryDirectory() as tmp:
            with EngineProbe(Path(tmp) / "activity-real") as probe:
                # Una licencia real aislada para el borrado gobernado del final.
                license_path = probe.base / "license.json"
                license_path.write_text('{"edition": "pro", "stub": true}', encoding="utf-8")
                async with probe.app.run_test(size=(120, 36)) as pilot:
                    from nexo.conversation_scope import CLI_CONVERSATION_ID

                    client = probe.client
                    assert client is not None
                    await _wait_until(pilot, lambda: client.active_conversation_id == CLI_CONVERSATION_ID)
                    probe.app.query_one("#nav-chat").focus()
                    await pilot.pause()
                    # Actividad con observability.get real (datos vacios o no: honesto).
                    await pilot.press("8")
                    await _wait_until(
                        pilot,
                        lambda: any(
                            token in _rendered_text(probe.app.query_one("#activity-table-state", Static))
                            for token in ("eventos", "no disponible", "Sin ejecuciones", "Sin salidas", "Error")
                        ),
                        timeout=60,
                    )
                    await _wait_until(pilot, lambda: len(probe.events.of("observability.snapshot")) >= 1, timeout=60)
                    # Diagnostico real: entorno y doctor con progreso.
                    await pilot.press("f5")
                    await _wait_until(pilot, lambda: len(probe.app.screen_stack) == 2)
                    screen = probe.app.screen
                    env_rows = await _wait_widget(pilot, screen, "#dg-env-rows", Static)
                    await _wait_until(pilot, lambda: "Nexo" in _rendered_text(env_rows), timeout=60)
                    await pilot.press("d")
                    report_state = await _wait_widget(pilot, screen, "#dg-report-state", Static)
                    await _wait_until(
                        pilot,
                        lambda: "Informe doctor" in _rendered_text(report_state),
                        timeout=120,
                    )
                    self.assertGreaterEqual(len(probe.events.of("diagnostics.progress")), 1)
                    # Borrado de licencia gobernado con el handler real.
                    rail = await _wait_widget(pilot, screen, "#dg-rail-list", ListView)
                    rail.index = 2
                    await pilot.pause()
                    clear_btn = await _wait_widget(pilot, screen, "#dg-clear-btn", Button)
                    clear_btn.press()
                    await _wait_until(pilot, lambda: len(probe.app.screen_stack) == 3, timeout=30)
                    modal = probe.app.screen
                    answer = await _wait_widget(pilot, modal, "#dg-confirm-input", Input)
                    answer.value = CLEAR_TOKEN
                    await pilot.press("enter")
                    await _wait_until(pilot, lambda: len(probe.app.screen_stack) == 2, timeout=60)
                    action_result = await _wait_widget(pilot, screen, "#dg-action-result", Static)
                    await _wait_until(
                        pilot,
                        lambda: "Licencia borrada" in _rendered_text(action_result),
                        timeout=60,
                    )
                    self.assertFalse(license_path.exists())
                    await pilot.press("escape")
                    await _wait_until(pilot, lambda: len(probe.app.screen_stack) == 1)


if __name__ == "__main__":
    import unittest

    unittest.main()
