from __future__ import annotations

import unittest

from nexo.agent_actions import ActionExecutionResult, AgentAction
from nexo.job_memory import (
    MAX_MEMORY_OBSERVATIONS,
    MAX_READ_OBSERVATION_EXCERPT_CHARS,
    MAX_SEMANTIC_CHECKPOINTS,
    JobWorkingMemory,
)


class JobWorkingMemoryTests(unittest.TestCase):
    def test_working_memory_adds_action_result(self) -> None:
        action = AgentAction(action_type="read_file", args={"path": "app.py"})
        completed = action.with_status("completed", result={"path": "app.py", "content": "print('ok')"})
        memory = JobWorkingMemory(job_id="job_1")

        updated = memory.add_action_result(completed, ActionExecutionResult(completed, "Archivo leido"))

        self.assertEqual(len(updated.observations), 1)
        self.assertEqual(updated.observations[0].action_type, "read_file")
        self.assertIn("print('ok')", updated.observations[0].output_excerpt)
        self.assertEqual(updated.observations[0].paths, ("app.py",))

    def test_working_memory_keeps_command_in_excerpt(self) -> None:
        action = AgentAction(action_type="run_tests")
        completed = action.with_status(
            "completed",
            result={"command": "python pruebas-nexo/run_checks.py", "returncode": 1},
        )

        memory = JobWorkingMemory(job_id="job_1").add_action_result(completed)

        self.assertIn("command: python pruebas-nexo/run_checks.py", memory.observations[0].output_excerpt)

    def test_summarize_preserves_multiline_read_file_excerpt(self) -> None:
        action = AgentAction(action_type="read_file", args={"path": "app.py"})
        completed = action.with_status(
            "completed",
            result={"path": "app.py", "content": "def f():\n    return 1\n"},
        )

        summary = JobWorkingMemory(job_id="job_1").add_action_result(completed).summarize()

        self.assertIn("def f():\n    return 1", summary)

    def test_read_many_files_excerpt_keeps_later_small_files(self) -> None:
        action = AgentAction(action_type="read_many_files", args={"paths": ["a.py", "b.py", "c.py"]})
        content = "\n\n".join(
            [
                "## a.py\n" + ("a = 1\n" * 120),
                "## b.py\n" + ("b = 2\n" * 80),
                "## c.py\ndef later_file():\n    return 'visible'\n",
            ]
        )
        completed = action.with_status(
            "completed",
            result={"paths": ["a.py", "b.py", "c.py"], "content": content},
        )

        summary = JobWorkingMemory(job_id="job_1").add_action_result(completed).summarize(max_chars=5000)

        self.assertIn("def later_file():\n    return 'visible'", summary)

    def test_working_memory_serializes_roundtrip(self) -> None:
        action = AgentAction(action_type="search_repo")
        completed = action.with_status("completed", result={"selected_paths": ["a.py"], "context": "ctx"})
        memory = JobWorkingMemory(job_id="job_1").add_action_result(completed)

        loaded = JobWorkingMemory.from_dict(memory.to_dict())

        self.assertEqual(loaded.job_id, "job_1")
        self.assertEqual(loaded.observations[0].paths, ("a.py",))
        self.assertIn("search_repo", loaded.summarize())

    def test_working_memory_truncates_large_outputs(self) -> None:
        action = AgentAction(action_type="read_file")
        completed = action.with_status("completed", result={"content": "x" * 5000})

        memory = JobWorkingMemory(job_id="job_1").add_action_result(completed)

        self.assertLessEqual(len(memory.observations[0].output_excerpt), MAX_READ_OBSERVATION_EXCERPT_CHARS)

    def test_checkpoint_hash_is_stable_sha256_prefix(self) -> None:
        memory = JobWorkingMemory(job_id="job_1").add_checkpoint(phase="review", summary="same")

        checkpoint = memory.semantic_checkpoints[0]

        self.assertEqual(len(checkpoint.state_hash), 12)
        self.assertEqual(checkpoint.state_hash, "78b7977a9745")

    def test_from_dict_bounds_persisted_memory(self) -> None:
        payload = {
            "job_id": "job_1",
            "observations": [
                {"action_id": str(index), "action_type": "read_file", "summary": "s", "output_excerpt": "o"}
                for index in range(40)
            ],
            "facts": [f"fact-{index}" for index in range(40)],
            "open_questions": [f"q-{index}" for index in range(40)],
            "semantic_checkpoints": [
                {"checkpoint_id": str(index), "phase": "p", "summary": "s"} for index in range(30)
            ],
        }

        loaded = JobWorkingMemory.from_dict(payload)

        self.assertEqual(len(loaded.observations), MAX_MEMORY_OBSERVATIONS)
        self.assertEqual(len(loaded.facts), MAX_MEMORY_OBSERVATIONS)
        self.assertEqual(len(loaded.open_questions), MAX_MEMORY_OBSERVATIONS)
        self.assertEqual(len(loaded.semantic_checkpoints), MAX_SEMANTIC_CHECKPOINTS)
        self.assertEqual(loaded.observations[0].action_id, "28")


if __name__ == "__main__":
    unittest.main()
