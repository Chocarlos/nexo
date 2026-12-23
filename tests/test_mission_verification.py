from __future__ import annotations

import shutil
import unittest
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

from nexo.job_memory import JobObservation, JobWorkingMemory
from nexo.jobs import AgentJob, JobStatus
from nexo.mission_verification import MissionVerifier, propose_delegation_requirements
from nexo.reporting import ReportGenerator
from nexo.subagent_acceptance import (
    DelegationContract,
    DelegationRequirement,
    compute_files_digest,
    new_receipt,
    result_receipt,
)
from nexo.tool_evidence import ToolEvidenceRecord


def _evidence_record(*, tool_name: str, ok: bool, job_id: str = "", mission_id: str = "") -> ToolEvidenceRecord:
    return ToolEvidenceRecord(
        evidence_id=f"evi_{uuid4().hex[:12]}",
        tool_name=tool_name,
        action_type=tool_name,
        source="test",
        workspace=".",
        ok=ok,
        status="ok" if ok else "failed",
        job_id=job_id,
        mission_id=mission_id,
    )


class _FakeEvidenceLedger:
    def __init__(self, records: tuple[ToolEvidenceRecord, ...]) -> None:
        self._records = list(records)

    def recent(self, *, limit: int = 50, job_id: str = "", mission_id: str = "") -> tuple[ToolEvidenceRecord, ...]:
        rows = self._records
        if job_id:
            rows = [row for row in rows if row.job_id == job_id]
        if mission_id:
            rows = [row for row in rows if row.mission_id == mission_id]
        return tuple(rows[-max(1, int(limit or 1)) :])


class _RaisingEvidenceLedger:
    def recent(self, *, limit: int = 50, job_id: str = "", mission_id: str = "") -> tuple[ToolEvidenceRecord, ...]:
        raise OSError("ledger unavailable")


class _InvalidEvidenceLedger:
    def recent(self, *, limit: int = 50, job_id: str = "", mission_id: str = "") -> object:
        return object()


class _NoRecentEvidenceLedger:
    recent = ()


class MissionVerificationTests(unittest.TestCase):
    def setUp(self) -> None:
        workspace_root = Path(__file__).resolve().parents[1]
        self.root = workspace_root / ".test_tmp" / f"verification-{uuid4().hex}"
        self.root.mkdir(parents=True, exist_ok=True)

    def tearDown(self) -> None:
        shutil.rmtree(self.root, ignore_errors=True)

    def _job(self, **kwargs) -> AgentJob:
        base = {
            "job_id": "job_test",
            "kind": "debug",
            "objective": "Corrige router y deja tests pasando",
            "input_query": "fix",
            "status": JobStatus.COMPLETED.value,
            "affected_paths": ("app/router.py",),
        }
        base.update(kwargs)
        return AgentJob(**base)

    def _memory(self, *, tests_returncode: int = 0) -> JobWorkingMemory:
        return JobWorkingMemory(
            "job_x",
            observations=(
                JobObservation("a1", "read_file", "router leido", "ok", ("app/router.py",)),
                JobObservation("a2", "apply_patch", "patch aplicado", "ok", ("app/router.py",)),
                JobObservation("a3", "run_tests", "tests", f"returncode: {tests_returncode}"),
            ),
        )

    def test_report_passes_with_context_patch_tests_and_no_rollback(self) -> None:
        report = MissionVerifier().build_report(self._job(), self._memory())

        self.assertEqual(report.status, "pass")
        self.assertIn("tests_passed", report.passed_criteria)
        self.assertGreaterEqual(report.confidence, 0.8)

    def test_affected_paths_alone_do_not_count_as_patch_evidence(self) -> None:
        memory = JobWorkingMemory(
            "job_x",
            observations=(
                JobObservation("a1", "read_file", "router leido", "ok", ("app/router.py",)),
                JobObservation("a3", "run_tests", "tests", "returncode: 0"),
            ),
        )

        report = MissionVerifier().build_report(self._job(), memory)

        self.assertIn("patch_applied", report.failed_criteria)
        self.assertNotEqual(report.status, "pass")

    def test_final_result_alone_does_not_count_as_close_evidence(self) -> None:
        job = self._job(
            objective="Revisa router",
            final_result="Revise router.py y todo esta bien.",
            artifacts={"expected_actions": ["read_file"]},
        )
        memory = JobWorkingMemory("job_x", observations=())

        report = MissionVerifier().build_report(job, memory)

        self.assertEqual(report.status, "fail")
        self.assertIn("context_read", report.failed_criteria)
        self.assertIn("final_state", report.failed_criteria)

    def test_blocked_read_observation_does_not_count_as_context(self) -> None:
        # R1: una lectura BLOCKED/FAILED registrada en memoria NO demuestra que
        # el contexto se inspecciono y no puede respaldar un final_report.
        job = self._job(
            objective="Revisa router",
            final_result="Revise router.py y todo esta bien.",
            artifacts={"expected_actions": ["read_file"]},
        )
        memory = JobWorkingMemory(
            "job_x",
            observations=(
                JobObservation(
                    "a1", "read_file", "lectura bloqueada", "politica de riesgo", ("app/router.py",), status="BLOCKED"
                ),
                JobObservation("a2", "list_dir", "listado fallido", "permiso denegado", ("app",), status="FAIL"),
                JobObservation("a3", "final_report", "reporte emitido", "reporte", (), status="PASS"),
            ),
        )

        report = MissionVerifier().build_report(job, memory)

        self.assertEqual(report.status, "fail")
        self.assertIn("context_read", report.failed_criteria)
        self.assertIn("final_state", report.failed_criteria)

    def test_read_many_files_success_counts_as_context(self) -> None:
        # Residual adversarial de R1: el planner autonomo emite read_many_files
        # y los jobs autonomos no llevan artifact tool_evidence; una lectura
        # multiple exitosa debe satisfacer context_read.
        job = self._job(
            objective="Revisa el modulo router",
            final_result="Revision lista.",
            artifacts={"expected_actions": ["read_many_files"]},
        )
        memory = JobWorkingMemory(
            "job_x",
            observations=(
                JobObservation(
                    "a1", "read_many_files", "lectura multiple", "3 archivos", ("app/router.py",), status="PASS"
                ),
            ),
        )

        report = MissionVerifier().build_report(job, memory)

        self.assertEqual(report.status, "pass")
        self.assertIn("context_read", report.passed_criteria)

    def test_successful_read_observation_still_counts_as_context(self) -> None:
        # Contraparte de R1: la lectura exitosa sigue contando (sin regresion).
        job = self._job(
            objective="Revisa router",
            final_result="Revise router.py.",
            artifacts={"expected_actions": ["read_file"]},
        )
        memory = JobWorkingMemory(
            "job_x",
            observations=(
                JobObservation("a1", "read_file", "router leido", "contenido", ("app/router.py",), status="PASS"),
            ),
        )

        report = MissionVerifier().build_report(job, memory)

        self.assertEqual(report.status, "pass")
        self.assertIn("context_read", report.passed_criteria)

    def test_failed_tool_evidence_does_not_count_as_context(self) -> None:
        job = self._job(
            objective="Revisa router",
            final_result="No pude revisar router.py.",
            artifacts={
                "expected_actions": ["read_file"],
                "tool_evidence": {
                    "used_tools": ["read_file"],
                    "missing_tools": [],
                    "last_success": None,
                    "last_failure": {"tool_name": "read_file", "status": "failed"},
                },
            },
        )

        report = MissionVerifier().build_report(job, JobWorkingMemory("job_x", observations=()))

        self.assertEqual(report.status, "fail")
        self.assertIn("context_read", report.failed_criteria)

    def test_fabricated_tool_evidence_rejected_when_ledger_has_no_records(self) -> None:
        job = self._job(
            objective="Revisa router",
            final_result="Revise router.py.",
            artifacts={
                "expected_actions": ["read_file"],
                "tool_evidence": {
                    "used_tools": ["read_file"],
                    "missing_tools": [],
                    "last_success": {"tool_name": "read_file", "status": "ok"},
                },
            },
        )
        empty_ledger = _FakeEvidenceLedger(())

        trusted = MissionVerifier().build_report(job, JobWorkingMemory("job_x", observations=()))
        verified = MissionVerifier(tool_evidence_ledger=empty_ledger).build_report(
            job, JobWorkingMemory("job_x", observations=())
        )

        # Sin ledger se conserva el comportamiento historico (artifact confiable).
        self.assertIn("context_read", trusted.passed_criteria)
        # Con ledger, un claim sin registro real detras queda rechazado.
        self.assertIn("context_read", verified.failed_criteria)

    def test_tool_evidence_confirmed_by_ledger_counts_as_context(self) -> None:
        job = self._job(
            objective="Revisa router",
            final_result="Revise router.py.",
            artifacts={
                "expected_actions": ["read_file"],
                "tool_evidence": {
                    "used_tools": ["read_file"],
                    "missing_tools": [],
                    "last_success": {"tool_name": "read_file", "status": "ok"},
                },
            },
        )
        ledger = _FakeEvidenceLedger((_evidence_record(tool_name="read_file", ok=True, job_id="job_test"),))

        report = MissionVerifier(tool_evidence_ledger=ledger).build_report(
            job, JobWorkingMemory("job_x", observations=())
        )

        self.assertIn("context_read", report.passed_criteria)

    def test_tool_evidence_confirmed_by_mission_scope_counts_as_context(self) -> None:
        job = self._job(
            objective="Revisa router",
            final_result="Revise router.py.",
            artifacts={
                "mission_id": "mission_test",
                "expected_actions": ["read_file"],
                "tool_evidence": {
                    "used_tools": ["read_file"],
                    "missing_tools": [],
                    "last_success": {"tool_name": "read_file", "status": "ok"},
                },
            },
        )
        ledger = _FakeEvidenceLedger((_evidence_record(tool_name="read_file", ok=True, mission_id="mission_test"),))

        report = MissionVerifier(tool_evidence_ledger=ledger).build_report(
            job, JobWorkingMemory("job_x", observations=())
        )

        self.assertIn("context_read", report.passed_criteria)

    def test_job_scoped_records_without_context_tool_reject_claim(self) -> None:
        job = self._job(
            objective="Revisa router",
            final_result="Revise router.py.",
            artifacts={
                "expected_actions": ["read_file"],
                "tool_evidence": {
                    "used_tools": ["read_file"],
                    "missing_tools": [],
                    "last_success": {"tool_name": "read_file", "status": "ok"},
                },
            },
        )
        # El job tiene registros propios (sin herramienta de contexto); un registro
        # global de otra ejecucion NO debe avalar el claim: decide el scope estrecho.
        ledger = _FakeEvidenceLedger(
            (
                _evidence_record(tool_name="apply_patch", ok=True, job_id="job_test"),
                _evidence_record(tool_name="read_file", ok=True, job_id="otro_job"),
            )
        )

        report = MissionVerifier(tool_evidence_ledger=ledger).build_report(
            job, JobWorkingMemory("job_x", observations=())
        )

        self.assertIn("context_read", report.failed_criteria)

    def test_ledger_claim_confirmation_fails_closed_on_bad_ledger_shapes(self) -> None:
        job = self._job(
            artifacts={
                "tool_evidence": {
                    "used_tools": ["read_file"],
                    "missing_tools": [],
                    "last_success": {"tool_name": "read_file", "status": "ok"},
                }
            }
        )

        for ledger in (_NoRecentEvidenceLedger(), _RaisingEvidenceLedger(), _InvalidEvidenceLedger()):
            with self.subTest(ledger=type(ledger).__name__):
                verifier = MissionVerifier(tool_evidence_ledger=ledger)
                self.assertFalse(verifier._tool_evidence_used(job, {"read_file"}))

    def test_ledger_does_not_fall_back_from_populated_job_scope_to_global_scope(self) -> None:
        job = self._job(
            artifacts={
                "tool_evidence": {
                    "used_tools": ["read_file"],
                    "missing_tools": [],
                    "last_success": {"tool_name": "read_file", "status": "ok"},
                }
            }
        )
        ledger = _FakeEvidenceLedger(
            (
                _evidence_record(tool_name="apply_patch", ok=True, job_id="job_test"),
                _evidence_record(tool_name="read_file", ok=True),
            )
        )

        verifier = MissionVerifier(tool_evidence_ledger=ledger)

        self.assertFalse(verifier._tool_evidence_used(job, {"read_file"}))

    def test_final_report_counts_as_close_only_with_runtime_evidence(self) -> None:
        job = self._job(objective="Revisa README.md", final_result="Reporte listo.")
        memory = JobWorkingMemory(
            "job_x",
            observations=(
                JobObservation("a1", "read_file", "README leido", "ok", ("README.md",)),
                JobObservation("a2", "final_report", "reporte emitido", "PASS", ()),
            ),
        )

        report = MissionVerifier().build_report(job, memory)

        self.assertEqual(report.status, "pass")
        self.assertIn("final_state", report.passed_criteria)

    def test_report_fails_when_critical_validation_failed(self) -> None:
        job = self._job(artifacts={"validation_report": {"status": "FAILED", "passed": False}})

        report = MissionVerifier().build_report(job, self._memory())

        self.assertEqual(report.status, "fail")
        self.assertIn("validation_not_failed", report.failed_criteria)

    def test_report_is_partial_when_noncritical_test_evidence_is_missing(self) -> None:
        report = MissionVerifier().build_report(self._job(), self._memory(tests_returncode=1))

        self.assertEqual(report.status, "partial")
        self.assertIn("tests_passed", report.failed_criteria)

    def test_rollback_artifact_fails_no_rollback_criterion(self) -> None:
        job = self._job(artifacts={"rolled_back": True})

        report = MissionVerifier().build_report(job, self._memory())

        self.assertEqual(report.status, "fail")
        self.assertIn("no_rollback", report.failed_criteria)

    def test_validation_status_failure_without_passed_flag_is_critical(self) -> None:
        job = self._job(artifacts={"completion_evaluation": {"status": "BLOCKED"}})

        report = MissionVerifier().build_report(job, self._memory())

        self.assertEqual(report.status, "fail")
        self.assertIn("validation_not_failed", report.failed_criteria)

    def test_report_is_blocked_for_pending_sensitive_action(self) -> None:
        job = self._job(
            status=JobStatus.AWAITING_APPROVAL.value,
            artifacts={"pending_action": {"description": "modificar .env", "requires_confirmation": True}},
        )

        report = MissionVerifier().build_report(job, self._memory())

        self.assertEqual(report.status, "blocked")
        self.assertIn("no_pending_approval", report.failed_criteria)

    def test_private_helpers_keep_terminal_action_guidance_specific(self) -> None:
        verifier = MissionVerifier()

        self.assertTrue(verifier._has_pending_approval(self._job(requires_approval=True)))
        self.assertEqual(
            verifier._next_action_for_failed(("no_pending_approval",)),
            "esperar aprobacion explicita",
        )
        self.assertEqual(
            verifier._next_action_for_failed(("unknown",)),
            "replanificar con evidencia adicional",
        )

    def test_formal_mission_report_redacts_secret_evidence(self) -> None:
        job = self._job(objective="Corrige API_KEY=super-secret-token-12345678901234567890")
        report = MissionVerifier().build_report(job, self._memory())

        path = ReportGenerator(data_dir=self.root, workflow_store=None).generate_mission_report(
            job, verification=report
        )

        text = path.read_text(encoding="utf-8")
        self.assertIn("Mission Report", text)
        self.assertNotIn("super-secret-token", text)
        self.assertIn("[REDACTED", text)

    def test_propose_and_freeze_delegation_fallback_and_reference_filtering(self) -> None:
        self.assertIsNone(propose_delegation_requirements("Revisa app/router.py", model_caller=None))

        class _BadJsonCaller:
            def call_model(self, *args, **kwargs):
                return "no-json"

        job = self._job(affected_paths=("app/router.py",))
        (self.root / "app").mkdir(parents=True, exist_ok=True)
        (self.root / "app" / "router.py").write_text("ok = True\n", encoding="utf-8")

        contract_model_fallback = MissionVerifier().freeze_delegation(
            job,
            "Revisa sub/../../escape.py missing.py app/router.py TBD",
            model_caller=_BadJsonCaller(),
            decompose_with_model=True,
            project_root=self.root,
        )
        self.assertEqual(contract_model_fallback.decomposition_source, "deterministic")
        self.assertEqual(contract_model_fallback.requirements[0].required_evidence, "ambiguous")
        self.assertEqual(contract_model_fallback.requirements[0].references, ("app/router.py",))

        refs_without_root = MissionVerifier._extract_objective_references(
            job,
            "Revisa a/../escape.py app/router.py otro.py",
            project_root=None,
        )
        self.assertEqual(refs_without_root, ("app/router.py",))

    def test_ledger_test_records_and_confirmation_edge_cases(self) -> None:
        job_with_mission = SimpleNamespace(job_id="", artifacts={"mission_id": "m1"})
        self.assertEqual(MissionVerifier()._ledger_test_records(job_with_mission), (False, []))  # type: ignore[arg-type]
        self.assertEqual(
            MissionVerifier(tool_evidence_ledger=_NoRecentEvidenceLedger())._ledger_test_records(job_with_mission),  # type: ignore[arg-type]
            (True, []),
        )
        self.assertEqual(
            MissionVerifier(tool_evidence_ledger=_RaisingEvidenceLedger())._ledger_test_records(job_with_mission),  # type: ignore[arg-type]
            (True, []),
        )
        self.assertEqual(
            MissionVerifier(tool_evidence_ledger=_InvalidEvidenceLedger())._ledger_test_records(job_with_mission),  # type: ignore[arg-type]
            (True, []),
        )
        self.assertEqual(
            MissionVerifier(tool_evidence_ledger=_FakeEvidenceLedger(()))._ledger_test_records(job_with_mission),  # type: ignore[arg-type]
            (True, []),
        )

        rows = [
            ToolEvidenceRecord("e1", "read_file", "read_file", "agent_runtime", ".", True, "ok", job_id="job_test"),
            ToolEvidenceRecord(
                "e2", "run_tests", "run_tests", "agent_runtime", ".", False, "failed", outcome="fail", job_id="job_test"
            ),
            ToolEvidenceRecord(
                "e3", "run_tests", "run_tests", "agent_runtime", ".", True, "ok", outcome="fail", job_id="job_test"
            ),
            ToolEvidenceRecord(
                "e4",
                "run_tests",
                "run_tests",
                "agent_runtime",
                ".",
                True,
                "ok",
                outcome="pass",
                command="pytest -q",
                job_id="job_test",
            ),
        ]
        self.assertTrue(
            MissionVerifier._ledger_confirms_test_record({"ledger_evidence_id": "e4", "command": "pytest -q"}, rows)
        )
        self.assertTrue(MissionVerifier._ledger_confirms_test_record({"command": "pytest -q"}, rows))
        self.assertFalse(MissionVerifier._ledger_confirms_test_record({"command": "unittest"}, rows))

    def test_collect_test_candidates_and_evaluation_failure_reasons(self) -> None:
        (self.root / "app").mkdir(parents=True, exist_ok=True)
        (self.root / "app" / "router.py").write_text("x = 1\n", encoding="utf-8")
        digest_before = compute_files_digest(self.root, ("app/router.py",))
        (self.root / "app" / "router.py").write_text("x = 2\n", encoding="utf-8")

        contract = DelegationContract.freeze(
            "job_test",
            "Corrige y corre tests",
            1,
            (DelegationRequirement("test", "Pruebas", "test", ("app/router.py",)),),
            project_root=self.root,
            target_paths=("app/router.py",),
        ).to_dict()

        from nexo.job_memory import memory_from_job
        from nexo.test_evidence_history import history_for_memory

        incomplete_job = self._job(
            artifacts={
                "working_memory": {
                    "job_id": "job_test",
                    "test_history": {"revision": 1, "runs": [], "incomplete": True},
                }
            }
        )
        ok, _, reason, _ = MissionVerifier()._evaluate_test_requirement(
            incomplete_job,
            contract,
            {"task_id": "sub_1"},
            current_digest="",
            expected_patch="",
            history=history_for_memory(memory_from_job(incomplete_job)),
            contract_files_changed=False,
        )
        self.assertFalse(ok)
        self.assertEqual(reason, "test_evidence_unavailable")

        job_no_ledger = self._job(
            artifacts={
                "working_memory": {
                    "job_id": "job_test",
                    "test_history": {"revision": 1, "runs": [], "incomplete": False},
                },
                "subagent_test_evidence": [
                    {
                        "task_id": "other",
                        "delegation_id": contract["delegation_id"],
                        "executor_role": "test_writer",
                        "command": "c",
                        "output": "o",
                        "passed": True,
                        "base_revision": 1,
                        "validation_revision": 1,
                    },
                    {
                        "task_id": "sub_1",
                        "delegation_id": "dlg_other",
                        "executor_role": "test_writer",
                        "command": "c",
                        "output": "o",
                        "passed": True,
                        "base_revision": 1,
                        "validation_revision": 1,
                    },
                ],
            }
        )
        history_ok = history_for_memory(memory_from_job(job_no_ledger))
        receipt_cases = {
            "task_id": "sub_1",
            "test_evidence": [
                {
                    "evidence_id": "bad_role",
                    "executor_role": "worker",
                    "command": "c",
                    "output": "o",
                    "passed": True,
                    "base_revision": 1,
                    "validation_revision": 1,
                },
                {
                    "evidence_id": "no_out",
                    "executor_role": "test_writer",
                    "command": "c",
                    "output": "",
                    "passed": True,
                    "base_revision": 1,
                    "validation_revision": 1,
                },
                {
                    "evidence_id": "failed",
                    "executor_role": "test_writer",
                    "command": "c",
                    "output": "o",
                    "passed": False,
                    "base_revision": 1,
                    "validation_revision": 1,
                },
                {
                    "evidence_id": "stale_files",
                    "executor_role": "test_writer",
                    "command": "c",
                    "output": "o",
                    "passed": True,
                    "base_revision": 1,
                    "validation_revision": 1,
                    "target_paths": ["app/router.py"],
                    "files_digest": digest_before,
                },
            ],
        }
        ok2, _, reason2, statuses2 = MissionVerifier()._evaluate_test_requirement(
            job_no_ledger,
            contract,
            receipt_cases,
            current_digest="",
            expected_patch="",
            history=history_ok,
            contract_files_changed=False,
            project_root=self.root,
        )
        self.assertFalse(ok2)
        self.assertEqual(reason2, "stale_test_evidence")
        self.assertEqual(len(statuses2), 4)

        empty_id_ledger = _FakeEvidenceLedger(
            (
                ToolEvidenceRecord(
                    "",
                    "run_tests",
                    "run_tests",
                    "parent",
                    ".",
                    True,
                    "ok",
                    outcome="pass",
                    command="pytest -q",
                    output_excerpt="1 passed",
                    job_id="job_test",
                ),
            )
        )
        ok3, _, reason3, _ = MissionVerifier(tool_evidence_ledger=empty_id_ledger)._evaluate_test_requirement(
            job_no_ledger,
            contract,
            {"task_id": "sub_1"},
            current_digest="",
            expected_patch="",
            history=history_ok,
            contract_files_changed=False,
        )
        self.assertFalse(ok3)
        self.assertEqual(reason3, "test_evidence_unavailable")

        # Parent fallback from ledger: denied when history run failed, accepted when clean and deduplicated
        cmd_digest = "a" * 64
        job_hist_fail = self._job(
            artifacts={
                "working_memory": {
                    "job_id": "job_test",
                    "test_history": {
                        "revision": 1,
                        "runs": [{"command_digest": cmd_digest, "action_id": "a1", "revision": 1, "passed": False}],
                        "incomplete": False,
                    },
                }
            }
        )
        ledger = _FakeEvidenceLedger(
            (
                ToolEvidenceRecord(
                    "e_read", "read_file", "read_file", "agent_runtime", ".", True, "ok", job_id="job_test"
                ),
                ToolEvidenceRecord(
                    "e_bad_rev",
                    "run_tests",
                    "run_tests",
                    "agent_runtime",
                    ".",
                    True,
                    "ok",
                    outcome="pass",
                    command="pytest",
                    output_excerpt="1 passed",
                    sanitized_input={"base_revision": "bad"},
                    job_id="job_test",
                ),
                ToolEvidenceRecord(
                    "e_dup",
                    "run_tests",
                    "run_tests",
                    "agent_runtime",
                    ".",
                    True,
                    "ok",
                    outcome="pass",
                    command="pytest",
                    output_excerpt="1 passed",
                    job_id="job_test",
                ),
                ToolEvidenceRecord(
                    "e_parent",
                    "run_tests",
                    "run_tests",
                    "parent",
                    ".",
                    True,
                    "ok",
                    outcome="pass",
                    command="pytest",
                    output_excerpt="1 passed",
                    job_id="job_test",
                ),
            )
        )
        verifier = MissionVerifier(tool_evidence_ledger=ledger)
        hist_fail = history_for_memory(memory_from_job(job_hist_fail))
        candidates_skipped = verifier._collect_test_candidates(
            job_hist_fail,
            contract,
            {
                "task_id": "sub_1",
                "test_evidence": [
                    {
                        "evidence_id": "e_unconfirmed",
                        "executor_role": "test_writer",
                        "command": "pytest",
                        "output": "ok",
                        "passed": True,
                        "base_revision": 1,
                        "validation_revision": 1,
                    }
                ],
            },
            current_digest="",
            history=hist_fail,
            has_ledger=True,
            ledger_rows=list(ledger.recent(job_id="job_test")),
        )
        self.assertEqual(len(candidates_skipped), 1)
        ok_unconf, _, reason_unconf, _ = verifier._evaluate_test_requirement(
            job_hist_fail,
            contract,
            {
                "task_id": "sub_1",
                "test_evidence": [
                    {
                        "evidence_id": "e_unconfirmed",
                        "ledger_evidence_id": "e_missing_ledger",
                        "executor_role": "test_writer",
                        "command": "pytest -k unconfirmed",
                        "output": "ok",
                        "passed": True,
                        "base_revision": 1,
                        "validation_revision": 1,
                    }
                ],
            },
            current_digest="",
            expected_patch="",
            history=hist_fail,
            contract_files_changed=False,
        )
        self.assertFalse(ok_unconf)
        self.assertEqual(reason_unconf, "test_evidence_unavailable")

        ok_hfail, _, reason_hfail, _ = MissionVerifier()._evaluate_test_requirement(
            job_hist_fail,
            contract,
            {
                "task_id": "sub_1",
                "test_evidence": [
                    {
                        "evidence_id": "e_ok",
                        "executor_role": "test_writer",
                        "command": "pytest",
                        "output": "ok",
                        "passed": True,
                        "base_revision": 1,
                        "validation_revision": 1,
                    }
                ],
            },
            current_digest="",
            expected_patch="",
            history=hist_fail,
            contract_files_changed=False,
        )
        self.assertFalse(ok_hfail)
        self.assertEqual(reason_hfail, "test_failed")

        receipt_with_dup = {
            "task_id": "sub_1",
            "test_evidence": [
                {
                    "evidence_id": "e_dup",
                    "ledger_evidence_id": "e_dup",
                    "executor_role": "test_writer",
                    "command": "pytest",
                    "output": "ok",
                    "passed": True,
                    "base_revision": 1,
                    "validation_revision": 1,
                }
            ],
        }
        job_hist_pass = self._job(
            artifacts={
                "working_memory": {
                    "job_id": "job_test",
                    "test_history": {
                        "revision": 1,
                        "runs": [{"command_digest": cmd_digest, "action_id": "a1", "revision": 1, "passed": True}],
                        "incomplete": False,
                    },
                }
            }
        )
        cands_ok = verifier._collect_test_candidates(
            job_hist_pass,
            contract,
            receipt_with_dup,
            current_digest="",
            history=history_for_memory(memory_from_job(job_hist_pass)),
            has_ledger=True,
            ledger_rows=list(ledger.recent(job_id="job_test")),
        )
        self.assertEqual([c["evidence_id"] for c in cands_ok], ["e_dup", "e_parent"])

    def test_delegation_verdicts_and_legacy_receipt_defensive_branches(self) -> None:
        verifier = MissionVerifier()
        contract = DelegationContract.freeze(
            "job_v",
            "Revisa y parchea",
            0,
            (
                DelegationRequirement("R1", "Revisa", "review"),
                DelegationRequirement("R2", "Parche", "patch"),
            ),
        )
        contract_dict = contract.to_dict()
        initial = new_receipt(contract, (("sub_1", "reviewer"),))["tasks"][0]
        job = self._job(job_id="job_v")

        not_delivered = verifier.delegation_verdicts(
            job,
            contract_dict,
            {**initial, "requirement_verdicts": "invalid"},
            {"R1": ("accepted", "ok")},
        )
        self.assertEqual(not_delivered["requirement_verdicts"]["R1"]["unavailable"], "not_delivered")

        delivered = result_receipt(initial, {"status": "completed", "delivery_state": "delivered", "summary": "ok"})
        patch_missing = verifier.delegation_verdicts(
            job,
            contract_dict,
            {**delivered, "requirement_verdicts": {"R2": "invalid"}},
            {"R2": ("accepted", "ok")},
        )
        self.assertEqual(patch_missing["requirement_verdicts"]["R2"]["unavailable"], "patch_missing")

        stale_job = self._job(
            job_id="job_v",
            artifacts={
                "working_memory": {"job_id": "job_v", "test_history": {"revision": 2, "runs": [], "incomplete": False}}
            },
        )
        stale_verdict = verifier.delegation_verdicts(stale_job, contract_dict, delivered, {"R1": ("accepted", "ok")})
        self.assertEqual(stale_verdict["requirement_verdicts"]["R1"]["unavailable"], "stale_delivery")

        class _EmptyStore:
            def list_delegations(self, job_id: str) -> list[str]:
                return []

        legacy_only_bad = self._job(artifacts={"subagent_results": ["not-a-dict"]})
        self.assertEqual(verifier.read_delegation_receipts(_EmptyStore(), legacy_only_bad), [])

        ledger = _FakeEvidenceLedger((_evidence_record(tool_name="read_file", ok=True, mission_id="m_scope"),))
        verifier_with_ledger = MissionVerifier(tool_evidence_ledger=ledger)
        job_meta = self._job(
            artifacts={
                "mission_id": "m_scope",
                "tool_evidence": {
                    "used_tools": [],
                    "missing_tools": ["apply_patch"],
                    "last_success": {"tool_name": "other"},
                },
                "actions": [{"action_type": "apply_patch", "status": "failed"}],
            },
        )
        ev = verifier_with_ledger._evidence(job_meta, JobWorkingMemory("job_x"))
        self.assertIn("tool_evidence.missing=apply_patch", ev)
        self.assertFalse(verifier_with_ledger._patch_evidence(job_meta, JobWorkingMemory("job_x")))
        self.assertFalse(verifier_with_ledger._tool_evidence_used(job_meta, {"read_file"}))
        job_mission_only = SimpleNamespace(job_id="", artifacts={"mission_id": "m_scope"})
        self.assertTrue(
            verifier_with_ledger._ledger_confirms_tool(ledger, job_mission_only, "read_file", {"read_file"})
        )  # type: ignore[arg-type]

        blocked_report = verifier.build_report(self._job(status=JobStatus.BLOCKED.value), self._memory())
        self.assertEqual(blocked_report.status, "blocked")
        persisted = blocked_report.persist(self.root / "reports" / "verification.json")
        self.assertTrue(persisted.is_file())


if __name__ == "__main__":
    unittest.main()
