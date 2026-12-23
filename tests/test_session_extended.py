from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock

from nexo.commands.base import CommandResult
from nexo.contracts import PendingPlan, TaskRuntimeState
from nexo.memory import ConversationMemory
from nexo.patcher import PendingPatch, ProposedFileChange
from nexo.session import SessionManager
from nexo.shell_runner import PendingAction
from nexo.storage import ProjectStateStore


def _make_session(**overrides) -> SessionManager:
    tmp = tempfile.mkdtemp()
    state_store = ProjectStateStore(Path(tmp) / "state.json")
    memory = ConversationMemory(max_messages=10, summary_max_chars=500)
    defaults = {
        "memory": memory,
        "state_store": state_store,
        "mode": "programacion",
    }
    defaults.update(overrides)
    return SessionManager(**defaults)


def _make_patch() -> PendingPatch:
    return PendingPatch(changes=(ProposedFileChange(path="a.py", content="x", language="python"),))


def _make_action() -> PendingAction:
    return PendingAction(
        description="test",
        argv=["git", "status"],
        cwd="/tmp",
        requires_confirmation=False,
    )


class TestSessionClear(unittest.TestCase):
    def test_clear_resets_memory(self) -> None:
        session = _make_session()
        session.memory.add("user", "hola")
        session.clear()
        messages, _ = session.memory.snapshot()
        self.assertEqual(messages, [])

    def test_clear_resets_active_context(self) -> None:
        session = _make_session()
        session.active_context = "contexto previo"
        session.clear()
        self.assertEqual(session.active_context, "")

    def test_clear_resets_pending_action(self) -> None:
        session = _make_session()
        session.pending_action = _make_action()
        session.clear()
        self.assertIsNone(session.pending_action)

    def test_clear_resets_pending_patch(self) -> None:
        session = _make_session()
        session.pending_patch = _make_patch()
        session.clear()
        self.assertIsNone(session.pending_patch)

    def test_clear_resets_pending_plan(self) -> None:
        session = _make_session()
        session.pending_plan = PendingPlan(
            original_input="q", effective_query="q", summary="s", kind="task", tasks=("t1",)
        )
        session.clear()
        self.assertIsNone(session.pending_plan)

    def test_clear_resets_patch_retry_count(self) -> None:
        session = _make_session()
        session.patch_retry_count = 5
        session.clear()
        self.assertEqual(session.patch_retry_count, 0)

    def test_clear_resets_agent_state(self) -> None:
        session = _make_session()
        session.last_agent_goal = MagicMock()
        session.last_agent_state = MagicMock()
        session.last_agent_plan = (MagicMock(),)
        session.last_action_results = (MagicMock(),)
        session.clear()
        self.assertIsNone(session.last_agent_goal)
        self.assertIsNone(session.last_agent_state)
        self.assertEqual(session.last_agent_plan, ())
        self.assertEqual(session.last_action_results, ())


class TestApplyCommandResult(unittest.TestCase):
    def _apply(self, result: CommandResult, session: SessionManager | None = None) -> SessionManager:
        if session is None:
            session = _make_session()
        session.apply_command_result(
            result,
            user_input="hola",
            activity_logger=MagicMock(),
            inventory=MagicMock(),
            learning_engine=MagicMock(),
            learning_runtime=MagicMock(),
            refresh_learning_profile=MagicMock(),
        )
        return session

    def test_new_mode_updates_session_mode(self) -> None:
        session = _make_session()
        self._apply(CommandResult(handled=True, new_mode="depuracion"), session)
        self.assertEqual(session.mode, "depuracion")

    def test_clear_memory_clears_it(self) -> None:
        session = _make_session()
        session.memory.add("user", "hola")
        self._apply(CommandResult(handled=True, clear_memory=True), session)
        messages, _ = session.memory.snapshot()
        self.assertEqual(messages, [])

    def test_context_note_updates_active_context(self) -> None:
        session = _make_session()
        self._apply(CommandResult(handled=True, context_note="nuevo contexto"), session)
        self.assertEqual(session.active_context, "nuevo contexto")

    def test_pending_action_set(self) -> None:
        session = _make_session()
        action = _make_action()
        self._apply(CommandResult(handled=True, pending_action=action), session)
        self.assertIs(session.pending_action, action)

    def test_clear_pending_action(self) -> None:
        session = _make_session()
        session.pending_action = _make_action()
        self._apply(CommandResult(handled=True, clear_pending_action=True), session)
        self.assertIsNone(session.pending_action)

    def test_pending_patch_set(self) -> None:
        session = _make_session()
        patch_ = _make_patch()
        self._apply(CommandResult(handled=True, pending_patch=patch_), session)
        self.assertIs(session.pending_patch, patch_)

    def test_clear_pending_patch(self) -> None:
        session = _make_session()
        session.pending_patch = _make_patch()
        self._apply(CommandResult(handled=True, clear_pending_patch=True), session)
        self.assertIsNone(session.pending_patch)

    def test_clear_pending_patch_resets_retry_count(self) -> None:
        session = _make_session()
        session.patch_retry_count = 3
        self._apply(CommandResult(handled=True, clear_pending_patch=True, preserve_patch_retry_count=False), session)
        self.assertEqual(session.patch_retry_count, 0)

    def test_preserve_patch_retry_count(self) -> None:
        session = _make_session()
        session.patch_retry_count = 3
        self._apply(CommandResult(handled=True, clear_pending_patch=True, preserve_patch_retry_count=True), session)
        self.assertEqual(session.patch_retry_count, 3)

    def test_patch_retry_count_updated_when_set(self) -> None:
        session = _make_session()
        self._apply(CommandResult(handled=True, patch_retry_count=2), session)
        self.assertEqual(session.patch_retry_count, 2)

    def test_pending_plan_set(self) -> None:
        session = _make_session()
        plan = PendingPlan(original_input="q", effective_query="q", summary="s", kind="task", tasks=("t1",))
        self._apply(CommandResult(handled=True, pending_plan=plan), session)
        self.assertIs(session.pending_plan, plan)

    def test_clear_pending_plan(self) -> None:
        session = _make_session()
        session.pending_plan = PendingPlan(original_input="q", effective_query="q", summary="s", kind="task")
        self._apply(CommandResult(handled=True, clear_pending_plan=True), session)
        self.assertIsNone(session.pending_plan)

    def test_show_reasoning_updated(self) -> None:
        session = _make_session()
        self._apply(CommandResult(handled=True, show_reasoning=True), session)
        self.assertTrue(session.show_reasoning)

    def test_reasoning_effort_override_updated(self) -> None:
        session = _make_session()
        self._apply(CommandResult(handled=True, reasoning_effort_override="high"), session)
        self.assertEqual(session.reasoning_effort_override, "high")

    def test_task_state_updated(self) -> None:
        session = _make_session()
        state = TaskRuntimeState(status="completed", current_step="done", loop_iteration=1)
        self._apply(CommandResult(handled=True, task_state=state), session)
        self.assertIs(session.last_task_state, state)

    def test_refresh_inventory_calls_callbacks(self) -> None:
        session = _make_session()
        mock_inventory = MagicMock()
        mock_learning_engine = MagicMock()
        mock_learning_runtime = MagicMock()
        mock_refresh = MagicMock()
        session.apply_command_result(
            CommandResult(handled=True, refresh_inventory=True),
            user_input="refresh",
            activity_logger=MagicMock(),
            inventory=mock_inventory,
            learning_engine=mock_learning_engine,
            learning_runtime=mock_learning_runtime,
            refresh_learning_profile=mock_refresh,
        )
        mock_inventory.refresh.assert_called_once_with(force=True)
        mock_learning_engine.invalidate.assert_called_once()
        mock_learning_runtime.mark_dirty.assert_called_once()
        mock_refresh.assert_called_once_with(force=True)


class TestRecordExchange(unittest.TestCase):
    def test_increments_turn_count(self) -> None:
        session = _make_session()
        session.record_exchange(user_input="hola", response="resp", effective_mode="programacion")
        self.assertEqual(session.turn_count, 1)

    def test_updates_mode(self) -> None:
        session = _make_session()
        session.record_exchange(user_input="h", response="r", effective_mode="revision")
        self.assertEqual(session.mode, "revision")

    def test_sets_task_state_from_pipeline_run(self) -> None:
        session = _make_session()
        state = TaskRuntimeState(status="completed", current_step="done", loop_iteration=0)
        pipeline_run = MagicMock()
        pipeline_run.task_state = state
        session.record_exchange(user_input="h", response="r", effective_mode="prog", pipeline_run=pipeline_run)
        self.assertIs(session.last_task_state, state)

    def test_does_not_override_existing_task_state(self) -> None:
        session = _make_session()
        existing_state = TaskRuntimeState(status="running", current_step="work", loop_iteration=1)
        session.last_task_state = existing_state
        pipeline_run = MagicMock()
        pipeline_run.task_state = MagicMock()
        session.record_exchange(user_input="h", response="r", effective_mode="prog", pipeline_run=pipeline_run)
        self.assertIs(session.last_task_state, existing_state)

    def test_redacts_secret_in_user_input(self) -> None:
        # [33]p2: una credencial pegada en una consulta normal no debe quedar en
        # claro en la memoria conversacional (secreto en reposo).
        session = _make_session()
        secret = "sk-ABCDEFGHIJKLMNOP1234567890abcd"
        session.record_exchange(
            user_input=f"revisa esto: OPENAI_API_KEY={secret}",
            response="ok",
            effective_mode="programacion",
        )
        messages, _ = session.memory.snapshot()
        user_message = next(m for m in messages if m["role"] == "user")
        self.assertNotIn(secret, user_message["content"])
        self.assertIn("[REDACTED", user_message["content"])

    def test_preserves_normal_user_input(self) -> None:
        # No hay sobre-redaccion: el texto normal se conserva intacto.
        session = _make_session()
        session.record_exchange(
            user_input="arregla el bug del parser en core.py",
            response="hecho",
            effective_mode="programacion",
        )
        messages, _ = session.memory.snapshot()
        user_message = next(m for m in messages if m["role"] == "user")
        self.assertEqual(user_message["content"], "arregla el bug del parser en core.py")


class TestHandlePendingPlanResponse(unittest.TestCase):
    def _plan(self) -> PendingPlan:
        return PendingPlan(
            original_input="pregunta original",
            effective_query="pregunta original",
            summary="s",
            kind="task",
            tasks=("t1",),
        )

    def test_returns_none_when_no_pending_plan(self) -> None:
        session = _make_session()
        result = session.handle_pending_plan_response("si", lambda p: "executed")
        self.assertIsNone(result)

    def test_cancel_clears_plan(self) -> None:
        session = _make_session()
        session.pending_plan = self._plan()
        result = session.handle_pending_plan_response("/cancel", lambda p: "")
        self.assertEqual(result, "Plan cancelado.")
        self.assertIsNone(session.pending_plan)

    def test_cancel_word_clears_plan(self) -> None:
        session = _make_session()
        session.pending_plan = self._plan()
        result = session.handle_pending_plan_response("cancelar", lambda p: "")
        self.assertEqual(result, "Plan cancelado.")

    def test_si_executes_plan(self) -> None:
        session = _make_session()
        session.pending_plan = self._plan()
        executed = []
        result = session.handle_pending_plan_response("si", lambda p: (executed.append(p), "ok")[1])
        self.assertEqual(result, "ok")
        self.assertIsNone(session.pending_plan)
        self.assertEqual(len(executed), 1)

    def test_si_procede_executes_plan(self) -> None:
        session = _make_session()
        session.pending_plan = self._plan()
        result = session.handle_pending_plan_response("sí procede", lambda p: "done")
        self.assertEqual(result, "done")

    def test_slash_command_returns_none(self) -> None:
        session = _make_session()
        session.pending_plan = self._plan()
        result = session.handle_pending_plan_response("/status", lambda p: "")
        self.assertIsNone(result)

    def test_adjustment_applies_to_plan(self) -> None:
        session = _make_session()
        session.pending_plan = self._plan()
        captured = []
        session.handle_pending_plan_response("ajuste especifico", lambda p: (captured.append(p), "adj")[1])
        self.assertIsNone(session.pending_plan)
        self.assertEqual(len(captured), 1)
        self.assertEqual(captured[0].adjustment, "ajuste especifico")


class TestApprovedPlanQuery(unittest.TestCase):
    def test_no_adjustment_returns_original_input(self) -> None:
        plan = PendingPlan(original_input="pregunta", effective_query="pregunta", summary="s", kind="task")
        result = SessionManager.approved_plan_query(plan)
        self.assertEqual(result, "pregunta")

    def test_with_adjustment_includes_both(self) -> None:
        plan = PendingPlan(
            original_input="pregunta", effective_query="pregunta", summary="s", kind="task", adjustment="ajuste"
        )
        result = SessionManager.approved_plan_query(plan)
        self.assertIn("pregunta", result)
        self.assertIn("ajuste", result)
        self.assertIn("Ajuste del usuario", result)
