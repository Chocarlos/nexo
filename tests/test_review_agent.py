from __future__ import annotations

import shutil
import unittest
from pathlib import Path
from uuid import uuid4

from nexo.inventory import ProjectInventory
from nexo.patcher import PendingPatch, ProposedFileChange, RepoPatcher
from nexo.project_context import ProjectContextManager
from nexo.review_agent import ReviewAgent
from nexo.validator import ResponseValidator, ValidationResult


class ReviewAgentTests(unittest.TestCase):
    def setUp(self) -> None:
        workspace_root = Path(__file__).resolve().parents[1]
        self.root = workspace_root / ".test_tmp" / f"review-agent-{uuid4().hex}"
        self.root.mkdir(parents=True, exist_ok=True)
        (self.root / ".git").mkdir(parents=True, exist_ok=True)
        (self.root / "nexo").mkdir(parents=True, exist_ok=True)
        (self.root / "nexo" / "__init__.py").write_text("", encoding="utf-8")
        (self.root / "nexo" / "storage.py").write_text("def load():\n    return {}\n", encoding="utf-8")
        self.context = ProjectContextManager(self.root, ".chatbot_data")
        self.inventory = ProjectInventory(
            project_context=self.context,
            index_file=self.context.profile.index_file,
            max_file_chars=10000,
        )
        self.inventory.refresh()
        self.validator = ResponseValidator(
            project_context=self.context,
            inventory=self.inventory,
            patcher=RepoPatcher(self.context),
        )
        self.review_agent = ReviewAgent(validator=self.validator)

    def tearDown(self) -> None:
        shutil.rmtree(self.root, ignore_errors=True)

    def test_review_agent_approves_clean_response(self) -> None:
        decision = self.review_agent.evaluate(
            user_input="explica nexo/storage.py",
            response="El archivo `nexo/storage.py` expone `load()` y devuelve un diccionario.",
            effective_mode="programacion",
            route_reason="consulta_general",
            retrieval_paths=("nexo/storage.py",),
            pending_patch=None,
        )

        self.assertEqual(decision.status, "APPROVE")
        self.assertGreaterEqual(decision.score, 40)

    def test_review_agent_requests_revision_for_medium_quality_patch(self) -> None:
        pending_patch = PendingPatch(
            changes=(
                ProposedFileChange(
                    path="nexo/storage.py",
                    content="from nexo.missing import nope\n\ndef load():\n    return {}\n",
                    language="python",
                ),
            )
        )
        decision = self.review_agent.evaluate(
            user_input="corrige nexo/storage.py",
            response=(
                "Propongo este cambio.\n\n"
                "```python path=nexo/storage.py\n"
                "from nexo.missing import nope\n\n"
                "def load():\n"
                "    return {}\n"
                "```\n"
            ),
            effective_mode="depuracion",
            route_reason="fix_request",
            retrieval_paths=("nexo/storage.py",),
            pending_patch=pending_patch,
        )

        self.assertEqual(decision.status, "REVISE")
        self.assertTrue(decision.notes)

    def test_review_agent_rejects_low_quality_fix_without_patch(self) -> None:
        decision = self.review_agent.evaluate(
            user_input="arregla este traceback en nexo/storage.py",
            response="Creo que hay un error pero no dejo patch.",
            effective_mode="depuracion",
            route_reason="fix_request",
            retrieval_paths=("nexo/storage.py",),
            pending_patch=None,
        )

        self.assertEqual(decision.status, "REJECT")
        self.assertLess(decision.score, 25)

    def test_review_agent_revision_can_coexist_with_pass_validation(self) -> None:
        decision = self.review_agent.evaluate(
            user_input="corrige nexo/storage.py",
            response="La propuesta necesita una revision tecnica adicional.",
            effective_mode="depuracion",
            route_reason="fix_request",
            retrieval_paths=("nexo/storage.py",),
            pending_patch=None,
            validation=ValidationResult(status="PASS"),
        )

        self.assertEqual(decision.validation.status, "PASS")
        self.assertEqual(decision.status, "REVISE")

    def test_review_agent_rejects_fail_validation_without_double_penalty(self) -> None:
        decision = self.review_agent.evaluate(
            user_input="explica nexo/storage.py",
            response="El archivo `nexo/storage.py` expone `load()` y devuelve un diccionario.",
            effective_mode="programacion",
            route_reason="consulta_general",
            retrieval_paths=("nexo/storage.py",),
            pending_patch=None,
            validation=ValidationResult(status="FAIL"),
        )

        self.assertEqual(decision.status, "REJECT")
        self.assertEqual(decision.score, 20)


if __name__ == "__main__":
    unittest.main()
