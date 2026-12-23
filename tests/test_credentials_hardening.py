"""Regression tests for hardening fixes in chatbot/credentials.py.

Covers two confirmed findings:

1. ``scrub_secret_arguments`` must redact a credential command even when it is
   NOT at the very start of the input (the old ``^`` anchor let mid-string
   ``/keys set NAME <secret>`` leak the value verbatim into memory).

2. The POSIX file fallback (base64-decodable secrets) must be owner-only from
   creation, including the temporary file used during the atomic write, so no
   group/world-readable window exists on shared multi-user POSIX hosts.

Each test fails against the pre-fix code and passes with the fix.
"""

from __future__ import annotations

import os
import stat
import tempfile
import unittest
from pathlib import Path

from nexo.credentials import CredentialStore, scrub_secret_arguments

SECRET = "sk-hardening-1234567890abcdefZ"
# A plausible custom proxy token that does NOT match any known sk-/pattern, so
# only the structural scrub protects it.
PLAIN_TOKEN = "proxytoken1234567890ABCDEF"


class TestScrubNonLeading(unittest.TestCase):
    def test_redacts_when_command_not_at_start(self) -> None:
        text = f"por favor corre /keys set OPENAI_API_KEY {SECRET}"
        scrubbed = scrub_secret_arguments(text)
        self.assertNotIn(SECRET, scrubbed)
        self.assertIn("[REDACTED]", scrubbed)
        # The credential name and command structure stay readable.
        self.assertIn("OPENAI_API_KEY", scrubbed)
        self.assertIn("/keys set", scrubbed)

    def test_redacts_plain_token_mid_string(self) -> None:
        text = f"nota: /keys add MY_PROXY {PLAIN_TOKEN}"
        scrubbed = scrub_secret_arguments(text)
        self.assertNotIn(PLAIN_TOKEN, scrubbed)
        self.assertIn("[REDACTED]", scrubbed)

    def test_still_redacts_leading_command(self) -> None:
        # The original (anchored) behaviour must be preserved.
        scrubbed = scrub_secret_arguments(f"/keys set OPENAI_API_KEY {SECRET}")
        self.assertNotIn(SECRET, scrubbed)
        self.assertIn("[REDACTED]", scrubbed)
        self.assertIn("OPENAI_API_KEY", scrubbed)

    def test_does_not_overmask_trailing_words(self) -> None:
        # Only the secret token is masked; following words survive.
        text = f"/keys set OPENAI_API_KEY {SECRET} gracias amigo"
        scrubbed = scrub_secret_arguments(text)
        self.assertNotIn(SECRET, scrubbed)
        self.assertIn("gracias amigo", scrubbed)

    def test_leaves_non_credential_input_untouched(self) -> None:
        for text in ("/keys list", "/keys delete MY_KEY", "hola que tal", "/status"):
            self.assertEqual(scrub_secret_arguments(text), text)


class TestFileFallbackOwnerOnly(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.store = CredentialStore(Path(self._tmp.name) / "credentials.json")

    def test_owner_only_helper_roundtrips_content(self) -> None:
        target = Path(self._tmp.name) / "sub" / "secrets.json"
        CredentialStore._atomic_write_owner_only(target, "contenido-secreto")
        self.assertTrue(target.exists())
        self.assertEqual(target.read_text(encoding="utf-8"), "contenido-secreto")
        # No temporary sibling files are left behind.
        leftovers = [p for p in target.parent.iterdir() if p.name != target.name]
        self.assertEqual(leftovers, [])

    def test_owner_only_helper_overwrites(self) -> None:
        target = Path(self._tmp.name) / "secrets.json"
        CredentialStore._atomic_write_owner_only(target, "primero")
        CredentialStore._atomic_write_owner_only(target, "segundo")
        self.assertEqual(target.read_text(encoding="utf-8"), "segundo")

    def test_saved_credentials_file_is_protected(self) -> None:
        # Force the file fallback so the base64 secrets live in the JSON file.
        self.store._backend = _ForceFileBackend()
        self.store.set("OPENAI_API_KEY", SECRET)
        if os.name == "nt":
            info = self.store.describe_one("OPENAI_API_KEY")
            self.assertEqual(info.storage, "file")
            self.assertEqual(self.store.get("OPENAI_API_KEY"), SECRET)
            self.assertTrue(self.store.file_path.exists())
            return
        mode = stat.S_IMODE(os.stat(self.store.file_path).st_mode)
        # No group/other read or write bits.
        forbidden = stat.S_IRGRP | stat.S_IWGRP | stat.S_IXGRP | stat.S_IROTH | stat.S_IWOTH | stat.S_IXOTH
        self.assertEqual(mode & forbidden, 0, oct(mode))
        self.assertTrue(mode & stat.S_IRUSR)
        self.assertTrue(mode & stat.S_IWUSR)

    def test_no_world_readable_window_via_temp(self) -> None:
        # Any temporary file created during the write must itself be owner-only.
        target = Path(self._tmp.name) / "win.json"
        if os.name == "nt":
            CredentialStore._atomic_write_owner_only(target, "secreto")
            self.assertEqual(target.read_text(encoding="utf-8"), "secreto")
            leftovers = [path for path in target.parent.iterdir() if path.name != target.name]
            self.assertEqual(leftovers, [])
            return
        captured: list[int] = []
        real_open = os.open

        def spy_open(path, flags, *a, **kw):  # type: ignore[no-untyped-def]
            fd = real_open(path, flags, *a, **kw)
            if str(path).endswith(".tmp"):
                captured.append(stat.S_IMODE(os.fstat(fd).st_mode))
            return fd

        try:
            os.open = spy_open  # type: ignore[assignment]
            CredentialStore._atomic_write_owner_only(target, "secreto")
        finally:
            os.open = real_open  # type: ignore[assignment]
        self.assertTrue(captured, "expected a temporary file to be created")
        forbidden = stat.S_IRGRP | stat.S_IWGRP | stat.S_IROTH | stat.S_IWOTH
        for tmp_mode in captured:
            self.assertEqual(tmp_mode & forbidden, 0, oct(tmp_mode))


class TestCorruptCredentialStore(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.store = CredentialStore(Path(self._tmp.name) / "credentials.json")

    def test_set_refuses_to_overwrite_corrupt_store(self) -> None:
        self.store.file_path.write_text("{not json", encoding="utf-8")

        with self.assertRaises(ValueError):
            self.store.set("OPENAI_API_KEY", SECRET)

        self.assertEqual(self.store.file_path.read_text(encoding="utf-8"), "{not json")
        self.assertTrue(self.store.file_path.with_suffix(".json.corrupt").exists())

    def test_delete_refuses_to_overwrite_corrupt_store(self) -> None:
        self.store.file_path.write_text("{not json", encoding="utf-8")

        with self.assertRaises(ValueError):
            self.store.delete("OPENAI_API_KEY")

        self.assertEqual(self.store.file_path.read_text(encoding="utf-8"), "{not json")


class _ForceFileBackend:
    """Minimal backend that base64-stores secrets in the JSON file."""

    name = "file"

    @staticmethod
    def available() -> bool:
        return True

    def protect(self, credential_name: str, value: str) -> str:
        import base64

        del credential_name
        return base64.b64encode(value.encode("utf-8")).decode("ascii")

    def unprotect(self, credential_name: str, payload: str) -> str:
        import base64

        del credential_name
        return base64.b64decode(payload.encode("ascii")).decode("utf-8")

    def discard(self, credential_name: str) -> None:
        del credential_name


if __name__ == "__main__":
    unittest.main()
