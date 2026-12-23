from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from nexo.agent_runtime import AgentRuntime, JobExecutor, JobStore
from nexo.contracts import ReasoningEffort
from nexo.intent_classifier import IntentClassifier
from nexo.inventory import ProjectInventory
from nexo.job_evaluator import JobObjectiveEvaluator
from nexo.job_memory import JobObservation, JobWorkingMemory
from nexo.jobs import AgentJob
from nexo.objective_evaluator import ObjectiveEvaluator
from nexo.patcher import RepoPatcher
from nexo.project_context import ProjectContextManager
from nexo.response_cycle_flow import ResponseCycleExecutionMixin
from nexo.turn_outcomes import outcome_from_validation
from nexo.validation_profiles import ValidationProfile
from nexo.validator import ResponseValidator


def test_typed_profile_controls_validator_and_turn_outcome(tmp_path):
    (tmp_path / ".git").mkdir()
    (tmp_path / "main.rs").write_text("fn main() {}", encoding="utf-8")
    context = ProjectContextManager(tmp_path, ".nexo_data")
    inventory = ProjectInventory(project_context=context, index_file=context.profile.index_file, max_file_chars=10000)
    inventory.refresh()
    validator = ResponseValidator(project_context=context, inventory=inventory, patcher=RepoPatcher(context))
    profile = ValidationProfile.derive(
        effective_mode="revision",
        route_reason="revision_tecnica",
        expects_patch=False,
        expected_actions=("audit_security",),
        artifact_paths=("main.rs",),
    )
    result = validator.validate(
        user_input="revisa el archivo",
        response="Problema en main.rs:1. Tests pendientes.",
        effective_mode="revision",
        route_reason="revision_tecnica",
        retrieval_paths=("main.rs",),
        validation_profile=profile,
    )
    assert any("seguridad solicitada" in issue for issue in result.issues)
    outcome = outcome_from_validation(
        status=result.status,
        classification=result.classification,
        task_status="blocked",
        awaiting_input=False,
        auto_model=False,
    )
    assert outcome.outcome == "validation_blocked"
    result = validator.validate(
        user_input="revisa el archivo",
        response="Problema de seguridad en main.rs:1. Tests pendientes.",
        effective_mode="revision",
        route_reason="revision_tecnica",
        retrieval_paths=("main.rs",),
        validation_profile=profile,
    )
    assert result.status == "PASS"
    # La fase de produccion deriva el perfil: una revision Rust ya no exige .py.
    task_state = SimpleNamespace(loop_iteration=0, status="running")
    host = SimpleNamespace(
        validator=validator,
        activity_logger=MagicMock(),
        _set_task_state=lambda state, **kw: setattr(state, "status", kw["status"]),
        _append_validation_failure_diagnostic=lambda response, validation: response,
    )
    _, validation, _ = ResponseCycleExecutionMixin._run_validation_loop(
        host,
        response="Problema de seguridad en main.rs:1. Tests pendientes.",
        pipeline_run=SimpleNamespace(task_state=task_state, interpretation=SimpleNamespace(expects_patch=False)),
        route=SimpleNamespace(reason="revision_tecnica", reasoning_effort=ReasoningEffort.MEDIUM),
        user_input="revisa el archivo",
        effective_mode="revision",
        context_text="",
        retrieval_paths=("main.rs",),
        repair_budget=0,
        progress_callback=None,
        stream_callback=None,
        nodes=[],
    )
    assert validation.status == "PASS"


def test_job_profile_prevents_complete_from_generic_tests():
    job = AgentJob(
        job_id="job-profile",
        kind="task",
        objective="ejecuta tests",
        input_query="ejecuta tests",
        artifacts={
            "validation_profile": {
                "task_kind": "change",
                "expected_actions": ["run_tests", "audit_security"],
                "artifact_paths": ["main.rs"],
            }
        },
    )
    memory = JobWorkingMemory(
        job.job_id, observations=(JobObservation("tests", "run_tests", "ok", "returncode: 0", status="PASS"),)
    )
    deterministic = ObjectiveEvaluator().evaluate_job(job, memory)
    assert deterministic.status == "partially_completed"
    assert "security" in deterministic.missing_requirements
    evaluation = JobObjectiveEvaluator().evaluate(job, memory)
    assert evaluation.status == "INCOMPLETE"
    assert "security" in evaluation.missing_items
    memory = replace(
        memory,
        observations=(
            *memory.observations,
            JobObservation("audit", "audit_security", "sin riesgos", "ok", status="PASS"),
        ),
    )
    assert JobObjectiveEvaluator().evaluate(job, memory).status == "COMPLETE"


def test_runtime_keeps_explicit_profile_durable(tmp_path):
    runtime = AgentRuntime(job_store=JobStore(tmp_path / "jobs"), executor=JobExecutor(), data_dir=tmp_path)
    explicit = {
        "task_kind": "change",
        "expected_actions": ["run_tests", "audit_security"],
        "artifact_paths": ["main.rs"],
    }
    job = runtime.create_job(
        kind="task",
        objective="verifica main.rs",
        input_query="verifica",
        artifacts={"expected_actions": ["run_tests", "audit_security"], "validation_profile": explicit},
    )
    stored = runtime.get_job(job.job_id)
    profile = ValidationProfile.from_dict(stored.artifacts["validation_profile"])
    assert profile.artifact_paths == ("main.rs",)
    assert JobObjectiveEvaluator().evaluate(stored, JobWorkingMemory(job.job_id)).missing_items == (
        "verification",
        "security",
    )


@pytest.mark.parametrize(
    ("objective", "kind", "observations"),
    [
        (
            "corrige el bug en app.py",
            "task",
            (
                JobObservation("r", "read_file", "leido", "x", paths=("app.py",)),
                JobObservation("p", "apply_patch", "aplicado", "ok", paths=("app.py",)),
                JobObservation("c", "close_job", "cerrado", "hecho"),
            ),
        ),
        (
            "revisa nexo/core.py y dame riesgos",
            "review",
            (
                JobObservation("r", "read_file", "leido", "x", paths=("C:/repo/nexo/core.py",)),
                JobObservation("c", "close_job", "cerrado", "hecho"),
            ),
        ),
    ],
)
def test_jobs_without_explicit_profile_close_like_before(tmp_path, objective, kind, observations):
    # Regresion: los jobs de codigo o analisis sin perfil explicito cierran igual
    # que antes del cableado; no se deriva un perfil que exija evidencia nueva.
    runtime = AgentRuntime(job_store=JobStore(tmp_path / "jobs"), executor=JobExecutor(), data_dir=tmp_path)
    actions = list(IntentClassifier().classify(objective).expected_actions)
    job = runtime.create_job(
        kind=kind, objective=objective, input_query=objective, artifacts={"expected_actions": actions}
    )
    stored = replace(runtime.get_job(job.job_id), final_result="hecho")
    assert "validation_profile" not in stored.artifacts
    memory = JobWorkingMemory(job.job_id, observations=observations)
    assert JobObjectiveEvaluator().evaluate(stored, memory).status == "COMPLETE"
    assert ObjectiveEvaluator().evaluate_job(stored, memory).status == "completed"


def test_explicit_review_profile_accepts_absolute_observed_path():
    job = AgentJob(
        job_id="job-review-abs",
        kind="review",
        objective="revisa nexo/core.py",
        input_query="revisa",
        final_result="hecho",
        artifacts={
            "validation_profile": {"task_kind": "review", "expected_actions": [], "artifact_paths": ["nexo/core.py"]}
        },
    )
    memory = JobWorkingMemory(
        job.job_id,
        observations=(
            JobObservation("r", "read_file", "leido", "x", paths=(r"C:\repo\nexo\core.py",)),
            JobObservation("l", "read_file", "leido", "y", paths=("README.md",)),
            JobObservation("c", "close_job", "cerrado", "hecho"),
        ),
    )
    assert JobObjectiveEvaluator().evaluate(job, memory).status == "COMPLETE"


def test_fix_job_profile_requires_real_patch_before_completion():
    job = AgentJob(
        job_id="job-fix-profile",
        kind="fix",
        objective="ejecuta tests",
        input_query="corrige",
        artifacts={
            "validation_profile": {"task_kind": "fix", "expected_actions": ["run_tests"], "artifact_paths": ["main.rs"]}
        },
    )
    memory = JobWorkingMemory(
        job.job_id, observations=(JobObservation("tests", "run_tests", "ok", "command: cargo test\nreturncode: 0"),)
    )
    assert JobObjectiveEvaluator().evaluate(job, memory).missing_items == ("patch",)
    memory = replace(
        memory,
        observations=(
            *memory.observations,
            JobObservation("patch", "apply_patch", "aplicado", "ok", paths=("main.rs",)),
        ),
    )
    assert JobObjectiveEvaluator().evaluate(job, memory).status != "COMPLETE"
    memory = replace(
        memory,
        observations=(
            *memory.observations,
            JobObservation("retest", "run_tests", "ok", "command: cargo test\nreturncode: 0"),
        ),
    )
    assert JobObjectiveEvaluator().evaluate(job, memory).status == "COMPLETE"


def test_profile_rejects_stale_security_success():
    job = AgentJob(
        job_id="job-stale-profile",
        kind="task",
        objective="ejecuta tests",
        input_query="verifica",
        artifacts={
            "validation_profile": {
                "task_kind": "change",
                "expected_actions": ["run_tests", "audit_security"],
                "artifact_paths": ["main.rs"],
            }
        },
    )
    memory = JobWorkingMemory(
        job.job_id,
        observations=(
            JobObservation("tests", "run_tests", "ok", "returncode: 0"),
            JobObservation("audit-old", "audit_security", "ok", "ok"),
            JobObservation("audit-new", "audit_security", "fallo", "riesgo", status="FAIL"),
        ),
    )
    assert JobObjectiveEvaluator().evaluate(job, memory).missing_items == ("security",)


def test_implicit_turn_profile_is_advisory_and_keeps_base_outcome(tmp_path):
    (tmp_path / ".git").mkdir()
    (tmp_path / "main.rs").write_text("fn main() {}", encoding="utf-8")
    context = ProjectContextManager(tmp_path, ".nexo_data")
    inventory = ProjectInventory(project_context=context, index_file=context.profile.index_file, max_file_chars=10000)
    inventory.refresh()
    validator = ResponseValidator(project_context=context, inventory=inventory, patcher=RepoPatcher(context))
    profile = ValidationProfile.derive(
        effective_mode="revision",
        route_reason="revision_tecnica",
        expects_patch=False,
        expected_actions=("audit_security",),
        artifact_paths=("main.rs",),
    )
    kwargs = {
        "user_input": "revisa el archivo",
        "response": "Problema en main.rs:1. Tests pendientes.",
        "effective_mode": "revision",
        "route_reason": "revision_tecnica",
        "retrieval_paths": ("main.rs",),
        "validation_profile": profile,
    }
    # Explicito: la cobertura del perfil bloquea.
    assert validator.validate(**kwargs).status == "REVISE"
    # Implicito (derivado del turno): solo informa; no fuerza revision ni outcome parcial.
    advisory = validator.validate(**kwargs, profile_advisory=True)
    assert advisory.status == "PASS"
    assert advisory.classification == ""
