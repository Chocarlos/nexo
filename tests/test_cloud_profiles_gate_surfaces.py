"""NEXO-2a4.21: el gate de licencia cloud_profiles tambien rige en bridge, CLI y TUI (no solo HTTP)."""

from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

from nexo.bridge.production_services import ConversationModelSettingsAdapter
from nexo.commands.builtin import BuiltinCommandPlugin
from nexo.conversation_scope import ConversationScopeStore
from nexo.licensing import Entitlements, LicenseSnapshot
from nexo.model_targets import (
    AUTO_MODEL_TARGET,
    ConversationModelSettingsService,
    ModelTarget,
    ModelTargetBinding,
    ModelTargetOrigin,
    ModelTargetScope,
)
from nexo.models import ModelRegistry


def _snapshot(edition: str, cloud: bool) -> LicenseSnapshot:
    return LicenseSnapshot(
        edition=edition,
        effective_edition=edition,
        status="valid",
        source="mock",
        entitlements=Entitlements(edition=edition, features={"cloud_profiles": cloud}),
    )


class _CloudInventory:
    def __init__(self) -> None:
        self.cloud = ModelTarget(
            target_id="openai_compatible:gpt-4.1-mini",
            provider="openai_compatible",
            model="gpt-4.1-mini",
            display_name="GPT 4.1 mini",
            origin=ModelTargetOrigin.CONFIGURED,
            scope=ModelTargetScope.CLOUD,
            ready=True,
        )

    def selector_options(self, *, force: bool = False) -> tuple[ModelTarget, ...]:
        return AUTO_MODEL_TARGET, self.cloud

    def resolve_target(self, target_id: str) -> ModelTargetBinding:
        if target_id == "auto":
            return ModelTargetBinding(AUTO_MODEL_TARGET)
        if target_id == self.cloud.target_id:
            return ModelTargetBinding(self.cloud, "cloud_fallback")
        raise ValueError("target desconocido")

    def local_fallbacks(self, *, exclude_target_id: str = "") -> tuple[ModelTarget, ...]:
        return ()


class CloudProfilesGateSurfaceTests(unittest.TestCase):
    def setUp(self) -> None:
        patcher = patch.dict(os.environ, {"NEXO_LICENSE_ENFORCEMENT": "1"})
        patcher.start()
        self.addCleanup(patcher.stop)
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)

    # -- bridge ----------------------------------------------------------------
    def _adapter(self):
        store = ConversationScopeStore(self.root / "data")
        scope = store.create("gate-a")
        inventory = _CloudInventory()
        adapter = ConversationModelSettingsAdapter(inventory, ConversationModelSettingsService(inventory), store)
        return adapter, store, scope, inventory

    def test_bridge_model_set_rejects_cloud_target_on_free(self) -> None:
        adapter, store, scope, inventory = self._adapter()
        with patch("nexo.licensing.LicenseService.status", return_value=_snapshot("free", False)):
            with self.assertRaises(PermissionError) as raised:
                adapter.set_model(scope, inventory.cloud.target_id)
        self.assertIn("cloud_profiles", str(raised.exception))
        self.assertEqual(store.load(scope.conversation_id).model_target_id, "auto")

    def test_bridge_model_set_allows_cloud_target_with_license(self) -> None:
        adapter, store, scope, inventory = self._adapter()
        with patch("nexo.licensing.LicenseService.status", return_value=_snapshot("personal", True)):
            selected = adapter.set_model(scope, inventory.cloud.target_id)
        self.assertEqual(selected, inventory.cloud)
        self.assertEqual(store.load(scope.conversation_id).model_target_id, inventory.cloud.target_id)

    def test_bridge_model_list_marks_cloud_targets_unavailable_on_free(self) -> None:
        """NEXO-2a4.40: el selector no ofrece como elegible lo que model.set rechazara."""
        adapter, _store, scope, inventory = self._adapter()
        with patch("nexo.licensing.LicenseService.status", return_value=_snapshot("free", False)):
            listed = {target.target_id: target for target in adapter.list_models(scope)}
        cloud = listed[inventory.cloud.target_id]
        self.assertFalse(cloud.ready)
        self.assertEqual(cloud.blocker, "license:cloud_profiles")
        self.assertTrue(listed["auto"].ready)

    def test_bridge_model_list_keeps_cloud_targets_ready_with_license(self) -> None:
        adapter, _store, scope, inventory = self._adapter()
        with patch("nexo.licensing.LicenseService.status", return_value=_snapshot("personal", True)):
            listed = {target.target_id: target for target in adapter.list_models(scope)}
        self.assertEqual(listed[inventory.cloud.target_id], inventory.cloud)

    def test_bridge_model_list_keeps_cloud_targets_ready_in_advisory_mode(self) -> None:
        """Revision Opus .40: sin enforcement (advisory) Free sigue viendo y eligiendo los cloud."""
        adapter, store, scope, inventory = self._adapter()
        with patch.dict(os.environ, {"NEXO_LICENSE_ENFORCEMENT": "0"}):
            with patch("nexo.licensing.LicenseService.status", return_value=_snapshot("free", False)):
                listed = {target.target_id: target for target in adapter.list_models(scope)}
                selected = adapter.set_model(scope, inventory.cloud.target_id)
        self.assertEqual(listed[inventory.cloud.target_id], inventory.cloud)
        self.assertEqual(selected, inventory.cloud)

    def test_bridge_model_list_and_set_agree_for_every_target(self) -> None:
        """Revision Opus .40: lo que list_models marca bloqueado por licencia es justo lo que model.set rechaza."""
        adapter, _store, scope, _inventory = self._adapter()
        for edition, cloud in (("free", False), ("personal", True)):
            with (
                self.subTest(edition=edition),
                patch("nexo.licensing.LicenseService.status", return_value=_snapshot(edition, cloud)),
            ):
                for target in adapter.list_models(scope):
                    license_blocked = target.blocker == "license:cloud_profiles"
                    try:
                        adapter.set_model(scope, target.target_id)
                        rejected = False
                    except PermissionError:
                        rejected = True
                    self.assertEqual(license_blocked, rejected, target.target_id)

    # -- CLI / TUI: /model set backend (REPL de la CLI y Terminal Face pasan por engine.process) ----
    def _command_context(self):
        from tests.test_model_doctor_status import _context

        context = _context()
        context.model_registry = ModelRegistry.from_payload(
            {
                "model_selection": {"mode": "manual", "default_backend": "local_default"},
                "local_default": {"provider": "ollama", "model": "deepseek"},
                "cloud_fallback": {
                    "provider": "openai_compatible",
                    "model": "gpt-4.1-mini",
                    "base_url": "https://api.openai.com/v1",
                },
            },
            fallback_model="llama3",
        )
        manager = MagicMock()
        manager.load_registry.return_value = context.model_registry
        context.model_config_manager = manager
        context.model_reload_callback = MagicMock()
        return context, manager

    def _cloud_alias(self, context) -> str:
        from nexo.models import is_cloud_egress_profile

        for alias in context.model_registry.aliases():
            if is_cloud_egress_profile(context.model_registry.resolve(alias)):
                return alias
        self.fail("el registry de prueba debe incluir un alias cloud para probar el gate")
        return ""

    def test_model_set_backend_command_rejects_cloud_on_free(self) -> None:
        context, manager = self._command_context()
        alias = self._cloud_alias(context)
        with patch("nexo.licensing.LicenseService.status", return_value=_snapshot("free", False)):
            result = BuiltinCommandPlugin().handle(f"/model set backend {alias}", context)
        self.assertTrue(result.handled)
        self.assertIn("cloud_profiles", result.user_message or "")
        manager.update_selection.assert_not_called()

    def test_model_set_backend_command_without_enforcement_keeps_free_use(self) -> None:
        context, manager = self._command_context()
        alias = self._cloud_alias(context)
        with patch.dict(os.environ, {"NEXO_LICENSE_ENFORCEMENT": "0"}):
            BuiltinCommandPlugin().handle(f"/model set backend {alias}", context)
        manager.update_selection.assert_called_once()

    def test_cli_model_setup_openai_branch_rejects_on_free(self) -> None:
        import nexo.cli as cli

        engine = MagicMock()
        manager = engine.model_config_manager
        with (
            patch.object(cli, "_cli_dependency", return_value=MagicMock(create=MagicMock(return_value=engine))),
            patch.object(cli, "_prompt_choice", return_value="4"),
            patch("builtins.input", return_value=""),
            patch("nexo.licensing.LicenseService.status", return_value=_snapshot("free", False)),
        ):
            code = cli._run_model_setup()
        self.assertEqual(code, 1)
        manager.update_selection.assert_not_called()
        manager.update_profile.assert_not_called()


if __name__ == "__main__":
    unittest.main()
