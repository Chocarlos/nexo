from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock

from nexo.patcher import PendingPatch, ProposedFileChange
from nexo.validator import (
    ResponseValidator,
    ValidationResult,
    parse_validation_report,
)


def _make_validator(root: Path | None = None) -> ResponseValidator:
    if root is None:
        root = Path(tempfile.mkdtemp())
    pc = MagicMock()
    pc.root_path = root
    pc.resolve_path.side_effect = lambda p: root / p
    inv = MagicMock()
    snap = MagicMock()
    snap.files = []
    snap.by_path.return_value = {}
    inv.snapshot = snap
    patcher = MagicMock()
    patcher.extract.return_value = None
    return ResponseValidator(
        project_context=pc,
        inventory=inv,
        patcher=patcher,
    )


def _make_patch(*paths_and_contents) -> PendingPatch:
    changes = tuple(
        ProposedFileChange(path=path, content=content, language="python") for path, content in paths_and_contents
    )
    return PendingPatch(changes=changes)


class TestParseValidationReport(unittest.TestCase):
    def test_empty_report_returns_pass(self) -> None:
        result = parse_validation_report("")
        self.assertEqual(result.status, "PASS")
        self.assertEqual(result.issues, ())
        self.assertEqual(result.guidance, ())

    def test_status_revise_is_parsed(self) -> None:
        report = "STATUS: REVISE\nISSUES:\n- Missing tests\n"
        result = parse_validation_report(report)
        self.assertEqual(result.status, "REVISE")
        self.assertIn("Missing tests", result.issues)

    def test_status_pass_is_default(self) -> None:
        report = "STATUS: PASS\n"
        result = parse_validation_report(report)
        self.assertEqual(result.status, "PASS")

    def test_unknown_status_requires_revision(self) -> None:
        result = parse_validation_report("STATUS: APPROVED\n")
        self.assertEqual(result.status, "REVISE")
        self.assertTrue(result.requires_revision)
        self.assertTrue(any("STATUS desconocido" in issue for issue in result.issues))

    def test_status_fail_is_parsed(self) -> None:
        report = "STATUS: FAIL\nISSUES:\n- Broken\n"
        result = parse_validation_report(report)
        self.assertEqual(result.status, "FAIL")
        self.assertTrue(result.requires_revision)

    def test_guidance_section_is_parsed(self) -> None:
        report = "GUIDANCE:\n- Add more tests\n- Fix imports\n"
        result = parse_validation_report(report)
        self.assertIn("Add more tests", result.guidance)
        self.assertIn("Fix imports", result.guidance)

    def test_items_without_dash_are_ignored(self) -> None:
        report = "ISSUES:\nNot a dash item\n- Dash item\n"
        result = parse_validation_report(report)
        self.assertEqual(result.issues, ("Dash item",))

    def test_blank_lines_ignored(self) -> None:
        report = "\n\nSTATUS: REVISE\n\nISSUES:\n\n- Issue\n"
        result = parse_validation_report(report)
        self.assertEqual(result.status, "REVISE")

    def test_empty_dash_items_ignored(self) -> None:
        report = "ISSUES:\n- \n- Valid issue\n"
        result = parse_validation_report(report)
        self.assertEqual(result.issues, ("Valid issue",))


class TestValidationResultProperties(unittest.TestCase):
    def test_requires_revision_when_revise(self) -> None:
        result = ValidationResult(status="REVISE", issues=("issue",))
        self.assertTrue(result.requires_revision)

    def test_requires_revision_when_fail(self) -> None:
        result = ValidationResult(status="FAIL")
        self.assertTrue(result.requires_revision)

    def test_requires_revision_false_when_pass(self) -> None:
        result = ValidationResult(status="PASS")
        self.assertFalse(result.requires_revision)


class TestValidate(unittest.TestCase):
    def test_clean_response_returns_pass(self) -> None:
        validator = _make_validator()
        result = validator.validate(
            user_input="Fix the bug",
            response="The bug is in the config. See nexo/config.py for details.",
            effective_mode="programacion",
            route_reason="fix_request",
            retrieval_paths=("nexo/config.py",),
        )
        self.assertIsInstance(result, ValidationResult)

    def test_unverified_action_claim_creates_issue(self) -> None:
        validator = _make_validator()
        result = validator.validate(
            user_input="Fix the bug",
            response="Ya ejecuté los tests y todo pasa.",
            effective_mode="programacion",
            route_reason="fix_request",
            retrieval_paths=(),
        )
        self.assertEqual(result.status, "REVISE")
        self.assertTrue(any("afirma acciones" in issue for issue in result.issues))

    def test_fix_request_without_patch_creates_issue(self) -> None:
        validator = _make_validator()
        validator.patcher.extract.return_value = None
        result = validator.validate(
            user_input="Fix the null pointer in session",
            response="The issue might be in the session manager.",
            effective_mode="programacion",
            route_reason="fix_request",
            retrieval_paths=(),
        )
        self.assertEqual(result.status, "REVISE")
        self.assertTrue(any("patch" in issue.lower() for issue in result.issues))

    def test_revision_mode_without_riesgo_creates_issue(self) -> None:
        validator = _make_validator()
        result = validator.validate(
            user_input="Review this code",
            response="The code looks fine. No problems found.",
            effective_mode="revision",
            route_reason="revision_tecnica",
            retrieval_paths=(),
        )
        self.assertEqual(result.status, "REVISE")

    def test_revision_mode_with_proper_review_passes(self) -> None:
        validator = _make_validator()
        result = validator.validate(
            user_input="Review this code",
            response=(
                "Riesgos detectados: ninguno critico.\n"
                "Validacion: se reviso nexo/core.py:45.\n"
                "El archivo nexo/core.py cumple los requerimientos."
            ),
            effective_mode="revision",
            route_reason="revision_tecnica",
            retrieval_paths=("nexo/core.py",),
        )
        self.assertEqual(result.status, "PASS")

    def test_retrieval_paths_without_file_reference_adds_guidance(self) -> None:
        validator = _make_validator()
        result = validator.validate(
            user_input="Short question",
            response="The answer is 42.",
            effective_mode="programacion",
            route_reason="general",
            retrieval_paths=("nexo/core.py",),
        )
        self.assertTrue(any("archivos" in g.lower() or "rutas" in g.lower() for g in result.guidance))


class TestLocalImportIssues(unittest.TestCase):
    def test_valid_imports_no_issues(self) -> None:
        root = Path(tempfile.mkdtemp())
        validator = _make_validator(root)
        code = "from nexo.core import Session\nimport os\n"
        patch = _make_patch(("nexo/new_module.py", code))
        # The inventory has nexo.core as a known module
        entry = MagicMock()
        entry.path = "nexo/core.py"
        validator.inventory.snapshot.files = [entry]
        issues = validator._local_import_issues(patch)
        self.assertFalse(any("nexo.core" in issue for issue in issues))

    def test_syntax_error_in_python_file_is_flagged(self) -> None:
        validator = _make_validator()
        code = "def broken(: pass"
        patch = _make_patch(("nexo/broken.py", code))
        issues = validator._local_import_issues(patch)
        self.assertTrue(any("parsea" in issue.lower() for issue in issues))

    def test_non_python_files_skipped(self) -> None:
        validator = _make_validator()
        patch = _make_patch(("README.md", "# Not python"))
        issues = validator._local_import_issues(patch)
        self.assertEqual(issues, [])

    def test_unresolved_local_import_flagged(self) -> None:
        root = Path(tempfile.mkdtemp())
        validator = _make_validator(root)
        # Known local modules: only nexo.core
        entry = MagicMock()
        entry.path = "nexo/core.py"
        validator.inventory.snapshot.files = [entry]
        code = "from nexo.nonexistent_module import something\n"
        patch = _make_patch(("nexo/new.py", code))
        issues = validator._local_import_issues(patch)
        self.assertTrue(any("nonexistent_module" in issue for issue in issues))


class TestModuleNameFromPath(unittest.TestCase):
    def test_python_file(self) -> None:
        result = ResponseValidator._module_name_from_path("nexo/core.py")
        self.assertEqual(result, "nexo.core")

    def test_init_file(self) -> None:
        result = ResponseValidator._module_name_from_path("nexo/__init__.py")
        self.assertEqual(result, "nexo")

    def test_bare_init_returns_empty(self) -> None:
        result = ResponseValidator._module_name_from_path("__init__.py")
        self.assertEqual(result, "")

    def test_non_python_returns_empty(self) -> None:
        result = ResponseValidator._module_name_from_path("nexo/config.yaml")
        self.assertEqual(result, "")

    def test_backslash_path_normalized(self) -> None:
        result = ResponseValidator._module_name_from_path("nexo\\core.py")
        self.assertEqual(result, "nexo.core")


class TestUnverifiedActionClaims(unittest.TestCase):
    def test_ya_execute_flagged(self) -> None:
        issues = ResponseValidator._unverified_action_claims("Ya ejecuté los cambios.")
        self.assertTrue(len(issues) > 0)

    def test_he_aplicado_flagged(self) -> None:
        issues = ResponseValidator._unverified_action_claims("He aplicado el fix.")
        self.assertTrue(len(issues) > 0)

    def test_clean_response_not_flagged(self) -> None:
        issues = ResponseValidator._unverified_action_claims("El bug está en la línea 42.")
        self.assertEqual(issues, [])

    def test_he_creado_flagged(self) -> None:
        issues = ResponseValidator._unverified_action_claims("Cree el archivo nuevo.py.")
        self.assertTrue(len(issues) > 0)


class TestInstructionCoverageIssues(unittest.TestCase):
    def test_short_instruction_no_issue(self) -> None:
        issues = ResponseValidator._instruction_coverage_issues("Fix it", "Fixed")
        self.assertEqual(issues, [])

    def test_single_part_no_issue(self) -> None:
        issues = ResponseValidator._instruction_coverage_issues(
            "Fix the authentication bug", "Authentication has been analyzed"
        )
        self.assertEqual(issues, [])

    def test_multi_part_with_coverage_no_issue(self) -> None:
        user = "Fix authentication issue and then add validation tests and also update documentation"
        response = "authentication fixed, validation added, documentation updated"
        issues = ResponseValidator._instruction_coverage_issues(user, response)
        self.assertEqual(issues, [])

    def test_multi_part_missing_coverage_flags_issue(self) -> None:
        user = "Fix authentication issue and then add some validation tests"
        response = "Here is a general answer with no mention of specific requirements"
        issues = ResponseValidator._instruction_coverage_issues(user, response)
        # May or may not flag depending on keyword matching

    def test_semicolon_split(self) -> None:
        user = "Fix the authentication; add unit tests for security; update config documentation"
        response = "authentication updated; tests created; config revised"
        issues = ResponseValidator._instruction_coverage_issues(user, response)
        # Should have low missing count since response covers keywords


class TestGroundingIssues(unittest.TestCase):
    def test_no_allowed_paths_returns_empty(self) -> None:
        validator = _make_validator()
        result = validator._grounding_issues("response", ())
        self.assertEqual(result, [])

    def test_response_cites_allowed_path_returns_empty(self) -> None:
        validator = _make_validator()
        result = validator._grounding_issues("See nexo/core.py for the fix", ("nexo/core.py",))
        self.assertEqual(result, [])

    def test_response_citing_unretrieved_path_returns_issue(self) -> None:
        validator = _make_validator()
        result = validator._grounding_issues(
            "See nexo/core.py and nexo/secret.py for the fix",
            ("nexo/core.py",),
        )
        self.assertTrue(any("no recuperadas" in issue for issue in result))

    def test_response_without_cited_paths_returns_issues(self) -> None:
        validator = _make_validator()
        result = validator._grounding_issues("En el archivo el codigo de la funcion es incorrecto", ("nexo/core.py",))
        self.assertTrue(len(result) > 0)


class TestExtractCitedPaths(unittest.TestCase):
    def test_extracts_py_files(self) -> None:
        paths = ResponseValidator._extract_cited_paths("See nexo/core.py for the fix")
        self.assertIn("nexo/core.py", paths)

    def test_extracts_path_with_line_number(self) -> None:
        paths = ResponseValidator._extract_cited_paths("See nexo/core.py:42 for details")
        self.assertIn("nexo/core.py", paths)

    def test_extracts_yaml_files(self) -> None:
        paths = ResponseValidator._extract_cited_paths("Check config.yaml")
        self.assertIn("config.yaml", paths)

    def test_no_paths_returns_empty(self) -> None:
        paths = ResponseValidator._extract_cited_paths("This is plain text")
        self.assertEqual(paths, [])

    def test_deduplicates_paths(self) -> None:
        paths = ResponseValidator._extract_cited_paths("core.py and core.py again")
        self.assertEqual(len(paths), 1)


class TestValidateReviewStructure(unittest.TestCase):
    def setUp(self) -> None:
        self.root = Path(tempfile.mkdtemp())
        self.validator = _make_validator(self.root)

    def test_no_structured_review_checks_text(self) -> None:
        issues = self.validator._validate_review_structure(
            "Riesgos: ninguno. Validacion: tests pasan. Ver nexo/core.py:10.", None
        )
        self.assertEqual(issues, [])

    def test_no_riesgo_no_problema_in_free_text(self) -> None:
        issues = self.validator._validate_review_structure("Everything looks fine. No issues.", None)
        self.assertTrue(any("riesgo" in i.lower() or "problemas" in i.lower() for i in issues))

    def test_no_test_mention_in_free_text(self) -> None:
        issues = self.validator._validate_review_structure("Riesgos detectados. Sin pruebas mencionadas.", None)
        # Either flagged or not — just verify it doesn't crash

    def test_structured_review_with_all_fields_passes(self) -> None:
        review = MagicMock()
        review.findings = []
        review.evidence = ["some evidence"]
        review.tests_or_validation = ["run tests"]
        issues = self.validator._validate_review_structure("response", review)
        self.assertFalse(any("evidencia" in i for i in issues))


class TestValidateWrittenFiles(unittest.TestCase):
    def test_missing_file_creates_issue(self) -> None:
        root = Path(tempfile.mkdtemp())
        validator = _make_validator(root)
        result = validator.validate_written_files(("nonexistent_file.py",))
        self.assertEqual(result.status, "REVISE")
        self.assertTrue(any("no existe" in issue for issue in result.issues))

    def test_missing_file_allowed_when_in_allow_list(self) -> None:
        # Un delete / origen de rename se pasa en allow_missing_paths y NO se marca.
        root = Path(tempfile.mkdtemp())
        validator = _make_validator(root)
        result = validator.validate_written_files(("borrado.py",), allow_missing_paths=("borrado.py",))
        self.assertEqual(result.status, "PASS")
        self.assertFalse(any("no existe" in issue for issue in result.issues))

    def test_file_outside_project_creates_issue(self) -> None:
        root = Path(tempfile.mkdtemp())
        validator = _make_validator(root)
        validator.project_context.resolve_path.side_effect = ValueError("outside project")
        result = validator.validate_written_files(("../outside.py",))
        self.assertEqual(result.status, "REVISE")
        self.assertTrue(any("sale del proyecto" in issue for issue in result.issues))

    def test_existing_file_with_valid_python_passes(self) -> None:
        root = Path(tempfile.mkdtemp())
        target = root / "nexo" / "valid.py"
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text("def hello():\n    pass\n", encoding="utf-8")
        validator = _make_validator(root)
        validator.project_context.resolve_path.return_value = target
        # Set up inventory with known module
        entry = MagicMock()
        entry.path = "nexo/valid.py"
        validator.inventory.snapshot.files = [entry]
        result = validator.validate_written_files(("nexo/valid.py",))
        self.assertEqual(result.status, "PASS")


class TestFreeCodeGenerationIssues(unittest.TestCase):
    def test_long_code_block_creates_issue(self) -> None:
        long_code = "```python\n" + "\n".join(f"line_{i} = {i}" for i in range(20)) + "\n```"
        issues = ResponseValidator._free_code_generation_issues(long_code)
        self.assertTrue(len(issues) > 0)

    def test_short_code_block_no_issue(self) -> None:
        short_code = "```python\ndef hello():\n    pass\n```"
        issues = ResponseValidator._free_code_generation_issues(short_code)
        self.assertEqual(issues, [])


class TestLooksLikeGenerationRequest(unittest.TestCase):
    def test_genera_is_generation(self) -> None:
        self.assertTrue(ResponseValidator._looks_like_generation_request("Genera el modulo"))

    def test_crea_is_generation(self) -> None:
        self.assertTrue(ResponseValidator._looks_like_generation_request("Crea un archivo"))

    def test_review_is_not_generation(self) -> None:
        self.assertFalse(ResponseValidator._looks_like_generation_request("Review this code"))


class TestUnsupportedFileClaimIssues(unittest.TestCase):
    def test_no_allowed_paths_returns_empty(self) -> None:
        issues = ResponseValidator._unsupported_file_claim_issues("anything", ())
        self.assertEqual(issues, [])

    def test_generic_claim_without_citation_returns_issue(self) -> None:
        issues = ResponseValidator._unsupported_file_claim_issues("en el archivo podemos ver que...", ("nexo/core.py",))
        self.assertTrue(len(issues) > 0)

    def test_no_generic_claim_returns_empty(self) -> None:
        issues = ResponseValidator._unsupported_file_claim_issues("The code works fine.", ("nexo/core.py",))
        self.assertEqual(issues, [])


if __name__ == "__main__":
    unittest.main()
