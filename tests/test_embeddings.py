from __future__ import annotations

import json
import shutil
import unittest
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

from nexo.config import Settings
from nexo.core import ChatbotEngine
from nexo.embeddings import LocalEmbeddingStore, SentenceTransformerBackend, _cosine_similarity


class EmbeddingStoreTests(unittest.TestCase):
    def setUp(self) -> None:
        workspace_root = Path(__file__).resolve().parents[1]
        self.root = workspace_root / ".test_tmp" / f"embeddings-{uuid4().hex}"
        self.root.mkdir(parents=True, exist_ok=True)

    def tearDown(self) -> None:
        shutil.rmtree(self.root, ignore_errors=True)

    def test_sentence_transformer_backend_is_cache_only_by_default(self) -> None:
        # NEXO-AUDIT-010: local-first. El backend instancia el modelo en modo
        # cache-only (local_files_only=True) por defecto; descargar es opt-in.
        import nexo.embeddings as emb

        captured: dict[str, object] = {}

        class _FakeST:
            def __init__(self, model_name, *, local_files_only=False, **kwargs):
                captured["local_files_only"] = local_files_only

            def encode(self, texts, normalize_embeddings=True):
                return [[0.0]]

        with patch.object(emb, "_try_import_sentence_transformers", return_value=_FakeST):
            SentenceTransformerBackend("modelo-x")
            self.assertIs(captured["local_files_only"], True)
            captured.clear()
            SentenceTransformerBackend("modelo-x", allow_download=True)
            self.assertIs(captured["local_files_only"], False)

    def test_engine_uses_only_cached_embeddings_in_privacy_strict(self) -> None:
        (self.root / ".git").mkdir()
        settings = Settings(
            workspace_path=self.root, embedding_allow_download=True, model_privacy_mode="privacy_strict"
        )
        engine = ChatbotEngine._create_for_project(settings, self.root)

        self.assertFalse(engine.embedding_store.allow_download)

    def test_backend_caches_are_instance_scoped(self) -> None:
        store_a = LocalEmbeddingStore(
            embeddings_dir=self.root / "a",
            model_name="model-a",
            enabled=True,
            max_chars=200,
        )
        store_b = LocalEmbeddingStore(
            embeddings_dir=self.root / "b",
            model_name="model-b",
            enabled=True,
            max_chars=200,
        )

        store_a.status()

        self.assertIsNot(store_a._backend_cache, store_b._backend_cache)
        self.assertIsNot(store_a._status_cache, store_b._status_cache)
        self.assertTrue(store_a._backend_cache)
        self.assertFalse(store_b._backend_cache)

    def test_sentence_transformer_backend_import_is_lazy_and_optional(self) -> None:
        with patch("nexo.embeddings._try_import_sentence_transformers", return_value=None):
            with self.assertRaises(ModuleNotFoundError):
                SentenceTransformerBackend("sentence-transformers/all-MiniLM-L6-v2")

    def test_python_310_uses_hash_even_with_a_previous_semantic_backend(self) -> None:
        import nexo.embeddings as emb

        cache = self.root / "cache"
        store = LocalEmbeddingStore(embeddings_dir=cache, model_name="model-a", enabled=True, max_chars=200)
        with (
            patch.object(emb.sys, "version_info", (3, 10)),
            patch.object(emb, "_sentence_transformer_class") as transformer,
        ):
            self.assertEqual(store.status().backend, "hash")
            self.assertIn("Python 3.11", store.status().detail)
            transformer.assert_not_called()

        data = {"query": "local cache", "cache_key": "file-a", "text": "local cache"}
        store.similarity(**data)
        cache_file = next(cache.glob("*.json"))
        previous = json.loads(cache_file.read_text(encoding="utf-8"))
        previous.update(backend="sentence-transformers", vector=[1.0])
        cache_file.write_text(json.dumps(previous), encoding="utf-8")

        self.assertAlmostEqual(store.similarity(**data), 1.0)
        self.assertEqual(json.loads(cache_file.read_text(encoding="utf-8"))["backend"], "hash")

    def test_cosine_similarity_preserves_negative_values(self) -> None:
        score = _cosine_similarity([1.0, 0.0], [-1.0, 0.0])

        self.assertLess(score, 0.0)
        self.assertGreaterEqual(score, -1.0)

    def test_corrupt_cached_vector_is_regenerated(self) -> None:
        store = LocalEmbeddingStore(
            embeddings_dir=self.root / "cache",
            model_name="model-a",
            enabled=True,
            max_chars=200,
        )
        first = store.similarity(query="cache lookup", cache_key="file-a", text="def cache(): return 1")
        cache_file = next((self.root / "cache").glob("*.json"))
        cache_file.write_text("{bad json", encoding="utf-8")

        second = store.similarity(query="cache lookup", cache_key="file-a", text="def cache(): return 1")

        self.assertIsInstance(first, float)
        self.assertIsInstance(second, float)


if __name__ == "__main__":
    unittest.main()
