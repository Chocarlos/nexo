from __future__ import annotations

from nexo.config import RISK_SURFACE_THRESHOLD
from nexo.deep_investigation import EvidenceLedger, is_sensitive_runtime_path
from nexo.pipeline_types import GatheredFile, PipelineExecutionContext, PipelineInterpretation, PipelinePlan

AUTO_DEEP_ANALYSIS_KINDS = {"generate_module", "analisis_estructural"}


def interpret_pipeline_input(path_resolver, user_input: str, route, effective_mode: str) -> PipelineInterpretation:
    stripped = user_input.strip()
    lowered = stripped.lower()
    is_generate = lowered.startswith("/generate ")
    effective_query = stripped[10:].strip() if is_generate else stripped
    lowered_effective = effective_query.lower()

    output_paths = path_resolver.extract_output_paths(effective_query)
    reference_paths = path_resolver.extract_reference_paths(lowered_effective, effective_query)
    target_paths = path_resolver.extract_target_paths(route, effective_query)

    if is_generate or any(
        token in lowered_effective
        for token in [
            "crea un modulo",
            "crea un módulo",
            "crear modulo",
            "crear módulo",
            "nuevo modulo",
            "nuevo módulo",
        ]
    ):
        kind = "generate_module"
        expects_patch = True
    elif route.reason in {"stack_trace_o_error", "fix_request"} or effective_mode == "depuracion":
        kind = "debug_fix"
        expects_patch = True
    elif any(
        token in lowered_effective
        for token in [
            "refactorizacion transversal",
            "refactorización transversal",
            "refactor global",
            "refactoriza todo",
        ]
    ):
        kind = "refactor_global"
        expects_patch = True
    elif any(token in lowered_effective for token in ["refactoriza", "modifica", "actualiza", "edita"]):
        kind = "code_edit"
        expects_patch = True
    elif route.reason == "analisis_estructural":
        kind = "analisis_estructural"
        expects_patch = False
    elif effective_mode == "revision":
        kind = "review"
        expects_patch = False
    else:
        kind = "general"
        expects_patch = False

    return PipelineInterpretation(
        raw_query=user_input,
        effective_query=effective_query,
        kind=kind,
        target_paths=target_paths,
        reference_paths=reference_paths,
        output_paths=output_paths,
        expects_patch=expects_patch,
    )


def plan_pipeline(
    plan_engine,
    interpretation: PipelineInterpretation,
    route,
    effective_mode: str,
    *,
    deep_analysis_enabled: bool,
) -> PipelinePlan:
    read_targets = tuple(dict.fromkeys([*interpretation.target_paths, *interpretation.reference_paths]))
    response_contract = plan_engine.response_contract(interpretation, route, effective_mode)
    return PipelinePlan(
        steps=("interpret", "plan", "gather", "execute", "validate", "respond"),
        read_targets=read_targets,
        subtasks=plan_engine.plan_subtasks(interpretation),
        response_contract=response_contract,
        should_validate=interpretation.kind
        in {"debug_fix", "generate_module", "code_edit", "review", "refactor_global"},
        needs_deep_analysis=deep_analysis_enabled and should_auto_deep_analysis(interpretation),
    )


def build_risk_surface(
    target_paths: tuple[str, ...],
    module_risk_scores: dict[str, float],
    *,
    threshold: float = RISK_SURFACE_THRESHOLD,
) -> str:
    if not target_paths or not module_risk_scores:
        return ""
    rows: list[str] = []
    for target in tuple(dict.fromkeys(path.replace("\\", "/") for path in target_paths if path)):
        score = risk_score_for_path(target, module_risk_scores)
        if score > threshold:
            rows.append(f"- {target}: score={score:.2f}. Tratar cambios como zona historicamente sensible.")
    if not rows:
        return ""
    return "Superficie de riesgo proactiva:\n" + "\n".join(rows)


def contract_check_targets(
    inventory, interpretation: PipelineInterpretation, *, exclude: set[str], limit: int
) -> tuple[str, ...]:
    candidates: list[str] = []
    focus_paths = tuple(
        dict.fromkeys([*interpretation.target_paths, *interpretation.reference_paths, *interpretation.output_paths])
    )
    focus_dirs = {"/".join(path.replace("\\", "/").split("/")[:-1]) for path in focus_paths if "/" in path}
    for entry in inventory.snapshot.files:
        if entry.path in exclude:
            continue
        if entry.category in {"entry_point", "config"} and (
            not focus_dirs or any(entry.path.startswith(f"{directory}/") for directory in focus_dirs if directory)
        ):
            candidates.append(entry.path)
        elif is_sensitive_runtime_path(entry.path) and interpretation.kind in {
            "debug_fix",
            "refactor_global",
            "analisis_estructural",
        }:
            candidates.append(entry.path)
        if len(candidates) >= max(1, limit):
            break
    return tuple(dict.fromkeys(candidates[:limit]))


def should_expand_conditional_depth(
    *,
    context: PipelineExecutionContext,
    all_files: tuple[GatheredFile, ...],
    execution_notes: tuple[str, ...],
) -> tuple[bool, str]:
    score = 0
    reasons: list[str] = []
    files = tuple(item.path for item in all_files)
    if context.strategy and context.strategy.risk_paths:
        score += 2
        reasons.append("riesgo historico")
    if context.interpretation.kind in {"debug_fix", "refactor_global", "analisis_estructural"}:
        score += 1
        reasons.append("tipo de tarea sensible")
    if any(path.startswith("tests/") for path in files):
        score += 1
        reasons.append("tests vinculados")
    if any(is_sensitive_runtime_path(path) for path in files):
        score += 2
        reasons.append("modulo sensible")
    if context.learning_profile and any(
        risk_score_for_path(path, context.learning_profile.module_risk_scores) >= 0.6 for path in files
    ):
        score += 1
        reasons.append("riesgo operativo")
    if any("contrato" in note.lower() or "entry point" in note.lower() for note in execution_notes):
        score += 1
        reasons.append("contratos compartidos")
    if len(files) >= 6:
        score += 1
        reasons.append("evidencia suficiente")
    return score >= 3, ", ".join(reasons[:4]) or "sin senales"


def has_minimum_investigation_coverage(ledger: EvidenceLedger) -> bool:
    if not ledger.inspected_files:
        return False
    if not ledger.hypotheses:
        return False
    return bool(ledger.confirmed_findings or ledger.test_mapping or ledger.architecture_constraints)


def estimate_investigation_confidence(
    *,
    all_files: tuple[GatheredFile, ...],
    execution_notes: tuple[str, ...],
    ledger: EvidenceLedger,
) -> float:
    score = 0.28
    score += min(0.24, len(all_files) * 0.03)
    score += min(0.14, len(ledger.hypotheses) * 0.04)
    score += min(0.14, len(ledger.confirmed_findings) * 0.035)
    score += min(0.10, len(ledger.test_mapping) * 0.03)
    score += min(0.08, len(ledger.architecture_constraints) * 0.04)
    if any("profundidad 4" in note.lower() for note in execution_notes):
        score += 0.04
    return round(max(0.0, min(1.0, score)), 4)


def should_auto_deep_analysis(interpretation: PipelineInterpretation) -> bool:
    return interpretation.kind in AUTO_DEEP_ANALYSIS_KINDS


def risk_score_for_path(path: str, scores: dict[str, float]) -> float:
    normalized = path.replace("\\", "/")
    for candidate, score in scores.items():
        candidate_norm = candidate.replace("\\", "/")
        if (
            normalized == candidate_norm
            or normalized.endswith(f"/{candidate_norm}")
            or candidate_norm.endswith(f"/{normalized}")
        ):
            return float(score)
    return 0.0


def paths_match(left: str, right: str) -> bool:
    left_norm = left.replace("\\", "/").strip().lower()
    right_norm = right.replace("\\", "/").strip().lower()
    return left_norm == right_norm or left_norm.endswith(f"/{right_norm}") or right_norm.endswith(f"/{left_norm}")


def prioritize_targets_by_risk(
    targets: tuple[str, ...],
    *,
    module_risk_scores: dict[str, float],
    limit: int,
) -> tuple[str, ...]:
    if limit <= 0 or not targets:
        return ()
    ordered = sorted(
        targets,
        key=lambda path: (-risk_score_for_path(path, module_risk_scores), path),
    )
    return tuple(ordered[:limit])


def dependency_limit_for_task(task_kind: str) -> int:
    if task_kind == "debug_fix":
        return 3
    if task_kind in {"code_edit", "review", "refactor_global", "analisis_estructural"}:
        return 2
    if task_kind == "generate_module":
        return 0
    return 1
