"""NX-13 / GAP-NEXO-018: el fallback de credenciales en archivo (base64
reversible) exige opt-in explicito via NEXO_ALLOW_FILE_CREDENTIALS para
ESCRIBIR; la lectura de entradas ya escritas sigue funcionando sin el flag.
"""

import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from nexo.credentials import (
    NEXO_ALLOW_FILE_CREDENTIALS_ENV,
    CredentialStore,
    _FileBackend,
)

VALUE = "sk-test-1234567890abcdef"


def _file_store(tmp: str) -> CredentialStore:
    store = CredentialStore(file_path=Path(tmp) / "credentials.json")
    # Simula un host POSIX sin DPAPI/keyring: backend activo = archivo.
    store._backend = _FileBackend()
    return store


class FileFallbackOptInTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)

    def test_set_fails_closed_without_opt_in(self) -> None:
        store = _file_store(self._tmp.name)
        with patch.dict(os.environ, {}, clear=False):
            os.environ.pop(NEXO_ALLOW_FILE_CREDENTIALS_ENV, None)
            with self.assertRaises(ValueError) as ctx:
                store.set("OPENAI_API_KEY", VALUE)
        self.assertIn(NEXO_ALLOW_FILE_CREDENTIALS_ENV, str(ctx.exception))
        self.assertNotIn(VALUE, str(ctx.exception))
        self.assertFalse(store.has("OPENAI_API_KEY"))

    def test_no_reversible_secret_persisted_without_opt_in(self) -> None:
        # El fail-closed no debe escribir NADA reversible a disco: ni el fichero
        # completo, ni un base64 que decodifique al secreto.
        import base64

        store = _file_store(self._tmp.name)
        with patch.dict(os.environ, {}, clear=False):
            os.environ.pop(NEXO_ALLOW_FILE_CREDENTIALS_ENV, None)
            with self.assertRaises(ValueError):
                store.set("OPENAI_API_KEY", VALUE)
        # El fichero no se creo por el intento fallido.
        self.assertFalse(store.file_path.exists())
        # Y si existiera cualquier contenido, no contendria el secreto reversible.
        if store.file_path.exists():
            raw = store.file_path.read_bytes()
            self.assertNotIn(VALUE.encode(), raw)
            self.assertNotIn(base64.b64encode(VALUE.encode()), raw)

    def test_dir_is_owner_only_on_posix(self) -> None:
        # NX-13: el directorio de credenciales queda owner-only (0o700) en POSIX.
        import stat

        store = _file_store(self._tmp.name)
        with patch.dict(os.environ, {NEXO_ALLOW_FILE_CREDENTIALS_ENV: "1"}):
            store.set("OPENAI_API_KEY", VALUE)
        if os.name == "posix":
            self.assertEqual(stat.S_IMODE(store.file_path.parent.stat().st_mode), 0o700)
            self.assertEqual(stat.S_IMODE(store.file_path.stat().st_mode), 0o600)

    def test_set_works_with_explicit_opt_in(self) -> None:
        store = _file_store(self._tmp.name)
        with patch.dict(os.environ, {NEXO_ALLOW_FILE_CREDENTIALS_ENV: "1"}):
            info = store.set("OPENAI_API_KEY", VALUE)
        self.assertEqual(info.storage, "file")
        self.assertNotIn(VALUE, str(info.to_dict()))

    def test_existing_entries_remain_readable_without_opt_in(self) -> None:
        store = _file_store(self._tmp.name)
        with patch.dict(os.environ, {NEXO_ALLOW_FILE_CREDENTIALS_ENV: "1"}):
            store.set("OPENAI_API_KEY", VALUE)
        with patch.dict(os.environ, {}, clear=False):
            os.environ.pop(NEXO_ALLOW_FILE_CREDENTIALS_ENV, None)
            fresh = _file_store(self._tmp.name)
            self.assertEqual(fresh.get("OPENAI_API_KEY"), VALUE)

    def test_secure_backend_is_not_gated(self) -> None:
        store = CredentialStore(file_path=Path(self._tmp.name) / "credentials.json")
        if store.backend_name == "file":
            self.skipTest("host sin backend seguro; el gate aplica (cubierto arriba)")
        with patch.dict(os.environ, {}, clear=False):
            os.environ.pop(NEXO_ALLOW_FILE_CREDENTIALS_ENV, None)
            info = store.set("OPENAI_API_KEY", VALUE)
        self.assertNotEqual(info.storage, "file")


if __name__ == "__main__":
    unittest.main()
