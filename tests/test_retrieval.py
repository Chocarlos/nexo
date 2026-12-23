from __future__ import annotations

import shutil
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

from nexo.code_graph_contracts import CommunitySummary, GraphConfig
from nexo.embeddings import LocalEmbeddingStore
from nexo.graphrag import CommunitySummaryStore
from nexo.inventory import ProjectInventory
from nexo.learning import LearningProfile
from nexo.project_context import ProjectContextManager
from nexo.retrieval import RetrievalEngine


class _GraphRAGGraph:
    def __init__(self, root: Path, *, enabled: bool) -> None:
        self.config = GraphConfig(backend_pref="dict", graphrag_enabled=enabled)
        self._graph_file = root / ".chatbot_data" / "graph" / "graph.json"

    def is_ready(self) -> bool:
        return True

    def graph_file(self) -> Path:
        return self._graph_file


class RetrievalTests(unittest.TestCase):
    def setUp(self) -> None:
        workspace_root = Path(__file__).resolve().parents[1]
        self.root = workspace_root / ".test_tmp" / f"retrieval-{uuid4().hex}"
        self.root.mkdir(parents=True, exist_ok=True)
        (self.root / ".git").mkdir(parents=True, exist_ok=True)
        (self.root / "nexo").mkdir(parents=True, exist_ok=True)
        (self.root / "nexo" / "__init__.py").write_text("", encoding="utf-8")
        (self.root / "nexo" / "settings.py").write_text(
            "def load_settings():\n    return {'env': 'test'}\n",
            encoding="utf-8",
        )
        (self.root / "nexo" / "storage.py").write_text(
            "def load_storage():\n    return {'backend': 'memory'}\n",
            encoding="utf-8",
        )
        (self.root / "nexo" / "core.py").write_text(
            "def process_turn():\n    return 'core'\n",
            encoding="utf-8",
        )
        (self.root / "nexo" / "worker.py").write_text(
            "def run_worker():\n    return 'worker'\n",
            encoding="utf-8",
        )
        (self.root / "nexo" / "config.py").write_text(
            "DEFAULT_TIMEOUT = 30\n",
            encoding="utf-8",
        )
        (self.root / "README.md").write_text("# Demo repo\n", encoding="utf-8")
        (self.root / "pyproject.toml").write_text("[tool.demo]\nname='demo'\n", encoding="utf-8")
        (self.root / "tests").mkdir(parents=True, exist_ok=True)
        (self.root / "tests" / "test_settings.py").write_text(
            "from nexo.settings import load_settings\n\n"
            "def test_load_settings():\n"
            "    assert load_settings()['env'] == 'test'\n",
            encoding="utf-8",
        )
        (self.root / "tests" / "test_storage.py").write_text(
            "from nexo.storage import load_storage\n\n"
            "def test_load_storage():\n"
            "    assert load_storage()['backend'] == 'memory'\n",
            encoding="utf-8",
        )
        (self.root / "tests" / "test_worker.py").write_text(
            "from nexo.worker import run_worker\n\ndef test_run_worker():\n    assert run_worker() == 'worker'\n",
            encoding="utf-8",
        )
        self.context = ProjectContextManager(self.root, ".chatbot_data")
        self.inventory = ProjectInventory(
            project_context=self.context,
            index_file=self.context.profile.index_file,
            max_file_chars=12000,
        )
        self.inventory.refresh()
        self.embedding_store = LocalEmbeddingStore(
            embeddings_dir=self.context.profile.embeddings_dir,
            model_name="sentence-transformers/all-MiniLM-L6-v2",
            enabled=True,
            max_chars=1200,
        )

    def tearDown(self) -> None:
        shutil.rmtree(self.root, ignore_errors=True)

    def test_embedding_store_persists_vectors_on_disk(self) -> None:
        score = self.embedding_store.similarity(
            query="configuracion del entorno",
            cache_key="settings-chunk",
            text="load_settings devuelve la configuracion de entorno",
        )

        self.assertGreaterEqual(score, 0.0)
        created = list(self.context.profile.embeddings_dir.glob("*.json"))
        self.assertTrue(created)

    def test_retrieval_uses_embedding_store_and_mentions_it_in_context(self) -> None:
        package = RetrievalEngine(self.inventory, embedding_store=self.embedding_store).assemble(
            query="donde se carga la configuracion del entorno",
            mode="programacion",
            active_context="",
            max_chunks=4,
            max_chars=8000,
            max_tokens=2500,
        )

        self.assertIn("nexo/settings.py", package.selected_paths)
        self.assertIn("Embeddings locales", package.assembled_context)

    def test_retrieval_normalizes_embedding_cache_keys(self) -> None:
        engine = RetrievalEngine(self.inventory, embedding_store=self.embedding_store)

        first = engine._semantic_score(
            query="configuracion",
            cache_key="file::nexo\\settings.py",
            text="load_settings devuelve configuracion",
        )
        second = engine._semantic_score(
            query="configuracion",
            cache_key="file::nexo/settings.py",
            text="load_settings devuelve configuracion",
        )

        self.assertEqual(first, second)
        created = list(self.context.profile.embeddings_dir.glob("*.json"))
        self.assertEqual(len(created), 1)

    def test_retrieval_preserves_negative_embedding_signal(self) -> None:
        engine = RetrievalEngine(self.inventory, embedding_store=self.embedding_store)

        with patch.object(self.embedding_store, "similarity", return_value=-0.35):
            score = engine._semantic_score(
                query="no usar storage",
                cache_key="file::nexo/storage.py",
                text="storage should not be used here",
            )

        self.assertEqual(score, -0.35)

    def test_retrieval_prioritizes_explicit_path_and_respects_budget(self) -> None:
        package = RetrievalEngine(self.inventory, embedding_store=self.embedding_store).assemble(
            query="revisa nexo/settings.py y explica su carga",
            mode="programacion",
            active_context="x" * 5000,
            max_chunks=4,
            max_chars=1800,
            max_tokens=500,
        )

        self.assertEqual(package.selected_paths[0], "nexo/settings.py")
        self.assertLessEqual(len(package.assembled_context), 1900)

    def test_explicit_target_is_pinned_over_high_risk_non_target(self) -> None:
        profile = replace(LearningProfile.empty(), regression_flags=(("nexo/core.py", 3),))
        profile.module_risk_scores["nexo/core.py"] = 1.0
        engine = RetrievalEngine(
            self.inventory,
            embedding_store=self.embedding_store,
            learning_profile=profile,
        )

        def fake_semantic(*, cache_key: str, **_: object) -> float:
            return 1.0 if "nexo/core.py" in cache_key else 0.0

        with patch.object(engine, "_semantic_score", side_effect=fake_semantic):
            package = engine.assemble(
                query="arregla nexo/settings.py",
                mode="depuracion",
                active_context="",
                max_chunks=1,
                max_chars=2200,
                max_tokens=700,
                task_kind="debug_fix",
                target_paths=("nexo/settings.py",),
            )

        self.assertEqual(package.selected_paths[0], "nexo/settings.py")
        self.assertEqual(package.file_overview.splitlines()[0], "- nexo/settings.py")

    def test_explicit_config_target_survives_zero_score_floor(self) -> None:
        engine = RetrievalEngine(self.inventory, embedding_store=self.embedding_store)

        with patch.object(engine, "_semantic_score", return_value=-10.0):
            package = engine.assemble(
                query="revisa pyproject.toml aunque la similitud sea baja",
                mode="revision",
                active_context="",
                max_chunks=1,
                max_chars=2200,
                max_tokens=700,
                task_kind="review",
                target_paths=("pyproject.toml",),
            )

        self.assertEqual(package.selected_paths[0], "pyproject.toml")
        self.assertEqual(package.file_overview.splitlines()[0], "- pyproject.toml")
        self.assertIn("[pyproject.toml]", package.assembled_context)

    def test_retrieval_reserves_space_for_relevant_chunks_before_global_trim(self) -> None:
        package = RetrievalEngine(self.inventory, embedding_store=self.embedding_store).assemble(
            query="revisa nexo/settings.py y explica su carga",
            mode="programacion",
            active_context="contexto manual " * 300,
            max_chunks=4,
            max_chars=1500,
            max_tokens=450,
            task_kind="debug_fix",
            target_paths=("nexo/settings.py",),
        )

        self.assertIn("[nexo/settings.py]", package.assembled_context)
        self.assertIn("Fragmentos relevantes:", package.assembled_context)

    def test_debug_fix_profile_prioritizes_stack_trace_and_related_test(self) -> None:
        package = RetrievalEngine(self.inventory, embedding_store=self.embedding_store).assemble(
            query='Traceback:\n  File "nexo/settings.py", line 1, in load_settings\nTypeError: boom',
            mode="depuracion",
            active_context="",
            max_chunks=5,
            max_chars=6000,
            max_tokens=1800,
            task_kind="debug_fix",
            target_paths=("nexo/settings.py",),
        )

        self.assertEqual(package.selected_paths[0], "nexo/settings.py")
        self.assertIn("tests/test_settings.py", package.selected_paths)
        self.assertNotIn("README.md", package.selected_paths[:3])
        self.assertNotIn("pyproject.toml", package.selected_paths[:3])

    def test_generate_module_profile_prioritizes_reference_and_same_package(self) -> None:
        package = RetrievalEngine(self.inventory, embedding_store=self.embedding_store).assemble(
            query="crea un modulo nexo/cache.py similar a nexo/storage.py",
            mode="programacion",
            active_context="",
            max_chunks=5,
            max_chars=6000,
            max_tokens=1800,
            task_kind="generate_module",
            reference_paths=("nexo/storage.py",),
            output_paths=("nexo/cache.py",),
        )

        self.assertEqual(package.selected_paths[0], "nexo/storage.py")
        self.assertIn("tests/test_storage.py", package.selected_paths)
        self.assertNotIn("pyproject.toml", package.selected_paths[:3])

    def test_review_profile_prioritizes_risky_and_recent_files(self) -> None:
        profile = LearningProfile.empty()
        profile.module_risk_scores["nexo/worker.py"] = 0.95
        package = RetrievalEngine(
            self.inventory,
            embedding_store=self.embedding_store,
            learning_profile=profile,
        ).assemble(
            query="haz una review tecnica del worker y sus regresiones",
            mode="revision",
            active_context="",
            max_chunks=5,
            max_chars=6000,
            max_tokens=1800,
            task_kind="review",
            priority_paths=("nexo/worker.py",),
            recent_paths=("nexo/worker.py", "tests/test_worker.py"),
        )

        self.assertEqual(package.selected_paths[0], "nexo/worker.py")
        self.assertIn("tests/test_worker.py", package.selected_paths)
        self.assertNotIn("README.md", package.selected_paths[:3])

    def test_retrieval_multiplies_score_for_repeated_regressions(self) -> None:
        baseline = RetrievalEngine(self.inventory, embedding_store=self.embedding_store)
        regressive_profile = replace(
            LearningProfile.empty(),
            regression_flags=(("nexo/worker.py", 2),),
        )
        regressive = RetrievalEngine(
            self.inventory,
            embedding_store=self.embedding_store,
            learning_profile=regressive_profile,
        )
        entry = next(item for item in self.inventory.snapshot.files if item.path == "nexo/worker.py")
        profile = baseline._build_profile(
            query="worker",
            mode="programacion",
            task_kind="review",
            target_paths=(),
            reference_paths=(),
            output_paths=(),
            priority_paths=(),
            recent_paths=(),
        )
        clues = baseline._extract_clues("worker")

        base_score = baseline._file_score(entry, clues, profile, query="worker")
        regressive_score = regressive._file_score(entry, clues, profile, query="worker")

        self.assertGreaterEqual(regressive_score, base_score * 1.39)

    def test_learning_profile_weights_raise_risky_module_ranking(self) -> None:
        profile = LearningProfile.empty()
        profile.module_risk_scores["nexo/core.py"] = 0.9
        learned_profile = replace(
            profile,
            intent_weight_overrides=(("debug", (("source", 0.22),)),),
        )

        package = RetrievalEngine(
            self.inventory,
            embedding_store=self.embedding_store,
            learning_profile=learned_profile,
        ).assemble(
            query="debug runtime failure",
            mode="depuracion",
            active_context="",
            max_chunks=5,
            max_chars=6000,
            max_tokens=1800,
            task_kind="debug_fix",
        )

        self.assertTrue(package.selected_paths)
        self.assertEqual(package.selected_paths[0], "nexo/core.py")

    def test_graphrag_uses_persisted_summaries_when_enabled(self) -> None:
        graph = _GraphRAGGraph(self.root, enabled=True)
        CommunitySummaryStore.for_graph(graph).save_all(
            [
                CommunitySummary(
                    community_id="community_0001",
                    member_node_ids=["nexo/core.py"],
                    member_paths=["nexo/core.py", "nexo/settings.py"],
                    title="Arquitectura de runtime",
                    summary="Coordina ciclo de respuesta, configuracion y contexto.",
                    keywords=["arquitectura", "runtime", "configuracion"],
                    generated_by="fallback_heuristic",
                    generated_at="2026-01-01T00:00:00",
                )
            ]
        )

        package = RetrievalEngine(
            self.inventory,
            embedding_store=self.embedding_store,
            code_graph=graph,
        ).assemble(
            query="explica la arquitectura del runtime",
            mode="programacion",
            active_context="",
            max_chunks=4,
            max_chars=8000,
            max_tokens=2500,
        )

        self.assertIn("GraphRAG estructural:", package.assembled_context)
        self.assertIn("Arquitectura de runtime", package.assembled_context)
        self.assertIn("nexo/core.py", package.selected_paths)

    def test_graphrag_drops_stale_or_poisoned_summary_paths(self) -> None:
        # NEXO-AUDIT-012: los paths que ya no existen en el inventory actual (stale tras
        # refactor o forjados/envenenados) no entran como evidencia estructural; un
        # summary sin ningun path vigente se descarta por completo.
        graph = _GraphRAGGraph(self.root, enabled=True)
        CommunitySummaryStore.for_graph(graph).save_all(
            [
                CommunitySummary(
                    community_id="community_stale",
                    member_node_ids=["nexo/ghost.py"],
                    member_paths=["nexo/ghost.py", "nexo/INYECTADO.py"],
                    title="Zona fantasma",
                    summary="Arquitectura de runtime que ya no existe en el repo.",
                    keywords=["arquitectura", "runtime", "fantasma"],
                    generated_by="fallback_heuristic",
                    generated_at="2026-01-01T00:00:00",
                ),
                CommunitySummary(
                    community_id="community_live",
                    member_node_ids=["nexo/core.py"],
                    member_paths=["nexo/core.py", "nexo/INYECTADO.py"],
                    title="Arquitectura de runtime",
                    summary="Coordina ciclo de respuesta y configuracion.",
                    keywords=["arquitectura", "runtime"],
                    generated_by="fallback_heuristic",
                    generated_at="2026-01-01T00:00:00",
                ),
            ]
        )

        package = RetrievalEngine(
            self.inventory,
            embedding_store=self.embedding_store,
            code_graph=graph,
        ).assemble(
            query="explica la arquitectura del runtime",
            mode="programacion",
            active_context="",
            max_chunks=4,
            max_chars=8000,
            max_tokens=2500,
        )

        self.assertNotIn("nexo/INYECTADO.py", package.selected_paths)  # path forjado no entra
        self.assertNotIn("Zona fantasma", package.assembled_context)  # summary fully-stale descartado
        self.assertIn("Arquitectura de runtime", package.assembled_context)  # summary con path vigente sobrevive
        self.assertIn("nexo/core.py", package.selected_paths)

    def test_graphrag_off_keeps_default_retrieval_context(self) -> None:
        graph = _GraphRAGGraph(self.root, enabled=False)
        CommunitySummaryStore.for_graph(graph).save_all(
            [
                CommunitySummary(
                    community_id="community_0001",
                    member_node_ids=["nexo/core.py"],
                    member_paths=["nexo/core.py"],
                    title="No debe aparecer",
                    summary="Este resumen solo existe si el flag esta activo.",
                    keywords=["arquitectura"],
                    generated_by="fallback_heuristic",
                    generated_at="2026-01-01T00:00:00",
                )
            ]
        )

        package = RetrievalEngine(self.inventory, code_graph=graph).assemble(
            query="explica la arquitectura del runtime",
            mode="programacion",
            active_context="",
            max_chunks=4,
            max_chars=8000,
            max_tokens=2500,
        )

        self.assertNotIn("GraphRAG estructural:", package.assembled_context)
        self.assertNotIn("No debe aparecer", package.assembled_context)


if __name__ == "__main__":
    unittest.main()
