from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass

from nexo.attachment_history import append_journal_with_attachment_refs
from nexo.contracts import TaskRuntimeState
from nexo.conversation_attachments import AttachmentRef
from nexo.learning_runtime import LearningRuntime
from nexo.pipeline import PipelineRun
from nexo.retrieval import RetrievalPackage
from nexo.router import RouteDecision
from nexo.session import SessionManager
from nexo.storage import JsonlStore
from nexo.validator import ValidationResult


@dataclass
class ExchangeRecorder:
    session: SessionManager
    memory_store: JsonlStore
    learning_runtime: LearningRuntime
    project_id: str
    maybe_reflect: Callable[[RouteDecision, RetrievalPackage | None, str], None]
    last_task_state_getter: Callable[[], TaskRuntimeState | None]

    def record(
        self,
        *,
        user_input: str,
        response: str,
        route: RouteDecision,
        effective_mode: str,
        retrieval: RetrievalPackage | None,
        model_alias: str,
        prompt_tokens: int,
        workflow_nodes: list[str],
        validation: ValidationResult,
        pipeline_run: PipelineRun | None = None,
        budget_input_tokens: int = 0,
        budget_reasoning_tokens: int = 0,
        budget_output_tokens: int = 0,
        prompt_prefix_hash: str = "",
        prompt_prefix_stable: bool = False,
        context_windows: tuple[dict[str, object], ...] = (),
        job_id: str = "",
        model_provider: str = "",
        model_name: str = "",
        selection_mode: str = "",
        fallback_used: bool = False,
        latency_ms: int = 0,
        tokens_per_second: float = 0.0,
        attachment_refs: Sequence[AttachmentRef] = (),
    ) -> None:
        self.session.record_exchange(
            user_input=user_input,
            response=response,
            effective_mode=effective_mode,
            pipeline_run=pipeline_run,
            attachment_refs=attachment_refs,
        )
        journal_entry: dict[str, object] = {
            "turn": self.session.turn_count,
            "mode": effective_mode,
            "route_reason": route.reason,
            "model_alias": model_alias,
            "user": user_input,
            "assistant": response,
            "selected_paths": retrieval.selected_paths if retrieval else [],
        }
        if attachment_refs:
            append_journal_with_attachment_refs(self.memory_store, journal_entry, attachment_refs)
        else:
            self.memory_store.append(journal_entry)
        self.maybe_reflect(route, retrieval, response)
        self.learning_runtime.record_workflow_trace(
            turn_count=self.session.turn_count,
            project_id=self.project_id,
            route=route,
            retrieval=retrieval,
            response=response,
            effective_mode=effective_mode,
            model_alias=model_alias,
            prompt_tokens=prompt_tokens,
            workflow_nodes=workflow_nodes + ["postmortem"],
            validation=validation,
            pipeline_run=pipeline_run,
            last_task_state=self.last_task_state_getter(),
            budget_input_tokens=budget_input_tokens,
            budget_reasoning_tokens=budget_reasoning_tokens,
            budget_output_tokens=budget_output_tokens,
            prompt_prefix_hash=prompt_prefix_hash,
            prompt_prefix_stable=prompt_prefix_stable,
            context_windows=context_windows,
            job_id=job_id,
            model_provider=model_provider,
            model_name=model_name,
            selection_mode=selection_mode,
            fallback_used=fallback_used,
            latency_ms=latency_ms,
            tokens_per_second=tokens_per_second,
        )
        self.session.save()
