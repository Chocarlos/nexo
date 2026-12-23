from __future__ import annotations

import logging
from collections import OrderedDict
from collections.abc import Mapping
from threading import Lock
from typing import Any

from nexo.skills.runtime import SkillRuntime

LOGGER = logging.getLogger(__name__)

# Persistent action names differ from declarative manifest tool names (for
# example, testing declares run_relevant_tests while the action is run_tests).
# Map only verified capability equivalents; unknown actions are not comparable.
_ACTION_TO_SKILL_TOOL = {
    "inspect_project": "inspect_project",
    "refresh_inventory": "inspect_project",
    "retrieve_context": "retrieve_context",
    "search_repo": "search_repo",
    "list_dir": "list_dir",
    "expand_dependencies": "read_dependencies",
    "read_related_tests": "read_related_tests",
    "read_file": "read_file",
    "read_many_files": "read_file",
    "run_tests": "run_relevant_tests",
    "final_report": "final_report",
    "emit_report": "final_report",
    "propose_patch": "propose_patch",
    "classify_patch_risk": "classify_patch_risk",
}
_AUDITED: OrderedDict[tuple[str, str, str], None] = OrderedDict()
_AUDITED_LOCK = Lock()
_AUDITED_LIMIT = 4096


def _audit_once(job_id: str, skill_id: str, tool_name: str, declared_tools: tuple[str, ...]) -> None:
    if not declared_tools or tool_name in declared_tools:
        return
    key = (job_id, skill_id, tool_name)
    with _AUDITED_LOCK:
        if key in _AUDITED:
            return
        _AUDITED[key] = None
        if len(_AUDITED) > _AUDITED_LIMIT:
            _AUDITED.popitem(last=False)
    SkillRuntime().audit_tool_use(skill_id, declared_tools, tool_name, job_id)


def audit_skill_tool_use(job: Any, tool_name: str) -> None:
    """Log declared-tool mismatches without changing action execution."""
    artifacts = getattr(job, "artifacts", None)
    if not isinstance(artifacts, Mapping):
        return
    constraints = artifacts.get("skill_tool_constraints", {})
    if not isinstance(constraints, Mapping):
        return
    mapped_tool = _ACTION_TO_SKILL_TOOL.get(tool_name)
    if mapped_tool is None:
        return
    for skill_id, declared_tools in constraints.items():
        if not isinstance(declared_tools, (list, tuple, set)):
            continue
        _audit_once(str(job.job_id), str(skill_id), mapped_tool, tuple(str(item) for item in declared_tools))


def safe_audit_skill_tool_use(job: Any, tool_name: str) -> None:
    """Run the diagnostic audit without letting it affect action execution."""
    try:
        audit_skill_tool_use(job, tool_name)
    except Exception:
        LOGGER.debug("No se pudo auditar el uso de tools de la Skill", exc_info=True)
