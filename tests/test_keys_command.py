from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

from nexo.commands.base import CommandContext
from nexo.commands.builtin import BuiltinCommandPlugin
from nexo.credentials import ConnectionTestResult, CredentialStore

SECRET = "sk-keyscmd1234567890abcdefXYZ"


def _make_context(**overrides) -> CommandContext:
    ctx = MagicMock(spec=CommandContext)
    ctx.pending_action = None
    ctx.pending_patch = None
    ctx.pending_plan = None
    ctx.agent_runtime = None
    ctx.model_registry = None
    ctx.activity_logger = MagicMock()
    for key, value in overrides.items():
        setattr(ctx, key, value)
    return ctx


def _registry_with_cloud_profile(name: str = "OPENAI_API_KEY", base_url: str = "https://api.example.com/v1"):
    profile = MagicMock()
    profile.alias = "cloud_fallback"
    profile.provider = "openai_compatible"
    profile.api_key_env = name
    profile.base_url = base_url
    registry = MagicMock()
    registry.iter_profiles.return_value = [profile]
    return registry


class _KeysTestCase(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.store = CredentialStore(Path(self._tmp.name) / "credentials.json")
        patcher = patch("nexo.credentials.default_credential_store", return_value=self.store)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.plugin = BuiltinCommandPlugin()

    def _handle(self, command: str, ctx=None):
        return self.plugin.handle(command, ctx or _make_context())


class TestKeysList(_KeysTestCase):
    def test_empty_list(self) -> None:
        result = self._handle("/keys")
        self.assertTrue(result.handled)
        self.assertIn("Sin credenciales registradas", result.user_message)

    def test_list_masks_values(self) -> None:
        self.store.set("OPENAI_API_KEY", SECRET)
        result = self._handle("/keys list")
        self.assertIn("OPENAI_API_KEY", result.user_message)
        self.assertNotIn(SECRET, result.user_message)

    def test_list_shows_referencing_profiles(self) -> None:
        self.store.set("OPENAI_API_KEY", SECRET)
        ctx = _make_context(model_registry=_registry_with_cloud_profile())
        result = self._handle("/keys list", ctx)
        self.assertIn("cloud_fallback", result.user_message)

    def test_file_backend_label_warns_not_encrypted(self) -> None:
        class _FileStore:
            backend_name = "file"
            backend_is_secure = False

        label = self.plugin._keys_backend_label(_FileStore())

        self.assertIn("base64", label)
        self.assertIn("no es cifrado", label)


class TestKeysSet(_KeysTestCase):
    def test_set_inline_value(self) -> None:
        result = self._handle(f"/keys set NEXO_TEST_KEY {SECRET}")
        self.assertTrue(result.handled)
        self.assertNotIn(SECRET, result.user_message or "")
        self.assertNotIn(SECRET, result.memory_note or "")
        self.assertEqual(self.store.get("NEXO_TEST_KEY"), SECRET)

    def test_set_invalid_name(self) -> None:
        result = self._handle(f"/keys set lowercase {SECRET}")
        self.assertIn("No se guardo", result.user_message)
        self.assertEqual(self.store.list_names(), ())

    def test_set_invalid_value_keeps_previous(self) -> None:
        self.store.set("NEXO_TEST_KEY", SECRET)
        result = self._handle("/keys set NEXO_TEST_KEY short")
        self.assertIn("No se guardo", result.user_message)
        self.assertEqual(self.store.get("NEXO_TEST_KEY"), SECRET)

    def test_set_without_value_non_tty(self) -> None:
        with patch("sys.stdin") as fake_stdin:
            fake_stdin.isatty.return_value = False
            result = self._handle("/keys set NEXO_TEST_KEY")
        self.assertIn("No se recibio", result.user_message)

    def test_set_runs_connection_test_when_profile_matches(self) -> None:
        ctx = _make_context(model_registry=_registry_with_cloud_profile(name="NEXO_TEST_KEY"))
        ok = ConnectionTestResult(True, "https://api.example.com/v1", "credencial aceptada", 10)
        with patch("nexo.credentials.test_connection", return_value=ok):
            result = self._handle(f"/keys set NEXO_TEST_KEY {SECRET}", ctx)
        self.assertIn("Test de conexion", result.user_message)
        self.assertIn("OK", result.user_message)
        self.assertEqual(self.store.get("NEXO_TEST_KEY"), SECRET)

    def test_set_rolls_back_on_rejected_credential(self) -> None:
        ctx = _make_context(model_registry=_registry_with_cloud_profile(name="NEXO_TEST_KEY"))
        rejected = ConnectionTestResult(
            False,
            "https://api.example.com/v1",
            "credencial rechazada (HTTP 401)",
            10,
            error_code="auth_rejected",
        )
        with patch("nexo.credentials.test_connection", return_value=rejected):
            result = self._handle(f"/keys set NEXO_TEST_KEY {SECRET}", ctx)
        self.assertIn("rechazada", result.user_message)
        self.assertFalse(self.store.has("NEXO_TEST_KEY"))

    def test_set_rolls_back_to_previous_on_rejection(self) -> None:
        previous = SECRET + "prev"
        self.store.set("NEXO_TEST_KEY", previous)
        ctx = _make_context(model_registry=_registry_with_cloud_profile(name="NEXO_TEST_KEY"))
        rejected = ConnectionTestResult(
            False,
            "https://api.example.com/v1",
            "credencial rechazada (HTTP 401)",
            10,
            error_code="auth_rejected",
        )
        with patch("nexo.credentials.test_connection", return_value=rejected):
            self._handle(f"/keys set NEXO_TEST_KEY {SECRET}", ctx)
        self.assertEqual(self.store.get("NEXO_TEST_KEY"), previous)

    def test_set_reports_when_rejected_credential_cannot_be_removed(self) -> None:
        from nexo.credentials import CredentialBackendError

        ctx = _make_context(model_registry=_registry_with_cloud_profile(name="NEXO_TEST_KEY"))
        rejected = ConnectionTestResult(
            False,
            "https://api.example.com/v1",
            "credencial rechazada (HTTP 401)",
            10,
            error_code="auth_rejected",
        )
        with (
            patch("nexo.credentials.test_connection", return_value=rejected),
            patch.object(self.store, "delete", side_effect=CredentialBackendError("sin acceso al keyring")),
        ):
            result = self._handle(f"/keys set NEXO_TEST_KEY {SECRET}", ctx)
        self.assertIn("no se pudo revertir", result.user_message)
        self.assertNotIn("se elimino del store", result.user_message)

    def test_set_keeps_credential_on_network_error(self) -> None:
        ctx = _make_context(model_registry=_registry_with_cloud_profile(name="NEXO_TEST_KEY"))
        offline = ConnectionTestResult(
            False,
            "https://api.example.com/v1",
            "error de red (ConnectionError)",
            10,
            error_code="network_error",
        )
        with patch("nexo.credentials.test_connection", return_value=offline):
            result = self._handle(f"/keys set NEXO_TEST_KEY {SECRET}", ctx)
        self.assertEqual(self.store.get("NEXO_TEST_KEY"), SECRET)
        self.assertIn("FALLO", result.user_message)


class TestKeysDelete(_KeysTestCase):
    def test_delete_existing(self) -> None:
        self.store.set("NEXO_TEST_KEY", SECRET)
        result = self._handle("/keys delete NEXO_TEST_KEY")
        self.assertIn("eliminada", result.user_message)
        self.assertFalse(self.store.has("NEXO_TEST_KEY"))

    def test_delete_missing(self) -> None:
        result = self._handle("/keys delete NEXO_TEST_KEY")
        self.assertIn("No existe", result.user_message)

    def test_delete_backend_failure_is_reported_not_claimed(self) -> None:
        # ProjectMem #0012: si el borrado en el keyring falla, no se dice "eliminada".
        from nexo.credentials import CredentialBackendError

        self.store.set("NEXO_TEST_KEY", SECRET)
        with patch.object(self.store, "delete", side_effect=CredentialBackendError("sin acceso al keyring")):
            result = self._handle("/keys delete NEXO_TEST_KEY")
        self.assertIn("No se pudo eliminar", result.user_message)
        self.assertNotIn("eliminada del store", result.user_message)
        self.assertTrue(self.store.has("NEXO_TEST_KEY"))


class TestKeysTest(_KeysTestCase):
    def test_test_without_credential(self) -> None:
        result = self._handle("/keys test NEXO_TEST_KEY")
        self.assertIn("No hay credencial", result.user_message)

    def test_test_without_base_url(self) -> None:
        self.store.set("NEXO_TEST_KEY", SECRET)
        result = self._handle("/keys test NEXO_TEST_KEY")
        self.assertIn("base_url", result.user_message)

    def test_test_with_explicit_url(self) -> None:
        self.store.set("NEXO_TEST_KEY", SECRET)
        ok = ConnectionTestResult(True, "https://api.example.com/v1", "credencial aceptada", 10)
        with patch("nexo.credentials.test_connection", return_value=ok) as fake:
            result = self._handle("/keys test NEXO_TEST_KEY https://api.example.com/v1")
        self.assertIn("[OK]", result.user_message)
        self.assertEqual(fake.call_args.kwargs["api_key"], SECRET)
        self.assertNotIn(SECRET, result.user_message)

    def test_privacy_strict_blocks_test_and_skips_post_set_egress(self) -> None:
        self.store.set("NEXO_TEST_KEY", SECRET)
        ctx = _make_context(
            model_registry=_registry_with_cloud_profile(name="NEXO_TEST_KEY"),
            settings=type("S", (), {"model_privacy_mode": "privacy_strict"})(),
        )
        with patch("nexo.credentials.test_connection") as fake:
            res_set = self._handle(f"/keys set NEXO_TEST_KEY {SECRET}", ctx)
            res_test = self._handle("/keys test NEXO_TEST_KEY https://api.example.com/v1", ctx)
        fake.assert_not_called()
        self.assertIn("privacy_strict", res_set.user_message)
        self.assertIn("privacy_strict", res_test.user_message)


class TestKeysUsage(_KeysTestCase):
    def test_unknown_action_shows_usage(self) -> None:
        result = self._handle("/keys frobnicate")
        self.assertIn("Uso de /keys", result.user_message)

    def test_help_mentions_keys(self) -> None:
        result = self._handle("/help")
        self.assertIn("/keys", result.user_message)


if __name__ == "__main__":
    unittest.main()
