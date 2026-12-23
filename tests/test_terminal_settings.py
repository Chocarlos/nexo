"""Pantalla Ajustes (S13, F6): nube, paralelismo, aislamiento, canal, apariencia, licencia, AA y bridge real."""

from __future__ import annotations

import hashlib
import io
import json
import os
import subprocess
import sys
import tempfile
import zipfile
from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import patch

import pytest
from textual.geometry import Region
from textual.widgets import Button, ContentSwitcher, Input, ListView, Select, Static

from nexo.bridge import protocol
from nexo.bridge.handlers import release_channel as channel_handler
from nexo.bridge.multiplexer import BridgeMultiplexer
from nexo.bridge.production_services import (
    ConversationCatalogLifecycleAdapter,
    ConversationModelSettingsAdapter,
    DesktopCredentialSettingsAdapter,
)
from nexo.conversation_catalog import ConversationCatalog
from nexo.conversation_scope import CLI_CONVERSATION_ID, ConversationScopeStore
from nexo.credentials import CredentialStore
from nexo.http_handlers.http_action_grants import HttpActionGrantStore
from nexo.model_inventory import ModelInventoryService
from nexo.model_targets import AUTO_MODEL_TARGET, ConversationModelSettingsService, ModelTargetBinding
from nexo.project_cloud_policy import CURRENT_CLOUD_CONSENT_VERSION, ProjectCloudPolicyStore
from nexo.terminal.app import TerminalFaceApp
from nexo.terminal.bridge_client import TerminalBridgeClient, _Started
from nexo.terminal.credentials_ui import CredentialSecretModal, TypedConfirmationModal
from nexo.terminal.screens import settings as settings_mod
from nexo.terminal.screens.confirmation import ConfirmActionModal
from nexo.terminal.screens.models import ModelsScreen
from nexo.terminal.screens.settings import (
    _default_release_target,
    _is_isolation_downgrade,
    format_cloud_status,
)
from nexo.updater import GitHubReleaseChannel
from tests.terminal_contrast_utils import measure, visible_region
from tests.test_terminal_face_app import (
    _fake_credential_store,
    _fake_engine,
    _wait_for_selector,
    _wait_until,
)
from tests.textual_pilot_utils import PilotTestCase

REPO_ROOT = Path(__file__).resolve().parents[1]
CONV = "cli-default"


def _rendered_text(widget: Any) -> str:
    width = max(int(getattr(widget.region, "width", 0) or 0), 1)
    height = max(int(getattr(widget.region, "height", 0) or 0), 1)
    region = Region(0, 0, width, height)
    return "\n".join("".join(seg.text for seg in strip.simplify()) for strip in widget.render_lines(region))


async def _confirm_setting(app: TerminalFaceApp, pilot: Any, token: str) -> None:
    await _wait_until(pilot, lambda: isinstance(app.screen, TypedConfirmationModal))
    await _wait_for_selector(app, pilot, "#typed-accept-btn")
    entry = app.screen.query_one("#typed-confirm-input", Input)
    assert entry.value == ""
    entry.value = token
    app.screen.query_one("#typed-accept-btn", Button).press()


class SettingsFakeBridge:
    """Fake correlacionado para todas las operaciones de Ajustes (S13) y Modelos."""

    def __init__(self) -> None:
        self.active_conversation_id = CONV
        self.engine = _fake_engine()
        self.requests: list[dict[str, Any]] = []
        self.parallelism = 2
        self.cloud_policy: dict[str, Any] = {
            "available": True,
            "enabled": False,
            "configured": False,
            "inherits_global": True,
            "requires_reconsent": False,
            "project_id": "proj-1234",
            "consent_version": "",
            "current_consent_version": CURRENT_CLOUD_CONSENT_VERSION,
        }
        self.isolation_sequence: list[dict[str, Any]] = []
        self.isolation: dict[str, Any] = {
            "preferences": {
                "mode": "untrusted_only",
                "session": "oneshot",
                "provider": "auto",
                "image": "",
                "memory": "",
                "cpus": "",
                "pids_limit": "",
                "host_on_approval": False,
            },
            "status": {
                "kind": "container",
                "provider": "docker",
                "available": True,
                "real": True,
                "can_execute": True,
                "reason": "ok",
            },
            "restart_required": False,
            "env_locked": [],
        }
        self.busy_on_cloud_set = False
        self.fail_parallelism_without_id = False
        self.release_candidate = {
            "repository": "carlos/nexo",
            "version": "9.9.0",
            "release_url": "https://github.com/carlos/nexo/releases/tag/v9.9.0",
            "asset_name": "nexo-9.9.0-windows-x64.zip",
            "size": 1024,
            "sha256": "a" * 64,
            "target": "windows-x64",
        }
        self.download_grant_active = False
        self.download_cancelled = False
        self._sink: Callable[[dict[str, Any]], None] | None = None
        self._next = 0

    def set_event_sink(self, sink: Callable[[dict[str, Any]], None]) -> None:
        self._sink = sink

    def start(self) -> None:
        self.emit({"type": "ready", "capabilities": {"features": {"approvals": 1, "release_channel": 1}}})

    def wait_ready(self, timeout: float | None = None) -> Any:
        del timeout
        return self.engine

    def close(self) -> None:
        return None

    def emit(self, event: dict[str, Any]) -> None:
        if self._sink is not None:
            self._sink(event)

    def send(self, request_type: str, **fields: Any) -> str:
        self._next += 1
        req_id = f"st-{self._next}"
        self.requests.append({"type": request_type, "id": req_id, **fields})
        conv = fields.get("conversation_id", self.active_conversation_id)

        if request_type == "model.list":
            self.emit({"type": "ack", "id": req_id, "conversation_id": conv})
            self.emit(
                {
                    "type": "model.catalog",
                    "conversation_id": conv,
                    "active_model": "auto",
                    "selected_model": "auto",
                    "models": [
                        {
                            "target_id": "auto",
                            "provider": "auto",
                            "model": "auto",
                            "display_name": "Automatico (local)",
                            "scope": "local",
                            "ready": True,
                            "capabilities": ["local"],
                        },
                        {
                            "target_id": "ollama:qwen3:8b",
                            "provider": "ollama",
                            "model": "qwen3:8b",
                            "display_name": "Qwen 3 8B",
                            "scope": "local",
                            "ready": True,
                            "capabilities": ["tools"],
                        },
                    ],
                }
            )
        elif request_type == "model.action":
            self.emit({"type": "ack", "id": req_id, "conversation_id": conv})
            self.emit(
                {
                    "type": "model.action.result",
                    "id": req_id,
                    "conversation_id": conv,
                    "result": {
                        "operation": str(fields.get("operation", "status")),
                        "status": "ok",
                        "summary": "OK",
                        "details": {
                            "profiles": [
                                {
                                    "alias": "local_default",
                                    "provider": "ollama",
                                    "model": "qwen3:8b",
                                    "scope": "local",
                                    "enabled": True,
                                }
                            ],
                            "fallback_order": ["local_default"],
                        },
                    },
                }
            )
        elif request_type == "credentials.list":
            self.emit({"type": "ack", "id": req_id, "conversation_id": conv})
            self.emit(
                {
                    "type": "credentials.catalog",
                    "credentials": [
                        {
                            "name": "OPENAI_API_KEY",
                            "hint": "sk-t...1234",
                            "storage": "dpapi",
                            "source": "store",
                            "updated_at": "2026-11-16",
                            "profiles": ["gpt-cloud"],
                        }
                    ],
                }
            )
        elif request_type == "cloud.policy.get":
            self.emit({"type": "ack", "id": req_id, "conversation_id": conv})
            self.emit(
                {
                    "type": "cloud.policy.changed",
                    "id": req_id,
                    "conversation_id": conv,
                    "policy": dict(self.cloud_policy),
                }
            )
        elif request_type == "cloud.policy.set":
            self.emit({"type": "ack", "id": req_id, "conversation_id": conv})
            if self.busy_on_cloud_set and not fields.get("prepare"):
                self.emit({"type": "busy", "id": req_id, "conversation_id": conv})
                return req_id
            enabled = bool(fields.get("enabled"))
            token = "permitir nube" if enabled else "revocar nube"
            if fields.get("prepare"):
                self.emit(
                    {
                        "type": "cloud.policy.changed",
                        "id": req_id,
                        "conversation_id": conv,
                        "policy": dict(
                            self.cloud_policy, confirmation={"approval_id": "cloud-review", "confirmation_token": token}
                        ),
                    }
                )
                return req_id
            assert fields.get("approval_id") == "cloud-review" and fields.get("confirmation_token") == token
            self.cloud_policy = {
                **self.cloud_policy,
                "enabled": enabled,
                "configured": True,
                "inherits_global": False,
                "requires_reconsent": False,
                "consent_version": str(fields.get("consent_version") or CURRENT_CLOUD_CONSENT_VERSION),
            }
            self.emit(
                {
                    "type": "cloud.policy.changed",
                    "id": req_id,
                    "conversation_id": conv,
                    "policy": dict(self.cloud_policy),
                }
            )
        elif request_type == "isolation.get":
            self.emit({"type": "ack", "id": req_id, "conversation_id": conv})
            snap = self.isolation_sequence.pop(0) if self.isolation_sequence else self.isolation
            self.emit(
                {
                    "type": "isolation.changed",
                    "id": req_id,
                    "conversation_id": conv,
                    "isolation": dict(snap),
                }
            )
        elif request_type == "isolation.set":
            self.emit({"type": "ack", "id": req_id, "conversation_id": conv})
            token = "confirmar aislamiento"
            if fields.get("prepare"):
                self.emit(
                    {
                        "type": "isolation.changed",
                        "id": req_id,
                        "conversation_id": conv,
                        "isolation": dict(
                            self.isolation,
                            confirmation={"approval_id": "isolation-review", "confirmation_token": token},
                        ),
                    }
                )
                return req_id
            assert fields.get("approval_id") == "isolation-review" and fields.get("confirmation_token") == token
            prefs = dict(self.isolation["preferences"])
            restart = False
            for key in ("mode", "session", "provider", "image", "memory", "cpus", "pids_limit", "host_on_approval"):
                if key in fields:
                    prefs[key] = fields[key]
                    if key in {"provider", "image", "memory", "cpus", "pids_limit"}:
                        restart = True
            self.isolation = {**self.isolation, "preferences": prefs, "restart_required": restart}
            self.emit(
                {
                    "type": "isolation.changed",
                    "id": req_id,
                    "conversation_id": conv,
                    "isolation": dict(self.isolation),
                }
            )
        elif request_type == "parallelism.set":
            self.emit({"type": "ack", "id": req_id, "conversation_id": conv})
            if self.fail_parallelism_without_id:
                self.fail_parallelism_without_id = False
                self.emit({"type": "error", "message": "parallelism debe estar entre 1 y 8"})
                return req_id
            self.parallelism = int(fields["parallelism"])
            self.emit({"type": "parallelism.changed", "parallelism": self.parallelism})
        elif request_type == "release.channel":
            self._handle_release(req_id, conv, fields)
        elif request_type == "diagnostics.get":
            self.emit({"type": "ack", "id": req_id, "conversation_id": conv})
            self.emit(
                {
                    "type": "diagnostics.snapshot",
                    "id": req_id,
                    "conversation_id": conv,
                    "diagnostics": {
                        "license": {
                            "edition": "Pro",
                            "status": "active",
                            "source": "archivo",
                            "expires_at": "2027-01-01",
                            "degraded_to_free": False,
                            "enforcement": "warn",
                        }
                    },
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

    def _handle_release(self, req_id: str, conv: Any, fields: dict[str, Any]) -> None:
        self.emit({"type": "ack", "id": req_id, "conversation_id": conv})
        op = str(fields.get("operation", ""))
        if op == "check":
            self.emit(
                {
                    "type": "release.channel.result",
                    "id": req_id,
                    "conversation_id": conv,
                    "result": {
                        "operation": "check",
                        "status": "available",
                        "reason": None,
                        "candidate": dict(self.release_candidate),
                        "approval_id": None,
                        "confirmation_token": None,
                        "destination": None,
                        "download": None,
                    },
                }
            )
            return
        if op == "prepare_download":
            self.download_grant_active = True
            self.emit(
                {
                    "type": "release.channel.result",
                    "id": req_id,
                    "conversation_id": conv,
                    "result": {
                        "operation": "prepare_download",
                        "status": "approval_required",
                        "reason": None,
                        "candidate": dict(self.release_candidate),
                        "approval_id": "rel-grant-1",
                        "confirmation_token": "download 9.9.0",
                        "destination": str(fields.get("output_dir", "")),
                        "download": None,
                    },
                }
            )
            return
        if op == "download":
            if fields.get("approved") is False:
                self.download_grant_active = False
                self.download_cancelled = True
                self.emit(
                    {
                        "type": "release.channel.result",
                        "id": req_id,
                        "conversation_id": conv,
                        "result": {
                            "operation": "download",
                            "status": "cancelled",
                            "reason": "cancelled",
                            "candidate": dict(self.release_candidate),
                            "approval_id": "rel-grant-1",
                            "confirmation_token": None,
                            "destination": None,
                            "download": None,
                        },
                    }
                )
                return
            self.download_grant_active = False
            self.emit(
                {
                    "type": "release.channel.result",
                    "id": req_id,
                    "conversation_id": conv,
                    "result": {
                        "operation": "download",
                        "status": "downloaded",
                        "reason": None,
                        "candidate": dict(self.release_candidate),
                        "approval_id": "rel-grant-1",
                        "confirmation_token": None,
                        "destination": "C:\\descargas\\nexo-9.9.0-windows-x64.zip",
                        "download": {
                            "path": "C:\\descargas\\nexo-9.9.0-windows-x64.zip",
                            "sha256": "a" * 64,
                            "size": 1024,
                        },
                    },
                }
            )


class SettingsHelpersUnitTests(PilotTestCase):
    def test_format_cloud_status_y_reglas_de_aislamiento(self) -> None:
        self.assertIn("proyecto", format_cloud_status({"available": False}).lower())
        self.assertIn("obsoleto", format_cloud_status({"available": True, "requires_reconsent": True}).lower())
        self.assertIn("global", format_cloud_status({"available": True, "inherits_global": True}).lower())
        self.assertIn("permitida", format_cloud_status({"available": True, "enabled": True}).lower())
        self.assertIn("desactivada", format_cloud_status({"available": True, "enabled": False}).lower())

        base = {"mode": "strict", "session": "oneshot", "provider": "docker", "host_on_approval": False}
        down_host = _is_isolation_downgrade(base, {"host_on_approval": True})
        self.assertEqual(down_host[:2], (True, True))
        down_none = _is_isolation_downgrade(base, {"provider": "none"})
        self.assertEqual(down_none[:2], (True, True))
        down_mode = _is_isolation_downgrade(base, {"mode": "untrusted_only"})
        self.assertEqual(down_mode[:2], (True, False))
        down_sess = _is_isolation_downgrade(base, {"session": "persistent"})
        self.assertEqual(down_sess[:2], (True, False))
        upgrade = _is_isolation_downgrade({"mode": "untrusted_only", "session": "oneshot"}, {"mode": "strict"})
        self.assertEqual(upgrade[:2], (False, False))
        self.assertIn("-", _default_release_target())


class SettingsPilotTests(PilotTestCase):
    async def _open_settings(self, app: TerminalFaceApp, pilot: Any) -> None:
        await _wait_until(pilot, lambda: app._engine is not None)
        app.query_one("#nav-chat").focus()
        await pilot.pause()
        await pilot.press("9")
        await _wait_until(
            pilot,
            lambda: app.query_one("#sections", ContentSwitcher).current == "section-settings",
        )

    async def test_nube_confirmacion_tecleada_revocacion_y_ocupado(self) -> None:
        bridge = SettingsFakeBridge()
        app = TerminalFaceApp(bridge=bridge)
        self.enterContext(patch("nexo.credentials.default_credential_store", return_value=_fake_credential_store()))

        async with app.run_test(size=(120, 36)) as pilot:
            await self._open_settings(app, pilot)
            app.query_one("#st-nav-cloud", Button).press()
            await _wait_until(pilot, lambda: "proj-1234" in _rendered_text(app.query_one("#st-cloud-info", Static)))

            # Intentar habilitar nube pide token tecleado exacto "permitir nube".
            app.query_one("#st-cloud-enable-btn", Button).press()
            await _wait_until(pilot, lambda: isinstance(app.screen, TypedConfirmationModal))
            await _wait_for_selector(app, pilot, "#typed-accept-btn")
            modal = app.screen
            self.assertEqual(modal.query_one("#typed-confirm-input", Input).value, "")

            # Cancelar no muta politica.
            modal.query_one("#typed-cancel-btn", Button).press()
            await _wait_until(pilot, lambda: len(app.screen_stack) == 1)
            self.assertFalse(bridge.cloud_policy["enabled"])

            # Si hay turno ocupado durante cloud.policy.set, falla cerrado sin mentir.
            bridge.busy_on_cloud_set = True
            app.query_one("#st-cloud-enable-btn", Button).press()
            await _wait_until(pilot, lambda: isinstance(app.screen, TypedConfirmationModal))
            await _wait_for_selector(app, pilot, "#typed-accept-btn")
            app.screen.query_one("#typed-confirm-input", Input).value = "permitir nube"
            app.screen.query_one("#typed-accept-btn", Button).press()
            await _wait_until(pilot, lambda: len(app.screen_stack) == 1)
            await _wait_until(pilot, lambda: "ocupada" in _rendered_text(app.query_one("#st-status", Static)).lower())
            self.assertFalse(bridge.cloud_policy["enabled"])
            bridge.busy_on_cloud_set = False

            # Ambos cambios se confirman con el plan del bridge.
            app.query_one("#st-cloud-enable-btn", Button).press()
            await _wait_until(pilot, lambda: isinstance(app.screen, TypedConfirmationModal))
            await _wait_for_selector(app, pilot, "#typed-accept-btn")
            app.screen.query_one("#typed-confirm-input", Input).value = "permitir nube"
            app.screen.query_one("#typed-accept-btn", Button).press()
            await _wait_until(pilot, lambda: len(app.screen_stack) == 1)
            await _wait_until(pilot, lambda: bridge.cloud_policy["enabled"] is True)
            await _wait_until(
                pilot, lambda: "permitida" in _rendered_text(app.query_one("#st-cloud-info", Static)).lower()
            )

            app.query_one("#st-cloud-revoke-btn", Button).press()
            await _confirm_setting(app, pilot, "revocar nube")
            await _wait_until(pilot, lambda: len(app.screen_stack) == 1)
            await _wait_until(pilot, lambda: bridge.cloud_policy["enabled"] is False)

    async def test_aislamiento_sondeo_env_locked_y_confirmacion_por_reduccion(self) -> None:
        bridge = SettingsFakeBridge()
        # Secuencia: primero detecting -> luego real con env_locked.
        bridge.isolation_sequence = [
            {
                **bridge.isolation,
                "status": {
                    "kind": "none",
                    "provider": "none",
                    "available": False,
                    "real": False,
                    "can_execute": False,
                    "reason": "detecting",
                },
                "env_locked": ["NEXO_SANDBOX_MODE"],
            },
            {
                **bridge.isolation,
                "status": {
                    "kind": "container",
                    "provider": "docker",
                    "available": True,
                    "real": True,
                    "can_execute": True,
                    "reason": "ok",
                },
                "env_locked": ["NEXO_SANDBOX_MODE"],
            },
        ]
        app = TerminalFaceApp(bridge=bridge)
        self.enterContext(patch("nexo.credentials.default_credential_store", return_value=_fake_credential_store()))
        self.enterContext(patch.object(settings_mod, "ISOLATION_POLL_SECONDS", 0.05))

        async with app.run_test(size=(120, 36)) as pilot:
            await self._open_settings(app, pilot)
            app.query_one("#st-nav-isolation", Button).press()
            # Espera que detecting sondee automaticamente y resuelva docker ok + env_locked.
            await _wait_until(
                pilot, lambda: "docker" in _rendered_text(app.query_one("#st-iso-status", Static)).lower()
            )
            self.assertTrue(app.query_one("#st-iso-mode", Select).disabled)
            self.assertIn("NEXO_SANDBOX_MODE", _rendered_text(app.query_one("#st-iso-warnings", Static)))

            # Reducir seguridad (host_on_approval=yes) exige token estricto; cancelar revierte Select.
            app.query_one("#st-iso-host", Select).value = "yes"
            await pilot.pause()
            app.query_one("#st-iso-apply-btn", Button).press()
            await _wait_until(pilot, lambda: isinstance(app.screen, TypedConfirmationModal))
            await _wait_for_selector(app, pilot, "#typed-accept-btn")
            app.screen.query_one("#typed-cancel-btn", Button).press()
            await _wait_until(pilot, lambda: len(app.screen_stack) == 1)
            self.assertEqual(app.query_one("#st-iso-host", Select).value, "no")

            # El plan de aislamiento tambien confirma el cambio de sesion.
            app.query_one("#st-iso-session", Select).value = "persistent"
            await pilot.pause()
            app.query_one("#st-iso-apply-btn", Button).press()
            await _confirm_setting(app, pilot, "confirmar aislamiento")
            await _wait_until(pilot, lambda: len(app.screen_stack) == 1)
            await _wait_until(pilot, lambda: bridge.isolation["preferences"]["session"] == "persistent")

            # Cambiar cpus dispara restart_required honesto.
            app.query_one("#st-iso-cpus", Input).value = "4"
            app.query_one("#st-iso-apply-btn", Button).press()
            await _confirm_setting(app, pilot, "confirmar aislamiento")
            await _wait_until(pilot, lambda: bridge.isolation["preferences"]["cpus"] == "4")
            await _wait_until(
                pilot,
                lambda: "reiniciar" in _rendered_text(app.query_one("#st-iso-warnings", Static)).lower(),
            )

    async def test_paralelismo_apariencia_canal_y_licencia_d9a(self) -> None:
        bridge = SettingsFakeBridge()
        app = TerminalFaceApp(bridge=bridge)
        doctor_calls: list[bool] = []
        self.enterContext(patch("nexo.credentials.default_credential_store", return_value=_fake_credential_store()))

        async with app.run_test(size=(120, 36)) as pilot:
            await self._open_settings(app, pilot)
            app.action_diagnostics = lambda: doctor_calls.append(True)  # type: ignore[method-assign]

            # 1) Paralelismo.
            app.query_one("#st-nav-execution", Button).press()
            await pilot.pause()
            app.query_one("#st-par-4", Button).press()
            await _wait_until(pilot, lambda: bridge.parallelism == 4)
            await _wait_until(pilot, lambda: "4" in _rendered_text(app.query_one("#st-par-current", Static)))
            self.assertTrue(app.query_one("#st-par-4", Button).has_class("selected"))

            bridge.fail_parallelism_without_id = True
            app.query_one("#st-par-6", Button).press()
            await _wait_until(
                pilot, lambda: "entre 1 y 8" in _rendered_text(app.query_one("#st-status", Static)).lower()
            )

            # 2) Apariencia en vivo (sin llamada de settings al bridge).
            non_poll_before = [
                r for r in bridge.requests if r["type"] not in {"mission.get", "proc.list", "approval.list"}
            ]
            app.query_one("#st-nav-appearance", Button).press()
            await pilot.pause()
            app.query_one("#st-theme-light", Button).press()
            await pilot.pause()
            self.assertEqual(app.theme, "textual-light")
            non_poll_after = [
                r for r in bridge.requests if r["type"] not in {"mission.get", "proc.list", "approval.list"}
            ]
            self.assertEqual(len(non_poll_after), len(non_poll_before))
            app.query_one("#st-theme-dark", Button).press()
            await pilot.pause()
            self.assertEqual(app.theme, "textual-dark")

            # 3) Canal de version: check + cancelacion + descarga verificada.
            app.query_one("#st-nav-release", Button).press()
            await pilot.pause()
            app.query_one("#st-rel-repo", Input).value = "invalido"
            app.query_one("#st-rel-check-btn", Button).press()
            await pilot.pause()
            self.assertIn("invalido", _rendered_text(app.query_one("#st-status", Static)).lower())

            app.query_one("#st-rel-repo", Input).value = "carlos/nexo"
            app.query_one("#st-rel-check-btn", Button).press()
            await _wait_until(pilot, lambda: isinstance(app.screen, ConfirmActionModal))
            await _wait_for_selector(app, pilot, "#confirm-accept")
            app.screen.query_one("#confirm-accept", Button).press()
            await _wait_until(pilot, lambda: len(app.screen_stack) == 1)
            await _wait_until(pilot, lambda: "9.9.0" in _rendered_text(app.query_one("#st-rel-candidate", Static)))

            app.query_one("#st-rel-outdir", Input).value = "C:\\descargas"
            app.query_one("#st-rel-prepare-btn", Button).press()
            await _wait_until(pilot, lambda: isinstance(app.screen, TypedConfirmationModal))
            await _wait_for_selector(app, pilot, "#typed-accept-btn")
            # Cancelar envia approved=False para liberar el grant en el bridge.
            app.screen.query_one("#typed-cancel-btn", Button).press()
            await _wait_until(pilot, lambda: len(app.screen_stack) == 1)
            await _wait_until(pilot, lambda: bridge.download_cancelled is True)

            # Confirmar tecleando token exacto ejecuta descarga.
            app.query_one("#st-rel-prepare-btn", Button).press()
            await _wait_until(pilot, lambda: isinstance(app.screen, TypedConfirmationModal))
            await _wait_for_selector(app, pilot, "#typed-accept-btn")
            app.screen.query_one("#typed-confirm-input", Input).value = "download 9.9.0"
            app.screen.query_one("#typed-accept-btn", Button).press()
            await _wait_until(pilot, lambda: len(app.screen_stack) == 1)
            await _wait_until(
                pilot,
                lambda: "descarga verificada" in _rendered_text(app.query_one("#st-rel-candidate", Static)).lower(),
            )

            # 4) Cuenta y licencia (D9a).
            app.query_one("#st-nav-license", Button).press()
            await _wait_until(pilot, lambda: "Pro" in _rendered_text(app.query_one("#st-lic-info", Static)))
            self.assertIn("nexo license", " ".join(_rendered_text(app.query_one("#st-lic-note", Static)).split()))
            app.query_one("#st-lic-diag-btn", Button).press()
            await pilot.pause()
            self.assertEqual(doctor_calls, [True])

    async def test_tema_en_vivo_aa_paneles_60x20_y_aislamiento_no_pisa_edicion(self) -> None:
        bridge = SettingsFakeBridge()
        app = TerminalFaceApp(bridge=bridge)
        self.enterContext(patch("nexo.credentials.default_credential_store", return_value=_fake_credential_store()))
        self.enterContext(patch.object(settings_mod, "ISOLATION_POLL_SECONDS", 0.05))
        bridge.isolation_sequence = [
            {
                "preferences": {
                    "mode": "strict",
                    "session": "oneshot",
                    "provider": "docker",
                    "image": "nexo-base:1",
                    "memory": "2g",
                    "cpus": "2",
                    "pids_limit": 256,
                    "host_on_approval": False,
                },
                "status": {
                    "kind": "unknown",
                    "provider": "unknown",
                    "available": False,
                    "real": False,
                    "can_execute": False,
                    "reason": "detecting",
                },
                "restart_required": False,
                "env_locked": [],
            },
            {
                "preferences": {
                    "mode": "strict",
                    "session": "oneshot",
                    "provider": "docker",
                    "image": "nexo-base:1",
                    "memory": "2g",
                    "cpus": "2",
                    "pids_limit": 256,
                    "host_on_approval": False,
                },
                "status": {
                    "kind": "container",
                    "provider": "docker",
                    "available": True,
                    "real": True,
                    "can_execute": True,
                    "reason": "ok",
                },
                "restart_required": False,
                "env_locked": [],
            },
        ]

        async with app.run_test(size=(120, 36)) as pilot:
            await self._open_settings(app, pilot)
            app.query_one("#st-nav-appearance", Button).press()
            await pilot.pause()

            # Cambio de tema en vivo -> claro -> comprobar contraste AA real en Ajustes y Modelos.
            app.query_one("#st-theme-light", Button).press()
            await _wait_until(
                pilot,
                lambda: "claro" in _rendered_text(app.query_one("#st-theme-state", Static)).lower(),
            )
            self.assertEqual(app.query_one("#st-main").styles.background.hex.upper(), "#FBFBF9")
            for sel in ("#st-status", "#st-theme-state", "#st-theme-light"):
                samples = measure(app.query_one(sel))
                self.assertTrue(samples)
                self.assertTrue(all(s["ratio"] >= s["threshold"] for s in samples), (sel, samples))

            await pilot.press("f2")
            await _wait_until(pilot, lambda: isinstance(app.screen, ModelsScreen))
            await _wait_for_selector(app, pilot, "#mdl-footer")
            mdl = app.screen
            for sel in ("#mdl-status", "#mdl-providers"):
                samples = measure(mdl.query_one(sel))
                self.assertTrue(samples)
                self.assertTrue(all(s["ratio"] >= s["threshold"] for s in samples), (sel, samples))
            await pilot.press("escape")
            await _wait_until(pilot, lambda: len(app.screen_stack) == 1)

            app.query_one("#st-theme-dark", Button).press()
            await _wait_until(
                pilot,
                lambda: "oscuro" in _rendered_text(app.query_one("#st-theme-state", Static)).lower(),
            )

            # Barrido de los 8 paneles en 60x20: clase .st-short activa y controles alcanzables.
            await pilot.resize_terminal(60, 20)
            await _wait_until(pilot, lambda: app.size.width == 60)
            section = app.shell.sections["settings"]
            self.assertTrue(section.has_class("st-short"))
            for pane_id, control_sel in (
                ("models", "#st-models-open-btn"),
                ("credentials", "#st-cred-set-btn"),
                ("cloud", "#st-cloud-enable-btn"),
                ("isolation", "#st-iso-apply-btn"),
                ("execution", "#st-par-4"),
                ("appearance", "#st-theme-light"),
                ("release", "#st-rel-check-btn"),
                ("license", "#st-lic-diag-btn"),
            ):
                app.query_one(f"#st-nav-{pane_id}", Button).press()
                await _wait_until(
                    pilot,
                    lambda pane_id=pane_id: app.query_one("#st-work").current == f"st-pane-{pane_id}",
                )
                ctrl = app.query_one(control_sel)

                def _control_visible_after_layout(ctrl=ctrl) -> bool:
                    ctrl.scroll_visible(animate=False, force=True)
                    return bool(visible_region(app.query_one("#st-status"))) and visible_region(ctrl).height >= 2

                await _wait_until(pilot, _control_visible_after_layout)
                self.assertTrue(visible_region(app.query_one("#st-status")), pane_id)
                self.assertGreaterEqual(visible_region(ctrl).height, 2, (pane_id, control_sel))
                ctrl_samples = measure(ctrl)
                self.assertTrue(ctrl_samples, (pane_id, control_sel))
                self.assertTrue(all(s["ratio"] >= s["threshold"] for s in ctrl_samples), (pane_id, control_sel))

            # Polling en segundo plano de isolation no pisa edicion sin guardar ni falla silencioso al vaciar imagen.
            await pilot.resize_terminal(120, 36)
            await _wait_until(pilot, lambda: app.size.width == 120)
            app.query_one("#st-nav-isolation", Button).press()
            await _wait_until(pilot, lambda: app.query_one("#st-iso-image", Input).value == "nexo-base:1")
            app.query_one("#st-iso-image", Input).value = "mi-edit-temporal"
            await _wait_until(pilot, lambda: not bridge.isolation_sequence, timeout=15)
            await _wait_until(
                pilot, lambda: "docker" in _rendered_text(app.query_one("#st-iso-status", Static)).lower()
            )
            self.assertEqual(app.query_one("#st-iso-image", Input).value, "mi-edit-temporal")

            app.query_one("#st-iso-image", Input).value = ""
            app.query_one("#st-iso-apply-btn", Button).press()
            await _wait_until(pilot, lambda: "vacio" in _rendered_text(app.query_one("#st-status", Static)).lower())

            # Cancelar confirmacion de release.channel reporta cancelacion honesta.
            app.query_one("#st-nav-release", Button).press()
            app.query_one("#st-rel-repo", Input).value = "carlos/nexo"
            app.query_one("#st-rel-check-btn", Button).press()
            await _wait_until(pilot, lambda: isinstance(app.screen, ConfirmActionModal))
            await _wait_for_selector(app, pilot, "#confirm-cancel")
            app.screen.query_one("#confirm-cancel", Button).press()
            await _wait_until(pilot, lambda: len(app.screen_stack) == 1)
            self.assertIn("cancelada", _rendered_text(app.query_one("#st-status", Static)).lower())

    async def test_demo_mode_muestra_paralelismo_inicial_en_ajustes(self) -> None:
        with patch.dict(os.environ, {"NEXO_TUI_DEMO": "1"}):
            app = TerminalFaceApp()
        async with app.run_test(size=(120, 36)) as pilot:
            await self._open_settings(app, pilot)
            app.query_one("#st-nav-execution", Button).press()
            await _wait_until(
                pilot,
                lambda: ": 2" in _rendered_text(app.query_one("#st-par-current", Static)),
            )


class _FakeResponse:
    def __init__(self, *, payload: Any = None, raw: bytes = b"", url: str = "https://api.github.com") -> None:
        self.status_code = 200
        self.headers = {}
        self.url = url
        self._payload = payload
        self._raw = json.dumps(payload).encode("utf-8") if payload is not None and not raw else raw

    def json(self) -> Any:
        return self._payload

    def raise_for_status(self) -> None:
        return None

    def close(self) -> None:
        return None

    def iter_content(self, chunk_size: int = 8192):
        for start in range(0, len(self._raw), chunk_size):
            yield self._raw[start : start + chunk_size]

    def __enter__(self) -> _FakeResponse:
        return self

    def __exit__(self, *args: object) -> None:
        return None


class _FakeHttpSite:
    def __init__(self, routes: dict[str, _FakeResponse]) -> None:
        self._routes = routes

    def get(self, url: str, **_kwargs: Any) -> _FakeResponse:
        return self._routes[url]


class SettingsRealBridgeTests(PilotTestCase):
    """Pruebas integradas contra BridgeMultiplexer y servicios/stores reales."""

    async def test_paralelismo_nube_aislamiento_y_release_con_multiplexer_real(self) -> None:
        events: list[dict[str, Any]] = []
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            project_dir = root / "proyecto"
            project_dir.mkdir()
            downloads_dir = root / "downloads"
            downloads_dir.mkdir()

            from urllib.parse import quote

            buf = io.BytesIO()
            with zipfile.ZipFile(buf, "w") as zf:
                zf.writestr("nexo.txt", "bin")
            archive_bytes = buf.getvalue()
            archive_sha = hashlib.sha256(archive_bytes).hexdigest()
            target = _default_release_target()
            arch, suffix = GitHubReleaseChannel._TARGETS[target]
            asset_name = f"Nexo Desktop-99.0.0-{arch}{suffix}"
            latest_url = "https://api.github.com/repos/carlos/nexo/releases/latest"
            sums_url = "https://github.com/carlos/nexo/releases/download/v99.0.0/SHA256SUMS.txt"
            asset_url = f"https://github.com/carlos/nexo/releases/download/v99.0.0/{quote(asset_name)}"
            site = _FakeHttpSite(
                {
                    latest_url: _FakeResponse(
                        payload={
                            "tag_name": "v99.0.0",
                            "draft": False,
                            "prerelease": False,
                            "html_url": "https://github.com/carlos/nexo/releases/tag/v99.0.0",
                            "assets": [
                                {"name": asset_name, "browser_download_url": asset_url, "size": len(archive_bytes)},
                                {"name": "SHA256SUMS.txt", "browser_download_url": sums_url, "size": 90},
                            ],
                        },
                        url=latest_url,
                    ),
                    sums_url: _FakeResponse(raw=f"{archive_sha}  {asset_name}\n".encode(), url=sums_url),
                    asset_url: _FakeResponse(raw=archive_bytes, url=asset_url),
                }
            )

            scope_store = ConversationScopeStore(root / "nexo-data")
            scope = scope_store.create(CLI_CONVERSATION_ID, title="Ajustes Reales").open_as_project(
                project_dir, data_root=root / "nexo-data"
            )
            scope_store.save(scope)
            inventory = SimpleNamespace(
                selector_options=lambda *, force=False: (AUTO_MODEL_TARGET,),
                resolve_target=lambda _id: ModelTargetBinding(AUTO_MODEL_TARGET),
                local_fallbacks=lambda *, exclude_target_id="": (),
            )
            model_settings = ConversationModelSettingsAdapter(
                cast(ModelInventoryService, inventory),
                ConversationModelSettingsService(cast(Any, inventory)),
                scope_store,
            )
            lifecycle = ConversationCatalogLifecycleAdapter(ConversationCatalog(scope_store))
            registry = SimpleNamespace(
                iter_profiles=lambda: (),
                selection=SimpleNamespace(allow_runtime_switching=True, fallback_order=()),
            )
            credentials = DesktopCredentialSettingsAdapter(registry, store=CredentialStore(root / "creds.json"))

            engine = _fake_engine()
            engine.pending_plan = None
            engine.conversation_scope = scope
            engine.conversation_scope_store = scope_store
            engine.model_registry = registry
            engine.project_context = SimpleNamespace(profile=None, project_id=scope.project_id, root_path=project_dir)

            from nexo import isolation_settings as iso

            self.enterContext(patch.dict(os.environ, {}, clear=False))
            self.addCleanup(iso.reset_runtime_state)
            self.enterContext(
                patch.object(channel_handler, "_GRANTS", HttpActionGrantStore(ttl_seconds=300, max_grants=8))
            )
            self.enterContext(patch.object(channel_handler, "_HELD", {}))
            self.enterContext(patch.object(channel_handler, "_BUSY", set()))
            self.enterContext(
                patch.object(channel_handler, "_new_channel", lambda repo: GitHubReleaseChannel(repo, session=site))
            )
            self.enterContext(patch("nexo.credentials.default_credential_store", return_value=_fake_credential_store()))

            mux_holder: list[BridgeMultiplexer] = []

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
                mux_holder.append(mux)
                return _Started(mux, engine)

            client = TerminalBridgeClient(factory)
            app = TerminalFaceApp(engine, bridge=client)

            async with app.run_test(size=(120, 36)) as pilot:
                await _wait_until(pilot, lambda: bool(client.active_conversation_id))
                app.query_one("#nav-chat").focus()
                await pilot.pause()
                await pilot.press("9")
                await _wait_until(
                    pilot,
                    lambda: app.query_one("#sections", ContentSwitcher).current == "section-settings",
                )

                # 1) parallelism.set en BridgeMultiplexer real.
                app.query_one("#st-nav-execution", Button).press()
                await pilot.pause()
                app.query_one("#st-par-5", Button).press()
                await _wait_until(pilot, lambda: mux_holder[0].pool.parallelism == 5, timeout=20)

                # 2) cloud.policy.get/set real contra ProjectCloudPolicyStore.
                app.query_one("#st-nav-cloud", Button).press()
                await _wait_until(
                    pilot,
                    lambda: not app.query_one("#st-cloud-enable-btn", Button).disabled,
                    timeout=20,
                )
                app.query_one("#st-cloud-enable-btn", Button).press()
                await _wait_until(pilot, lambda: isinstance(app.screen, TypedConfirmationModal))
                await _wait_for_selector(app, pilot, "#typed-accept-btn")
                app.screen.query_one("#typed-confirm-input", Input).value = "permitir nube"
                app.screen.query_one("#typed-accept-btn", Button).press()
                await _wait_until(pilot, lambda: len(app.screen_stack) == 1)
                policy_store = ProjectCloudPolicyStore(root / "nexo-data")
                await _wait_until(pilot, lambda: policy_store.load(scope).enabled is True, timeout=20)

                # 3) isolation.get/set real.
                app.query_one("#st-nav-isolation", Button).press()
                await _wait_until(
                    pilot,
                    lambda: "sin motivo" not in _rendered_text(app.query_one("#st-iso-status", Static)).lower(),
                    timeout=20,
                )
                app.query_one("#st-iso-mode", Select).value = "strict"
                await pilot.pause()
                app.query_one("#st-iso-apply-btn", Button).press()
                await _confirm_setting(app, pilot, "confirmar aislamiento")
                await _wait_until(
                    pilot,
                    lambda: any(
                        e.get("type") == "isolation.changed"
                        and (e.get("isolation") or {}).get("preferences", {}).get("mode") == "strict"
                        for e in events
                    ),
                    timeout=20,
                )

                # 4) release.channel check + prepare + download real con hash verificado.
                app.query_one("#st-nav-release", Button).press()
                await pilot.pause()
                app.query_one("#st-rel-repo", Input).value = "carlos/nexo"
                app.query_one("#st-rel-check-btn", Button).press()
                await _wait_until(pilot, lambda: isinstance(app.screen, ConfirmActionModal))
                await _wait_for_selector(app, pilot, "#confirm-accept")
                app.screen.query_one("#confirm-accept", Button).press()
                await _wait_until(pilot, lambda: len(app.screen_stack) == 1)
                await _wait_until(
                    pilot,
                    lambda: "99.0.0" in _rendered_text(app.query_one("#st-rel-candidate", Static)),
                    timeout=20,
                )
                app.query_one("#st-rel-outdir", Input).value = str(downloads_dir)
                app.query_one("#st-rel-prepare-btn", Button).press()
                await _wait_until(pilot, lambda: isinstance(app.screen, TypedConfirmationModal), timeout=20)
                await _wait_for_selector(app, pilot, "#typed-accept-btn")
                app.screen.query_one("#typed-confirm-input", Input).value = "download 99.0.0"
                app.screen.query_one("#typed-accept-btn", Button).press()
                await _wait_until(pilot, lambda: len(app.screen_stack) == 1, timeout=20)
                await _wait_until(pilot, lambda: (downloads_dir / asset_name).exists(), timeout=20)
                self.assertEqual((downloads_dir / asset_name).read_bytes(), archive_bytes)

            self.assertIn(protocol.REQ_PARALLELISM_SET, {protocol.REQ_PARALLELISM_SET})


class S13ContrastProbe(PilotTestCase):
    """Sonda montada de contraste AA y 3 tamanos para Ajustes, Modelos y sus modales."""

    __test__ = False

    async def test_sonda_aa_y_capturas_s13(self) -> None:
        from nexo.terminal_theme import current_theme

        bridge = SettingsFakeBridge()
        app = TerminalFaceApp(bridge=bridge)
        theme = current_theme().name
        evidence = os.environ.get("NEXO_S13_EVIDENCE", "")
        report: dict[str, list[dict[str, Any]]] = {}

        def capture(label: str, widget: Any) -> None:
            samples = measure(widget)
            if samples:
                report.setdefault(label, []).extend(samples)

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
            await pilot.pause(0.2)

            capture("ajustes/status", app.query_one("#st-status"))
            capture("ajustes/rail-selected", app.query_one("#st-nav-models"))
            capture("ajustes/rail-item", app.query_one("#st-nav-cloud"))
            capture("ajustes/models-summary", app.query_one("#st-models-summary"))
            if evidence:
                Path(evidence).mkdir(parents=True, exist_ok=True)
                Path(evidence, f"ajustes-{theme}-120x36.svg").write_text(app.export_screenshot(), encoding="utf-8")

            app.query_one("#st-nav-cloud", Button).press()
            await _wait_until(pilot, lambda: "proj-1234" in _rendered_text(app.query_one("#st-cloud-info", Static)))
            capture("ajustes/cloud-warn", app.query_one("#st-pane-cloud .st-warn-box"))
            capture("ajustes/cloud-info", app.query_one("#st-cloud-info"))
            if evidence:
                Path(evidence, f"ajustes-nube-{theme}-120x36.svg").write_text(app.export_screenshot(), encoding="utf-8")

            app.query_one("#st-nav-isolation", Button).press()
            await _wait_until(
                pilot, lambda: "docker" in _rendered_text(app.query_one("#st-iso-status", Static)).lower()
            )
            capture("ajustes/iso-status", app.query_one("#st-iso-status"))

            app.query_one("#st-nav-execution", Button).press()
            await pilot.pause()
            capture("ajustes/par-card", app.query_one("#st-par-current"))
            capture("ajustes/exec-effort", app.query_one("#st-exec-effort"))

            # Tamanos medios y estrechos en Ajustes.
            for size in ((80, 24), (60, 20)):
                await pilot.resize_terminal(*size)
                await _wait_until(pilot, lambda size=size: app.size.width == size[0])
                await pilot.pause()
                status_w = app.query_one("#st-status")
                self.assertIsNotNone(visible_region(status_w), f"#st-status oculto en {size}")
                capture(f"ajustes/status-{size[0]}", status_w)
                capture(f"ajustes/rail-{size[0]}", app.query_one("#st-nav-execution"))
                if evidence:
                    Path(evidence, f"ajustes-{theme}-{size[0]}x{size[1]}.svg").write_text(
                        app.export_screenshot(), encoding="utf-8"
                    )

            # Modelos en 120x36, modal estricto, modal credenciales y tamanos estrechos.
            await pilot.resize_terminal(120, 36)
            await _wait_until(pilot, lambda: app.size.width == 120)
            await pilot.press("f2")
            await _wait_until(pilot, lambda: isinstance(app.screen, ModelsScreen))
            await _wait_for_selector(app, pilot, "#mdl-list")
            mdl = app.screen
            await _wait_until(
                pilot, lambda: "ollama" in _rendered_text(mdl.query_one("#mdl-providers", Static)).lower()
            )
            mdl.query_one("#mdl-list", ListView).index = 1
            await _wait_until(pilot, lambda: "Qwen 3 8B" in _rendered_text(mdl.query_one("#mdl-detail", Static)))
            capture("modelos/title", mdl.query_one("#mdl-title"))
            capture("modelos/scope-note", mdl.query_one("#mdl-scope-note"))
            capture("modelos/status", mdl.query_one("#mdl-status"))
            capture("modelos/providers", mdl.query_one("#mdl-providers"))
            for row in mdl.query("#mdl-list .mdl-row"):
                capture("modelos/row", row)
            capture("modelos/detail", mdl.query_one("#mdl-detail"))
            capture("modelos/footer", mdl.query_one("#mdl-footer"))
            if evidence:
                Path(evidence, f"modelos-{theme}-120x36.svg").write_text(app.export_screenshot(), encoding="utf-8")

            for size in ((80, 24), (60, 20)):
                await pilot.resize_terminal(*size)
                await _wait_until(pilot, lambda size=size: app.size.width == size[0])
                await pilot.pause()
                rows = [r for r in mdl.query("#mdl-list .mdl-row") if visible_region(r)]
                self.assertTrue(rows, f"Sin filas visibles en Modelos {size}")
                capture(f"modelos/providers-{size[0]}", mdl.query_one("#mdl-providers"))
                for row in rows:
                    capture(f"modelos/row-{size[0]}", row)
                if evidence:
                    Path(evidence, f"modelos-{theme}-{size[0]}x{size[1]}.svg").write_text(
                        app.export_screenshot(), encoding="utf-8"
                    )

            # Modales de credenciales y confirmacion tecleada en 120x36.
            await pilot.resize_terminal(120, 36)
            await _wait_until(pilot, lambda: app.size.width == 120)
            app.push_screen(
                TypedConfirmationModal(
                    "Confirmar cambio sensible",
                    "Solo prueba de contraste AA.",
                    "permitir nube",
                )
            )
            await _wait_until(pilot, lambda: isinstance(app.screen, TypedConfirmationModal))
            await _wait_for_selector(app, pilot, "#typed-accept-btn")
            tmodal = app.screen
            tmodal.query_one("#typed-confirm-input", Input).value = "malo"
            tmodal.query_one("#typed-accept-btn", Button).press()
            await pilot.pause()
            for sel in (
                "#typed-confirm-title",
                "#typed-confirm-consequence",
                "#typed-confirm-token",
                "#typed-confirm-error",
            ):
                capture(f"modal-typed/{sel}", tmodal.query_one(sel))
            if evidence:
                Path(evidence, f"modal-confirm-{theme}-120x36.svg").write_text(
                    app.export_screenshot(), encoding="utf-8"
                )
            await pilot.press("escape")
            await _wait_until(pilot, lambda: isinstance(app.screen, ModelsScreen))

            app.push_screen(CredentialSecretModal(initial_name="OPENAI_API_KEY", suggested_names=("OPENAI_API_KEY",)))
            await _wait_until(pilot, lambda: isinstance(app.screen, CredentialSecretModal))
            await _wait_for_selector(app, pilot, "#cred-save-btn")
            cmodal = app.screen
            for sel in ("#cred-modal-title", "#cred-modal-note", "#cred-save-btn"):
                capture(f"modal-cred/{sel}", cmodal.query_one(sel))
            if evidence:
                Path(evidence, f"modal-cred-{theme}-120x36.svg").write_text(app.export_screenshot(), encoding="utf-8")
            await pilot.press("escape")
            await _wait_until(pilot, lambda: isinstance(app.screen, ModelsScreen))

        failures: list[tuple[str, dict[str, Any]]] = []
        for label, samples in report.items():
            failures.extend((label, s) for s in samples if s["ratio"] < s["threshold"])
        self.assertFalse(failures, failures)
        print("S13_REPORT=" + json.dumps({"theme": theme, "samples": report}))


@pytest.fixture(scope="module", params=("dark", "light"))
def s13_contrast_report(request: pytest.FixtureRequest) -> dict[str, Any]:
    """Ejecuta la sonda montada de S13 en subproceso limpio por tema."""
    result = subprocess.run(
        [sys.executable, "-m", "tests.test_terminal_settings", "-k", "S13ContrastProbe"],
        cwd=REPO_ROOT,
        env={
            **{k: v for k, v in os.environ.items() if k not in {"NO_COLOR", "NEXO_S13_EVIDENCE"}},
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
        next(line.split("=", 1)[1] for line in result.stdout.splitlines() if line.startswith("S13_REPORT="))
    )


def test_ajustes_y_modelos_cumplen_aa_en_ambos_temas(s13_contrast_report: dict[str, Any]) -> None:
    failures: list[tuple[str, dict[str, Any]]] = []
    for label, samples in s13_contrast_report["samples"].items():
        minimum = min(s["ratio"] for s in samples)
        print(f"{s13_contrast_report['theme']} {label}: {minimum:.2f}:1")
        failures.extend((label, s) for s in samples if s["ratio"] < s["threshold"])
    assert not failures, failures


if __name__ == "__main__":
    import unittest

    unittest.main()
