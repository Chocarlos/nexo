from __future__ import annotations

import shutil
import unittest
from pathlib import Path
from uuid import uuid4

from nexo.inventory import ProjectInventory
from nexo.patcher import RepoPatcher
from nexo.project_context import ProjectContextManager
from nexo.validator import ResponseValidator


class ValidatorTests(unittest.TestCase):
    def setUp(self) -> None:
        workspace_root = Path(__file__).resolve().parents[1]
        self.root = workspace_root / ".test_tmp" / f"validator-{uuid4().hex}"
        self.root.mkdir(parents=True, exist_ok=True)
        (self.root / ".git").mkdir(parents=True, exist_ok=True)
        (self.root / "main.py").write_text("from nexo.storage import load\n", encoding="utf-8")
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

    def tearDown(self) -> None:
        shutil.rmtree(self.root, ignore_errors=True)

    def test_validator_flags_missing_patch_in_fix_flow(self) -> None:
        result = self.validator.validate(
            user_input="arregla este traceback en nexo/storage.py",
            response="La causa raiz esta en storage.py pero no incluyo patch.",
            effective_mode="depuracion",
            route_reason="fix_request",
            retrieval_paths=("nexo/storage.py",),
        )

        self.assertTrue(result.requires_revision)
        self.assertTrue(any("path=" in issue or "patch" in issue.lower() for issue in result.issues))

    def test_validator_flags_unresolved_local_imports(self) -> None:
        response = "```python path=nexo/storage.py\nfrom nexo.missing import nope\n\ndef load():\n    return {}\n```\n"

        result = self.validator.validate(
            user_input="corrige nexo/storage.py",
            response=response,
            effective_mode="depuracion",
            route_reason="fix_request",
            retrieval_paths=("nexo/storage.py",),
        )

        self.assertTrue(result.requires_revision)
        self.assertTrue(any("Import local no resuelto" in issue for issue in result.issues))

    def test_validator_revision_requires_risks_tests_and_evidence(self) -> None:
        result = self.validator.validate(
            user_input="haz una revision tecnica",
            response="Revision general: todo bien por ahora.",
            effective_mode="revision",
            route_reason="consulta_general",
            retrieval_paths=("nexo/storage.py",),
        )

        self.assertTrue(result.requires_revision)
        self.assertTrue(any("riesgos o problemas" in issue.lower() for issue in result.issues))
        self.assertTrue(any("tests o validacion" in issue.lower() for issue in result.issues))
        self.assertTrue(any("archivo o linea" in issue.lower() for issue in result.issues))

    def test_validator_revision_accepts_structured_review(self) -> None:
        response = (
            "Hallazgo principal: Riesgo de regresion en nexo/storage.py:12.\n"
            "Problema: el guardado no es atomico en ciertos escenarios.\n"
            "Prueba recomendada: validar roundtrip y fallo parcial con test_storage.py.\n"
            "Verificar tambien nexo/storage.py:24 antes de cerrar.\n"
        )

        result = self.validator.validate(
            user_input="haz una revision tecnica",
            response=response,
            effective_mode="revision",
            route_reason="consulta_general",
            retrieval_paths=("nexo/storage.py", "test_storage.py"),
        )

        self.assertFalse(any("Revision tecnica sin" in issue for issue in result.issues))

    def test_validator_rejects_invalid_structured_patch(self) -> None:
        response = (
            "```json\n"
            "{"
            '"type":"debug_fix",'
            '"diagnosis":"bug",'
            '"root_cause":"cause",'
            '"evidence":[],'
            '"changes":[{"operation":"rename","path":"nexo/storage.py"}],'
            '"verification_steps":[],'
            '"risk_level":"medium"'
            "}\n"
            "```"
        )

        result = self.validator.validate(
            user_input="corrige nexo/storage.py",
            response=response,
            effective_mode="depuracion",
            route_reason="fix_request",
            retrieval_paths=("nexo/storage.py",),
        )

        self.assertTrue(result.requires_revision)
        self.assertTrue(any("evidencia" in issue.lower() for issue in result.issues))
        self.assertTrue(any("new_path" in issue for issue in result.issues))

    def test_validate_written_files_accepts_delete_and_rename_source_paths(self) -> None:
        renamed = self.root / "renamed.py"
        renamed.write_text("print('ok')\n", encoding="utf-8")

        result = self.validator.validate_written_files(
            ("deleted.py", "old_name.py", "renamed.py"),
            allow_missing_paths=("deleted.py", "old_name.py"),
        )

        self.assertEqual(result.status, "PASS")
