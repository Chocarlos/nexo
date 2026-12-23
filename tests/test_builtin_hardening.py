from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

from nexo.commands.base import CommandContext
from nexo.commands.builtin import BuiltinCommandPlugin
from nexo.credentials import ConnectionTestResult, CredentialStore

SECRET = "sk-hardening1234567890abcdefXYZ"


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


def _registry_with_cloud_profile(name: str = "NEXO_TEST_KEY", base_url: str = "https://api.example.com/v1"):
    profile = MagicMock()
    profile.alias = "cloud_fallback"
    profile.provider = "openai_compatible"
    profile.api_key_env = name
    profile.base_url = base_url
    registry = MagicMock()
    registry.iter_profiles.return_value = [profile]
    return registry


class _UnrecoverablePreviousStore(CredentialStore):
    """Store where one seeded entry exists (has() == True) but is unrecoverable.

    Reproduces the real-world state where a credential was written under a
    backend that is no longer available (e.g. keyring removed), so the JSON
    file still lists the name but CredentialStore.get() returns '' for it.
    The simulated unrecoverable state only applies BEFORE the user re-sets the
    credential; once a fresh value is stored, get() behaves normally so the
    connection test can read the new key.
    """

    def __init__(self, file_path: Path, *, unrecoverable_name: str) -> None:
        super().__init__(file_path)
        self._unrecoverable_name = unrecoverable_name
        self._reset_done = False

    def set(self, name, value):  # type: ignore[override]
        info = super().set(name, value)
        if str(name or "").strip() == self._unrecoverable_name:
            # A new (recoverable) value replaced the broken entry.
            self._reset_done = True
        return info

    def get(self, name):  # type: ignore[override]
        if str(name or "").strip() == self._unrecoverable_name and not self._reset_done:
            return ""
        return super().get(name)


class _UnrecoverablePreviousCase(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.store = _UnrecoverablePreviousStore(
            Path(self._tmp.name) / "credentials.json",
            unrecoverable_name="NEXO_TEST_KEY",
        )
        # Seed the entry so has() is True even though get() is unrecoverable.
        self.store.set("NEXO_TEST_KEY", SECRET + "old")
        # The seed itself does not count as the user's re-set; the entry must
        # still read as unrecoverable until the command stores a fresh value.
        self.store._reset_done = False
        patcher = patch("nexo.credentials.default_credential_store", return_value=self.store)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.plugin = BuiltinCommandPlugin()

    def test_set_unrecoverable_previous_rejected_does_not_crash_and_deletes(self) -> None:
        """Regression: editing an existing-but-unrecoverable credential with a
        value the endpoint rejects must not raise and must NOT leave the
        rejected credential persisted (delete fallback, not a crash)."""
        self.assertTrue(self.store.has("NEXO_TEST_KEY"))
        self.assertEqual(self.store.get("NEXO_TEST_KEY"), "")  # unrecoverable

        ctx = _make_context(model_registry=_registry_with_cloud_profile(name="NEXO_TEST_KEY"))
        rejected = ConnectionTestResult(
            False,
            "https://api.example.com/v1",
            "credencial rechazada (HTTP 401)",
            10,
            error_code="auth_rejected",
        )
        with patch("nexo.credentials.test_connection", return_value=rejected):
            # Must not raise ValueError("credencial vacia").
            result = self.plugin.handle(f"/keys set NEXO_TEST_KEY {SECRET}", ctx)

        self.assertTrue(result.handled)
        # The auth-rejected credential must not remain in the store.
        self.assertFalse(self.store.has("NEXO_TEST_KEY"))
        # Unrecoverable previous => treated as no prior value => "se elimino del store".
        self.assertIn("se elimino del store", result.user_message)
        # The new secret must never leak into user-facing text.
        self.assertNotIn(SECRET, result.user_message or "")


class _RollbackBackendErrorCase(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.store = CredentialStore(Path(self._tmp.name) / "credentials.json")
        self.store.set("NEXO_TEST_KEY", SECRET + "prev")
        patcher = patch("nexo.credentials.default_credential_store", return_value=self.store)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.plugin = BuiltinCommandPlugin()

    def test_rollback_set_failure_degrades_to_delete(self) -> None:
        """Regression: if restoring the previous value during rollback fails
        with a backend error, degrade to deleting the rejected credential
        instead of crashing the turn."""
        from nexo import credentials as creds

        ctx = _make_context(model_registry=_registry_with_cloud_profile(name="NEXO_TEST_KEY"))
        rejected = ConnectionTestResult(
            False,
            "https://api.example.com/v1",
            "credencial rechazada (HTTP 401)",
            10,
            error_code="auth_rejected",
        )

        real_set = self.store.set
        real_delete = self.store.delete

        def flaky_set(name, value):
            # The restore of the previous value (during rollback) blows up.
            if value == SECRET + "prev":
                raise creds.CredentialBackendError("keyring no disponible para restaurar")
            return real_set(name, value)

        with (
            patch.object(self.store, "set", side_effect=flaky_set),
            patch.object(self.store, "delete", side_effect=real_delete),
            patch("nexo.credentials.test_connection", return_value=rejected),
        ):
            result = self.plugin.handle(f"/keys set NEXO_TEST_KEY {SECRET}", ctx)

        self.assertTrue(result.handled)
        # Restore failed -> the bad credential must have been deleted.
        self.assertFalse(self.store.has("NEXO_TEST_KEY"))
        self.assertNotIn(SECRET, result.user_message or "")


if __name__ == "__main__":
    unittest.main()
