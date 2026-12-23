"""Seleccion de perfiles y requisitos de evidencia en callers productivos."""

from __future__ import annotations

from typing import Any

from nexo.intent_classifier import IntentClassifier
from nexo.test_evidence_history import current_tests_passed
from nexo.validation_profiles import ValidationProfile, ValidationRequirement, extract_evidence_paths

_EVIDENCE_ACTIONS = {
    ValidationRequirement.VERIFICATION: {"run_tests", "verify_patch"},
    ValidationRequirement.DOCUMENTATION: {"document"},
    ValidationRequirement.ACCESSIBILITY: {"validate_accessibility"},
    ValidationRequirement.SECURITY: {"audit_security"},
    ValidationRequirement.PERFORMANCE: {"profile_performance"},
    ValidationRequirement.PLATFORMS: {"validate_platforms"},
}


def profile_for_turn(
    *, user_input: str, effective_mode: str, route_reason: str, artifact_paths: tuple[str, ...], expects_patch: bool
) -> ValidationProfile:
    intent = IntentClassifier().classify(user_input)
    return ValidationProfile.derive(
        effective_mode=effective_mode,
        route_reason=route_reason,
        expects_patch=expects_patch,
        expected_actions=intent.expected_actions,
        artifact_paths=artifact_paths or tuple(extract_evidence_paths(user_input)),
    )


def job_profile_missing(job, working_memory) -> tuple[str, ...]:
    raw = job.artifacts.get("validation_profile")
    if raw is None:
        return ()
    try:
        profile = ValidationProfile.from_dict(raw)
    except (TypeError, ValueError):
        return ("validation_profile_invalid",)
    observations: tuple[Any, ...] = tuple(getattr(working_memory, "observations", ()) or ())
    missing: list[str] = []
    latest = {item.action_type: item for item in observations}
    successful = [
        item
        for item in latest.values()
        if item.status.upper() in {"PASS", "OK", "COMPLETED", "SUCCESS"} and item.output_excerpt.strip()
    ]
    if profile.requires_patch and not (
        any(item.action_type in {"apply_patch", "repair_patch"} for item in successful)
        or any(isinstance(event, dict) and event.get("event_type") == "patch_applied" for event in job.execution_trace)
    ):
        missing.append("patch")
    if profile.requires_file_evidence:
        # Cualquier lectura exitosa cuenta (no solo la ultima por tipo) y una ruta
        # absoluta observada cubre la relativa del perfil.
        observed_paths = {
            path.replace("\\", "/").casefold()
            for item in observations
            if item.status.upper() in {"PASS", "OK", "COMPLETED", "SUCCESS"} and item.output_excerpt.strip()
            for path in item.paths
        }
        wanted = {path.casefold().removeprefix("./") for path in profile.artifact_paths}
        if not any(seen == path or seen.endswith("/" + path) for seen in observed_paths for path in wanted):
            missing.append("file_evidence")
    for requirement in profile.intent.requirements:
        actions = _EVIDENCE_ACTIONS[requirement.key]
        if requirement.key is ValidationRequirement.VERIFICATION and "run_tests" in profile.intent.expected_actions:
            actions = {"run_tests"}
        evidence = [
            item
            for item in latest.values()
            if item.action_type in actions
            and item.status.upper() in {"PASS", "OK", "COMPLETED", "SUCCESS"}
            and item.output_excerpt.strip()
        ]
        if requirement.key is ValidationRequirement.VERIFICATION:
            # Test evidence is durable per command/cwd/revision, outside the
            # bounded observation window. A later write invalidates the pass.
            evidence = [item for item in evidence if item.action_type != "run_tests"]
            if "run_tests" in actions and current_tests_passed(working_memory):
                continue
        if not evidence:
            missing.append(requirement.key.value)
    return tuple(missing)
