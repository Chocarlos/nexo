from __future__ import annotations

from dataclasses import dataclass, field


@dataclass(frozen=True)
class AgentProfile:
    name: str
    description: str
    tools: tuple[str, ...]
    risk_profile: str = "safe_auto"
    validation_level: int = 2
    # Orchestration contract (optional; defaults derived from `tools`).
    blocked_tools: tuple[str, ...] = ()
    preferred_tools: tuple[str, ...] = ()
    model_route_hint: str = ""  # local_fast | local_default | cloud_fallback
    context_strategy: str = "focused"  # focused | broad | dependency_bfs
    test_strategy: str = "relevant"  # none | relevant | full
    output_contract: str = "report"  # report | patch | review
    escalation_rules: tuple[str, ...] = ()
    completion_criteria: tuple[str, ...] = field(default_factory=tuple)

    @property
    def allowed_tools(self) -> tuple[str, ...]:
        return tuple(t for t in self.tools if t not in self.blocked_tools)

    def governs_tool(self, tool_name: str) -> bool:
        if tool_name in self.blocked_tools:
            return False
        return tool_name in self.tools

    def to_dict(self) -> dict[str, object]:
        return {
            "name": self.name,
            "description": self.description,
            "tools": list(self.tools),
            "allowed_tools": list(self.allowed_tools),
            "preferred_tools": list(self.preferred_tools),
            "blocked_tools": list(self.blocked_tools),
            "risk_profile": self.risk_profile,
            "validation_level": self.validation_level,
            "model_route_hint": self.model_route_hint,
            "context_strategy": self.context_strategy,
            "test_strategy": self.test_strategy,
            "output_contract": self.output_contract,
            "escalation_rules": list(self.escalation_rules),
            "completion_criteria": list(self.completion_criteria),
        }


DEFAULT_AGENT_PROFILES: tuple[AgentProfile, ...] = (
    AgentProfile(
        name="debugger",
        description="Diagnostica errores y propone fixes controlados.",
        tools=("read_file", "search_repo", "retrieve_context", "run_tests", "propose_patch"),
        risk_profile="safe_auto",
        validation_level=3,
        blocked_tools=("apply_patch",),
        preferred_tools=("run_tests", "propose_patch"),
        model_route_hint="local_default",
        context_strategy="dependency_bfs",
        test_strategy="relevant",
        output_contract="patch",
        escalation_rules=("repeated_test_failure -> ask_user",),
        completion_criteria=("bug reproducido", "fix propuesto", "tests relevantes verdes"),
    ),
    AgentProfile(
        name="architect",
        description="Evalua arquitectura, boundaries, riesgos y tradeoffs.",
        tools=("inspect_project", "search_repo", "retrieve_context", "read_many_files", "final_report"),
        risk_profile="plan_safe",
        validation_level=2,
        blocked_tools=("apply_patch", "propose_patch"),
        model_route_hint="local_default",
        context_strategy="broad",
        test_strategy="none",
        output_contract="report",
        completion_criteria=("tradeoffs documentados", "riesgos identificados"),
    ),
    AgentProfile(
        name="reviewer",
        description="Revisa calidad, deuda tecnica, seguridad y mantenibilidad.",
        tools=("read_file", "search_repo", "retrieve_context", "summarize_validation", "final_report"),
        risk_profile="read_only",
        validation_level=2,
        blocked_tools=("apply_patch", "propose_patch"),
        model_route_hint="local_fast",
        context_strategy="focused",
        test_strategy="none",
        output_contract="review",
        completion_criteria=("hallazgos con evidencia", "recomendaciones"),
    ),
    AgentProfile(
        name="test_writer",
        description="Identifica cobertura faltante y valida comportamiento.",
        tools=("read_related_tests", "read_file", "search_repo", "propose_patch", "run_tests"),
        risk_profile="safe_auto",
        validation_level=3,
        preferred_tools=("run_tests", "read_related_tests"),
        model_route_hint="local_default",
        context_strategy="focused",
        test_strategy="full",
        output_contract="patch",
        completion_criteria=("tests nuevos", "suite relevante verde"),
    ),
    AgentProfile(
        name="security_auditor",
        description="Busca riesgos de seguridad, secretos, paths sensibles y permisos.",
        tools=("read_file", "search_repo", "classify_patch_risk", "final_report"),
        risk_profile="strict",
        validation_level=3,
        blocked_tools=("apply_patch", "propose_patch"),
        model_route_hint="local_default",
        context_strategy="focused",
        test_strategy="none",
        output_contract="review",
        escalation_rules=("sensitive_path -> ask_strict",),
        completion_criteria=("riesgos clasificados", "secretos no expuestos"),
    ),
    AgentProfile(
        name="refactor_agent",
        description="Planifica y ejecuta refactors pequenos con validacion.",
        tools=("read_many_files", "search_repo", "propose_patch", "apply_patch", "run_tests"),
        risk_profile="safe_auto",
        validation_level=3,
        preferred_tools=("propose_patch", "run_tests"),
        model_route_hint="local_default",
        context_strategy="dependency_bfs",
        test_strategy="full",
        output_contract="patch",
        escalation_rules=("multi_file_diff -> validation_level_4",),
        completion_criteria=("refactor aplicado", "suite verde"),
    ),
    AgentProfile(
        name="doc_writer",
        description="Actualiza documentacion tecnica y reportes auditables.",
        tools=("read_file", "search_repo", "propose_patch", "final_report"),
        risk_profile="safe_auto",
        validation_level=2,
        model_route_hint="local_fast",
        context_strategy="focused",
        test_strategy="none",
        output_contract="patch",
        completion_criteria=("documentacion actualizada",),
    ),
    AgentProfile(
        name="performance_profiler",
        description="Analiza hotspots, tiempos y regresiones de rendimiento.",
        tools=("search_repo", "read_file", "run_tests", "summarize_validation", "final_report"),
        risk_profile="plan_safe",
        validation_level=3,
        blocked_tools=("apply_patch",),
        model_route_hint="local_default",
        context_strategy="broad",
        test_strategy="relevant",
        output_contract="report",
        completion_criteria=("hotspots identificados", "metricas reportadas"),
    ),
)


# Profile composition pipelines per mission intent (orchestration order).
ORCHESTRATION_PIPELINES: dict[str, tuple[str, ...]] = {
    "debug": ("debugger", "test_writer", "reviewer"),
    "build": ("architect", "refactor_agent", "test_writer", "reviewer"),
    "refactor": ("architect", "refactor_agent", "test_writer", "reviewer"),
    "security": ("security_auditor", "reviewer"),
    "review": ("architect", "reviewer"),
    "docs": ("doc_writer", "reviewer"),
    "performance": ("performance_profiler", "reviewer"),
}


class AgentProfileRegistry:
    def __init__(self, profiles: tuple[AgentProfile, ...] = DEFAULT_AGENT_PROFILES) -> None:
        self._profiles = {profile.name: profile for profile in profiles}

    def list_profiles(self) -> tuple[AgentProfile, ...]:
        return tuple(self._profiles[name] for name in sorted(self._profiles))

    def get(self, name: str) -> AgentProfile:
        return self._profiles[name]

    def to_dict(self) -> dict[str, object]:
        return {"profiles": [profile.to_dict() for profile in self.list_profiles()]}

    def select_for_objective(
        self,
        objective: str,
        *,
        mission_mode: str = "",
        expected_actions: tuple[str, ...] = (),
    ) -> tuple[AgentProfile, ...]:
        lowered = objective.lower()
        selected: list[str] = []
        mode = mission_mode.upper()
        if mode == "REVIEW" or any(token in lowered for token in ("revisa", "review", "audita", "deuda")):
            selected.extend(["architect", "reviewer"])
        if mode == "DEBUG" or any(
            token in lowered for token in ("bug", "error", "traceback", "corrige", "arregla", "fix")
        ):
            selected.extend(["debugger", "test_writer"])
        if mode == "BUILD" or any(token in lowered for token in ("implementa", "crea", "modifica", "aplica")):
            selected.extend(["refactor_agent", "test_writer"])
        if any(token in lowered for token in ("seguridad", "secret", "token", "password", ".env")):
            selected.append("security_auditor")
        if any(token in lowered for token in ("documenta", "readme", "docs", "reporte")):
            selected.append("doc_writer")
        if any(token in lowered for token in ("performance", "rendimiento", "latencia", "benchmark")):
            selected.append("performance_profiler")
        if any(action in expected_actions for action in ("run_tests", "write_tests")):
            selected.append("test_writer")
        if not selected:
            selected.append("architect" if mode == "PLAN" else "reviewer")
        return tuple(self._profiles[name] for name in dict.fromkeys(selected) if name in self._profiles)

    def resolve_orchestration(self, profiles: tuple[AgentProfile, ...]) -> ProfileOrchestration:
        """Combine selected profiles into one effective governance contract.

        - allowed tools = union of each profile's allowed tools;
        - blocked tools = union of blocked (a block by any profile wins);
        - validation floor = max validation_level (strictest wins);
        - risk profile = strictest among profiles;
        - model route hint = strongest hint (cloud > default > fast);
        - test strategy = strongest (full > relevant > none).
        """
        if not profiles:
            return ProfileOrchestration()
        allowed: list[str] = []
        blocked: set[str] = set()
        for p in profiles:
            blocked.update(p.blocked_tools)
        for p in profiles:
            for t in p.tools:
                if t not in blocked and t not in allowed:
                    allowed.append(t)
        risk_rank = {"read_only": 4, "strict": 3, "plan_safe": 2, "safe_auto": 1, "developer": 0}
        strictest_risk = max(profiles, key=lambda p: risk_rank.get(p.risk_profile, 1)).risk_profile
        route_rank = {"cloud_fallback": 3, "local_default": 2, "local_fast": 1, "": 0}
        route = max((p.model_route_hint for p in profiles), key=lambda r: route_rank.get(r, 0))
        test_rank = {"full": 3, "relevant": 2, "none": 1, "": 0}
        test_strategy = max((p.test_strategy for p in profiles), key=lambda s: test_rank.get(s, 0))
        return ProfileOrchestration(
            profile_names=tuple(p.name for p in profiles),
            allowed_tools=tuple(allowed),
            blocked_tools=tuple(sorted(blocked)),
            validation_floor=max(p.validation_level for p in profiles),
            risk_profile=strictest_risk,
            model_route_hint=route,
            test_strategy=test_strategy,
            pipeline=tuple(p.name for p in profiles),
        )


@dataclass(frozen=True)
class ProfileOrchestration:
    profile_names: tuple[str, ...] = ()
    allowed_tools: tuple[str, ...] = ()
    blocked_tools: tuple[str, ...] = ()
    validation_floor: int = 0
    risk_profile: str = "safe_auto"
    model_route_hint: str = ""
    test_strategy: str = "relevant"
    pipeline: tuple[str, ...] = ()

    def tool_allowed(self, tool_name: str) -> bool:
        if tool_name in self.blocked_tools:
            return False
        if not self.allowed_tools:
            return True
        return tool_name in self.allowed_tools

    def to_dict(self) -> dict[str, object]:
        return {
            "profile_names": list(self.profile_names),
            "allowed_tools": list(self.allowed_tools),
            "blocked_tools": list(self.blocked_tools),
            "validation_floor": self.validation_floor,
            "risk_profile": self.risk_profile,
            "model_route_hint": self.model_route_hint,
            "test_strategy": self.test_strategy,
            "pipeline": list(self.pipeline),
        }


def default_agent_profile_registry() -> AgentProfileRegistry:
    return AgentProfileRegistry()
