"""Regresiones de endurecimiento para ProjectInventory.

Cubre tres hallazgos confirmados sobre chatbot/inventory.py:
  1. Concurrencia: refresh()/lecturas comparten un RLock; la ventana de
     borrado+reescritura de resumenes no debe observarse parcialmente.
  2. Degradacion: index.json y archivos de chunk corruptos o con esquema
     desfasado degradan a vacio en vez de romper el arranque / la RAG, y las
     rutas de chunk se contienen dentro de chunks_dir (defensa en profundidad).
  3. Recurso: la lectura de archivos se acota en bytes para no cargar archivos
     de texto enormes enteros en memoria.

Cada prueba falla sin la correccion y pasa con ella.
"""

from __future__ import annotations

import json
import shutil
import threading
import unittest
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

from nexo.inventory import ChunkReference, IndexFileEntry, ProjectIndex, ProjectInventory
from nexo.project_context import ProjectContextManager
from nexo.retrieval import RetrievalEngine


class InventoryHardeningTests(unittest.TestCase):
    def setUp(self) -> None:
        workspace_root = Path(__file__).resolve().parents[1]
        self.root = workspace_root / ".test_tmp" / f"inv-hardening-{uuid4().hex}"
        (self.root / "src").mkdir(parents=True, exist_ok=True)
        (self.root / "tests").mkdir(parents=True, exist_ok=True)
        (self.root / ".git").mkdir(parents=True, exist_ok=True)
        (self.root / "README.md").write_text("# Demo\n", encoding="utf-8")
        (self.root / "main.py").write_text(
            "if __name__ == '__main__':\n    pass\n",
            encoding="utf-8",
        )
        (self.root / "src" / "app.py").write_text(
            "def run():\n    return 'ok'\n",
            encoding="utf-8",
        )
        self.project_context = ProjectContextManager(self.root, ".chatbot_data")
        self.inventory = ProjectInventory(
            project_context=self.project_context,
            index_file=self.project_context.profile.index_file,
            max_file_chars=12000,
        )

    def tearDown(self) -> None:
        shutil.rmtree(self.root, ignore_errors=True)

    def _new_inventory(self) -> ProjectInventory:
        return ProjectInventory(
            project_context=self.project_context,
            index_file=self.project_context.profile.index_file,
            max_file_chars=12000,
        )

    # --- Hallazgo 2: degradacion ante cache corrupta / esquema desfasado ---

    def test_corrupt_index_json_degrades_to_empty_index(self) -> None:
        self.project_context.profile.index_file.write_text("{ esto no es json", encoding="utf-8")

        # Sin la correccion, _load_index() (llamado en __init__) lanza
        # JSONDecodeError y rompe el arranque del motor.
        inventory = self._new_inventory()

        self.assertEqual(inventory.snapshot.files, [])

    def test_package_json_non_object_does_not_crash_dependency_detection(self) -> None:
        self.assertEqual(self.inventory._package_dependencies('["react"]'), [])
        self.assertEqual(
            self.inventory._package_dependencies('{"dependencies":{"react":"latest"},"devDependencies":[]}'),
            ["react"],
        )

    def test_schema_drifted_index_skips_bad_entries_without_crash(self) -> None:
        self.inventory.refresh()
        raw = json.loads(self.project_context.profile.index_file.read_text(encoding="utf-8"))
        self.assertTrue(raw["files"], "el index deberia tener entradas para la prueba")

        # Inyecta una clave extra desconocida en un chunk_ref (deriva de esquema):
        # ChunkReference(**chunk) lanzaria TypeError sin la construccion por .get().
        for entry in raw["files"]:
            for chunk in entry.get("chunk_refs", []):
                chunk["campo_inesperado"] = "x"
        # Y una entrada de archivo invalida (sin la clave requerida "path").
        raw["files"].append({"size_kb": 1.0, "chunk_refs": []})
        self.project_context.profile.index_file.write_text(json.dumps(raw), encoding="utf-8")

        inventory = self._new_inventory()

        loaded = inventory.snapshot.by_path()
        # La entrada invalida se descarta; las validas con clave extra sobreviven.
        self.assertIn("src/app.py", loaded)

    def test_corrupt_chunk_file_returns_empty_content(self) -> None:
        snapshot = self.inventory.refresh()
        entry = snapshot.by_path()["src/app.py"]
        self.assertTrue(entry.chunk_refs, "se esperaba al menos un chunk")
        ref = entry.chunk_refs[0]
        chunk_path = self.project_context.profile.chunks_dir / ref.chunk_file
        chunk_path.write_text("{ no es json valido", encoding="utf-8")

        # Sin la correccion, load_chunk_content lanza JSONDecodeError durante RAG.
        self.assertEqual(self.inventory.load_chunk_content(ref), "")

    def test_load_chunk_content_blocks_path_traversal(self) -> None:
        outside = self.root / "secreto.json"
        outside.write_text(json.dumps({"content": "TOP SECRET"}), encoding="utf-8")
        escape_ref = ChunkReference(
            chunk_id="x",
            file_path="src/app.py",
            start_line=1,
            end_line=1,
            kind="function",
            label="run",
            summary="",
            keywords=[],
            dependencies=[],
            chunk_file="../../secreto.json",
        )

        # La contencion debe rechazar la ruta que escapa de chunks_dir.
        self.assertEqual(self.inventory.load_chunk_content(escape_ref), "")

    def test_delete_chunks_does_not_unlink_outside_chunks_dir(self) -> None:
        outside = self.root / "no_borrar.txt"
        outside.write_text("intacto", encoding="utf-8")
        escape_ref = ChunkReference(
            chunk_id="x",
            file_path="src/app.py",
            start_line=1,
            end_line=1,
            kind="function",
            label="run",
            summary="",
            keywords=[],
            dependencies=[],
            chunk_file="../../no_borrar.txt",
        )

        self.inventory._delete_chunks([escape_ref])

        self.assertTrue(outside.exists(), "_delete_chunks no debe borrar fuera de chunks_dir")

    def test_delete_chunks_tolerates_locked_chunk_files(self) -> None:
        self.inventory.refresh()
        entry = self.inventory.snapshot.by_path()["src/app.py"]
        ref = entry.chunk_refs[0]

        with patch.object(Path, "unlink", side_effect=PermissionError("locked")):
            with self.assertLogs("nexo.inventory", level="WARNING"):
                self.inventory._delete_chunks([ref])

    # --- Hallazgo 3: lectura acotada en bytes ---

    def test_read_file_safe_respects_byte_bound(self) -> None:
        big = self.root / "src" / "grande.txt"
        big.write_text("A" * 200_000, encoding="utf-8")

        # Sin la correccion, _read_file_safe no acepta max_bytes (TypeError) y
        # leeria el archivo entero.
        content, encoding = self.inventory._read_file_safe(big, max_bytes=1024)

        self.assertLessEqual(len(content), 1024)
        self.assertEqual(encoding, "utf-8")

    def test_index_file_does_not_read_whole_large_file(self) -> None:
        big = self.root / "src" / "enorme.txt"
        # Mucho mayor que max_file_chars * 4 bytes.
        big.write_text("Z" * 500_000, encoding="utf-8")

        captured: dict[str, int | None] = {}
        original = ProjectInventory._read_file_safe  # staticmethod -> funcion plana

        def spy(path: Path, *, max_bytes: int | None = None):
            if path == big:
                captured["max_bytes"] = max_bytes
            return original(path, max_bytes=max_bytes)

        self.inventory._read_file_safe = spy  # type: ignore[assignment]
        self.inventory.refresh(force=True)

        self.assertIn("max_bytes", captured)
        self.assertIsNotNone(captured["max_bytes"])
        self.assertLessEqual(captured["max_bytes"], 12000 * 4)

    # --- Hallazgo 1: serializacion concurrente ---

    def test_index_lock_is_reentrant(self) -> None:
        lock = self.inventory._index_lock
        # Un RLock permite reentrada en el mismo hilo (refresh()->_refresh_partial()).
        self.assertTrue(lock.acquire())
        try:
            self.assertTrue(lock.acquire())
            lock.release()
        finally:
            lock.release()

    def test_summary_read_does_not_observe_cleanup_window(self) -> None:
        # Pobla resumenes iniciales.
        self.inventory.refresh()
        self.assertTrue(self.inventory.folder_summary_texts())

        in_cleanup = threading.Event()
        release_cleanup = threading.Event()
        original_cleanup = self.inventory._cleanup_generated_summaries

        def slow_cleanup() -> None:
            original_cleanup()  # borra TODOS los *.md
            in_cleanup.set()
            # Mantiene la ventana de "cero resumenes" abierta a proposito.
            release_cleanup.wait(timeout=5)

        self.inventory._cleanup_generated_summaries = slow_cleanup  # type: ignore[assignment]

        writer = threading.Thread(target=lambda: self.inventory.refresh(force=True))
        writer.start()
        self.assertTrue(in_cleanup.wait(timeout=5), "el writer no entro a cleanup")

        # En este punto el disco no tiene resumenes (cleanup ejecutado, reescritura
        # pendiente). Un lector debe BLOQUEARSE hasta que el writer termine, no
        # observar el conjunto vacio. Si folder_summary_texts() no toma el lock,
        # retornaria {} de inmediato.
        result: dict[str, dict[str, str]] = {}

        def reader() -> None:
            result["summaries"] = self.inventory.folder_summary_texts()

        reader_thread = threading.Thread(target=reader)
        reader_thread.start()
        reader_thread.join(timeout=0.5)

        # El lector debe seguir bloqueado (no termino) porque el writer retiene el lock.
        self.assertTrue(reader_thread.is_alive(), "el lector no fue serializado por el lock")

        release_cleanup.set()
        writer.join(timeout=5)
        reader_thread.join(timeout=5)

        self.assertFalse(reader_thread.is_alive())
        # Tras la serializacion, el lector ve los resumenes reescritos, nunca vacio.
        self.assertTrue(result.get("summaries"))

    # --- SEC-003: secretos no llegan crudos a chunking, embeddings ni caches ---

    def test_env_variants_are_denied_before_chunking(self) -> None:
        for name in (".env", ".env.local", ".env.production", ".ENV"):
            (self.root / name).write_text("API_KEY=sk-testsecret1234567890\n", encoding="utf-8")

        original_chunk = self.inventory._chunker.chunk
        chunked_paths: list[str] = []

        def spy(*, path: Path, content: str, dependencies):
            chunked_paths.append(path.name)
            return original_chunk(path=path, content=content, dependencies=dependencies)

        self.inventory._chunker.chunk = spy  # type: ignore[assignment]
        snapshot = self.inventory.refresh(force=True)

        paths = {entry.path for entry in snapshot.files}
        for name in (".env", ".env.local", ".env.production", ".ENV"):
            self.assertNotIn(name, paths)
            self.assertNotIn(name, chunked_paths)

    def test_env_example_is_sanitized_before_persistence(self) -> None:
        secret = "sk-envexample1234567890"
        (self.root / ".env.example").write_text(
            f"OPENAI_API_KEY={secret}\nPLACEHOLDER=your-key-here\n",
            encoding="utf-8",
        )

        snapshot = self.inventory.refresh(force=True)
        entry = snapshot.by_path()[".env.example"]
        content = "\n".join(self.inventory.load_chunk_content(ref) for ref in entry.chunk_refs)

        self.assertIn("OPENAI_API_KEY=[REDACTED]", content)
        self.assertIn("PLACEHOLDER=your-key-here", content)
        self.assertNotIn(secret, content)

    def test_secret_in_normal_file_is_redacted_before_embedding(self) -> None:
        secret = "sk-normalfile1234567890"
        target = self.root / "src" / "leaky.txt"
        target.write_text(f"API_KEY={secret}\nnormal documentation\n", encoding="utf-8")
        self.inventory.refresh(force=True)
        entry = self.inventory.snapshot.by_path()["src/leaky.txt"]
        persisted = "\n".join(self.inventory.load_chunk_content(ref) for ref in entry.chunk_refs)
        self.assertNotIn(secret, persisted)
        self.assertIn("API_KEY=[REDACTED]", persisted)

        class CapturingEmbeddingStore:
            enabled = True

            def __init__(self) -> None:
                self.texts: list[str] = []

            def status(self):
                return type("Status", (), {"backend": "test", "detail": "capture"})()

            def similarity(self, *, query: str, cache_key: str, text: str) -> float:
                self.texts.append(text)
                return 0.5

        embedding_store = CapturingEmbeddingStore()
        RetrievalEngine(self.inventory, embedding_store=embedding_store).assemble(
            query="API_KEY run",
            mode="programacion",
            active_context="",
            max_chunks=3,
            max_chars=6000,
            max_tokens=1500,
        )

        self.assertTrue(embedding_store.texts)
        self.assertFalse(any(secret in text for text in embedding_store.texts))

    def test_symlink_to_sensitive_file_is_not_indexed_when_supported(self) -> None:
        sensitive = self.root / ".env"
        sensitive.write_text("API_KEY=sk-symlink1234567890\n", encoding="utf-8")
        link = self.root / "src" / "safe_name.txt"
        try:
            link.symlink_to(sensitive)
        except (OSError, NotImplementedError) as exc:
            self.skipTest(f"symlink no disponible: {exc}")

        snapshot = self.inventory.refresh(force=True)

        self.assertNotIn("src/safe_name.txt", snapshot.by_path())

    def test_sensitive_chunk_purge_is_idempotent(self) -> None:
        secret = "sk-legacychunk1234567890"
        env_chunk = self.project_context.profile.chunks_dir / "env_chunk.json"
        normal_chunk = self.project_context.profile.chunks_dir / "normal_chunk.json"
        env_chunk.write_text(
            json.dumps({"content": f"API_KEY={secret}", "label": "API_KEY", "summary": secret, "keywords": [secret]}),
            encoding="utf-8",
        )
        normal_chunk.write_text(
            json.dumps(
                {
                    "content": f"TOKEN={secret}\ndef run(): pass",
                    "label": "function run",
                    "summary": f"usa {secret}",
                    "keywords": [secret],
                }
            ),
            encoding="utf-8",
        )
        (self.project_context.profile.embeddings_dir / "tainted.json").write_text(
            json.dumps({"content_hash": "legacy", "vector": [1.0]}),
            encoding="utf-8",
        )
        env_ref = ChunkReference("env", ".env", 1, 1, "section", "API_KEY", secret, [secret], [], "env_chunk.json")
        normal_ref = ChunkReference(
            "normal",
            "src/app.py",
            1,
            1,
            "function",
            "function run",
            f"usa {secret}",
            [secret],
            [],
            "normal_chunk.json",
        )
        env_entry = IndexFileEntry(
            path=".env",
            size_kb=1.0,
            mtime=1,
            encoding="utf-8",
            score=1.0,
            importance="critical",
            type="text",
            category="config",
            summary=secret,
            keywords=[secret],
            dependencies=[],
            chunk_refs=[env_ref],
            content_hash="legacy",
        )
        normal_entry = IndexFileEntry(
            path="src/app.py",
            size_kb=1.0,
            mtime=1,
            encoding="utf-8",
            score=1.0,
            importance="important",
            type="python",
            category="source",
            summary=f"usa {secret}",
            keywords=[secret],
            dependencies=[],
            chunk_refs=[normal_ref],
            content_hash="legacy",
        )
        self.inventory._index = ProjectIndex(
            project_root=".",
            project_id=self.project_context.profile.project_id,
            last_indexed="legacy",
            files=[env_entry, normal_entry],
            entry_points=[],
            configs=[".env"],
            key_folders=[],
            tests=[],
            logs=[],
            docs=[],
        )

        first = self.inventory.purge_sensitive_persisted_data()
        second = self.inventory.purge_sensitive_persisted_data()

        self.assertEqual(first.removed_entries, 1)
        self.assertEqual(first.deleted_chunks, 1)
        self.assertGreaterEqual(first.redacted_chunks, 1)
        self.assertEqual(first.cleared_embeddings, 1)
        self.assertEqual(second.removed_entries, 0)
        self.assertEqual(second.deleted_chunks, 0)
        self.assertEqual(second.redacted_chunks, 0)
        self.assertEqual(second.cleared_embeddings, 0)
        self.assertFalse(env_chunk.exists())
        self.assertFalse(any(self.project_context.profile.embeddings_dir.glob("*.json")))
        redacted_normal = normal_chunk.read_text(encoding="utf-8")
        self.assertNotIn(secret, redacted_normal)
        self.assertIn("[REDACTED", redacted_normal)
        self.assertNotIn(".env", self.inventory.snapshot.by_path())

    def test_sensitive_purge_handles_orphan_chunks(self) -> None:
        secret = "sk-orphanchunk1234567890"
        env_orphan = self.project_context.profile.chunks_dir / "orphan_env.json"
        normal_orphan = self.project_context.profile.chunks_dir / "orphan_normal.json"
        env_orphan.write_text(
            json.dumps({"file_path": ".env", "content": f"API_KEY={secret}", "summary": secret}),
            encoding="utf-8",
        )
        normal_orphan.write_text(
            json.dumps({"file_path": "docs/notes.md", "content": f"TOKEN={secret}", "summary": secret}),
            encoding="utf-8",
        )

        first = self.inventory.purge_sensitive_persisted_data()
        second = self.inventory.purge_sensitive_persisted_data()

        self.assertEqual(first.deleted_chunks, 1)
        self.assertGreaterEqual(first.redacted_chunks, 1)
        self.assertEqual(second.deleted_chunks, 0)
        self.assertEqual(second.redacted_chunks, 0)
        self.assertFalse(env_orphan.exists())
        persisted = normal_orphan.read_text(encoding="utf-8")
        self.assertNotIn(secret, persisted)
        self.assertIn("[REDACTED", persisted)

    def test_sensitive_purge_deletes_unreadable_orphan_chunks(self) -> None:
        secret = "sk-corruptorphan1234567890"
        corrupt_orphan = self.project_context.profile.chunks_dir / "corrupt_orphan.json"
        corrupt_orphan.write_bytes(f"file_path=.env\nAPI_KEY={secret}\n".encode() + b"\xff")

        first = self.inventory.purge_sensitive_persisted_data()
        second = self.inventory.purge_sensitive_persisted_data()

        self.assertEqual(first.deleted_chunks, 1)
        self.assertEqual(second.deleted_chunks, 0)
        self.assertFalse(corrupt_orphan.exists())

    def test_sensitive_purge_deletes_referenced_corrupt_chunks(self) -> None:
        secret = "sk-corruptreferenced1234567890"
        corrupt_chunk = self.project_context.profile.chunks_dir / "referenced_corrupt.json"
        corrupt_chunk.write_bytes(f"content={secret}\n".encode() + b"\xff")
        ref = ChunkReference(
            "normal",
            "src/app.py",
            1,
            1,
            "function",
            "function run",
            "summary",
            [],
            [],
            "referenced_corrupt.json",
        )
        entry = IndexFileEntry(
            path="src/app.py",
            size_kb=1.0,
            mtime=1,
            encoding="utf-8",
            score=1.0,
            importance="important",
            type="python",
            category="source",
            summary="summary",
            keywords=[],
            dependencies=[],
            chunk_refs=[ref],
            content_hash="legacy",
        )
        self.inventory._index = ProjectIndex(
            project_root=".",
            project_id=self.project_context.profile.project_id,
            last_indexed="legacy",
            files=[entry],
            entry_points=[],
            configs=[],
            key_folders=[],
            tests=[],
            logs=[],
            docs=[],
        )

        first = self.inventory.purge_sensitive_persisted_data()
        second = self.inventory.purge_sensitive_persisted_data()

        self.assertEqual(first.deleted_chunks, 1)
        self.assertEqual(second.deleted_chunks, 0)
        self.assertFalse(corrupt_chunk.exists())


class InventoryIndexCapTests(unittest.TestCase):
    """NX-23: cap del primer indexado para monorepos (con honestidad de truncacion)."""

    def setUp(self) -> None:
        workspace_root = Path(__file__).resolve().parents[1]
        self.root = workspace_root / ".test_tmp" / f"inv-cap-{uuid4().hex}"
        (self.root / "src").mkdir(parents=True, exist_ok=True)
        (self.root / ".git").mkdir(parents=True, exist_ok=True)
        # 8 ficheros de codigo (alta relevancia: +0.40 code + reciente) y 8 docs
        # (baja relevancia: 0.0 + reciente). El cap debe quedarse con el codigo.
        for i in range(8):
            (self.root / "src" / f"mod_{i}.py").write_text(f"def f{i}():\n    return {i}\n", encoding="utf-8")
            (self.root / f"notes_{i}.md").write_text(f"# nota {i}\n", encoding="utf-8")
        self.project_context = ProjectContextManager(self.root, ".chatbot_data")

    def tearDown(self) -> None:
        shutil.rmtree(self.root, ignore_errors=True)

    def _inventory(self, max_index_files: int | None) -> ProjectInventory:
        return ProjectInventory(
            project_context=self.project_context,
            index_file=self.project_context.profile.index_file,
            max_file_chars=8000,
            max_index_files=max_index_files,
        )

    def test_cap_truncates_and_keeps_high_relevance(self) -> None:
        inventory = self._inventory(max_index_files=8)
        snapshot = inventory.refresh(force=True)
        self.assertEqual(len(snapshot.files), 8)
        self.assertTrue(snapshot.index_truncated)
        self.assertGreaterEqual(snapshot.total_candidate_files, 16)
        # Los 8 seleccionados deben ser los .py (mayor relevancia) sobre los .md.
        self.assertTrue(
            all(entry.path.endswith(".py") for entry in snapshot.files),
            f"el cap deberia conservar el codigo de alta relevancia: {[e.path for e in snapshot.files]}",
        )

    def test_no_cap_indexes_everything(self) -> None:
        inventory = self._inventory(max_index_files=0)  # 0 -> deshabilitado
        snapshot = inventory.refresh(force=True)
        self.assertFalse(snapshot.index_truncated)
        self.assertGreaterEqual(len(snapshot.files), 16)

    def test_report_flags_partial_index(self) -> None:
        inventory = self._inventory(max_index_files=8)
        inventory.refresh(force=True)
        report = inventory.build_inventory_report()
        self.assertIn("PARCIAL", report)

    def test_env_override_resolves_cap(self) -> None:
        with patch.dict("os.environ", {"NEXO_MAX_INDEX_FILES": "8"}, clear=False):
            inventory = self._inventory(max_index_files=None)
        self.assertEqual(inventory.max_index_files, 8)
        snapshot = inventory.refresh(force=True)
        self.assertTrue(snapshot.index_truncated)


if __name__ == "__main__":
    unittest.main()
