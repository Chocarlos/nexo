from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from nexo.tool_evidence import OperationalClaimGuard, ToolEvidenceLedger


class ToolEvidenceLedgerTests(unittest.TestCase):
    def test_secret_shaped_tool_args_and_output_are_absent_from_evidence_jsonl(self) -> None:
        secret = "sk-proj-PR2distinctive_1234567890abcdef"
        with tempfile.TemporaryDirectory() as tmp:
            ledger = ToolEvidenceLedger.for_data_dir(Path(tmp) / "data")
            ledger.record_tool_result(
                tool_name="run_read_only_command",
                input_payload={"arguments": [f"--token={secret}"]},
                status="ok",
                ok=True,
                output=f"tool output token={secret}",
                artifacts={},
            )
            evidence_file = Path(tmp) / "data" / "artifacts" / "tool_evidence.jsonl"
            self.assertNotIn(secret, evidence_file.read_text(encoding="utf-8"))

    def test_records_and_reloads_tool_evidence(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            data_dir = Path(tmp) / ".chatbot_data" / "project"
            ledger = ToolEvidenceLedger.for_data_dir(data_dir)

            record = ledger.record_tool_result(
                tool_name="read_file",
                input_payload={"path": "README.md", "api_key": "sk-abc123456789012345678901"},
                status="ok",
                ok=True,
                output="hello",
                artifacts={"path": "README.md", "chars": 5},
                workspace=Path(tmp),
                source="turn_prepass",
                job_id="job_1",
                mission_id="mission_1",
            )

            self.assertTrue(record.authorizes_operational_claim)
            reloaded = ToolEvidenceLedger.for_data_dir(data_dir)
            recent = reloaded.recent(limit=5)
            self.assertEqual(len(recent), 1)
            self.assertEqual(recent[0].tool_name, "read_file")
            self.assertEqual(recent[0].affected_path, "README.md")
            self.assertEqual(recent[0].job_id, "job_1")
            self.assertNotIn("sk-abc", str(recent[0].sanitized_input))

    def test_summary_separates_registered_used_and_missing_tools(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ledger = ToolEvidenceLedger.for_data_dir(Path(tmp) / "data")
            ledger.record_tool_result(
                tool_name="read_file",
                input_payload={"path": "a.py"},
                status="ok",
                ok=True,
                artifacts={"path": "a.py", "chars": 1},
                workspace=Path(tmp),
                source="agent_runtime",
            )

            summary = ledger.summarize(
                registered_tools=("read_file", "search_repo", "run_tests"),
                required_tools=("read_file", "run_tests"),
            )

            self.assertEqual(summary.used_tools, ("read_file",))
            self.assertEqual(summary.missing_tools, ("run_tests",))
            self.assertEqual(summary.last_success.tool_name, "read_file")  # type: ignore[union-attr]


class OperationalClaimGuardTests(unittest.TestCase):
    def test_blocks_operational_claim_without_evidence(self) -> None:
        decision = OperationalClaimGuard().validate("Lei README.md y ejecute los tests.", None)

        self.assertFalse(decision.allowed)
        self.assertIn("Claims bloqueados", decision.response)
        self.assertIn("lectura", decision.missing_claims[0])

    def test_allows_operational_claim_with_matching_evidence(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ledger = ToolEvidenceLedger.for_data_dir(Path(tmp) / "data")
            ledger.record_tool_result(
                tool_name="read_file",
                input_payload={"path": "README.md"},
                status="ok",
                ok=True,
                artifacts={"path": "README.md", "chars": 100},
                workspace=Path(tmp),
                source="turn_prepass",
                job_id="job_1",
            )

            decision = OperationalClaimGuard().validate("Lei README.md.", ledger, job_id="job_1")

            self.assertTrue(decision.allowed)

    def test_negation_does_not_disable_unrelated_claims(self) -> None:
        response = "No pude ejecutar tests.\nModifique chatbot/core.py."
        decision = OperationalClaimGuard().validate(response, None)

        self.assertFalse(decision.allowed)
        self.assertTrue(any("filesystem" in item for item in decision.missing_claims))


if __name__ == "__main__":
    unittest.main()
