"""Regresion A17 (informe #25 5.3): refresh reutiliza hash/chunks obsoletos.

El camino rapido del inventario comparaba mtime TRUNCADO a segundos + tamano:
una edicion dentro del mismo segundo con igual tamano dejaba el indice con los
chunks del contenido anterior. Ahora la frescura exige coincidir mtime con
precision de nanosegundos (campo nuevo mtime_ns, 0 = indice previo al campo y
se re-hashea una vez). El estado adversarial (mtime_ns forzado igual al cache)
sigue siendo indistinguible por diseno de filesystem y no es el caso del gap.
"""

from __future__ import annotations

import os
import shutil
import unittest
from pathlib import Path
from uuid import uuid4

from nexo.inventory import ProjectInventory
from nexo.project_context import ProjectContextManager

SECOND_NS = 1_000_000_000


class InventoryMtimeCollisionTests(unittest.TestCase):
    def setUp(self) -> None:
        self.root = Path(__file__).resolve().parents[1] / ".test_tmp" / f"inv-a17-{uuid4().hex}"
        (self.root / "src").mkdir(parents=True, exist_ok=True)
        (self.root / ".git").mkdir(parents=True, exist_ok=True)
        self.target = self.root / "src" / "feature.py"
        self.target.write_text("OLD_ALPHA = 1\nOLD_BETA = 2\n", encoding="utf-8")
        # Mtime determinista dentro del segundo S, fraccion temprana.
        base_s = 1_800_000_000
        os.utime(self.target, ns=(base_s * SECOND_NS + 100_000_000, base_s * SECOND_NS + 100_000_000))
        self.project_context = ProjectContextManager(self.root, ".chatbot_data")
        self.inventory = ProjectInventory(
            project_context=self.project_context,
            index_file=self.project_context.profile.index_file,
            max_file_chars=12000,
        )

    def tearDown(self) -> None:
        shutil.rmtree(self.root, ignore_errors=True)

    def _entry(self):
        return self.inventory._index.by_path()["src/feature.py"]  # noqa: SLF001

    def test_full_refresh_detects_same_second_same_size_change(self) -> None:
        first = self.inventory.refresh()
        original_hash = first.by_path()["src/feature.py"].content_hash
        self.assertTrue(first.by_path()["src/feature.py"].mtime_ns > 0)

        # Edicion con IDENTICO tamano dentro del mismo segundo (ns distinto).
        self.target.write_text("NEW_ALPHA = 1\nNEW_BETA = 2\n", encoding="utf-8")
        stat_ns = self.target.stat().st_mtime_ns
        same_second_ns = (stat_ns // SECOND_NS) * SECOND_NS + 600_000_000
        os.utime(self.target, ns=(same_second_ns, same_second_ns))
        self.assertEqual(int(same_second_ns // SECOND_NS), int(stat_ns // SECOND_NS))

        refreshed = self.inventory.refresh()
        entry = refreshed.by_path()["src/feature.py"]
        self.assertNotEqual(entry.content_hash, original_hash)
        self.assertEqual(entry.mtime_ns, same_second_ns)

    def test_partial_refresh_detects_same_second_same_size_change(self) -> None:
        first = self.inventory.refresh()
        original_hash = first.by_path()["src/feature.py"].content_hash

        self.target.write_text("NEW_ALPHA = 1\nNEW_BETA = 2\n", encoding="utf-8")
        stat_ns = self.target.stat().st_mtime_ns
        same_second_ns = (stat_ns // SECOND_NS) * SECOND_NS + 700_000_000
        os.utime(self.target, ns=(same_second_ns, same_second_ns))

        refreshed = self.inventory.refresh(paths=("src/feature.py",))
        entry = refreshed.by_path()["src/feature.py"]
        self.assertNotEqual(entry.content_hash, original_hash)
        self.assertEqual(entry.mtime_ns, same_second_ns)

    def test_legacy_entry_without_mtime_ns_rehashes_and_stamps(self) -> None:
        first = self.inventory.refresh()
        self.inventory._index.by_path()["src/feature.py"].mtime_ns = 0  # noqa: SLF001 - entrada previa al campo

        refreshed = self.inventory.refresh()
        entry = refreshed.by_path()["src/feature.py"]
        # Sin mtime_ns no hay camino rapido: re-hashea, conserva chunks (mismo
        # contenido) y estampa la precision nueva para la siguiente pasada.
        self.assertTrue(entry.mtime_ns > 0)
        self.assertEqual(entry.content_hash, first.by_path()["src/feature.py"].content_hash)

    def test_unchanged_file_keeps_cached_entry_via_fast_path(self) -> None:
        first = self.inventory.refresh()
        cached = first.by_path()["src/feature.py"]

        refreshed = self.inventory.refresh()
        self.assertIs(refreshed.by_path()["src/feature.py"], cached)


if __name__ == "__main__":
    unittest.main()
