from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from nexo.tool_evidence import OperationalClaimGuard, ToolEvidenceLedger, _paths_match


class OperationalClaimGuardNegationScopeTests(unittest.TestCase):
    """Regression: the negation check in validate() must be LINE-scoped, never
    response-scoped.

    Original bug (flaw_report.json -> confirmed: "OperationalClaimGuard is fully
    bypassed when any negation phrase appears anywhere in the response"): the
    per-rule guard did `if self.NEGATION_RE.search(response): continue`, scanning
    the ENTIRE response. A single stock negation token anywhere ("no afirmo",
    "sin evidencia", ...) short-circuited every claim rule, so an unsupported
    operational claim slipped through with allowed=True and no ledger backing.

    These tests fail against the response-scoped version and pass against the
    line-scoped fix.
    """

    def test_negation_elsewhere_does_not_excuse_unsupported_claim(self) -> None:
        # Real unsupported claims on their own lines, plus a stock negation token
        # on a DIFFERENT line. The negation must NOT exonerate the claim lines.
        response = "Modifique el archivo config.py y los tests pasaron.\nNo afirmo nada mas sin evidencia."
        decision = OperationalClaimGuard().validate(response, None)

        self.assertFalse(
            decision.allowed,
            "una negacion en otra linea no debe desactivar el guard del claim real",
        )
        # The filesystem-change claim ("Modifique ... config.py") must be flagged.
        self.assertTrue(
            any("filesystem" in item for item in decision.missing_claims),
            f"se esperaba claim de filesystem bloqueado, hubo: {decision.missing_claims}",
        )
        # And the test-execution claim ("los tests pasaron") must be flagged too.
        self.assertTrue(
            any("tests" in item for item in decision.missing_claims),
            f"se esperaba claim de tests bloqueado, hubo: {decision.missing_claims}",
        )

    def test_guarded_response_strips_the_unsupported_claim_line(self) -> None:
        # When blocked, the unsupported claim line must be stripped from the
        # returned response (validate() and _strip_unsupported_claim_lines() must
        # agree on granularity). The fabricated claim text must not survive.
        response = "Modifique el archivo config.py y los tests pasaron.\nNo afirmo nada mas sin evidencia."
        decision = OperationalClaimGuard().validate(response, None)

        self.assertFalse(decision.allowed)
        self.assertIn("Claims bloqueados", decision.response)
        self.assertNotIn(
            "Modifique el archivo config.py y los tests pasaron",
            decision.response,
            "la linea con el claim no soportado debe eliminarse de la respuesta",
        )

    def test_same_line_negation_still_exonerates_that_line(self) -> None:
        # Sanity / lockstep check: a negation on the SAME line as the claim still
        # treats that line as non-claiming (line-scoped semantics), so it is
        # allowed. This guards against an over-correction to response-scoped-OFF.
        response = "Modifique config.py, aunque no afirmo nada sin evidencia."
        decision = OperationalClaimGuard().validate(response, None)

        self.assertTrue(decision.allowed, "negacion en la misma linea exonera ese claim")
        self.assertEqual(decision.missing_claims, ())

    def test_multiple_claims_one_negated_inline_other_not(self) -> None:
        # Two separate claims: one inline-negated (allowed), one not (blocked).
        # The blocked one must still be caught even though a negation token exists.
        response = "Lei README.md, aunque no afirmo nada sin evidencia.\nEjecute los tests y pasaron."
        decision = OperationalClaimGuard().validate(response, None)

        self.assertFalse(decision.allowed)
        self.assertTrue(
            any("tests" in item for item in decision.missing_claims),
            f"el claim de tests no negado debe bloquearse, hubo: {decision.missing_claims}",
        )
        # The inline-negated read claim should NOT be flagged.
        self.assertFalse(
            any("lectura" in item for item in decision.missing_claims),
            f"el claim de lectura negado en linea no debe bloquearse, hubo: {decision.missing_claims}",
        )

    def test_supported_claim_with_negation_elsewhere_is_allowed(self) -> None:
        # With real ledger evidence for the claim, a negation token elsewhere is
        # irrelevant and the claim is allowed (no false positives from the fix).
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

            response = "Lei README.md.\nNo afirmo nada mas sin evidencia."
            decision = OperationalClaimGuard().validate(response, ledger, job_id="job_1")

            self.assertTrue(decision.allowed)
            self.assertEqual(decision.missing_claims, ())

    def test_paths_match_requires_parent_dir_for_specific_claims(self) -> None:
        # R4: un claim con ruta especifica (foo/config.py) no queda respaldado
        # por evidencia de basename puro (config.py): podria ser otro archivo
        # homonimo. Los casos legitimos (abs vs rel, sufijo multi-segmento y
        # claims con drive letter de Windows) siguen casando.
        cases = (
            ("foo/config.py", "config.py", False),
            ("foo/config.py", "bar/config.py", False),
            ("x/config.py", "y/b/config.py", False),
            ("config.py", "bar/config.py", True),
            ("README.md", "c:/repo/README.md", True),
            ("a/b/config.py", "b/config.py", True),
            ("C:/repo/foo/config.py", "foo/config.py", True),
            ("C:\\repo\\foo\\config.py", "foo/config.py", True),
            ("", "config.py", False),
        )
        for claimed, evidence, expected in cases:
            with self.subTest(claimed=claimed, evidence=evidence):
                self.assertEqual(_paths_match(claimed, evidence), expected)

    def test_specific_dir_claim_not_backed_by_basename_evidence(self) -> None:
        # R4 end-to-end: evidencia registrada solo como "config.py" no autoriza
        # el claim "Lei chatbot/config.py." (directorio no demostrado).
        with tempfile.TemporaryDirectory() as tmp:
            ledger = ToolEvidenceLedger.for_data_dir(Path(tmp) / "data")
            ledger.record_tool_result(
                tool_name="read_file",
                input_payload={"path": "config.py"},
                status="ok",
                ok=True,
                artifacts={"path": "config.py", "chars": 10},
                workspace=Path(tmp),
                source="turn_prepass",
                job_id="job_1",
            )

            decision = OperationalClaimGuard().validate("Lei chatbot/config.py.", ledger, job_id="job_1")

            self.assertFalse(decision.allowed)
            self.assertTrue(any("config.py" in item for item in decision.missing_claims))

    def test_file_claim_requires_matching_path_evidence(self) -> None:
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

            decision = OperationalClaimGuard().validate("Lei SECRET.md.", ledger, job_id="job_1")

            self.assertFalse(decision.allowed)
            self.assertTrue(any("SECRET.md" in item for item in decision.missing_claims))

    def test_search_claim_requires_matching_selected_path_evidence(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ledger = ToolEvidenceLedger.for_data_dir(Path(tmp) / "data")
            ledger.record_tool_result(
                tool_name="search_repo",
                input_payload={"query": "README.md"},
                status="ok",
                ok=True,
                artifacts={"selected_paths": ["README.md"]},
                workspace=Path(tmp),
                source="response_cycle",
                job_id="job_1",
            )

            decision = OperationalClaimGuard().validate("Busque SECRET.md en el repo.", ledger, job_id="job_1")

            self.assertFalse(decision.allowed)
            self.assertTrue(any("SECRET.md" in item for item in decision.missing_claims))

    def test_open_and_locate_claims_require_evidence(self) -> None:
        for response in ("Abri README.md y lo vi.", "Localice README.md en la PC."):
            with self.subTest(response=response):
                decision = OperationalClaimGuard().validate(response, None)

                self.assertFalse(decision.allowed)
                self.assertTrue(any("lectura" in item for item in decision.missing_claims))

    def test_passive_test_success_claim_requires_evidence(self) -> None:
        response = "Se ejecutó el validador.\nResultado: PASSED (No errores encontrados)"

        decision = OperationalClaimGuard().validate(response, None)

        self.assertFalse(decision.allowed)
        self.assertTrue(
            any("tests" in item for item in decision.missing_claims),
            f"se esperaba claim de tests bloqueado, hubo: {decision.missing_claims}",
        )
        self.assertNotIn("Resultado: PASSED", decision.response)

    def test_failed_test_evidence_does_not_authorize_passed_claim(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ledger = ToolEvidenceLedger.for_data_dir(Path(tmp) / "data")
            ledger.record_tool_result(
                tool_name="run_tests",
                input_payload={},
                status="failed",
                ok=False,
                artifacts={"command": "python pruebas-nexo/run_checks.py", "returncode": 1},
                output="FAIL",
                workspace=Path(tmp),
                source="agent_runtime",
                job_id="job_1",
            )

            decision = OperationalClaimGuard().validate(
                "Verificacion final OK; Resultado: PASSED.",
                ledger,
                job_id="job_1",
            )

            self.assertFalse(decision.allowed)
            self.assertTrue(any("tests" in item for item in decision.missing_claims))


if __name__ == "__main__":
    unittest.main()
