"""Regression tests for hardening fixes in chatbot/storage.py.

Cubre dos correcciones verificadas:

- Finding 28 (ADICION REQUERIDA): ``ProjectStateStore.load`` debe conservar el
  ``state.json`` corrupto en un sidecar ``.corrupt`` antes de partir de cero,
  porque ``save()`` lo sobrescribiria en el siguiente turno y la evidencia se
  perderia para siempre.
- Finding 23: ``JsonlStore`` debe serializar escrituras CRUZADAS entre
  instancias distintas que apuntan al mismo archivo fisico (p.ej. el mismo
  ``events.jsonl`` envuelto por separado en event_bus.py / metrics.py /
  autonomy.py). Un lock por instancia no basta; debe compartirse por ruta.

Cada test falla sin el fix y pasa con el.
"""

from __future__ import annotations

import shutil
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from uuid import uuid4

from nexo.storage import JsonlStore, PersistedState, ProjectStateStore


class CorruptStatePreservationTests(unittest.TestCase):
    def setUp(self) -> None:
        workspace_root = Path(__file__).resolve().parents[1]
        self.temp_dir = workspace_root / ".test_tmp" / f"storage-hardening-{uuid4().hex}"
        self.temp_dir.mkdir(parents=True, exist_ok=True)

    def tearDown(self) -> None:
        shutil.rmtree(self.temp_dir, ignore_errors=True)

    def test_corrupt_state_is_preserved_to_sidecar(self) -> None:
        state_file = self.temp_dir / "state.json"
        store = ProjectStateStore(state_file)
        state_file.write_text("{ esto no es json valido", encoding="utf-8")

        loaded = store.load(default_mode="programacion")

        # Degrada con gracia.
        self.assertIsInstance(loaded, PersistedState)
        self.assertEqual(loaded.mode, "programacion")

        # ADICION REQUERIDA: el archivo corrupto se conserva en un sidecar
        # ".corrupt" en lugar de quedar a merced del save() del siguiente turno.
        sidecar = state_file.with_suffix(state_file.suffix + ".corrupt")
        self.assertTrue(sidecar.exists(), "el estado corrupto debe conservarse en .corrupt")
        self.assertEqual(sidecar.read_text(encoding="utf-8"), "{ esto no es json valido")
        # El archivo original ya no debe contener el contenido corrupto.
        self.assertFalse(state_file.exists())

    def test_non_dict_state_is_preserved_to_sidecar(self) -> None:
        state_file = self.temp_dir / "state.json"
        store = ProjectStateStore(state_file)
        # JSON valido pero del tipo equivocado (lista en vez de objeto).
        state_file.write_text("[1, 2, 3]", encoding="utf-8")

        loaded = store.load(default_mode="chat")

        self.assertEqual(loaded.mode, "chat")
        sidecar = state_file.with_suffix(state_file.suffix + ".corrupt")
        self.assertTrue(sidecar.exists(), "un estado no-dict tambien debe conservarse")
        self.assertEqual(sidecar.read_text(encoding="utf-8"), "[1, 2, 3]")

    def test_valid_state_is_not_touched(self) -> None:
        state_file = self.temp_dir / "state.json"
        store = ProjectStateStore(state_file)
        store.save(PersistedState(mode="revision", summary="ok"))

        loaded = store.load(default_mode="fallback")

        self.assertEqual(loaded.mode, "revision")
        self.assertEqual(loaded.summary, "ok")
        # Un estado valido nunca genera sidecar y conserva el archivo original.
        sidecar = state_file.with_suffix(state_file.suffix + ".corrupt")
        self.assertFalse(sidecar.exists())
        self.assertTrue(state_file.exists())


class JsonlCrossInstanceLockingTests(unittest.TestCase):
    def setUp(self) -> None:
        workspace_root = Path(__file__).resolve().parents[1]
        self.temp_dir = workspace_root / ".test_tmp" / f"storage-hardening-{uuid4().hex}"
        self.temp_dir.mkdir(parents=True, exist_ok=True)

    def tearDown(self) -> None:
        shutil.rmtree(self.temp_dir, ignore_errors=True)

    def test_two_instances_same_path_share_one_lock(self) -> None:
        # Reproduce el cableado real: events.jsonl se envuelve por separado en
        # varios modulos. Sin el lock por ruta, cada instancia tendria su
        # propio lock y no se serializarian entre si.
        path = self.temp_dir / "events.jsonl"
        store_a = JsonlStore(path)
        store_b = JsonlStore(path)
        self.assertIs(
            store_a._lock,
            store_b._lock,
            "instancias sobre el mismo archivo deben compartir el mismo lock",
        )

    def test_different_paths_use_different_locks(self) -> None:
        store_a = JsonlStore(self.temp_dir / "a.jsonl")
        store_b = JsonlStore(self.temp_dir / "b.jsonl")
        self.assertIsNot(
            store_a._lock,
            store_b._lock,
            "archivos distintos no deben compartir lock (granularidad por ruta)",
        )

    def test_concurrent_cross_instance_appends_do_not_corrupt(self) -> None:
        path = self.temp_dir / "events.jsonl"
        stores = [JsonlStore(path) for _ in range(4)]

        def append_one(index: int) -> None:
            stores[index % len(stores)].append({"index": index})

        with ThreadPoolExecutor(max_workers=8) as pool:
            list(pool.map(append_one, range(80)))

        rows = JsonlStore(path).read_all()
        self.assertEqual(len(rows), 80, "ninguna linea debe perderse/corromperse")
        self.assertEqual(sorted(row["index"] for row in rows), list(range(80)))


if __name__ == "__main__":
    unittest.main()
