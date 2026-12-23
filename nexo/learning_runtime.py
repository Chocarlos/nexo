from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import datetime

from nexo.dream_scheduler import DreamScheduler
from nexo.graphrag import summarize_graph_communities
from nexo.learning import LearningEngine, LearningProfile
from nexo.meta_reflector import MetaReflector
from nexo.project_context import ProjectContextManager
from nexo.retrieval import RetrievalPackage
from nexo.router import RouteDecision
from nexo.storage import JsonlStore, atomic_write_text
from nexo.system_card import SystemCardGenerator

LOGGER = logging.getLogger(__name__)


@dataclass(frozen=True)
class LearningSnapshot:
    profile: LearningProfile
    context: str


@dataclass(frozen=True)
class DreamCycleResult:
    ran: bool
    last_dream_turn: int
    last_dream_at: str
    snapshot: LearningSnapshot


class LearningRuntime:
    def __init__(
        self,
        *,
        learning_engine: LearningEngine,
        project_context: ProjectContextManager,
        memory_store: JsonlStore,
        reflection_store: JsonlStore,
        workflow_store: JsonlStore,
        meta_reflector: MetaReflector | None = None,
        dream_scheduler: DreamScheduler | None = None,
        code_graph: object | None = None,
    ) -> None:
        self.learning_engine = learning_engine
        self.project_context = project_context
        self.memory_store = memory_store
        self.reflection_store = reflection_store
        self.workflow_store = workflow_store
        self.meta_reflector = meta_reflector
        self.dream_scheduler = dream_scheduler or DreamScheduler()
        self.code_graph = code_graph
        self._dirty = True
        self._snapshot = LearningSnapshot(
            profile=LearningProfile.empty(),
            context="",
        )
        self.system_card_generator = SystemCardGenerator()
        self.meta_reflection_file = self.project_context.profile.meta_reflection_file

    def mark_dirty(self) -> None:
        self._dirty = True

    def refresh(self, *, force: bool = False) -> LearningSnapshot:
        if not force and not self._dirty:
            return self._snapshot
        reflections = self.reflection_store.read_all()[-40:]
        memories = self.memory_store.read_all()[-40:]
        workflows = self.workflow_store.read_all()[-60:]
        meta_reflection = self.meta_reflector.load() if self.meta_reflector else self._load_meta_reflection()
        profile = self.learning_engine.build_profile(
            reflections,
            memories,
            workflows,
            meta_reflection.to_dict() if meta_reflection else None,
        )
        # GAP 1: empuja el LearningProfile fresco al code graph compartido para que
        # GraphNode.risk_score / transitive_risk hereden module_risk_scores en runtime
        # (el grafo se crea antes de existir el profile). No bloqueante.
        self._propagate_profile_to_graph(profile)
        kpi_context = self._kpi_learning_context(workflows, profile)
        rendered_context = self.learning_engine.render_learning_context(profile)
        meta_context = ""
        if meta_reflection and meta_reflection.pattern_lines:
            meta_context = "Meta-reflexion consolidada:\n" + "\n".join(
                f"- {item}" for item in meta_reflection.pattern_lines[:6]
            )
        self._snapshot = LearningSnapshot(
            profile=profile,
            context="\n".join(part for part in [kpi_context, rendered_context, meta_context] if part),
        )
        self._dirty = False
        return self._snapshot

    def current(self) -> LearningSnapshot:
        return self.refresh()

    def refresh_profile(self, *, force: bool = False) -> LearningSnapshot:
        return self.refresh(force=force)

    def load_learning_context(self) -> str:
        return self.refresh(force=True).context

    def maybe_reflect(
        self,
        *,
        route: RouteDecision,
        retrieval: RetrievalPackage | None,
        response: str,
        turn_count: int,
        last_reflection_turn: int,
        reflection_interval_turns: int,
    ) -> int:
        if route.deep_analysis or (turn_count - last_reflection_turn) >= reflection_interval_turns:
            selected_paths = retrieval.selected_paths if retrieval else []
            ignored_signal = (
                "No se recuperaron archivos relevantes." if not selected_paths else "Se recupero evidencia estructural."
            )
            assumption = (
                "La consulta pudo resolverse con contexto local."
                if selected_paths
                else "La respuesta dependio mas del razonamiento que de evidencia del repo."
            )
            optimization = (
                "Aumentar o reajustar chunks si faltan archivos clave."
                if not selected_paths
                else "Mantener la recuperacion estructural y revisar si faltan dependencias cercanas."
            )
            self.reflection_store.append(
                {
                    "turn": turn_count,
                    "route_reason": route.reason,
                    "assumption": assumption,
                    "ignored_signal": ignored_signal,
                    "optimization": optimization,
                    "response_excerpt": response[:220],
                }
            )
            self.mark_dirty()
            return turn_count
        return last_reflection_turn

    def maybe_run_dream_cycle(
        self,
        *,
        turn_count: int,
        last_dream_turn: int,
        last_dream_at: str,
        dream_interval_turns: int,
        dream_interval_seconds: int = 14400,
        force: bool = False,
    ) -> DreamCycleResult:
        schedule = self.dream_scheduler.evaluate(
            turn_count=turn_count,
            last_dream_turn=last_dream_turn,
            last_dream_at=last_dream_at,
        )
        if not force and not schedule.due:
            return DreamCycleResult(
                ran=False,
                last_dream_turn=last_dream_turn,
                last_dream_at=last_dream_at,
                snapshot=self.current(),
            )

        rows = self.memory_store.read_all()
        unique_tasks: list[str] = []
        seen: set[str] = set()
        important_paths: list[str] = []
        for row in rows[-20:]:
            user_text = str(row.get("user", "")).strip()
            key = user_text.lower()
            if user_text and key not in seen:
                seen.add(key)
                unique_tasks.append(user_text)
            for path in row.get("selected_paths", []):
                if path not in important_paths:
                    important_paths.append(str(path))

        profile = self.refresh(force=True).profile
        learned_patterns = list(profile.raw_pattern_lines[:10])
        conventions = [line for line in self.learning_engine.project_convention_lines() if line in learned_patterns]
        frequent_errors = [line for line in learned_patterns if line.startswith("Error recurrente detectado:")]
        user_preferences = [line for line in learned_patterns if line.startswith("Preferencia del usuario:")]
        meta_reflection = None
        if self.meta_reflector:
            meta_reflection = self.meta_reflector.analyze_traces(
                workflow_rows=self.workflow_store.read_all()[-120:],
                reflection_rows=self.reflection_store.read_all()[-80:],
                memory_rows=rows[-80:],
            )
            self.meta_reflector.persist(meta_reflection)

        body = [
            f"# Estado consolidado del proyecto {self.project_context.profile.project_name}",
            "",
            "## Tareas recientes",
        ]
        body.extend(f"- {item}" for item in unique_tasks[:10])
        body.extend(["", "## Archivos frecuentes"])
        body.extend(f"- {path}" for path in important_paths[:12] or ["- Sin evidencia frecuente"])
        if learned_patterns:
            body.extend(["", "## Patrones aprendidos"])
            body.extend(f"- {item}" for item in learned_patterns[:6])
        if conventions:
            body.extend(["", "## Convenciones del proyecto"])
            body.extend(f"- {item}" for item in conventions[:4])
        if frequent_errors:
            body.extend(["", "## Errores frecuentes"])
            body.extend(f"- {item}" for item in frequent_errors[:3])
        if user_preferences:
            body.extend(["", "## Preferencias detectadas"])
            body.extend(f"- {item}" for item in user_preferences[:4])
        if meta_reflection and meta_reflection.pattern_lines:
            body.extend(["", "## Meta-reflexion"])
            body.extend(f"- {item}" for item in meta_reflection.pattern_lines[:6])
        if meta_reflection and meta_reflection.recommended_actions:
            body.extend(["", "## Acciones recomendadas"])
            body.extend(f"- {item}" for item in meta_reflection.recommended_actions[:6])
        if meta_reflection:
            body.extend(["", "## Procedencia"])
            body.append(
                f"- Fuente: ciclo Auto-Dream (MetaReflector); generado {meta_reflection.generated_at}; "
                f"ventana={meta_reflection.analyzed_workflows} workflows / "
                f"{meta_reflection.analyzed_reflections} reflexiones / "
                f"{meta_reflection.analyzed_memories} memorias; "
                f"confianza={meta_reflection.confidence:.2f}"
            )
        graph_summaries = self._summarize_graph_communities_for_dream()
        if graph_summaries:
            body.extend(["", "## Comunidades GraphRAG"])
            body.extend(f"- {item.title}: {item.summary[:180]}" for item in graph_summaries[:6])
        atomic_write_text(self.project_context.profile.dream_file, "\n".join(body))
        self.generate_system_card()
        refreshed_at = datetime.now().isoformat(timespec="seconds")
        self.mark_dirty()
        snapshot = self.refresh(force=True)
        return DreamCycleResult(
            ran=True,
            last_dream_turn=turn_count,
            last_dream_at=refreshed_at,
            snapshot=snapshot,
        )

    def _propagate_profile_to_graph(self, profile: LearningProfile) -> None:
        """GAP 1: entrega el LearningProfile fresco al code graph real (module_risk_scores).

        ``code_graph`` es opcional y duck-typed. Si no expone ``update_learning_profile``
        (o falla) no pasa nada: el grafo es un acelerador/guardia, nunca un bloqueante del
        refresh de learning. La propia API del grafo ya traga errores; este guard extra
        cubre el caso de un code_graph que no sea un CodeKnowledgeGraph.
        """
        graph = self.code_graph
        if graph is None:
            return
        updater = getattr(graph, "update_learning_profile", None)
        if not callable(updater):
            return
        try:
            updater(profile)
        except Exception as exc:
            # Solo el tipo en WARNING: el texto de la excepcion podria arrastrar contenido.
            LOGGER.warning("No se pudo actualizar el perfil de aprendizaje (%s)", type(exc).__name__)
            LOGGER.debug("Detalle del fallo del perfil de aprendizaje", exc_info=True)

    def _summarize_graph_communities_for_dream(self):
        if self.code_graph is None:
            return []
        try:
            return summarize_graph_communities(self.code_graph)
        except Exception:
            return []

    def dream_context(self) -> str:
        dream_file = self.project_context.profile.dream_file
        if not dream_file.exists():
            return ""
        content = dream_file.read_text(encoding="utf-8")
        return f"Estado consolidado local:\n{content[:1200]}"

    def generate_system_card(self) -> str:
        target = self.project_context.profile.data_dir / "system_card.md"
        self.system_card_generator.generate(
            self.workflow_store,
            self.reflection_store,
            self.refresh(force=True).profile,
            self.project_context.profile.project_name,
            target,
        )
        return str(target)

    def record_workflow_trace(
        self,
        *,
        turn_count: int,
        project_id: str,
        route,
        retrieval,
        response: str,
        effective_mode: str,
        model_alias: str,
        prompt_tokens: int,
        workflow_nodes: list[str],
        validation,
        pipeline_run,
        last_task_state,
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
    ) -> None:
        self.workflow_store.append(
            {
                "turn": turn_count,
                "project_id": project_id,
                "job_id": job_id,
                "mode": effective_mode,
                "route_reason": route.reason,
                "reasoning_effort_used": getattr(route.reasoning_effort, "value", "medium"),
                "model_alias": model_alias,
                "model_provider": model_provider,
                "model_name": model_name,
                "selection_mode": selection_mode,
                "fallback_used": fallback_used,
                "prompt_tokens": prompt_tokens,
                "latency_ms": latency_ms,
                "tokens_per_second": tokens_per_second,
                "budget_input_tokens": budget_input_tokens,
                "budget_reasoning_tokens": budget_reasoning_tokens,
                "budget_output_tokens": budget_output_tokens,
                "prompt_prefix_hash": prompt_prefix_hash,
                "prompt_prefix_stable": prompt_prefix_stable,
                "context_windows": list(context_windows),
                "workflow_nodes": workflow_nodes,
                "deep_analysis": route.deep_analysis,
                "selected_paths": retrieval.selected_paths if retrieval else [],
                "retrieval_tokens": retrieval.approx_tokens if retrieval else 0,
                "pipeline_kind": pipeline_run.interpretation.kind if pipeline_run else "",
                "plan_approval_required": bool(pipeline_run.pending_plan) if pipeline_run else False,
                "plan_approval_kind": pipeline_run.pending_plan.kind
                if pipeline_run and pipeline_run.pending_plan
                else "",
                "plan_approval_output_count": (
                    len(pipeline_run.pending_plan.output_paths) if pipeline_run and pipeline_run.pending_plan else 0
                ),
                "pipeline_read_targets": list(pipeline_run.plan.read_targets) if pipeline_run else [],
                "pipeline_output_paths": list(pipeline_run.interpretation.output_paths) if pipeline_run else [],
                "pipeline_executed_read_targets": list(pipeline_run.executed_read_targets) if pipeline_run else [],
                "pipeline_dependency_depth_reached": pipeline_run.dependency_depth_reached if pipeline_run else 0,
                "pipeline_files_per_depth": [list(level) for level in pipeline_run.files_per_depth]
                if pipeline_run
                else [],
                "pipeline_progress_updates": [item.to_dict() for item in pipeline_run.progress_updates]
                if pipeline_run
                else [],
                "pipeline_task_state": pipeline_run.task_state.to_dict() if pipeline_run else {},
                "pipeline_subtasks": [item.to_dict() for item in pipeline_run.task_state.subtasks]
                if pipeline_run
                else [],
                "evidence_ledger": pipeline_run.evidence_ledger.to_dict()
                if pipeline_run and pipeline_run.evidence_ledger
                else {},
                "runtime_task_state": last_task_state.to_dict() if last_task_state else {},
                "validation_status": validation.status,
                "validation_issues": list(validation.issues),
                "response_preview": response[:240],
            }
        )
        self.mark_dirty()

    def _load_meta_reflection(self) -> dict[str, object] | None:
        if not self.meta_reflection_file.exists():
            return None
        try:
            import json

            payload = json.loads(self.meta_reflection_file.read_text(encoding="utf-8", errors="replace"))
        except Exception:
            return None
        return payload if isinstance(payload, dict) else None

    @staticmethod
    def _kpi_learning_context(
        workflow_rows: list[dict[str, object]],
        profile: LearningProfile,
    ) -> str:
        if not workflow_rows:
            return ""
        total = max(1, len(workflow_rows))
        revise_rate = sum(str(row.get("validation_status", "")).upper() == "REVISE" for row in workflow_rows) / total
        rollback_rate = (
            sum(
                str((row.get("runtime_task_state") or {}).get("status", "")).lower() == "rolled_back"
                for row in workflow_rows
                if isinstance(row.get("runtime_task_state"), dict)
            )
            / total
        )
        top_risks = sorted(profile.module_risk_scores.items(), key=lambda item: (-item[1], item[0]))[:3]
        lines = [
            "KPIs operativos recientes:",
            f"- Tasa de revisiones forzadas: {revise_rate:.1%}",
            f"- Tasa de rollbacks: {rollback_rate:.1%}",
        ]
        for path, score in top_risks:
            lines.append(f"- Riesgo historico prioritario: {path} ({score:.2f})")
        return "\n".join(lines)
