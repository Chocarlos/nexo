from __future__ import annotations

import json
import os
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

from nexo import credentials as creds
from nexo.credentials import (
    ConnectionTestResult,
    CredentialStore,
    credential_source,
    mask_secret,
    resolve_api_key,
    scrub_secret_arguments,
    test_connection,
    validate_credential_name,
    validate_credential_value,
)

SECRET = "sk-unittest1234567890abcdefXYZ"


class _StoreTestCase(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.store = CredentialStore(Path(self._tmp.name) / "credentials.json")


class TestBackendSelection(_StoreTestCase):
    def test_reading_empty_store_does_not_probe_the_host_keyring(self) -> None:
        with patch.object(creds, "_select_backend") as select_backend:
            store = CredentialStore(self.store.file_path)
            self.assertEqual(store.get("OPENAI_API_KEY"), "")
            self.assertEqual(store.describe(), ())
            select_backend.assert_not_called()


class TestMaskSecret(unittest.TestCase):
    def test_empty(self) -> None:
        self.assertEqual(mask_secret(""), "(vacia)")

    def test_short_values_fully_masked(self) -> None:
        self.assertEqual(mask_secret("abc12345678"), "****")

    def test_long_values_show_edges_only(self) -> None:
        masked = mask_secret(SECRET)
        self.assertIn("sk", masked)
        self.assertIn(SECRET[-4:], masked)
        self.assertNotIn(SECRET[4:-4], masked)

    def test_never_reveals_middle(self) -> None:
        masked = mask_secret(SECRET)
        self.assertNotIn(SECRET, masked)


class TestValidation(unittest.TestCase):
    def test_valid_name(self) -> None:
        self.assertEqual(validate_credential_name("OPENAI_API_KEY"), "")

    def test_invalid_names(self) -> None:
        for bad in ("", "lowercase", "1STARTS_WITH_DIGIT", "HAS SPACE", "AB"):
            self.assertNotEqual(validate_credential_name(bad), "", bad)

    def test_valid_value(self) -> None:
        self.assertEqual(validate_credential_value(SECRET), "")

    def test_invalid_values_never_echo_value(self) -> None:
        for bad in ("", "short", "has space inside", "tab\there", "x" * 600, " padded ", "validLen\x7f"):
            reason = validate_credential_value(bad)
            self.assertNotEqual(reason, "", repr(bad))
            if bad.strip():
                self.assertNotIn(bad, reason)


class TestDefaultCredentialPath(unittest.TestCase):
    def test_appdata_path_used_when_no_explicit_override(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            with patch.dict(os.environ, {"NEXO_CREDENTIALS_FILE": "", "APPDATA": tmp}):
                expected = (Path(tmp) / "Nexo" / "credentials.json").resolve()
                self.assertEqual(creds.default_credentials_path(), expected)


class TestScrub(unittest.TestCase):
    def test_scrubs_keys_set(self) -> None:
        scrubbed = scrub_secret_arguments(f"/keys set OPENAI_API_KEY {SECRET}")
        self.assertNotIn(SECRET, scrubbed)
        self.assertIn("[REDACTED]", scrubbed)
        self.assertIn("OPENAI_API_KEY", scrubbed)

    def test_scrubs_variants(self) -> None:
        for action in ("set", "add", "edit", "update", "SET"):
            scrubbed = scrub_secret_arguments(f"/keys {action} MY_KEY {SECRET}")
            self.assertNotIn(SECRET, scrubbed, action)

    def test_scrubs_embedded_keys_command(self) -> None:
        scrubbed = scrub_secret_arguments(f"por favor ejecuta /keys set OPENAI_API_KEY {SECRET} y sigue")

        self.assertNotIn(SECRET, scrubbed)
        self.assertIn("/keys set OPENAI_API_KEY [REDACTED]", scrubbed)
        self.assertTrue(scrubbed.endswith(" y sigue"))

    def test_leaves_other_input_untouched(self) -> None:
        for text in ("/keys list", "/keys delete MY_KEY", "hola que tal", "/status"):
            self.assertEqual(scrub_secret_arguments(text), text)


class TestCredentialStore(_StoreTestCase):
    def test_roundtrip(self) -> None:
        info = self.store.set("OPENAI_API_KEY", SECRET)
        self.assertEqual(self.store.get("OPENAI_API_KEY"), SECRET)
        self.assertEqual(info.length, len(SECRET))
        self.assertNotIn(SECRET, info.hint)

    def test_secret_not_in_file_plaintext(self) -> None:
        self.store.set("OPENAI_API_KEY", SECRET)
        raw = self.store.file_path.read_text(encoding="utf-8")
        self.assertNotIn(SECRET, raw)

    def test_describe_contains_no_secret(self) -> None:
        self.store.set("OPENAI_API_KEY", SECRET)
        rendered = json.dumps([info.to_dict() for info in self.store.describe()])
        self.assertNotIn(SECRET, rendered)

    def test_edit_preserves_created_at(self) -> None:
        first = self.store.set("OPENAI_API_KEY", SECRET)
        second = self.store.set("OPENAI_API_KEY", SECRET + "v2")
        self.assertEqual(first.created_at, second.created_at)
        self.assertEqual(self.store.get("OPENAI_API_KEY"), SECRET + "v2")

    def test_delete(self) -> None:
        self.store.set("OPENAI_API_KEY", SECRET)
        self.assertTrue(self.store.delete("OPENAI_API_KEY"))
        self.assertFalse(self.store.delete("OPENAI_API_KEY"))
        self.assertEqual(self.store.get("OPENAI_API_KEY"), "")

    def test_invalid_name_rejected(self) -> None:
        with self.assertRaises(ValueError):
            self.store.set("bad name", SECRET)

    def test_invalid_value_rejected_and_nothing_stored(self) -> None:
        with self.assertRaises(ValueError):
            self.store.set("OPENAI_API_KEY", "with space")
        self.assertFalse(self.store.has("OPENAI_API_KEY"))

    def test_corrupt_file_degrades_to_empty(self) -> None:
        self.store.file_path.parent.mkdir(parents=True, exist_ok=True)
        self.store.file_path.write_text("{not json", encoding="utf-8")
        self.assertEqual(self.store.list_names(), ())

    def test_invalid_store_shape_degrades_to_empty_on_read(self) -> None:
        self.store.file_path.parent.mkdir(parents=True, exist_ok=True)
        self.store.file_path.write_text('{"credentials": []}', encoding="utf-8")
        self.assertEqual(self.store.list_names(), ())

    def test_invalid_store_shape_blocks_mutation(self) -> None:
        self.store.file_path.parent.mkdir(parents=True, exist_ok=True)
        self.store.file_path.write_text('{"credentials": []}', encoding="utf-8")
        with self.assertRaises(creds.CredentialStoreCorruptError):
            self.store.set("OPENAI_API_KEY", SECRET)

    def test_get_empty_for_missing_payload_unknown_storage_and_backend_error(self) -> None:
        self.store.file_path.parent.mkdir(parents=True, exist_ok=True)
        self.store.file_path.write_text(
            json.dumps(
                {
                    "credentials": {
                        "EMPTY_PAYLOAD": {"storage": "file", "payload": ""},
                        "UNKNOWN_STORAGE": {"storage": "missing", "payload": "payload"},
                        "BROKEN_BACKEND": {"storage": "broken", "payload": "payload"},
                    }
                }
            ),
            encoding="utf-8",
        )

        class _BrokenBackend:
            @staticmethod
            def available() -> bool:
                return True

            def unprotect(self, credential_name: str, payload: str) -> str:
                del credential_name, payload
                raise creds.CredentialBackendError("backend roto")

        original = dict(creds._BACKENDS)
        try:
            creds._BACKENDS["broken"] = _BrokenBackend
            self.assertEqual(self.store.get("EMPTY_PAYLOAD"), "")
            self.assertEqual(self.store.get("UNKNOWN_STORAGE"), "")
            self.assertEqual(self.store.get("BROKEN_BACKEND"), "")
        finally:
            creds._BACKENDS.clear()
            creds._BACKENDS.update(original)

    def test_discard_external_handles_unknown_unavailable_and_backend_errors(self) -> None:
        calls: list[str] = []

        class _UnavailableBackend:
            @staticmethod
            def available() -> bool:
                return False

            def discard(self, credential_name: str) -> None:
                calls.append(credential_name)

        class _RaisingBackend:
            @staticmethod
            def available() -> bool:
                return True

            def discard(self, credential_name: str) -> None:
                del credential_name
                raise RuntimeError("cleanup failed")

        original = dict(creds._BACKENDS)
        try:
            creds._BACKENDS["unavailable"] = _UnavailableBackend
            creds._BACKENDS["raising"] = _RaisingBackend
            CredentialStore._discard_external("unknown", "OPENAI_API_KEY")
            CredentialStore._discard_external("unavailable", "OPENAI_API_KEY")
            self.assertEqual(calls, [])
            # ProjectMem #0012: un fallo real del backend ya no se traga en silencio.
            with self.assertRaisesRegex(RuntimeError, "cleanup failed"):
                CredentialStore._discard_external("raising", "OPENAI_API_KEY")
        finally:
            creds._BACKENDS.clear()
            creds._BACKENDS.update(original)

    def test_describe_one_missing_raises_key_error(self) -> None:
        with self.assertRaises(KeyError):
            self.store.describe_one("OPENAI_API_KEY")

    def test_preserve_corrupt_store_noops_when_backup_exists_or_copy_fails(self) -> None:
        self.store.file_path.parent.mkdir(parents=True, exist_ok=True)
        self.store.file_path.write_text("corrupto", encoding="utf-8")
        backup = self.store.file_path.with_suffix(".json.corrupt")
        backup.write_text("previo", encoding="utf-8")
        self.store._preserve_corrupt_store()
        self.assertEqual(backup.read_text(encoding="utf-8"), "previo")

        backup.unlink()
        with patch("nexo.credentials.shutil.copy2", side_effect=OSError):
            self.store._preserve_corrupt_store()
        self.assertFalse(backup.exists())

    def test_save_uses_shared_atomic_write_on_windows(self) -> None:
        entry = {"OPENAI_API_KEY": {"storage": "file", "payload": "payload"}}
        with (
            patch.object(creds.sys, "platform", "win32"),
            patch("nexo.credentials.atomic_write_text") as fake_write,
            patch.object(CredentialStore, "_restrict_permissions") as fake_restrict,
        ):
            self.store._save(entry)
        fake_write.assert_called_once()
        fake_restrict.assert_called_once()

    def test_restrict_permissions_windows_and_chmod_error_are_safe(self) -> None:
        with patch.object(creds.sys, "platform", "win32"):
            self.store._restrict_permissions()
        with patch.object(creds.sys, "platform", "linux"), patch("nexo.credentials.os.chmod", side_effect=OSError):
            self.store._restrict_permissions()


def _fake_keyring_module(keychain: dict[tuple[str, str], str]) -> types.ModuleType:
    """Modulo keyring falso que guarda secretos en un dict en memoria."""
    module = types.ModuleType("keyring")

    class _InMemoryBackend:
        pass

    def set_password(service: str, name: str, value: str) -> None:
        keychain[(service, name)] = value

    def get_password(service: str, name: str) -> str | None:
        return keychain.get((service, name))

    class PasswordDeleteError(Exception):
        """Imita keyring.errors.PasswordDeleteError (secreto inexistente)."""

    errors = types.ModuleType("keyring.errors")
    errors.PasswordDeleteError = PasswordDeleteError  # type: ignore[attr-defined]

    def delete_password(service: str, name: str) -> None:
        if (service, name) not in keychain:
            raise PasswordDeleteError("password not found")
        del keychain[(service, name)]

    module.errors = errors  # type: ignore[attr-defined]
    module.set_password = set_password  # type: ignore[attr-defined]
    module.get_password = get_password  # type: ignore[attr-defined]
    module.delete_password = delete_password  # type: ignore[attr-defined]
    module.get_keyring = lambda: _InMemoryBackend()  # type: ignore[attr-defined]
    return module


class TestKeyringBackend(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.keychain: dict[tuple[str, str], str] = {}
        self._fake = _fake_keyring_module(self.keychain)

    def _store(self) -> CredentialStore:
        return CredentialStore(Path(self._tmp.name) / "credentials.json")

    def _with_keyring(self):
        return patch.dict(sys.modules, {"keyring": self._fake})

    def _without_dpapi(self):
        return patch.object(creds._DpapiBackend, "available", return_value=False)

    def test_selected_when_dpapi_unavailable(self) -> None:
        with self._with_keyring(), self._without_dpapi():
            store = self._store()
            self.assertEqual(store.backend_name, "keyring")
            self.assertTrue(store.backend_is_secure)

    def test_roundtrip_keeps_secret_out_of_file(self) -> None:
        with self._with_keyring(), self._without_dpapi():
            store = self._store()
            store.set("OPENAI_API_KEY", SECRET)
            self.assertEqual(store.get("OPENAI_API_KEY"), SECRET)
            raw = store.file_path.read_text(encoding="utf-8")
            self.assertNotIn(SECRET, raw)
            self.assertEqual(self.keychain[("nexo-agent", "OPENAI_API_KEY")], SECRET)

    def test_delete_removes_from_keychain(self) -> None:
        with self._with_keyring(), self._without_dpapi():
            store = self._store()
            store.set("OPENAI_API_KEY", SECRET)
            self.assertTrue(store.delete("OPENAI_API_KEY"))
            self.assertEqual(self.keychain, {})
            self.assertEqual(store.get("OPENAI_API_KEY"), "")

    def test_env_opt_out_falls_back_to_file(self) -> None:
        with (
            self._with_keyring(),
            self._without_dpapi(),
            patch.dict(os.environ, {"NEXO_DISABLE_KEYRING": "1"}),
        ):
            self.assertEqual(self._store().backend_name, "file")

    def test_missing_keyring_falls_back_to_file(self) -> None:
        with patch.dict(sys.modules, {"keyring": None}), self._without_dpapi():
            store = self._store()
            self.assertEqual(store.backend_name, "file")
            self.assertFalse(store.backend_is_secure)

    def test_fail_backend_falls_back_to_file(self) -> None:
        class _FailBackend:
            pass

        _FailBackend.__module__ = "keyring.backends.fail"
        broken = _fake_keyring_module({})
        broken.get_keyring = lambda: _FailBackend()  # type: ignore[attr-defined]
        with patch.dict(sys.modules, {"keyring": broken}), self._without_dpapi():
            self.assertEqual(self._store().backend_name, "file")

    def test_keyring_get_backend_exception_falls_back_to_file(self) -> None:
        broken = _fake_keyring_module({})
        broken.get_keyring = MagicMock(side_effect=RuntimeError("sin daemon"))  # type: ignore[attr-defined]
        with patch.dict(sys.modules, {"keyring": broken}), self._without_dpapi():
            self.assertEqual(self._store().backend_name, "file")

    def test_keyring_protect_error_is_redacted_backend_error(self) -> None:
        broken = _fake_keyring_module({})
        broken.set_password = MagicMock(side_effect=RuntimeError(f"no guardar {SECRET}"))  # type: ignore[attr-defined]
        with patch.dict(sys.modules, {"keyring": broken}):
            with self.assertRaises(creds.CredentialBackendError) as ctx:
                creds._KeyringBackend().protect("OPENAI_API_KEY", SECRET)
        self.assertNotIn(SECRET, str(ctx.exception))

    def test_keyring_unprotect_error_and_missing_value_are_backend_errors(self) -> None:
        broken = _fake_keyring_module({})
        broken.get_password = MagicMock(side_effect=RuntimeError("sin acceso"))  # type: ignore[attr-defined]
        with patch.dict(sys.modules, {"keyring": broken}):
            with self.assertRaises(creds.CredentialBackendError):
                creds._KeyringBackend().unprotect("OPENAI_API_KEY", "keyring")

        empty = _fake_keyring_module({})
        with patch.dict(sys.modules, {"keyring": empty}):
            with self.assertRaises(creds.CredentialBackendError):
                creds._KeyringBackend().unprotect("OPENAI_API_KEY", "keyring")

    def test_keyring_discard_reports_backend_errors(self) -> None:
        # ProjectMem #0012: un fallo real del keyring ya no se traga en silencio.
        broken = _fake_keyring_module({})
        broken.delete_password = MagicMock(side_effect=RuntimeError("sin acceso"))  # type: ignore[attr-defined]
        with patch.dict(sys.modules, {"keyring": broken}):
            with self.assertRaises(creds.CredentialBackendError):
                creds._KeyringBackend().discard("OPENAI_API_KEY")

    def test_keyring_discard_treats_missing_secret_as_deleted(self) -> None:
        empty = _fake_keyring_module({})
        with patch.dict(sys.modules, {"keyring": empty}):
            creds._KeyringBackend().discard("OPENAI_API_KEY")  # PasswordDeleteError: nada que borrar

    def test_keyring_discard_without_keyring_module_is_backend_error(self) -> None:
        with patch.dict(sys.modules, {"keyring": None}):
            with self.assertRaises(creds.CredentialBackendError):
                creds._KeyringBackend().discard("OPENAI_API_KEY")

    def test_delete_keeps_entry_when_keyring_delete_fails(self) -> None:
        with self._with_keyring(), self._without_dpapi():
            store = self._store()
            store.set("OPENAI_API_KEY", SECRET)
            self._fake.delete_password = MagicMock(side_effect=RuntimeError("sin acceso"))  # type: ignore[attr-defined]
            with self.assertRaises(creds.CredentialBackendError):
                store.delete("OPENAI_API_KEY")
            self.assertTrue(self._store().has("OPENAI_API_KEY"))
            self.assertEqual(self.keychain[(creds._KEYRING_SERVICE, "OPENAI_API_KEY")], SECRET)

    def test_delete_refuses_when_keyring_entry_but_keyring_unavailable(self) -> None:
        with self._with_keyring(), self._without_dpapi():
            store = self._store()
            store.set("OPENAI_API_KEY", SECRET)
        with patch.dict(sys.modules, {"keyring": None}), self._without_dpapi():
            with self.assertRaises(creds.CredentialBackendError):
                self._store().delete("OPENAI_API_KEY")
            self.assertTrue(self._store().has("OPENAI_API_KEY"))

    def test_entry_unreadable_when_keyring_removed(self) -> None:
        with self._with_keyring(), self._without_dpapi():
            store = self._store()
            store.set("OPENAI_API_KEY", SECRET)
        with patch.dict(sys.modules, {"keyring": None}), self._without_dpapi():
            self.assertEqual(self._store().get("OPENAI_API_KEY"), "")

    def test_set_migrates_file_entry_to_keychain(self) -> None:
        with patch.dict(sys.modules, {"keyring": None}), self._without_dpapi():
            store = self._store()
            store.set("OPENAI_API_KEY", SECRET)
            self.assertEqual(store.backend_name, "file")
        with self._with_keyring(), self._without_dpapi():
            store = self._store()
            store.set("OPENAI_API_KEY", SECRET + "v2")
            self.assertEqual(store.get("OPENAI_API_KEY"), SECRET + "v2")
            self.assertEqual(self.keychain[("nexo-agent", "OPENAI_API_KEY")], SECRET + "v2")
            raw = store.file_path.read_text(encoding="utf-8")
            self.assertNotIn(SECRET, raw)


class TestResolveApiKey(_StoreTestCase):
    def test_env_takes_precedence(self) -> None:
        self.store.set("NEXO_TEST_KEY", SECRET)
        with patch.dict(os.environ, {"NEXO_TEST_KEY": "env-value-1234"}):
            self.assertEqual(resolve_api_key("NEXO_TEST_KEY", store=self.store), "env-value-1234")
            self.assertEqual(credential_source("NEXO_TEST_KEY", store=self.store), "env")

    def test_store_fallback(self) -> None:
        self.store.set("NEXO_TEST_KEY", SECRET)
        with patch.dict(os.environ, {}, clear=False):
            os.environ.pop("NEXO_TEST_KEY", None)
            self.assertEqual(resolve_api_key("NEXO_TEST_KEY", store=self.store), SECRET)
            self.assertEqual(credential_source("NEXO_TEST_KEY", store=self.store), "store")

    def test_missing_everywhere(self) -> None:
        os.environ.pop("NEXO_TEST_KEY", None)
        self.assertEqual(resolve_api_key("NEXO_TEST_KEY", store=self.store), "")
        self.assertEqual(credential_source("NEXO_TEST_KEY", store=self.store), "")

    def test_blank_name_and_store_errors_degrade_to_empty(self) -> None:
        class _BrokenStore:
            def get(self, name: str) -> str:
                del name
                raise RuntimeError("store roto")

        self.assertEqual(resolve_api_key("", store=self.store), "")
        self.assertEqual(credential_source("", store=self.store), "")
        self.assertEqual(resolve_api_key("NEXO_TEST_KEY", store=_BrokenStore()), "")

    def test_default_store_honors_env_override_path(self) -> None:
        target = Path(self._tmp.name) / "alt" / "credentials.json"
        with patch.dict(os.environ, {"NEXO_CREDENTIALS_FILE": str(target)}):
            store = creds.default_credential_store()
            self.assertEqual(store.file_path, target.resolve())


class TestConnectionTest(unittest.TestCase):
    def _response(self, status_code: int) -> MagicMock:
        response = MagicMock()
        response.status_code = status_code
        return response

    def test_accepted(self) -> None:
        with patch("requests.get", return_value=self._response(200)) as fake_get:
            result = test_connection(base_url="https://api.example.com/v1", api_key=SECRET)
        self.assertTrue(result.ok)
        sent_headers = fake_get.call_args.kwargs["headers"]
        self.assertIn(SECRET, sent_headers["Authorization"])
        self.assertNotIn(SECRET, result.render())

    def test_rejected(self) -> None:
        with patch("requests.get", return_value=self._response(401)):
            result = test_connection(base_url="https://api.example.com/v1", api_key=SECRET)
        self.assertFalse(result.ok)
        self.assertIn("rechazada", result.detail)
        self.assertEqual(result.error_code, "auth_rejected")
        self.assertNotIn(SECRET, result.render())

    def test_network_error(self) -> None:
        import requests

        with patch("requests.get", side_effect=requests.ConnectionError("boom")):
            result = test_connection(base_url="https://api.example.com/v1", api_key=SECRET)
        self.assertFalse(result.ok)
        self.assertIn("red", result.detail)
        self.assertEqual(result.error_code, "network_error")
        self.assertNotIn(SECRET, result.render())

    def test_http_error_after_all_candidate_endpoints(self) -> None:
        with patch("requests.get", return_value=self._response(500)) as fake_get:
            result = test_connection(base_url="https://api.example.com", api_key=SECRET)
        self.assertFalse(result.ok)
        self.assertEqual(result.error_code, "http_error")
        self.assertEqual(fake_get.call_count, 2)
        self.assertNotIn(SECRET, result.render())

    def test_missing_inputs(self) -> None:
        missing_url = test_connection(base_url="", api_key=SECRET)
        missing_key = test_connection(base_url="https://x/v1", api_key="")
        self.assertFalse(missing_url.ok)
        self.assertEqual(missing_url.error_code, "missing_base_url")
        self.assertFalse(missing_key.ok)
        self.assertEqual(missing_key.error_code, "missing_api_key")

    def test_result_render_shape(self) -> None:
        result = ConnectionTestResult(True, "https://x/v1", "credencial aceptada", 12)
        self.assertIn("[OK]", result.render())

    def test_privacy_strict_and_ssrf_targets_blocked(self) -> None:
        with patch.dict("os.environ", {"NEXO_MODEL_PRIVACY_MODE": "privacy_strict"}):
            with patch("requests.get") as fake_get:
                strict_res = test_connection(base_url="https://api.example.com/v1", api_key=SECRET)
            self.assertFalse(strict_res.ok)
            self.assertEqual(strict_res.error_code, "privacy_strict")
            fake_get.assert_not_called()

        for bad_url in (
            "http://api.example.com/v1",
            "https://169.254.169.254/latest",
            "https://224.0.0.1/v1",
            "https://100.64.0.1/v1",
        ):
            with self.subTest(bad_url=bad_url):
                with patch("requests.get") as fake_get:
                    bad_res = test_connection(base_url=bad_url, api_key=SECRET)
                self.assertFalse(bad_res.ok)
                self.assertEqual(bad_res.error_code, "invalid_base_url")
                fake_get.assert_not_called()

    def test_loopback_target_disables_env_proxies(self) -> None:
        with patch("requests.get", return_value=self._response(200)) as fake_get:
            res = test_connection(base_url="http://127.0.0.1:11434/v1", api_key=SECRET)
        self.assertTrue(res.ok)
        self.assertEqual(fake_get.call_args.kwargs.get("proxies"), {"no_proxy": "*"})


class TestActivityLoggerRedaction(unittest.TestCase):
    def test_secret_patterns_redacted_on_write(self) -> None:
        from nexo.activity import ActivityLogger

        with tempfile.TemporaryDirectory() as tmp:
            log_file = Path(tmp) / "activity.log"
            logger = ActivityLogger(log_file=log_file)
            logger.info(f"api_key={SECRET}")
            content = log_file.read_text(encoding="utf-8")
            self.assertNotIn(SECRET, content)
            self.assertIn("[REDACTED]", content)


class TestPrivacyStrictKeyringIsolation(unittest.TestCase):
    def test_privacy_strict_local_mission_and_profile_checks_never_probe_keyring_ipc(self) -> None:
        from nexo.models import ModelProfile

        probe_calls: list[str] = []

        class _SentinelKeyring:
            @staticmethod
            def get_keyring():
                probe_calls.append("dbus_get_keyring")
                raise AssertionError("Secret Service / D-Bus probed under privacy_strict")

            @staticmethod
            def get_password(service: str, name: str):
                probe_calls.append(f"dbus_get_password:{service}:{name}")
                raise AssertionError("keyring.get_password probed under privacy_strict")

            @staticmethod
            def set_password(*_args, **_kwargs):
                probe_calls.append("dbus_set_password")
                raise AssertionError("keyring.set_password probed under privacy_strict")

            @staticmethod
            def delete_password(*_args, **_kwargs):
                probe_calls.append("dbus_delete_password")
                raise AssertionError("keyring.delete_password probed under privacy_strict")

        with tempfile.TemporaryDirectory() as tmp:
            cred_path = Path(tmp) / "credentials.json"
            cred_path.write_text(
                '{"version": 1, "credentials": {"OPENAI_API_KEY": {"storage": "keyring", "payload": "keyring", "hint": "sk...abcd", "length": 20}}}',
                encoding="utf-8",
            )
            with (
                patch.dict(sys.modules, {"keyring": _SentinelKeyring}),
                patch.object(creds._DpapiBackend, "available", return_value=False),
                patch.dict(
                    os.environ, {"NEXO_MODEL_PRIVACY_MODE": "privacy_strict", "NEXO_CREDENTIALS_FILE": str(cred_path)}
                ),
            ):
                store = CredentialStore(cred_path)
                self.assertEqual(creds.resolve_api_key("OPENAI_API_KEY", store=store), "")
                self.assertEqual(creds.credential_source("OPENAI_API_KEY", store=store), "")
                self.assertEqual(store.backend_name, "file")
                profile = ModelProfile(
                    alias="cloud_fallback",
                    provider="openai",
                    model="gpt-5.4-mini",
                    base_url="https://api.openai.com/v1",
                    api_key_env="OPENAI_API_KEY",
                )
                self.assertFalse(profile.runtime_ready())
                self.assertIn("privacy_strict", profile.runtime_blocker())
        self.assertEqual(probe_calls, [])


if __name__ == "__main__":
    unittest.main()
