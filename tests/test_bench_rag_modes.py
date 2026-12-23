from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from benchmarks import bench_rag


class BenchRagModeTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.workspace = Path(self._tmp.name)
        self._write("chatbot/job_planner.py", "def parse_job_json():\n    return 'job planner json invalido'\n")
        self._write("chatbot/agent_runtime.py", "class AgentRuntime:\n    approvals = 'runtime approvals'\n")
        self._write("chatbot/learning_runtime.py", "class DreamLearning:\n    scheduler = 'dream scheduler'\n")

    def _write(self, relative_path: str, content: str) -> None:
        target = self.workspace / relative_path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")

    def test_fallback_mode_passes_without_sentence_transformers(self) -> None:
        # Fallback must succeed regardless of sentence-transformers presence.
        rc = bench_rag.main(["--mode", "fallback", "--workspace", str(self.workspace)])
        self.assertEqual(rc, 0)

    def test_full_mode_skips_or_passes_never_crashes(self) -> None:
        rc = bench_rag.main(["--mode", "full", "--workspace", str(self.workspace)])
        # 0 == SKIP (no st) or PASS (st present). Never a crash/non-zero here.
        self.assertEqual(rc, 0)

    def test_require_fails_clearly_when_dependency_missing(self) -> None:
        from nexo.embeddings import LocalEmbeddingStore

        probe = LocalEmbeddingStore(
            embeddings_dir=self.workspace / ".chatbot_data" / "_probe_emb",
            cache_dir=self.workspace / ".chatbot_data" / "models",
            model_name="sentence-transformers/all-MiniLM-L6-v2",
            enabled=True,
            max_chars=2400,
        )
        has_st = probe.status().backend == "sentence-transformers"
        rc = bench_rag.main(["--require-sentence-transformers", "--workspace", str(self.workspace)])
        if has_st:
            self.assertEqual(rc, 0)
        else:
            self.assertEqual(rc, 2)  # actionable failure exit code

    def test_auto_mode_never_crashes(self) -> None:
        rc = bench_rag.main(["--mode", "auto", "--workspace", str(self.workspace)])
        self.assertIn(rc, (0, 1))

    def test_fallback_retrieval_returns_relevant_context(self) -> None:
        engine, store = bench_rag._build_engine(self.workspace, semantic_enabled=False)
        self.assertNotEqual(store.status().backend, "sentence-transformers")
        pkg = engine.assemble(
            query="chatbot agent_runtime approvals job",
            mode="programacion",
            active_context="",
            max_chunks=8,
            max_chars=1600,
            max_tokens=1200,
        )
        self.assertIn("chatbot/agent_runtime.py", pkg.selected_paths)
        self.assertIn("runtime approvals", pkg.assembled_context)


if __name__ == "__main__":
    unittest.main()
