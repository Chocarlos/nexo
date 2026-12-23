from __future__ import annotations

import unittest

from nexo.context_virtualizer import ContextVirtualizer
from nexo.contracts import ReasoningEffort
from nexo.deep_investigation import EvidenceLedger
from nexo.learning import LearningProfile
from nexo.pipeline import PipelineInterpretation, PipelinePlan, PipelineRun
from nexo.retrieval import RetrievalPackage


class ContextVirtualizerTests(unittest.TestCase):
    def test_builds_windows_and_redistributes_empty_budgets(self) -> None:
        retrieval = RetrievalPackage(
            intent="debug",
            project_summary="Resumen breve",
            folder_summaries=[],
            file_overview="- chatbot/router.py",
            assembled_context="contexto bruto muy largo",
            selected_paths=["chatbot/router.py", "tests/test_router.py"],
            approx_tokens=20,
        )
        pipeline_run = PipelineRun(
            interpretation=PipelineInterpretation(
                raw_query="corrige router",
                effective_query="corrige router",
                kind="debug_fix",
                target_paths=("chatbot/router.py",),
                reference_paths=(),
                output_paths=("chatbot/router.py",),
                expects_patch=True,
            ),
            plan=PipelinePlan(
                steps=("gather",),
                read_targets=("chatbot/router.py",),
                subtasks=(),
                response_contract="usar JSON o path=",
                should_validate=True,
            ),
            gathered_files=(),
            gathered_context="",
            execution_notes=("note a",),
            files_per_depth=(("chatbot/router.py",), ("chatbot/storage.py",)),
        )
        profile = LearningProfile.empty()
        profile.module_risk_scores["chatbot/router.py"] = 0.9

        virtualized = ContextVirtualizer().build(
            retrieval=retrieval,
            pipeline_run=pipeline_run,
            learning_profile=profile,
            response_contract="usar JSON o path=",
            max_chars=1200,
        )

        self.assertTrue(virtualized.assembled_context)
        self.assertTrue(any(window.name == "contract_window" for window in virtualized.windows))
        self.assertIn("chatbot/router.py", virtualized.selected_paths)

    def test_builds_xhigh_multi_window_context_from_ledger(self) -> None:
        retrieval = RetrievalPackage(
            intent="debug",
            project_summary="Resumen breve",
            folder_summaries=[],
            file_overview="- chatbot/agent_runtime.py",
            assembled_context="contexto bruto",
            selected_paths=["chatbot/agent_runtime.py", "tests/test_agent_runtime.py"],
            approx_tokens=20,
        )
        ledger = EvidenceLedger(objective="Investigar agent_runtime")
        ledger.add_inspected_file("chatbot/agent_runtime.py")
        ledger.add_hypothesis("La causa raiz puede estar en el runtime.")
        ledger.confirm_finding("Se encontro dependencia hacia validator.")
        ledger.add_test_mapping("tests/test_agent_runtime.py")
        ledger.add_architecture_constraint("Mantener compatibilidad con el runtime agentic.")
        pipeline_run = PipelineRun(
            interpretation=PipelineInterpretation(
                raw_query="corrige agent_runtime",
                effective_query="corrige agent_runtime",
                kind="debug_fix",
                target_paths=("chatbot/agent_runtime.py",),
                reference_paths=(),
                output_paths=("chatbot/agent_runtime.py",),
                expects_patch=True,
            ),
            plan=PipelinePlan(
                steps=("gather",),
                read_targets=("chatbot/agent_runtime.py",),
                subtasks=(),
                response_contract="explica causa raiz",
                should_validate=True,
            ),
            gathered_files=(),
            gathered_context="",
            evidence_ledger=ledger,
        )

        virtualized = ContextVirtualizer().build(
            retrieval=retrieval,
            pipeline_run=pipeline_run,
            learning_profile=LearningProfile.empty(),
            response_contract="explica causa raiz",
            max_chars=1400,
            reasoning_effort=ReasoningEffort.XHIGH,
            evidence_ledger=ledger,
            allow_multi_window_context=True,
        )

        self.assertTrue(any(window.name == "objective_window" for window in virtualized.windows))
        self.assertTrue(any(window.name == "hypothesis_window" for window in virtualized.windows))
        self.assertTrue(any(window.name == "review_window" for window in virtualized.windows))
        self.assertIn("Hipotesis", virtualized.assembled_context)
        self.assertIn("chatbot/agent_runtime.py", virtualized.selected_paths)

    def test_xhigh_multi_window_build_handles_empty_ledger(self) -> None:
        ledger = EvidenceLedger(objective="Investigar repo")
        pipeline_run = PipelineRun(
            interpretation=PipelineInterpretation(
                raw_query="revisa repo",
                effective_query="revisa repo",
                kind="review",
                target_paths=(),
                reference_paths=(),
                output_paths=(),
                expects_patch=False,
            ),
            plan=PipelinePlan(
                steps=("gather",),
                read_targets=(),
                subtasks=(),
                response_contract="hallazgos",
                should_validate=True,
            ),
            gathered_files=(),
            gathered_context="",
            evidence_ledger=ledger,
        )

        virtualized = ContextVirtualizer().build(
            retrieval=None,
            pipeline_run=pipeline_run,
            learning_profile=LearningProfile.empty(),
            response_contract="hallazgos",
            max_chars=900,
            reasoning_effort=ReasoningEffort.XHIGH,
            evidence_ledger=ledger,
            allow_multi_window_context=True,
        )

        self.assertTrue(virtualized.assembled_context)
        self.assertTrue(any(window.name == "objective_window" for window in virtualized.windows))


if __name__ == "__main__":
    unittest.main()
