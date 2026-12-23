from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

# ---------------------------------------------------------------------------
# chatbot/context_drift.py
# ---------------------------------------------------------------------------


def _make_detector(root: Path | None = None):
    from nexo.context_drift import ContextDriftDetector

    ctx = MagicMock()
    if root is None:
        root = Path(tempfile.mkdtemp())
    ctx.profile.root_path = root
    ctx.resolve_path.side_effect = lambda p: root / p
    return ContextDriftDetector(project_context=ctx), ctx, root


class TestContextDriftRegisterNoneDigest(unittest.TestCase):
    def test_register_nonexistent_file_skips_continue(self) -> None:
        detector, ctx, root = _make_detector()
        # resolve_path returns path that doesn't exist → _hash_file returns None → continue (line 20)
        detector.register(["nonexistent_file.py"])
        self.assertEqual(detector._hashes, {})

    def test_register_resolve_raises_value_error(self) -> None:
        detector, ctx, root = _make_detector()
        ctx.resolve_path.side_effect = ValueError("bad path")
        detector.register(["some/path.py"])
        self.assertEqual(detector._hashes, {})


class TestContextDriftInvalidateNone(unittest.TestCase):
    def test_invalidate_none_returns_all_keys(self) -> None:
        detector, ctx, root = _make_detector()
        # Manually populate hashes
        detector._hashes["a.py"] = "abc"
        detector._hashes["b.py"] = "def"
        stale = detector.invalidate(None)  # lines 36-38
        self.assertIn("a.py", stale)
        self.assertIn("b.py", stale)
        self.assertEqual(detector._hashes, {})

    def test_invalidate_specific_path_removes_entry(self) -> None:
        detector, ctx, root = _make_detector()
        detector._hashes["src/module.py"] = "hash1"
        # resolve_path maps "src/module.py" → root / "src/module.py"
        # _normalize will attempt resolve and then relative_to
        ctx.resolve_path.side_effect = lambda p: root / p
        # Force normalize to return "src/module.py"
        with patch.object(detector, "_normalize", return_value="src/module.py"):
            result = detector.invalidate(["src/module.py"])  # lines 44-45
        self.assertIn("src/module.py", result)
        self.assertNotIn("src/module.py", detector._hashes)


class TestContextDriftHashFileErrors(unittest.TestCase):
    def test_hash_file_path_not_a_file_returns_none(self) -> None:
        detector, ctx, root = _make_detector()
        # resolve_path returns a directory, not a file (line 54)
        ctx.resolve_path.side_effect = lambda p: root  # root is a directory
        result = detector._hash_file("some_dir")
        self.assertIsNone(result)

    def test_hash_file_value_error_returns_none(self) -> None:
        detector, ctx, root = _make_detector()
        ctx.resolve_path.side_effect = ValueError("cannot resolve")
        result = detector._hash_file("bad/path.py")  # lines 51-52
        self.assertIsNone(result)


class TestContextDriftNormalize(unittest.TestCase):
    def test_normalize_os_error_falls_back_to_string(self) -> None:
        detector, ctx, root = _make_detector()
        ctx.resolve_path.side_effect = OSError("permission denied")
        result = detector._normalize("some\\path.py")  # lines 65-66
        self.assertEqual(result, "some/path.py")

    def test_normalize_value_error_falls_back_to_string(self) -> None:
        detector, ctx, root = _make_detector()
        ctx.resolve_path.side_effect = ValueError("bad path")
        result = detector._normalize("some\\path.py")
        self.assertEqual(result, "some/path.py")


# ---------------------------------------------------------------------------
# chatbot/deep_analysis.py
# ---------------------------------------------------------------------------


def _make_file_entry(path: str, category: str = "source", dependencies=None, importance: str = ""):
    entry = MagicMock()
    entry.path = path
    entry.category = category
    entry.dependencies = dependencies or []
    entry.importance = importance
    return entry


def _make_analyzer(files=None, entry_points=None, tests=None, key_folders=None):
    from nexo.deep_analysis import DeepRepoAnalyzer

    ctx = MagicMock()
    ctx.profile.project_name = "TestProject"
    ctx.profile.root_path = Path(".")
    ctx.profile.artifacts_dir = Path(tempfile.mkdtemp())
    inventory = MagicMock()
    snapshot = MagicMock()
    snapshot.files = files or []
    snapshot.entry_points = entry_points or []
    snapshot.tests = tests or []
    snapshot.configs = []
    snapshot.key_folders = key_folders or []
    inventory.snapshot = snapshot
    analyzer = DeepRepoAnalyzer(project_context=ctx, inventory=inventory)
    return analyzer


class TestDeepAnalyzerModuleNameFromPath(unittest.TestCase):
    def test_non_py_file_returns_empty(self) -> None:
        from nexo.deep_analysis import DeepRepoAnalyzer

        result = DeepRepoAnalyzer._module_name_from_path("src/styles.css")  # line 126
        self.assertEqual(result, "")

    def test_init_py_file_returns_empty(self) -> None:
        from nexo.deep_analysis import DeepRepoAnalyzer

        result = DeepRepoAnalyzer._module_name_from_path("__init__.py")  # line 128
        self.assertEqual(result, "")

    def test_normal_py_returns_module_name(self) -> None:
        from nexo.deep_analysis import DeepRepoAnalyzer

        result = DeepRepoAnalyzer._module_name_from_path("src/utils.py")
        self.assertEqual(result, "src.utils")


class TestDeepAnalyzerDependencyEdges(unittest.TestCase):
    def test_empty_source_module_skips_continue(self) -> None:
        # Line 59: source_module is empty (non-py file)
        file_entry = _make_file_entry("README.md", dependencies=["some.dep"])
        analyzer = _make_analyzer(files=[file_entry])
        edges = analyzer._dependency_edges()
        self.assertEqual(edges, [])

    def test_target_path_not_found_skips_continue(self) -> None:
        # Line 63: dependency not in module_to_path
        file_entry = _make_file_entry("src/main.py", dependencies=["nonexistent.module"])
        analyzer = _make_analyzer(files=[file_entry])
        edges = analyzer._dependency_edges()
        self.assertEqual(edges, [])


class TestDeepAnalyzerDeadCode(unittest.TestCase):
    def test_non_source_category_skipped(self) -> None:
        # Line 80: entry.category != "source"
        file_entry = _make_file_entry("src/test_foo.py", category="test")
        analyzer = _make_analyzer(files=[file_entry])
        candidates = analyzer._dead_code_candidates([])
        self.assertEqual(candidates, [])

    def test_zero_incoming_non_critical_adds_candidate(self) -> None:
        # Line 82: incoming == 0 and importance != "critical"
        file_entry = _make_file_entry("src/orphan.py", category="source", importance="normal")
        analyzer = _make_analyzer(files=[file_entry])
        candidates = analyzer._dead_code_candidates([])
        self.assertTrue(any("orphan.py" in c for c in candidates))


class TestDeepAnalyzerNamingIssues(unittest.TestCase):
    def test_hyphen_in_filename_detected(self) -> None:
        # Line 91
        file_entry = _make_file_entry("src/my-module.py")
        analyzer = _make_analyzer(files=[file_entry])
        issues = analyzer._naming_inconsistencies()
        self.assertTrue(any("guiones" in i for i in issues))

    def test_uppercase_in_stem_detected(self) -> None:
        # Line 93
        file_entry = _make_file_entry("src/MyModule.py")
        analyzer = _make_analyzer(files=[file_entry])
        issues = analyzer._naming_inconsistencies()
        self.assertTrue(any("snake_case" in i for i in issues))


# ---------------------------------------------------------------------------
# chatbot/mission_verification.py
# ---------------------------------------------------------------------------


def _make_job(**overrides):
    from nexo.jobs import AgentJob

    defaults = {
        "job_id": "job-001",
        "kind": "review",
        "objective": "fix the bug",
        "input_query": "fix the bug",
        "status": "completed",
        "artifacts": {},
        "affected_paths": (),
        "execution_trace": (),
        "pending_patch": None,
        "task_state": None,
        "final_result": "",
        "requires_approval": False,
    }
    defaults.update(overrides)
    return AgentJob(**defaults)


class TestMissionVerificationReportPersist(unittest.TestCase):
    def test_persist_writes_json_file(self) -> None:
        from nexo.mission_verification import MissionVerificationReport

        report = MissionVerificationReport(
            objective="test objective",
            success_criteria=(),
            passed_criteria=(),
            failed_criteria=(),
            evidence=(),
            confidence=1.0,
            status="pass",
            recommended_next_action="close",
        )
        import json

        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "subdir" / "report.json"
            result = report.persist(target)  # lines 49-51
            self.assertEqual(result, target)
            data = json.loads(target.read_text(encoding="utf-8"))
        self.assertEqual(data["status"], "pass")


class TestMissionVerifierPatchEvidence(unittest.TestCase):
    def test_pending_patch_returns_false(self) -> None:
        from nexo.job_memory import JobWorkingMemory
        from nexo.mission_verification import MissionVerifier

        job = _make_job(pending_patch={"changes": []})
        memory = JobWorkingMemory(job_id="job-001")
        result = MissionVerifier._patch_evidence(job, memory)  # line 157
        self.assertFalse(result)


class TestMissionVerifierRolledBack(unittest.TestCase):
    def test_task_state_rolled_back_returns_true(self) -> None:
        from nexo.mission_verification import MissionVerifier

        job = _make_job(task_state={"status": "rolled_back"})  # line 184
        result = MissionVerifier._rolled_back(job)
        self.assertTrue(result)

    def test_artifacts_rollback_key_returns_true(self) -> None:
        from nexo.mission_verification import MissionVerifier

        job = _make_job(artifacts={"rollback": True})  # line 187
        result = MissionVerifier._rolled_back(job)
        self.assertTrue(result)


class TestMissionVerifierNextAction(unittest.TestCase):
    def test_tests_passed_in_failed(self) -> None:
        from nexo.mission_verification import MissionVerifier

        result = MissionVerifier._next_action_for_failed(("tests_passed",))  # line 207
        self.assertIn("test", result)

    def test_context_read_in_failed(self) -> None:
        from nexo.mission_verification import MissionVerifier

        result = MissionVerifier._next_action_for_failed(("context_read",))  # line 213-214
        self.assertIn("contexto", result)


# ---------------------------------------------------------------------------
# chatbot/job_memory.py
# ---------------------------------------------------------------------------


def _make_agent_action(action_type="read_file"):
    from nexo.agent_actions import AgentAction

    action = MagicMock(spec=AgentAction)
    action.action_id = "act-001"
    action.action_type = action_type
    action.status = "completed"
    action.result = {}
    return action


class TestJobWorkingMemoryOverflow(unittest.TestCase):
    def test_add_action_result_overflow_promotes_to_facts(self) -> None:
        from nexo.agent_actions import ActionExecutionResult
        from nexo.job_memory import MAX_MEMORY_OBSERVATIONS, JobWorkingMemory

        memory = JobWorkingMemory(job_id="job-001")
        # Add MAX + 1 observations to trigger overflow (lines 121-123)
        for i in range(MAX_MEMORY_OBSERVATIONS + 1):
            action = _make_agent_action(f"action_{i}")
            result = MagicMock(spec=ActionExecutionResult)
            result.action = action
            result.message = f"msg {i}"
            memory = memory.add_action_result(action, result)
        self.assertLessEqual(len(memory.observations), MAX_MEMORY_OBSERVATIONS)
        self.assertGreater(len(memory.facts), 0)


class TestJobWorkingMemorySummarize(unittest.TestCase):
    def test_summarize_includes_facts(self) -> None:
        from nexo.job_memory import JobWorkingMemory

        memory = JobWorkingMemory(job_id="job-001", facts=("important fact",))
        result = memory.summarize()  # lines 153-154
        self.assertIn("Facts", result)
        self.assertIn("important fact", result)

    def test_summarize_includes_open_questions(self) -> None:
        from nexo.job_memory import JobWorkingMemory

        memory = JobWorkingMemory(job_id="job-001", open_questions=("what went wrong?",))
        result = memory.summarize()  # lines 156-157
        self.assertIn("Open questions", result)
        self.assertIn("what went wrong?", result)


class TestFactFromObservation(unittest.TestCase):
    def test_fact_with_paths_includes_paths(self) -> None:
        from nexo.job_memory import JobObservation, _fact_from_observation

        obs = JobObservation(
            action_id="a1",
            action_type="read_file",
            summary="read the file",
            output_excerpt="content",
            paths=("src/main.py",),
        )
        result = _fact_from_observation(obs)  # lines 241-242
        self.assertIn("src/main.py", result)
        self.assertIn("read_file", result)

    def test_fact_without_paths_no_parens(self) -> None:
        from nexo.job_memory import JobObservation, _fact_from_observation

        obs = JobObservation(
            action_id="a1",
            action_type="search_repo",
            summary="searched",
            output_excerpt="",
        )
        result = _fact_from_observation(obs)
        self.assertNotIn("(", result)


if __name__ == "__main__":
    unittest.main()
