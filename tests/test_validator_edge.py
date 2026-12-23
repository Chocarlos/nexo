from __future__ import annotations

import shutil
import unittest
from pathlib import Path
from uuid import uuid4

from nexo.inventory import ProjectInventory
from nexo.patcher import RepoPatcher
from nexo.project_context import ProjectContextManager
from nexo.validator import ResponseValidator


class ValidatorEdgeTests(unittest.TestCase):
    def setUp(self) -> None:
        workspace_root = Path(__file__).resolve().parents[1]
        self.root = workspace_root / ".test_tmp" / f"validator-edge-{uuid4().hex}"
        self.root.mkdir(parents=True, exist_ok=True)
        (self.root / ".git").mkdir(parents=True, exist_ok=True)
        (self.root / "chatbot").mkdir(parents=True, exist_ok=True)
        (self.root / "chatbot" / "__init__.py").write_text("", encoding="utf-8")
        (self.root / "chatbot" / "storage.py").write_text("def load():\n    return {}\n", encoding="utf-8")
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

    def tearDown(self) -> None:
        shutil.rmtree(self.root, ignore_errors=True)

    def test_validator_rejects_evasive_response(self) -> None:
        result = self.validator.validate(
            user_input="haz una revision tecnica",
            response="Hay riesgo, pero en general deberia estar bien.",
            effective_mode="revision",
            route_reason="consulta_general",
            retrieval_paths=("chatbot/storage.py", "test_storage.py"),
        )

        self.assertTrue(result.requires_revision)
        self.assertTrue(any("archivo o linea" in issue.lower() for issue in result.issues))
        self.assertTrue(any("tests o validacion" in issue.lower() for issue in result.issues))

    def test_validator_accepts_proper_review(self) -> None:
        result = self.validator.validate(
            user_input="haz una revision tecnica",
            response=(
                "Hallazgo: problema de coherencia en chatbot/storage.py:1.\n"
                "Riesgo: podria romper persistencia bajo concurrencia.\n"
                "Validar con test_storage.py y verificar roundtrip tras fallo parcial.\n"
            ),
            effective_mode="revision",
            route_reason="consulta_general",
            retrieval_paths=("chatbot/storage.py", "test_storage.py"),
        )

        self.assertFalse(result.requires_revision)

    def test_validator_rejects_structured_review_without_supported_evidence(self) -> None:
        result = self.validator.validate(
            user_input="revisa el codigo",
            response="El codigo parece correcto. El modulo principal deberia estar bien.",
            effective_mode="revision",
            route_reason="revision_tecnica",
            retrieval_paths=("chatbot/storage.py",),
            evidence_paths=("chatbot/storage.py",),
        )

        self.assertTrue(result.requires_revision)

    def test_validator_revision_tecnica_route_triggers_grounding(self) -> None:
        result = self.validator.validate(
            user_input="revisa el codigo",
            response=("Revision de chatbot/storage.py:5.\nRiesgo: ninguno detectado.\nTests: verificar con pytest.\n"),
            effective_mode="explicacion",
            route_reason="revision_tecnica",
            retrieval_paths=("chatbot/storage.py",),
            evidence_paths=("chatbot/storage.py",),
        )

        self.assertFalse(result.requires_revision)


if __name__ == "__main__":
    unittest.main()
