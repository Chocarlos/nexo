"""SkillRuntime integration for the production registry and durable jobs."""

from __future__ import annotations

import logging
import os
from collections.abc import Callable, Mapping
from functools import wraps
from pathlib import Path
from typing import Any, ParamSpec, TypeVar

from nexo.execution_capabilities import current_capabilities
from nexo.skills.execution_context import SkillExecutionScope, current_skill_ids, current_skill_scopes, skill_scopes
from nexo.skills.loader import SkillRecord, load_skill
from nexo.skills.runtime import ENFORCEMENT_ENV, SkillRuntime
from nexo.skills.selector import select_builtin_skills
from nexo.skills.state import SkillStateStore
from nexo.tools import ToolResult

LOGGER = logging.getLogger(__name__)
_P = ParamSpec("_P")
_T = TypeVar("_T")
_ALIASES = {
    "run_relevant_tests": "run_tests",
    "run_full_test_suite": "run_tests",
    "read_dependencies": "expand_dependencies",
}
_TRANSPORT_KEYS = frozenset({"_source", "_job_id", "_mission_id", "_workspace_lock_result", "_workspace_lock_required"})


def enforcement_mode() -> str:
    value = os.environ.get(ENFORCEMENT_ENV, "audit").strip().lower()
    return value if value in {"audit", "enforce", "off"} else "audit"


def canonical_tool(name: str) -> str:
    return _ALIASES.get(name, name)


class _SkillToolView:
    def __init__(self, registry, dispatch: Callable[[dict[str, object]], ToolResult] | None = None) -> None:
        self.registry = registry
        self.dispatch = dispatch

    def get(self, name: str):
        return self.registry.get(canonical_tool(name))

    def execute(self, name: str, **arguments: object) -> ToolResult:
        arguments.pop("_source", None)
        if self.dispatch is None:
            raise RuntimeError("ejecutor de Skill no configurado")
        return self.dispatch(arguments)


def _valid_records(scope: SkillExecutionScope) -> tuple[tuple[SkillRecord, ...], str]:
    if scope.invalid_reason:
        return (), scope.invalid_reason
    records: list[SkillRecord] = []
    for previous in scope.records:
        try:
            current = load_skill(scope.root, previous.manifest.skill_id)
            enabled = SkillStateStore(scope.root).enabled(current.manifest.skill_id, source=current.source)
            if not enabled or current.status != "available" or current.digest_sha256 != previous.digest_sha256:
                return (), "skill_revoked_or_digest_changed"
            records.append(current)
        except (KeyError, OSError, ValueError):
            return (), "skill_unavailable"
    return tuple(records), ""


def _assessment(registry, name: str, scopes: tuple[SkillExecutionScope, ...]):
    chosen = None
    for scope in scopes:
        if scope.allowed_tools is not None and name not in scope.allowed_tools:
            return "skill_tool_not_declared", None
        records, invalid = _valid_records(scope)
        if not records and not invalid:
            continue
        allowed: dict[str, tuple[SkillRecord, str]] = {}
        for record in records:
            prepared = SkillRuntime().prepare(record, _SkillToolView(registry), mode=scope.mode)
            if not prepared.ok:
                invalid = "skill_prepare_blocked"
            for declared in prepared.tool_names:
                allowed[canonical_tool(declared)] = (record, declared)
        if invalid or name not in allowed:
            return invalid or "skill_tool_not_declared", None
        chosen = (*allowed[name], scope.mode)
    return "", chosen


def _trace(registry, name: str, *, denial: str, status: str) -> None:
    from nexo.event_bus import AgentEvent

    ids = [record.manifest.skill_id for scope in current_skill_scopes() for record in scope.records]
    event = "skill_tool_violation" if denial else "skill_tool_execution"
    LOGGER.info(event, extra={"event": event, "skills": ids, "tool": name, "reason": denial})
    bus = getattr(registry, "event_bus", None)
    if bus is not None:
        try:
            bus.emit(
                AgentEvent(
                    event_type=event,
                    source="skill_runtime",
                    payload={
                        "skill_ids": ids,
                        "tool": name,
                        "reason": denial,
                        "status": status,
                        "mode": enforcement_mode(),
                    },
                )
            )
        except Exception:
            LOGGER.debug("No se pudo registrar evidencia de Skill", exc_info=True)


def execute_skill_tool(
    registry, name: str, arguments: dict[str, object], dispatch: Callable[[dict[str, object]], ToolResult]
) -> ToolResult:
    scopes = current_skill_scopes()
    mode = enforcement_mode()
    if not scopes or mode == "off":
        return dispatch(arguments)
    denial, chosen = _assessment(registry, name, scopes)
    if denial and mode == "enforce":
        result = ToolResult(name, "blocked", blocked_reason=denial, artifacts={"skill_ids": list(current_skill_ids())})
    elif chosen is not None and not denial:
        record, declared_name, scope_mode = chosen
        metadata = {key: value for key, value in arguments.items() if key in _TRANSPORT_KEYS}
        payload = {key: value for key, value in arguments.items() if key not in _TRANSPORT_KEYS}
        view = _SkillToolView(registry, lambda values: dispatch({**values, **metadata}))
        result = SkillRuntime().execute(record, view, declared_name, mode=scope_mode, arguments=payload)
        if isinstance(result, dict):
            result = ToolResult(
                name, "blocked", blocked_reason=str(result.get("blocked_reason", "skill_prepare_blocked"))
            )
    else:
        result = dispatch(arguments)
    _trace(registry, name, denial=denial, status=result.status)
    return result


def skill_filtered_specs(registry, specs):
    if enforcement_mode() != "enforce" or not current_skill_scopes():
        return specs
    return tuple(spec for spec in specs if not _assessment(registry, spec.name, current_skill_scopes())[0])


def activate_skill(registry, skill_id: str, *, mode: str = "ANY") -> str:
    if skill_id in {"off", "clear", "none"}:
        registry.active_skill_id = ""
        return "Skill manual desactivada."
    root = registry.project_context.profile.root_path
    record = load_skill(root, skill_id)
    if record.status != "available" or not SkillStateStore(root).enabled(skill_id, source=record.source):
        raise ValueError("la Skill no esta habilitada o disponible")
    prepared = SkillRuntime().prepare(record, _SkillToolView(registry), mode=mode)
    if enforcement_mode() == "enforce" and not prepared.ok:
        raise ValueError(prepared.reason)
    registry.active_skill_id = skill_id
    return f"Skill activa: {skill_id}. Gobierno: {enforcement_mode()}. Preparacion: {prepared.status}."


def scoped_skill_turn(function: Callable[_P, _T]) -> Callable[_P, _T]:
    @wraps(function)
    def wrapped(*args: _P.args, **kwargs: _P.kwargs) -> _T:
        engine = args[0] if args else None
        registry = getattr(engine, "tool_registry", None)
        root = getattr(getattr(getattr(engine, "project_context", None), "profile", None), "root_path", None)
        if not isinstance(root, Path) or registry is None:
            return function(*args, **kwargs)
        query = str(args[1] if len(args) > 1 else kwargs.get("user_input", ""))
        active = getattr(registry, "active_skill_id", "")
        explicit = (active,) if isinstance(active, str) and active else ()
        mode = current_capabilities().mode or "ANY"
        records = select_builtin_skills(root, query, mode=mode, explicit_ids=explicit, max_skills=1 if explicit else 2)
        invalid = (
            "skill_unavailable"
            if explicit and set(explicit) != {record.manifest.skill_id for record in records}
            else ""
        )
        with skill_scopes((SkillExecutionScope(root, records, mode, invalid_reason=invalid),)):
            return function(*args, **kwargs)

    return wrapped


def initialize_skill_artifacts(root: Path, objective: str, artifacts: dict[str, Any], registry) -> None:
    raw_ids = artifacts.get("skill_ids")
    explicit = current_skill_ids() or (
        tuple(str(item) for item in raw_ids) if isinstance(raw_ids, (list, tuple)) else ()
    )
    mode = str(artifacts.get("mission_mode", "ANY"))
    records = select_builtin_skills(
        root, objective, mode=mode, explicit_ids=explicit, max_skills=len(explicit) if explicit else 2
    )
    artifacts["skill_ids"] = [record.manifest.skill_id for record in records]
    artifacts["skill_digests"] = {record.manifest.skill_id: record.digest_sha256 for record in records}
    artifacts["skill_tool_constraints"] = {record.manifest.skill_id: list(record.manifest.tools) for record in records}
    artifacts["skill_workspace"] = str(root.resolve())
    allowed = {canonical_tool(tool) for record in records for tool in record.manifest.tools}
    inherited = False
    for parent in current_skill_scopes():
        if not parent.records and not parent.invalid_reason and parent.allowed_tools is None:
            continue
        inherited = True
        parent_allowed = {canonical_tool(tool) for record in parent.records for tool in record.manifest.tools}
        if parent.allowed_tools is not None:
            parent_allowed &= set(parent.allowed_tools)
        allowed &= parent_allowed
    artifacts["skill_allowed_tools"] = sorted(allowed) if records or inherited else None
    artifacts["skill_prepared"] = {
        record.manifest.skill_id: {
            key: value
            for key, value in SkillRuntime().prepare(record, _SkillToolView(registry), mode=mode).to_dict().items()
            if key != "instructions"
        }
        for record in records
    }
    if explicit and set(explicit) != {record.manifest.skill_id for record in records}:
        artifacts["skill_runtime_error"] = "skill_unavailable"


def scope_for_job(job, registry, root: Path) -> SkillExecutionScope:
    artifacts = job.artifacts
    raw_ids = artifacts.get("skill_ids", [])
    digests = artifacts.get("skill_digests", {})
    invalid = str(artifacts.get("skill_runtime_error", ""))
    records: list[SkillRecord] = []
    workspace = Path(str(artifacts.get("skill_workspace", root)))
    if (
        not isinstance(raw_ids, (list, tuple))
        or len(raw_ids) > 16
        or any(not isinstance(item, str) for item in raw_ids)
        or not isinstance(digests, Mapping)
    ):
        invalid = "skill_snapshot_invalid"
    else:
        for skill_id in raw_ids:
            try:
                record = load_skill(workspace, str(skill_id))
                if record.digest_sha256 != digests.get(skill_id):
                    invalid = "skill_revoked_or_digest_changed"
                records.append(record)
            except (KeyError, OSError, ValueError):
                invalid = "skill_unavailable"
    raw_allowed = artifacts.get("skill_allowed_tools")
    allowed = None
    if raw_allowed is not None:
        if (
            not isinstance(raw_allowed, list)
            or len(raw_allowed) > 512
            or any(not isinstance(item, str) for item in raw_allowed)
        ):
            invalid = "skill_snapshot_invalid"
        else:
            allowed = tuple(raw_allowed)
    return SkillExecutionScope(
        workspace, tuple(records), str(artifacts.get("mission_mode", "ANY")), str(job.job_id), invalid, allowed
    )


def job_action_denial(registry, action_name: str) -> str:
    if enforcement_mode() == "off" or not current_skill_scopes():
        return ""
    from nexo.runtime.skill_audit import _ACTION_TO_SKILL_TOOL

    if action_name in {"close_job", "close_mission"}:
        return ""  # Runtime outcome checks remain authoritative for termination.
    mapped = canonical_tool(_ACTION_TO_SKILL_TOOL.get(action_name, action_name))
    denial, _ = _assessment(registry, mapped, current_skill_scopes())
    if denial:
        _trace(registry, mapped, denial=denial, status="blocked" if enforcement_mode() == "enforce" else "audit")
    return denial if enforcement_mode() == "enforce" else ""
