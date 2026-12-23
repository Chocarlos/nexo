from __future__ import annotations

import unittest
from dataclasses import dataclass

from nexo.contracts import ReasoningEffort
from nexo.planner import AgentPlanner


@dataclass(frozen=True)
class FakeInterpretation:
    raw_query: str
    effective_query: str
    kind: str
    target_paths: tuple[str, ...] = ()
    reference_paths: tuple[str, ...] = ()
    output_paths: tuple[str, ...] = ()
    expects_patch: bool = False


@dataclass(frozen=True)
class FakeStrategy:
    expand_dependencies_immediately: bool = False
    load_related_tests: bool = False
    risk_paths: tuple[str, ...] = ()


@dataclass(frozen=True)
class FakeRoute:
    reasoning_effort: ReasoningEffort = ReasoningEffort.MEDIUM


class AgentPlannerTests(unittest.TestCase):
    def test_planner_creates_debug_fix_plan(self) -> None:
        planner = AgentPlanner()
        interpretation = FakeInterpretation(
            raw_query="corrige bug router",
            effective_query="corrige bug router",
            kind="debug_fix",
            target_paths=("chatbot/router.py",),
            expects_patch=True,
        )
        strategy = FakeStrategy(expand_dependencies_immediately=True, load_related_tests=True)
        goal = planner.build_goal("corrige bug router", interpretation=interpretation, strategy=strategy)

        plan = planner.create_plan(goal, interpretation=interpretation, strategy=strategy)

        names = [action.name for action in plan]
        self.assertEqual(goal.kind, "debug_fix")
        self.assertIn("read_file", names)
        self.assertIn("read_dependencies", names)
        self.assertIn("propose_patch", names)
        self.assertIn("validate_patch", names)

    def test_planner_creates_generate_module_plan(self) -> None:
        planner = AgentPlanner()
        interpretation = FakeInterpretation(
            raw_query="genera cache",
            effective_query="genera cache",
            kind="generate_module",
            reference_paths=("chatbot/storage.py",),
            output_paths=("chatbot/cache.py",),
            expects_patch=True,
        )
        goal = planner.build_goal("genera cache", interpretation=interpretation)

        plan = planner.create_plan(goal, interpretation=interpretation)

        names = [action.name for action in plan]
        self.assertEqual(
            names,
            [
                "inspect_project_structure",
                "read_reference_files",
                "infer_conventions",
                "generate_file",
                "validate_generated_code",
            ],
        )
        self.assertEqual(plan[3].args["path"], "chatbot/cache.py")

    def test_planner_revises_after_missing_context(self) -> None:
        planner = AgentPlanner()
        goal = planner.build_goal("busca router")

        revised = planner.revise_plan(
            goal,
            state=None,
            failed_result=type("Result", (), {"status": "failed", "error": "No existe el archivo"})(),
        )

        self.assertEqual(revised[0].name, "search_code")

    def test_planner_creates_xhigh_deep_investigation_prepass(self) -> None:
        planner = AgentPlanner()
        interpretation = FakeInterpretation(
            raw_query="corrige chatbot/agent_runtime.py sin romper nada",
            effective_query="corrige chatbot/agent_runtime.py sin romper nada",
            kind="debug_fix",
            target_paths=("chatbot/agent_runtime.py",),
            expects_patch=True,
        )
        goal = planner.build_goal("corrige chatbot/agent_runtime.py sin romper nada", interpretation=interpretation)

        plan = planner.create_plan(
            goal,
            interpretation=interpretation,
            route=FakeRoute(reasoning_effort=ReasoningEffort.XHIGH),
        )

        names = [action.name for action in plan]
        self.assertEqual(names[0], "inspect_inventory")
        self.assertIn("resolve_target", names)
        self.assertIn("inspect_recent_failures", names)
        self.assertIn("read_related_tests", names)
        self.assertEqual(names[-1], "stop")

    def test_planner_routes_global_file_search_to_live_filesystem_tool(self) -> None:
        planner = AgentPlanner()
        interpretation = FakeInterpretation(
            raw_query="busca el archivo config.py",
            effective_query="busca el archivo config.py",
            kind="analysis",
            target_paths=("config.py",),
        )
        goal = planner.build_goal(interpretation.raw_query, interpretation=interpretation)

        plan = planner.create_plan(
            goal,
            interpretation=interpretation,
            expected_actions=("inspect_project", "search_files"),
        )

        self.assertEqual([action.name for action in plan], ["search_files"])
        self.assertEqual(plan[0].args["query"], "config.py")


if __name__ == "__main__":
    unittest.main()
