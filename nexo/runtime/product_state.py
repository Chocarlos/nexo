from __future__ import annotations

from nexo.agent_profiles import default_agent_profile_registry
from nexo.execution_capabilities import READONLY_MODES, current_capabilities
from nexo.jobs import AgentJob
from nexo.mission_mode import MissionMode, mode_profile_for_objective
from nexo.mission_todo import progress_for_todos, serialize_todos, update_todos_for_job


class RuntimeProductStateMixin:
    # Todos los helpers son @staticmethod: el mixin no accede a miembros del host.

    @staticmethod
    def _initial_product_artifacts(
        *,
        objective: str,
        kind: str,
        autonomous: bool,
        artifacts: dict[str, object] | None,
    ) -> dict[str, object]:
        merged = dict(artifacts or {})
        inherited = current_capabilities()
        requested_mode = merged.get("mission_mode")
        if inherited.read_only:
            requested_mode = inherited.mode
        explicit_mode = MissionMode.from_value(requested_mode) if requested_mode else None
        raw_actions = merged.get("expected_actions")
        expected_actions = (
            tuple(str(item) for item in raw_actions if isinstance(item, str)) if isinstance(raw_actions, list) else ()
        )
        profile = mode_profile_for_objective(
            objective,
            mode_hint=explicit_mode.value if explicit_mode is not None else kind,
            autonomous=explicit_mode is MissionMode.AUTONOMOUS or (autonomous and explicit_mode is None),
            expected_actions=expected_actions,
        )
        merged["mission_mode"] = profile.mode.value
        merged["mission_mode_profile"] = profile.to_dict()
        merged["mission_mode_sequence"] = [item.value for item in profile.sequence]
        merged["file_changes_enabled"] = profile.file_changes_enabled
        if inherited.read_only or profile.mode in READONLY_MODES:
            merged["execution_read_only"] = True
        merged.setdefault("expected_actions", list(expected_actions))
        if "agent_profiles" not in merged:
            registry = default_agent_profile_registry()
            selected_profiles = registry.select_for_objective(
                objective,
                mission_mode=profile.mode.value,
                expected_actions=expected_actions,
            )
            merged["agent_profiles"] = [item.to_dict() for item in selected_profiles]
            orchestration = registry.resolve_orchestration(selected_profiles)
            merged["agent_orchestration"] = orchestration.to_dict()
            # Orchestration governs: risk profile, validation floor, route, tests.
            merged["risk_profile"] = str(merged.get("risk_profile") or orchestration.risk_profile or "safe_auto")
            merged["validation_target_level"] = max(
                int(merged.get("validation_target_level", 0) or 0),
                orchestration.validation_floor,
            )
            if orchestration.model_route_hint:
                merged.setdefault("model_route_hint", orchestration.model_route_hint)
            merged.setdefault("test_strategy_hint", orchestration.test_strategy)
        if "mission_todos" not in merged:
            from nexo.mission_todo import build_default_todos

            merged["mission_todos"] = serialize_todos(
                build_default_todos(objective, mode=profile.mode.value, expected_actions=expected_actions)
            )
        return merged

    @staticmethod
    def _enrich_product_state(job: AgentJob) -> AgentJob:
        todos = update_todos_for_job(job)
        artifacts = dict(job.artifacts)
        if not artifacts.get("mission_mode"):
            raw_actions = artifacts.get("expected_actions")
            expected_actions = (
                tuple(str(item) for item in raw_actions if isinstance(item, str))
                if isinstance(raw_actions, list)
                else ()
            )
            profile = mode_profile_for_objective(
                job.objective,
                mode_hint=job.kind,
                autonomous=job.autonomous,
                expected_actions=expected_actions,
            )
            artifacts["mission_mode"] = profile.mode.value
            artifacts["mission_mode_profile"] = profile.to_dict()
            artifacts["mission_mode_sequence"] = [item.value for item in profile.sequence]
            artifacts["file_changes_enabled"] = profile.file_changes_enabled
        if not artifacts.get("agent_profiles"):
            raw_actions = artifacts.get("expected_actions")
            expected_actions = (
                tuple(str(item) for item in raw_actions if isinstance(item, str))
                if isinstance(raw_actions, list)
                else ()
            )
            selected_profiles = default_agent_profile_registry().select_for_objective(
                job.objective,
                mission_mode=str(artifacts.get("mission_mode", "")),
                expected_actions=expected_actions,
            )
            artifacts["agent_profiles"] = [item.to_dict() for item in selected_profiles]
        artifacts["mission_todos"] = serialize_todos(todos)
        artifacts["mission_progress"] = progress_for_todos(todos)
        return job.with_runtime_payload(artifacts=artifacts)
