from __future__ import annotations

from enum import Enum


class ActionKind(str, Enum):
    INSPECT_PROJECT = "inspect_project"
    REFRESH_INVENTORY = "refresh_inventory"
    RETRIEVE_CONTEXT = "retrieve_context"
    SEARCH_REPO = "search_repo"
    LIST_ROOTS = "list_roots"
    SEARCH_FILES = "search_files"
    READ_FILE = "read_file"
    READ_MANY_FILES = "read_many_files"
    LIST_DIR = "list_dir"
    EXPAND_DEPENDENCIES = "expand_dependencies"
    READ_RELATED_TESTS = "read_related_tests"
    RUN_TESTS = "run_tests"
    RUN_READ_ONLY_COMMAND = "run_read_only_command"
    RUN_COMMAND = "run_command"
    WRITE_FILE = "write_file"
    APPLY_FILE_DIFF = "apply_file_diff"
    MULTI_EDIT_FILE = "multi_edit_file"
    MOVE_PATH = "move_path"
    RENAME_PATH = "rename_path"
    DELETE_PATH = "delete_path"
    ADD_WORKING_DIRECTORY = "add_working_directory"
    OPEN_AS_PROJECT = "open_as_project"
    PROPOSE_PATCH = "propose_patch"
    PREVIEW_PATCH = "preview_patch"
    CLASSIFY_PATCH_RISK = "classify_patch_risk"
    APPLY_PATCH = "apply_patch"
    VERIFY_PATCH = "verify_patch"
    ROLLBACK_PATCH = "rollback_patch"
    REPAIR_PATCH = "repair_patch"
    DIAGNOSE_TEST_FAILURE = "diagnose_test_failure"
    RUN_LSP_CHECK = "run_lsp_check"
    REQUEST_APPROVAL = "request_approval"
    ASK_USER = "ask_user"
    FINAL_REPORT = "final_report"
    CLOSE_MISSION = "close_mission"
    CAPTURE_OBSERVATION = "capture_observation"


ACTION_KIND_VALUES = {item.value for item in ActionKind}

FILE_MUTATION_ACTIONS = frozenset(
    {
        ActionKind.WRITE_FILE.value,
        ActionKind.APPLY_FILE_DIFF.value,
        ActionKind.MULTI_EDIT_FILE.value,
        ActionKind.MOVE_PATH.value,
        ActionKind.RENAME_PATH.value,
        ActionKind.DELETE_PATH.value,
        ActionKind.APPLY_PATCH.value,
    }
)


ACTION_KIND_TOOL_MAP: dict[str, str] = {
    ActionKind.INSPECT_PROJECT.value: "inspect_project",
    ActionKind.REFRESH_INVENTORY.value: "refresh_inventory",
    ActionKind.RETRIEVE_CONTEXT.value: "retrieve_context",
    ActionKind.SEARCH_REPO.value: "search_repo",
    ActionKind.LIST_ROOTS.value: "list_roots",
    ActionKind.SEARCH_FILES.value: "search_files",
    ActionKind.READ_FILE.value: "read_file",
    ActionKind.READ_MANY_FILES.value: "read_many_files",
    ActionKind.LIST_DIR.value: "list_dir",
    ActionKind.EXPAND_DEPENDENCIES.value: "expand_dependencies",
    ActionKind.READ_RELATED_TESTS.value: "read_related_tests",
    ActionKind.RUN_TESTS.value: "run_tests",
    ActionKind.RUN_READ_ONLY_COMMAND.value: "run_read_only_command",
    ActionKind.RUN_COMMAND.value: "run_command",
    ActionKind.WRITE_FILE.value: "write_file",
    ActionKind.APPLY_FILE_DIFF.value: "apply_file_diff",
    ActionKind.MULTI_EDIT_FILE.value: "multi_edit_file",
    ActionKind.MOVE_PATH.value: "move_path",
    ActionKind.RENAME_PATH.value: "rename_path",
    ActionKind.DELETE_PATH.value: "delete_path",
    ActionKind.ADD_WORKING_DIRECTORY.value: "add_working_directory",
    ActionKind.OPEN_AS_PROJECT.value: "open_as_project",
    ActionKind.PROPOSE_PATCH.value: "propose_patch",
    ActionKind.PREVIEW_PATCH.value: "preview_patch",
    ActionKind.CLASSIFY_PATCH_RISK.value: "classify_patch_risk",
    ActionKind.APPLY_PATCH.value: "apply_patch",
    ActionKind.VERIFY_PATCH.value: "verify_patch",
    ActionKind.ROLLBACK_PATCH.value: "rollback_patch",
    ActionKind.REPAIR_PATCH.value: "repair_patch",
    ActionKind.FINAL_REPORT.value: "final_report",
}


ACTION_KIND_EXECUTOR_ONLY = {
    ActionKind.REQUEST_APPROVAL.value,
    ActionKind.ASK_USER.value,
    ActionKind.CAPTURE_OBSERVATION.value,
    ActionKind.CLOSE_MISSION.value,
    # Acciones de runtime ejecutadas por ActionExecutor (_execute_diagnose_test_failure /
    # _execute_run_lsp_check); no se exponen como tool de registry/MCP/HTTP, por eso no
    # van en el tool map.
    ActionKind.DIAGNOSE_TEST_FAILURE.value,
    ActionKind.RUN_LSP_CHECK.value,
}


ACTION_ALIASES: dict[str, str] = {
    "inspect_inventory": ActionKind.INSPECT_PROJECT.value,
    "inspect project": ActionKind.INSPECT_PROJECT.value,
    "refresh index": ActionKind.REFRESH_INVENTORY.value,
    "run_safe_command": ActionKind.RUN_READ_ONLY_COMMAND.value,
    "emit_report": ActionKind.FINAL_REPORT.value,
    "close_job": ActionKind.CLOSE_MISSION.value,
    "list_directory": ActionKind.LIST_DIR.value,
    "search_code": ActionKind.RETRIEVE_CONTEXT.value,
    "resolve_target": ActionKind.SEARCH_REPO.value,
    "read_dependencies": ActionKind.EXPAND_DEPENDENCIES.value,
    "analyze_failure": ActionKind.RETRIEVE_CONTEXT.value,
    "diagnose_failure": ActionKind.DIAGNOSE_TEST_FAILURE.value,
    "diagnose_tests": ActionKind.DIAGNOSE_TEST_FAILURE.value,
    "analyze_test_failure": ActionKind.DIAGNOSE_TEST_FAILURE.value,
    "diagnose_test_failures": ActionKind.DIAGNOSE_TEST_FAILURE.value,
    "lsp_check": ActionKind.RUN_LSP_CHECK.value,
    "type_check": ActionKind.RUN_LSP_CHECK.value,
    "check_types": ActionKind.RUN_LSP_CHECK.value,
    "run_diagnostics": ActionKind.RUN_LSP_CHECK.value,
    "analyze_structure": ActionKind.INSPECT_PROJECT.value,
    "inspect_project_structure": ActionKind.INSPECT_PROJECT.value,
    "read_reference_files": ActionKind.READ_MANY_FILES.value,
    "infer_conventions": ActionKind.INSPECT_PROJECT.value,
    "evaluate_progress": ActionKind.FINAL_REPORT.value,
    "generate_file": ActionKind.PROPOSE_PATCH.value,
    "prepare_diff": ActionKind.PREVIEW_PATCH.value,
    "validate_response": ActionKind.FINAL_REPORT.value,
    "validate_patch": ActionKind.VERIFY_PATCH.value,
    "validate_generated_code": ActionKind.VERIFY_PATCH.value,
    "run_relevant_tests": ActionKind.RUN_TESTS.value,
    "decide_next_action": ActionKind.FINAL_REPORT.value,
    "replan": ActionKind.FINAL_REPORT.value,
    "stop": ActionKind.CLOSE_MISSION.value,
    "select_relevant_files": ActionKind.SEARCH_REPO.value,
    "analyze_risks": ActionKind.RETRIEVE_CONTEXT.value,
    "suggest_tests": ActionKind.READ_RELATED_TESTS.value,
    "review_characteristics": ActionKind.RETRIEVE_CONTEXT.value,
}


RUNTIME_ACTION_TYPES = {
    ActionKind.INSPECT_PROJECT.value,
    ActionKind.REFRESH_INVENTORY.value,
    ActionKind.RETRIEVE_CONTEXT.value,
    ActionKind.READ_FILE.value,
    ActionKind.READ_MANY_FILES.value,
    ActionKind.LIST_DIR.value,
    ActionKind.SEARCH_REPO.value,
    ActionKind.LIST_ROOTS.value,
    ActionKind.SEARCH_FILES.value,
    ActionKind.EXPAND_DEPENDENCIES.value,
    ActionKind.READ_RELATED_TESTS.value,
    ActionKind.RUN_READ_ONLY_COMMAND.value,
    ActionKind.RUN_COMMAND.value,
    ActionKind.WRITE_FILE.value,
    ActionKind.APPLY_FILE_DIFF.value,
    ActionKind.MULTI_EDIT_FILE.value,
    ActionKind.MOVE_PATH.value,
    ActionKind.RENAME_PATH.value,
    ActionKind.DELETE_PATH.value,
    ActionKind.ADD_WORKING_DIRECTORY.value,
    ActionKind.OPEN_AS_PROJECT.value,
    ActionKind.PROPOSE_PATCH.value,
    ActionKind.PREVIEW_PATCH.value,
    ActionKind.CLASSIFY_PATCH_RISK.value,
    ActionKind.APPLY_PATCH.value,
    ActionKind.RUN_TESTS.value,
    ActionKind.VERIFY_PATCH.value,
    ActionKind.ROLLBACK_PATCH.value,
    ActionKind.REPAIR_PATCH.value,
    ActionKind.DIAGNOSE_TEST_FAILURE.value,
    ActionKind.RUN_LSP_CHECK.value,
    ActionKind.CAPTURE_OBSERVATION.value,
    ActionKind.REQUEST_APPROVAL.value,
    ActionKind.ASK_USER.value,
    ActionKind.FINAL_REPORT.value,
    ActionKind.CLOSE_MISSION.value,
    "inspect_inventory",
    "run_safe_command",
    "emit_report",
    "close_job",
}


PREPASS_ACTION_TYPES = set(ACTION_ALIASES) | {
    ActionKind.INSPECT_PROJECT.value,
    ActionKind.RETRIEVE_CONTEXT.value,
    ActionKind.SEARCH_REPO.value,
    ActionKind.LIST_ROOTS.value,
    ActionKind.SEARCH_FILES.value,
    ActionKind.READ_FILE.value,
    ActionKind.READ_MANY_FILES.value,
    ActionKind.PROPOSE_PATCH.value,
    ActionKind.READ_RELATED_TESTS.value,
    ActionKind.RUN_TESTS.value,
    ActionKind.VERIFY_PATCH.value,
    ActionKind.DIAGNOSE_TEST_FAILURE.value,
    ActionKind.RUN_LSP_CHECK.value,
    ActionKind.RUN_COMMAND.value,
    ActionKind.WRITE_FILE.value,
    ActionKind.APPLY_FILE_DIFF.value,
    ActionKind.MOVE_PATH.value,
    ActionKind.RENAME_PATH.value,
    ActionKind.DELETE_PATH.value,
    ActionKind.ADD_WORKING_DIRECTORY.value,
    ActionKind.OPEN_AS_PROJECT.value,
}


def normalize_action_kind(raw_value: object) -> str:
    value = str(raw_value or "").strip()
    normalized = value.lower().replace("-", "_").replace(" ", "_")
    if normalized in ACTION_KIND_VALUES:
        return normalized
    mapped = ACTION_ALIASES.get(normalized)
    if mapped:
        return mapped
    if value in ACTION_KIND_VALUES:
        return value
    mapped = ACTION_ALIASES.get(value)
    if mapped:
        return mapped
    raise ValueError(f"Accion agentic desconocida: {raw_value!r}")


def tool_for_action_kind(raw_value: object) -> str:
    kind = normalize_action_kind(raw_value)
    tool = ACTION_KIND_TOOL_MAP.get(kind)
    if tool:
        return tool
    if kind in ACTION_KIND_EXECUTOR_ONLY:
        return kind
    raise ValueError(f"Accion sin tool o executor registrado: {raw_value!r}")


def is_known_action(raw_value: object) -> bool:
    try:
        normalize_action_kind(raw_value)
    except ValueError:
        return False
    return True
