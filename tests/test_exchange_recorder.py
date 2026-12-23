from __future__ import annotations

import unittest
from unittest.mock import MagicMock

from nexo.exchange_recorder import ExchangeRecorder
from nexo.router import RouteDecision
from nexo.validator import ValidationResult


class ExchangeRecorderTests(unittest.TestCase):
    def test_record_persists_exchange_and_workflow_trace(self) -> None:
        session = MagicMock()
        session.turn_count = 0

        def record_exchange(**kwargs) -> None:
            del kwargs
            session.turn_count = 3

        session.record_exchange.side_effect = record_exchange
        memory_store = MagicMock()
        learning_runtime = MagicMock()
        maybe_reflect = MagicMock()
        last_task_state = object()
        route = RouteDecision(
            mode_override=None,
            model_alias="local_fast",
            requires_retrieval=True,
            deep_analysis=False,
            deterministic_response=None,
            reason="consulta_general",
        )
        recorder = ExchangeRecorder(
            session=session,
            memory_store=memory_store,
            learning_runtime=learning_runtime,
            project_id="demo-project",
            maybe_reflect=maybe_reflect,
            last_task_state_getter=lambda: last_task_state,
        )

        recorder.record(
            user_input="explica router",
            response="respuesta",
            route=route,
            effective_mode="programacion",
            retrieval=None,
            model_alias="local_fast",
            prompt_tokens=42,
            workflow_nodes=["router", "call_model"],
            validation=ValidationResult(status="PASS"),
        )

        session.record_exchange.assert_called_once()
        maybe_reflect.assert_called_once_with(route, None, "respuesta")
        session.save.assert_called_once()
        memory_store.append.assert_called_once_with(
            {
                "turn": 3,
                "mode": "programacion",
                "route_reason": "consulta_general",
                "model_alias": "local_fast",
                "user": "explica router",
                "assistant": "respuesta",
                "selected_paths": [],
            }
        )
        learning_runtime.record_workflow_trace.assert_called_once()
        kwargs = learning_runtime.record_workflow_trace.call_args.kwargs
        self.assertEqual(kwargs["project_id"], "demo-project")
        self.assertEqual(kwargs["turn_count"], 3)
        self.assertEqual(kwargs["workflow_nodes"], ["router", "call_model", "postmortem"])
        self.assertIs(kwargs["last_task_state"], last_task_state)


if __name__ == "__main__":
    unittest.main()
