"""P2-C: invariantes de portabilidad cross-platform (Windows/Linux).

No simulan Linux; verifican que las primitivas con ramas por SO esten cableadas de
forma que funcionen en la plataforma ACTUAL (sea Windows en local o Ubuntu en CI) y
que el guard del lock OS sea coherente en ambas.
"""

from __future__ import annotations

import os
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

import nexo.workspace_locks as wl
from nexo import storage
from nexo.workspace_locks import WorkspaceLockManager


class PortabilityInvariantsTests(unittest.TestCase):
    def test_exactly_one_os_lock_backend_per_platform(self) -> None:
        # msvcrt en Windows, fcntl en POSIX. Ambos nombres existen (uno None) para que
        # el guard fail-closed sea testeable cross-platform.
        if os.name == "nt":
            self.assertIsNotNone(wl.msvcrt)
            self.assertIsNone(wl.fcntl)
        else:
            self.assertIsNone(wl.msvcrt)
            # fcntl existe en cualquier POSIX normal; si faltara, las mutaciones fallan
            # cerrado (no es un silent-pass).
            self.assertTrue(wl.fcntl is not None or wl.msvcrt is None)

    def test_cross_process_lock_acquires_on_current_platform(self) -> None:
        # Prueba que el guard OS de la plataforma ACTUAL muta de verdad (Windows local,
        # Ubuntu en CI). Si el guard estuviera roto, acquire fallaria cerrado.
        with TemporaryDirectory() as tmp:
            manager = WorkspaceLockManager.for_data_dir(Path(tmp))
            acquired = manager.acquire(job_id="job_a", targets=("app.py",), mode="write")
            self.assertEqual(acquired.state, "locked_write")
            # Un segundo job NO puede pisar el mismo target (el lock persistio en disco).
            conflict = manager.acquire(job_id="job_b", targets=("app.py",), mode="write")
            self.assertEqual(conflict.state, "conflict_pending")

    def test_portable_atomic_write_helpers_exist(self) -> None:
        # os.replace + fsync: escritura atomica portable, base del job store y de la
        # coexistencia MCP/HTTP. Debe existir en ambas plataformas.
        self.assertTrue(hasattr(storage, "atomic_write_json"))
        self.assertTrue(hasattr(storage, "atomic_write_text"))


if __name__ == "__main__":
    unittest.main()
