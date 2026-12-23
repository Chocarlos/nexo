from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from typing import Any, cast

from nexo.activity import ActivityLogger
from nexo.attachment_history import load_attachment_ref_overlay, preserve_state_attachment_refs
from nexo.commands import CommandResult
from nexo.contracts import ActionResult, AgentAction, AgentGoal, AgentRuntimeState, PendingPlan, TaskRuntimeState
from nexo.conversation_attachments import AttachmentRef
from nexo.inventory import ProjectInventory
from nexo.learning import LearningEngine, LearningProfile
from nexo.learning_runtime import LearningRuntime
from nexo.memory import ConversationMemory, Message
from nexo.modes import MODE_PROMPTS
from nexo.patcher import PendingPatch
from nexo.pipeline import PipelineRun
from nexo.project_context import ProjectContextManager
from nexo.shell_runner import PendingAction
from nexo.storage import JsonlStore, PersistedState, ProjectStateStore, _jsonl_lock_for
from nexo.transcript import TranscriptStore
from nexo.turn_todos import TurnTodoCheckpoint


@dataclass(frozen=True)
class SessionArtifacts:
    session: SessionManager
    memory_store: JsonlStore
    reflection_store: JsonlStore
    workflow_store: JsonlStore


@dataclass
class SessionManager:
    memory: ConversationMemory
    state_store: ProjectStateStore
    mode: str
    active_context: str = ""
    turn_count: int = 0
    last_reflection_turn: int = 0
    last_dream_turn: int = 0
    last_dream_at: str = ""
    deep_analysis_enabled: bool = False
    pending_action: PendingAction | None = None
    pending_patch: PendingPatch | None = None
    pending_plan: PendingPlan | None = None
    learning_context: str = ""
    learning_profile: LearningProfile = field(default_factory=LearningProfile.empty)
    last_model_alias_used: str = ""
    model_notice: str = ""
    last_task_state: TaskRuntimeState | None = None
    last_agent_goal: AgentGoal | None = None
    last_agent_state: AgentRuntimeState | None = None
    last_agent_plan: tuple[AgentAction, ...] = ()
    last_action_results: tuple[ActionResult, ...] = ()
    patch_retry_count: int = 0
    show_reasoning: bool = False
    reasoning_effort_override: str = ""
    mode_is_pinned: bool = False
    last_effective_mode: str = ""
    transcript: TranscriptStore | None = None

    @classmethod
    def create_for_project(
        cls,
        project_context: ProjectContextManager,
        *,
        default_mode: str,
        max_messages: int,
        summary_max_chars: int,
    ) -> SessionArtifacts:
        state_store = ProjectStateStore(project_context.profile.state_file)
        persisted_state = state_store.load(default_mode)
        memory_store = JsonlStore(project_context.profile.memory_file)
        reflection_store = JsonlStore(project_context.profile.reflections_file)
        workflow_store = JsonlStore(project_context.profile.workflow_file)
        memory = ConversationMemory(
            max_messages=max_messages,
            summary_max_chars=summary_max_chars,
        )
        memory.load(messages=persisted_state.messages, summary=persisted_state.summary)
        overlay = load_attachment_ref_overlay(
            project_context.profile.state_file,
            max_messages=max_messages,
            conversation_id=project_context.profile.conversation_id,
        )
        memory.apply_attachment_ref_overlay(overlay)
        # El journal es un overlay por mensaje, no un fallback todo-o-nada:
        # snapshots mixtos pueden conservar refs en unos turnos y perderlas en
        # otros durante una migracion legacy.
        memory.restore_attachment_refs_from_journal(
            memory_store.tail(max(1, max_messages)),
            conversation_id=project_context.profile.conversation_id,
        )
        transcript = TranscriptStore(
            project_context.profile.state_file.with_name("transcript.sqlite3"),
            project_context.profile.conversation_id or "legacy",
        )
        transcript.migrate_legacy(project_context.profile.state_file)
        if (
            persisted_state.transcript_generation or transcript.was_reset
        ) and persisted_state.transcript_generation != transcript.generation:
            # A crash after clear's SQL commit must not resurrect an older state/summary.
            memory.load(messages=transcript.page(limit=min(max_messages, 50))["messages"], summary="")
        memory.on_add = transcript.append
        memory.on_clear = transcript.clear
        session = cls(
            memory=memory,
            transcript=transcript,
            state_store=state_store,
            mode=persisted_state.mode or default_mode,
            mode_is_pinned=persisted_state.mode_is_pinned and persisted_state.mode in MODE_PROMPTS,
            last_effective_mode=persisted_state.last_effective_mode
            if persisted_state.last_effective_mode in MODE_PROMPTS
            else "",
            active_context=persisted_state.active_context,
            turn_count=persisted_state.turn_count,
            last_reflection_turn=persisted_state.last_reflection_turn,
            last_dream_turn=persisted_state.last_dream_turn,
            last_dream_at=persisted_state.last_dream_at,
            deep_analysis_enabled=persisted_state.deep_analysis_enabled,
            pending_patch=PendingPatch.from_dict(persisted_state.pending_patch),
            pending_plan=PendingPlan.from_dict(persisted_state.pending_plan),
            patch_retry_count=persisted_state.patch_retry_count,
            last_task_state=TaskRuntimeState.from_dict(persisted_state.last_task_state),
            last_agent_goal=_safe_agent_goal_from_dict(persisted_state.last_agent_goal),
            last_agent_state=_safe_agent_state_from_dict(persisted_state.last_agent_state),
            last_agent_plan=_safe_agent_actions_from_list(persisted_state.last_agent_plan),
            last_action_results=_safe_action_results_from_list(persisted_state.last_action_results),
            show_reasoning=persisted_state.show_reasoning,
            reasoning_effort_override=persisted_state.reasoning_effort_override,
        )
        return SessionArtifacts(
            session=session,
            memory_store=memory_store,
            reflection_store=reflection_store,
            workflow_store=workflow_store,
        )

    def save(self) -> None:
        # ProjectStateStore predates rich messages and has no cross-instance
        # lock.  Serialize its base write plus our structural-ref overlay under
        # the same path RLock used by the journal helpers.
        with _jsonl_lock_for(self.state_store.state_file):
            self._save_unlocked()

    def _save_unlocked(self) -> None:
        messages, summary = self.memory.snapshot()
        self.state_store.save(
            PersistedState(
                mode=self.mode,
                mode_is_pinned=self.mode_is_pinned,
                last_effective_mode=self.last_effective_mode,
                transcript_generation=self.transcript.generation if self.transcript else "",
                summary=summary,
                active_context=self.active_context,
                messages=cast(Any, messages),
                turn_count=self.turn_count,
                last_reflection_turn=self.last_reflection_turn,
                last_dream_turn=self.last_dream_turn,
                last_dream_at=self.last_dream_at,
                deep_analysis_enabled=self.deep_analysis_enabled,
                pending_patch=self.pending_patch.to_dict() if self.pending_patch else None,
                pending_plan=self.pending_plan.to_dict() if self.pending_plan else None,
                patch_retry_count=self.patch_retry_count,
                last_task_state=self.last_task_state.to_dict() if self.last_task_state else None,
                last_agent_goal=self.last_agent_goal.to_dict() if self.last_agent_goal else None,
                last_agent_state=self.last_agent_state.to_dict() if self.last_agent_state else None,
                last_agent_plan=[action.to_dict() for action in self.last_agent_plan],
                last_action_results=[result.to_dict() for result in self.last_action_results],
                show_reasoning=self.show_reasoning,
                reasoning_effort_override=self.reasoning_effort_override,
            )
        )
        if any(message.get("attachment_refs") for message in messages):
            preserve_state_attachment_refs(self.state_store.state_file, messages)

    def clear(self) -> None:
        TurnTodoCheckpoint(self.state_store.state_file).clear()
        self.memory.clear()
        self.active_context = ""
        self.pending_action = None
        self.pending_patch = None
        self.pending_plan = None
        self.last_agent_goal = None
        self.last_agent_state = None
        self.last_agent_plan = ()
        self.last_action_results = ()
        self.patch_retry_count = 0
        self.save()

    def apply_command_result(
        self,
        result: CommandResult,
        user_input: str,
        *,
        activity_logger: ActivityLogger,
        inventory: ProjectInventory,
        learning_engine: LearningEngine,
        learning_runtime: LearningRuntime,
        refresh_learning_profile,
    ) -> None:
        from nexo.credentials import scrub_secret_arguments
        from nexo.redaction import redact_sensitive_text

        # El input puede traer credenciales pegadas por el usuario: se enmascara
        # el argumento de /keys y, ademas, cualquier secreto generico (claves de
        # proveedor, asignaciones, tokens) antes de persistir en memoria local.
        command_messages: list[Message] = [
            {"role": "user", "content": redact_sensitive_text(scrub_secret_arguments(user_input))}
        ]
        if result.memory_note:
            command_messages.append({"role": "assistant", "content": result.memory_note})
        for message in command_messages:
            if result.compact_summary is None:
                self.memory.add(str(message["role"]), str(message["content"]))
            elif self.memory.on_add is not None:
                # /compact y su nota van al transcript, sin desplazar la cola viva original.
                self.memory.on_add(message)
        if result.new_mode:
            self.mode = result.new_mode
            activity_logger.info(f"Modo actualizado a: {self.mode}")
        if result.clear_memory:
            TurnTodoCheckpoint(self.state_store.state_file).clear()
            self.memory.clear()
        if result.compact_summary is not None:
            self.memory.compact(result.compact_summary, keep_recent=result.compact_keep_recent)
        if result.context_note is not None:
            self.active_context = result.context_note
        if result.pending_action is not None:
            self.pending_action = result.pending_action
        if result.clear_pending_action:
            self.pending_action = None
        if result.pending_patch is not None:
            self.pending_patch = result.pending_patch
        if result.clear_pending_patch:
            self.pending_patch = None
        if result.pending_plan is not None:
            self.pending_plan = result.pending_plan
        if result.clear_pending_plan:
            self.pending_plan = None
        if result.patch_retry_count:
            self.patch_retry_count = result.patch_retry_count
        elif result.clear_pending_patch and not result.preserve_patch_retry_count:
            self.patch_retry_count = 0
        if result.show_reasoning is not None:
            self.show_reasoning = result.show_reasoning
        if result.reasoning_effort_override is not None:
            self.reasoning_effort_override = result.reasoning_effort_override
        if result.task_state is not None:
            self.last_task_state = result.task_state
        if result.refresh_inventory:
            inventory.refresh(force=True)
            learning_engine.invalidate()
            learning_runtime.mark_dirty()
            refresh_learning_profile(force=True)
        self.save()

    def record_exchange(
        self,
        *,
        user_input: str,
        response: str,
        effective_mode: str,
        pipeline_run: PipelineRun | None = None,
        attachment_refs: Sequence[AttachmentRef] = (),
    ) -> None:
        from nexo.redaction import redact_sensitive_text

        # Defensa en profundidad de "secreto en reposo": si el usuario pega una
        # credencial en una consulta normal, no debe persistir en claro en
        # memory.jsonl. La respuesta del asistente se conserva tal cual (mismo
        # criterio que apply_command_result, que solo redacta el lado del usuario).
        self.memory.add("user", redact_sensitive_text(user_input), attachment_refs=attachment_refs)
        self.memory.add("assistant", response)
        self.turn_count += 1
        self.last_effective_mode = effective_mode
        if not self.mode_is_pinned:
            self.mode = effective_mode
        if pipeline_run and self.last_task_state is None:
            self.last_task_state = pipeline_run.task_state

    def handle_pending_plan_response(
        self,
        user_input: str,
        continue_with_plan: Callable[[PendingPlan], str],
    ) -> str | None:
        pending = self.pending_plan
        if pending is None:
            return None
        normalized = " ".join(user_input.lower().strip().split())
        if normalized in {"/cancel", "cancel", "cancela", "cancelar"}:
            self.pending_plan = None
            self.save()
            return "Plan cancelado."
        if normalized in {"si", "sí", "si procede", "sí procede", "si, procede", "sí, procede"}:
            self.pending_plan = None
            self.save()
            return continue_with_plan(pending)
        if user_input.strip().startswith("/"):
            return None
        adjusted = pending.with_adjustment(user_input.strip())
        self.pending_plan = None
        self.save()
        return continue_with_plan(adjusted)

    @staticmethod
    def approved_plan_query(pending: PendingPlan) -> str:
        if not pending.adjustment:
            return pending.original_input
        return f"{pending.original_input}\n\nAjuste del usuario al plan aprobado:\n{pending.adjustment}"


def _safe_agent_goal_from_dict(payload: dict[str, object] | None) -> AgentGoal | None:
    try:
        return AgentGoal.from_dict(payload)
    except (TypeError, ValueError):
        return None


def _safe_agent_state_from_dict(payload: dict[str, object] | None) -> AgentRuntimeState | None:
    try:
        return AgentRuntimeState.from_dict(payload)
    except (TypeError, ValueError):
        return None


def _safe_agent_actions_from_list(payload: list[dict[str, object]]) -> tuple[AgentAction, ...]:
    actions: list[AgentAction] = []
    for item in payload:
        try:
            parsed = AgentAction.from_dict(item if isinstance(item, dict) else None)
        except (TypeError, ValueError):
            parsed = None
        if parsed:
            actions.append(parsed)
    return tuple(actions)


def _safe_action_results_from_list(payload: list[dict[str, object]]) -> tuple[ActionResult, ...]:
    results: list[ActionResult] = []
    for item in payload:
        try:
            parsed = ActionResult.from_dict(item if isinstance(item, dict) else None)
        except (TypeError, ValueError):
            parsed = None
        if parsed:
            results.append(parsed)
    return tuple(results)
