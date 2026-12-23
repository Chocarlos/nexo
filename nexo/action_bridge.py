from __future__ import annotations

from nexo import action_contracts
from nexo import agent_actions as job_actions
from nexo import contracts as turn_contracts
from nexo.action_contracts import ActionKind

TURN_PREPASS_SCOPE = "turn_prepass"
PERSISTENT_JOB_SCOPE = "persistent_job"


_BRIDGE_TURN_NAMES = (
    action_contracts.PREPASS_ACTION_TYPES
    | action_contracts.RUNTIME_ACTION_TYPES
    | set(action_contracts.ACTION_ALIASES)
    | action_contracts.ACTION_KIND_VALUES
)

TURN_TO_JOB_ACTION_NAMES = {name: action_contracts.normalize_action_kind(name) for name in sorted(_BRIDGE_TURN_NAMES)}

_PREFERRED_TURN_NAME_BY_KIND = {
    ActionKind.LIST_DIR.value: "list_directory",
    ActionKind.RETRIEVE_CONTEXT.value: "search_code",
    ActionKind.INSPECT_PROJECT.value: "inspect_inventory",
    ActionKind.EXPAND_DEPENDENCIES.value: "read_dependencies",
    ActionKind.RUN_READ_ONLY_COMMAND.value: "run_safe_command",
    ActionKind.PREVIEW_PATCH.value: "prepare_diff",
    ActionKind.VERIFY_PATCH.value: "validate_patch",
    ActionKind.FINAL_REPORT.value: "emit_report",
    ActionKind.CLOSE_MISSION.value: "stop",
}

JOB_TO_TURN_ACTION_NAMES = {
    name: _PREFERRED_TURN_NAME_BY_KIND.get(action_contracts.normalize_action_kind(name), name)
    for name in sorted(action_contracts.RUNTIME_ACTION_TYPES)
}


def turn_action_to_job_action(action: turn_contracts.AgentAction) -> job_actions.AgentAction:
    try:
        action_type = action_contracts.normalize_action_kind(action.name)
    except ValueError as exc:
        raise ValueError(f"No hay mapeo turn->job para accion agentic: {action.name}") from exc
    if action_type not in action_contracts.RUNTIME_ACTION_TYPES:
        raise ValueError(f"No hay mapeo turn->job para accion agentic: {action.name}")
    confirmation_policy = _risk_level_to_confirmation_policy(action.risk_level)
    return job_actions.AgentAction(
        action_type=action_type,
        args=dict(action.args),
        risk_class=_risk_level_to_risk_class(action.risk_level, action_type=action_type),
        confirmation_policy=confirmation_policy,
        requires_confirmation=action.requires_confirmation or bool(confirmation_policy),
        expected_output=action.expected_output,
    )


def job_action_to_turn_action(action: job_actions.AgentAction) -> turn_contracts.AgentAction:
    try:
        normalized_type = action_contracts.normalize_action_kind(action.action_type)
    except ValueError as exc:
        raise ValueError(f"No hay mapeo job->turn para accion agentic: {action.action_type}") from exc
    name = JOB_TO_TURN_ACTION_NAMES.get(action.action_type) or _PREFERRED_TURN_NAME_BY_KIND.get(
        normalized_type, normalized_type
    )
    if normalized_type not in action_contracts.RUNTIME_ACTION_TYPES:
        raise ValueError(f"No hay mapeo job->turn para accion agentic: {action.action_type}")
    return turn_contracts.AgentAction(
        name=name,
        args=dict(action.args),
        reason="accion importada desde runtime persistente",
        expected_output=action.expected_output,
        risk_level=_risk_class_to_risk_level(action.risk_class, confirmation_policy=action.confirmation_policy),
        requires_confirmation=action.requires_confirmation,
    )


def _risk_level_to_risk_class(risk_level: str, action_type: str = "") -> str:
    raw = str(risk_level or "").strip()
    normalized_class = raw.upper()
    runtime_classes = {
        "READ_ONLY",
        "SANDBOX",
        "FILE_WRITE",
        "FILE_CREATE",
        "FILE_DELETE",
        "SHELL_SAFE",
        "SHELL_BUILD_TOOL",
        "SHELL_GIT_WRITE",
        "SHELL_UNSAFE",
        "CLIPBOARD_READ",
        "WINDOW_READ",
        "SCREEN_CAPTURE",
    }
    if normalized_class in runtime_classes:
        return normalized_class
    normalized = raw.lower()
    if normalized in {"high", "dangerous", "confirm", "confirm_strict", "write"}:
        return _default_risk_for_action(action_type)
    if normalized in {"medium", "sandbox"}:
        return "SANDBOX"
    if normalized in {"low", "read_only", "readonly"}:
        return "READ_ONLY"
    return _default_risk_for_action(action_type)


def _risk_level_to_confirmation_policy(risk_level: str) -> str:
    normalized = str(risk_level or "").strip().lower()
    if normalized == "confirm_strict":
        return "confirm_strict"
    if normalized in {"high", "dangerous", "confirm", "write"}:
        return "confirm"
    if normalized in {"low", "read_only", "readonly", "medium", "sandbox"}:
        return ""
    return "confirm_strict"


def _risk_class_to_risk_level(risk_class: str, confirmation_policy: str = "") -> str:
    policy = str(confirmation_policy or "").strip().lower()
    if policy in {"confirm", "confirm_strict"}:
        return policy
    normalized = str(risk_class or "").strip().upper()
    if normalized in {"CONFIRM_STRICT", "SHELL_UNSAFE", "FILE_DELETE"}:
        return "confirm_strict"
    if normalized in {"CONFIRM", "FILE_WRITE", "FILE_CREATE", "SHELL_GIT_WRITE", "SHELL_BUILD_TOOL"}:
        return "confirm"
    if normalized == "SANDBOX":
        return "medium"
    return "low"


def _default_risk_for_action(action_type: str) -> str:
    if action_type in {
        "read_file",
        "read_many_files",
        "list_dir",
        "search_repo",
        "retrieve_context",
        "inspect_project",
        "refresh_inventory",
        "expand_dependencies",
        "read_related_tests",
        "preview_patch",
        "classify_patch_risk",
        "final_report",
        "close_job",
        "close_mission",
    }:
        return "READ_ONLY"
    if action_type in {"run_tests", "verify_patch"}:
        return "SANDBOX"
    if action_type in {"run_safe_command", "run_read_only_command"}:
        return "SHELL_SAFE"
    if action_type in {"apply_patch", "propose_patch", "repair_patch", "rollback_patch"}:
        return "FILE_WRITE"
    return "FILE_WRITE"
