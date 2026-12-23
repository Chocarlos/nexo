from __future__ import annotations

import time
from collections.abc import Iterable
from concurrent.futures import TimeoutError as FutureTimeoutError
from contextvars import copy_context
from typing import TYPE_CHECKING

from nexo import pipeline_bfs, pipeline_planning
from nexo.contracts import PendingPlan, ProgressUpdate, StrategyDecision, TaskRuntimeState, effort_to_budget
from nexo.deep_analysis import DeepRepoAnalyzer
from nexo.deep_investigation import (
    EvidenceLedger,
    seed_evidence_ledger,
)
from nexo.pipeline_types import (
    BFSResult,
    ExecutionResult,
    GatheredFile,
    PipelineExecutionContext,
    PipelineInterpretation,
    PipelinePlan,
    PipelineRun,
)

if TYPE_CHECKING:
    from nexo.activity import ActivityLogger
    from nexo.context_drift import ContextDriftDetector
    from nexo.inventory import ProjectInventory
    from nexo.learning import LearningProfile
    from nexo.path_resolver import PathResolver
    from nexo.plan_engine import PlanEngine
    from nexo.project_context import ProjectContextManager
    from nexo.router import RouteDecision

DEEP_ANALYSIS_CONTEXT_CHARS = 4500
DEEP_ANALYSIS_CACHE_SECONDS = 300
AUTO_DEEP_ANALYSIS_KINDS = pipeline_planning.AUTO_DEEP_ANALYSIS_KINDS


class PipelineExecutionMixin:
    if TYPE_CHECKING:  # pragma: no cover
        # Miembros aportados por la clase host concreta (AgentPipeline).
        project_context: ProjectContextManager
        inventory: ProjectInventory
        activity_logger: ActivityLogger
        context_drift: ContextDriftDetector | None
        deep_analysis_timeout_seconds: int
        path_resolver: PathResolver
        plan_engine: PlanEngine
        _read_cache: dict[tuple[str, int, int], GatheredFile]

    def run(
        self,
        *,
        user_input: str,
        route: RouteDecision,
        effective_mode: str,
        max_file_chars: int,
        strategy: StrategyDecision | None = None,
        interpretation: PipelineInterpretation | None = None,
        learning_profile: LearningProfile | None = None,
        deep_analysis_enabled: bool = False,
        approved_plan: PendingPlan | None = None,
    ) -> PipelineRun:
        progress_updates: list[ProgressUpdate] = []
        if interpretation is None:
            interpretation = self.interpret(user_input, route, effective_mode)
        self._record_progress(progress_updates, "interpret", f"Tarea interpretada como `{interpretation.kind}`.")
        effort_budget = (
            effort_to_budget(strategy.reasoning_effort) if strategy else effort_to_budget(route.reasoning_effort)
        )
        evidence_ledger: EvidenceLedger | None = None
        if (
            effort_budget.requires_hypothesis_pass
            or effort_budget.requires_completion_checklist
            or effort_budget.allow_multi_window_context
        ):
            evidence_ledger = seed_evidence_ledger(
                objective=interpretation.effective_query or user_input,
                query=user_input,
                interpretation_kind=interpretation.kind,
                target_paths=interpretation.target_paths,
                reference_paths=interpretation.reference_paths,
                output_paths=interpretation.output_paths,
                risk_paths=strategy.risk_paths if strategy else (),
                max_evidence_items=effort_budget.max_evidence_items,
            )
            self._record_progress(
                progress_updates,
                "problem_map",
                "XHIGH: problema mapeado y ledger de evidencia inicializado.",
            )
            if evidence_ledger.hypotheses:
                self._record_progress(
                    progress_updates,
                    "hypothesis",
                    f"XHIGH: se registraron {len(evidence_ledger.hypotheses)} hipotesis iniciales para guiar la lectura.",
                )
        plan = self.plan(
            interpretation,
            route,
            effective_mode,
            deep_analysis_enabled=deep_analysis_enabled,
        )
        if strategy and strategy.risk_paths:
            supplemental_risk_paths = tuple(path for path in strategy.risk_paths if path not in plan.read_targets)
            plan = PipelinePlan(
                steps=plan.steps,
                read_targets=tuple(dict.fromkeys([*plan.read_targets, *supplemental_risk_paths])),
                subtasks=plan.subtasks,
                response_contract=plan.response_contract,
                should_validate=plan.should_validate,
                needs_deep_analysis=plan.needs_deep_analysis,
            )
        self._record_progress(
            progress_updates,
            "plan",
            f"Plan generado con {len(plan.subtasks)} subtarea(s) y {len(plan.read_targets)} lectura(s) inicial(es).",
        )
        if self.plan_engine.requires_plan_approval(interpretation, plan, approved_plan=approved_plan):
            self.plan_engine.record_plan_approval(interpretation)
            pending_plan = PendingPlan(
                original_input=user_input,
                effective_query=interpretation.effective_query,
                summary=self.plan_engine.generate_plan_summary(interpretation, plan),
                kind=interpretation.kind,
                output_paths=interpretation.output_paths,
            )
            task_state = TaskRuntimeState(
                status="awaiting_plan_confirmation",
                current_step="plan_approval",
                loop_iteration=0,
                read_paths=(),
                completed_steps=("interpret", "plan"),
                subtasks=plan.subtasks,
            )
            return PipelineRun(
                interpretation=interpretation,
                plan=plan,
                gathered_files=(),
                gathered_context="",
                strategy_decision=strategy,
                progress_updates=tuple(progress_updates),
                task_state=task_state,
                pending_plan=pending_plan,
                evidence_ledger=evidence_ledger,
            )
        gathered_files = self.gather(plan, max_file_chars=max_file_chars)
        if evidence_ledger is not None:
            for item in gathered_files:
                evidence_ledger.add_inspected_file(item.path, limit=effort_budget.max_evidence_items)
                if item.path.startswith("tests/") or "/test" in f"/{item.path}":
                    evidence_ledger.add_test_mapping(item.path, limit=max(4, effort_budget.max_evidence_items // 2))
            if gathered_files:
                evidence_ledger.confirm_finding(
                    f"Exploracion inicial amplia: {len(gathered_files)} archivo(s) reunidos antes del BFS.",
                    limit=effort_budget.max_evidence_items,
                )
        gathered_preview = ", ".join(item.path for item in gathered_files[:3]) or "sin lecturas directas"
        if len(gathered_files) > 3:
            gathered_preview += ", ..."
        self._record_progress(
            progress_updates,
            "gather",
            f"Se reunieron {len(gathered_files)} archivo(s) inicial(es): {gathered_preview}.",
        )
        execution_result = self.execute(
            interpretation,
            plan,
            gathered_files,
            max_file_chars=max_file_chars,
            strategy=strategy,
            max_iterations=effort_budget.max_loop_iterations,
            max_depth=effort_budget.max_dependency_depth,
            max_files=effort_budget.max_file_budget,
            learning_profile=learning_profile,
            conditional_max_depth=effort_budget.conditional_dependency_depth,
            max_evidence_items=effort_budget.max_evidence_items,
            early_stop_confidence=effort_budget.early_stop_confidence,
            evidence_ledger=evidence_ledger,
        )
        all_files = execution_result.gathered
        loop_iteration = execution_result.iterations
        progress_updates.extend(execution_result.progress_updates)
        approval_notes = ()
        if approved_plan and approved_plan.adjustment:
            approval_notes = (f"Plan aprobado con ajuste del usuario: {approved_plan.adjustment}",)
        execution_notes = tuple(dict.fromkeys([*approval_notes, *execution_result.execution_notes]))
        dynamic_context = list(dict.fromkeys(execution_notes))
        if evidence_ledger is not None:
            for item in all_files:
                evidence_ledger.add_inspected_file(item.path, limit=effort_budget.max_evidence_items)
                if item.path.startswith("tests/") or "/test" in f"/{item.path}":
                    evidence_ledger.add_test_mapping(item.path, limit=max(4, effort_budget.max_evidence_items // 2))
            if plan.should_validate:
                evidence_ledger.add_validation_step(
                    "Contrastar la solucion contra tests, contratos y validacion post-respuesta.",
                    limit=effort_budget.max_evidence_items,
                )
            confidence = self._estimate_investigation_confidence(
                all_files=all_files,
                execution_notes=execution_notes,
                ledger=evidence_ledger,
            )
            evidence_ledger.set_confidence(confidence)
            dynamic_context.extend(
                item
                for item in (
                    f"XHIGH: hipotesis activas={len(evidence_ledger.hypotheses)}",
                    f"XHIGH: tests mapeados={len(evidence_ledger.test_mapping)}",
                    f"XHIGH: confianza de evidencia={confidence:.2f}",
                )
                if item not in dynamic_context
            )

        self._record_progress(
            progress_updates,
            "validate",
            "El pipeline dejo lista la evidencia y el contrato de salida para la validacion posterior.",
            iteration=loop_iteration,
        )
        gathered_context = self._build_gathered_context(
            all_files,
            execution_notes,
            interpretation=interpretation,
            learning_profile=learning_profile,
            deep_analysis_context=execution_result.deep_analysis_context,
            evidence_ledger=evidence_ledger,
        )
        task_state = TaskRuntimeState(
            status="ready_for_model",
            current_step="respond",
            loop_iteration=loop_iteration,
            read_paths=tuple(item.path for item in all_files),
            completed_steps=("interpret", "plan", "gather", "execute"),
            subtasks=self.plan_engine.resolve_subtasks(
                plan.subtasks,
                interpretation=interpretation,
                all_files=all_files,
                executed_read_targets=execution_result.executed_read_targets,
            ),
            dynamic_context=tuple(dynamic_context),
        )
        return PipelineRun(
            interpretation=interpretation,
            plan=plan,
            gathered_files=all_files,
            gathered_context=gathered_context,
            strategy_decision=strategy,
            executed_read_targets=execution_result.executed_read_targets,
            execution_notes=execution_notes,
            strategy_summary=execution_result.strategy_summary,
            progress_updates=tuple(progress_updates),
            task_state=task_state,
            deep_analysis_context=execution_result.deep_analysis_context,
            dependency_depth_reached=execution_result.dependency_depth_reached,
            files_per_depth=execution_result.files_per_depth,
            evidence_ledger=evidence_ledger,
        )

    def interpret(self, user_input: str, route: RouteDecision, effective_mode: str) -> PipelineInterpretation:
        return pipeline_planning.interpret_pipeline_input(self.path_resolver, user_input, route, effective_mode)

    def plan(
        self,
        interpretation: PipelineInterpretation,
        route: RouteDecision,
        effective_mode: str,
        *,
        deep_analysis_enabled: bool = False,
    ) -> PipelinePlan:
        return pipeline_planning.plan_pipeline(
            self.plan_engine,
            interpretation,
            route,
            effective_mode,
            deep_analysis_enabled=deep_analysis_enabled,
        )

    def gather(self, plan: PipelinePlan, *, max_file_chars: int) -> tuple[GatheredFile, ...]:
        return self._read_targets(plan.read_targets, max_file_chars=max_file_chars)

    def execute(
        self,
        interpretation: PipelineInterpretation,
        plan: PipelinePlan,
        gathered_files: tuple[GatheredFile, ...],
        *,
        max_file_chars: int,
        strategy: StrategyDecision | None = None,
        max_iterations: int = 3,
        max_depth: int = 2,
        max_files: int = 12,
        learning_profile: LearningProfile | None = None,
        conditional_max_depth: int = 0,
        max_evidence_items: int = 12,
        early_stop_confidence: float = 1.01,
        evidence_ledger: EvidenceLedger | None = None,
    ) -> ExecutionResult:
        gathered_files = self._refresh_drifted_gathered_files(gathered_files, max_file_chars=max_file_chars)
        context = PipelineExecutionContext(
            interpretation=interpretation,
            plan=plan,
            gathered_files=gathered_files,
            max_file_chars=max_file_chars,
            strategy=strategy,
            max_iterations=max_iterations,
            max_depth=max_depth,
            max_files=max_files,
            learning_profile=learning_profile,
            conditional_max_depth=conditional_max_depth,
            max_evidence_items=max_evidence_items,
            early_stop_confidence=early_stop_confidence,
            evidence_ledger=evidence_ledger,
        )
        return self._bfs_expand_dependencies(context).to_execution_result()

    def _bfs_expand_dependencies(self, context: PipelineExecutionContext) -> BFSResult:
        return pipeline_bfs.expand_dependencies(self, context)

    def _execute_iteration(
        self,
        interpretation: PipelineInterpretation,
        plan: PipelinePlan,
        gathered_files: tuple[GatheredFile, ...],
        all_files: tuple[GatheredFile, ...],
        *,
        iteration: int,
        dependency_depth: int = 1,
        strategy: StrategyDecision | None = None,
        evidence_ledger: EvidenceLedger | None = None,
    ) -> tuple[tuple[str, ...], tuple[str, ...], str]:
        known_targets = {item.path for item in all_files}
        known_targets.update(plan.read_targets)
        additional_targets: list[str] = []
        notes: list[str] = []
        strategy_parts: list[str] = []
        dependency_limit = self._dependency_limit_for_task(interpretation.kind)
        if strategy and strategy.expand_dependencies_immediately:
            dependency_limit += 1

        if iteration == 1 and not all_files:
            inferred_targets = self.path_resolver.resolve_inventory_paths(
                interpretation.effective_query,
                limit=2 if interpretation.kind == "general" else 4,
                exclude=known_targets,
            )
            if inferred_targets:
                additional_targets.extend(inferred_targets)
                notes.append("El pipeline resolvio referencias por inventario y agrego: " + ", ".join(inferred_targets))
                strategy_parts.append("resolver modulos ambiguos con el indice antes de responder")
                known_targets.update(inferred_targets)

        if evidence_ledger is not None and iteration == 1:
            contract_targets = self._contract_check_targets(
                interpretation,
                exclude=known_targets,
                limit=2,
            )
            if contract_targets:
                additional_targets.extend(contract_targets)
                notes.append(
                    "XHIGH: la lectura guiada por hipotesis agrego contratos y puntos de integracion: "
                    + ", ".join(contract_targets)
                )
                strategy_parts.append("contrastar hipotesis contra contratos, entry points y archivos sensibles")
                known_targets.update(contract_targets)

        if dependency_limit > 0:
            dependency_targets = self._dependency_targets_graph_first(
                gathered_files,
                limit=dependency_limit,
                exclude=known_targets,
                depth=dependency_depth,
            )
            if dependency_targets:
                additional_targets.extend(dependency_targets)
                notes.append(
                    f"Iteracion {iteration}: el pipeline amplio el contexto con dependencias locales: "
                    + ", ".join(dependency_targets)
                )
                strategy_parts.append("rastrear dependencias locales cercanas para sostener la respuesta")
                known_targets.update(dependency_targets)

        related_test_targets = ()
        if strategy is None or strategy.load_related_tests:
            related_test_targets = self._load_related_tests(
                interpretation,
                gathered_files,
                exclude=known_targets,
            )
        if related_test_targets:
            additional_targets.extend(related_test_targets)
            notes.append(
                f"Iteracion {iteration}: el pipeline sumo tests relacionados para validar el impacto del cambio: "
                + ", ".join(related_test_targets)
            )
            strategy_parts.append("usar tests vecinos para validar impacto y regresiones")
            known_targets.update(related_test_targets)

        if strategy and strategy.risk_paths and iteration == 1:
            risk_targets = tuple(path for path in strategy.risk_paths if path not in known_targets)
            if risk_targets:
                additional_targets.extend(risk_targets)
                notes.append("El pipeline priorizo modulos con riesgo historico: " + ", ".join(risk_targets))
                strategy_parts.append("priorizar modulos con mayor historial de fallos")
                known_targets.update(risk_targets)

        if interpretation.kind == "review" and iteration == 1:
            recent_targets = self.path_resolver.recent_change_targets(exclude=known_targets)
            if recent_targets:
                additional_targets.extend(recent_targets)
                notes.append(
                    "El pipeline incorporo archivos recientemente modificados para enriquecer la revision: "
                    + ", ".join(recent_targets)
                )
                strategy_parts.append("cruzar evidencia con cambios recientes del repo")
                known_targets.update(recent_targets)

        if iteration == 1:
            sibling_targets = self.path_resolver.sibling_targets(
                interpretation,
                gathered_files,
                exclude=known_targets,
            )
            if sibling_targets:
                additional_targets.extend(sibling_targets)
                notes.append(
                    "El pipeline incorporo archivos hermanos para inferir convenciones: " + ", ".join(sibling_targets)
                )
                strategy_parts.append("inferir convenciones del repo desde archivos hermanos")

        if evidence_ledger is not None and interpretation.kind in {"debug_fix", "code_edit", "refactor_global"}:
            strategy_parts.append("mantener ledger de evidencia, hipotesis y test mapping durante la expansion")

        if not all_files and not additional_targets:
            strategy_parts.append("responder de forma conservadora porque no se encontro contexto adicional")
        if strategy:
            strategy_parts.append(f"estilo de respuesta preferido: {strategy.response_style}")

        if notes:
            for note in notes:
                self.activity_logger.info(f"PIPELINE execute: {note}")
        summary = "; ".join(dict.fromkeys(strategy_parts))
        return tuple(dict.fromkeys(additional_targets)), tuple(notes), summary

    def _dependency_targets_graph_first(
        self,
        gathered_files: tuple[GatheredFile, ...],
        *,
        limit: int,
        exclude: set[str],
        depth: int = 1,
    ) -> tuple[str, ...]:
        """Expansion de dependencias: GRAFO primero (vista A), BFS lexico como fallback.

        Con el grafo construido y COMPLETO, sus dependencias FORWARD (imports+calls)
        son un superconjunto de las del resolver lexico. Si el grafo no esta listo,
        esta TRUNCADO (no garantiza completitud), o falla, cae al resolver actual:
        comportamiento IDENTICO al de antes del graph layer. Drop-in: mismo tipo de
        retorno y semantica. El grafo es un acelerador y nunca rompe el turno.
        """
        graph = getattr(self, "code_graph", None)
        if graph is not None:
            try:
                # `not truncated`: un grafo truncado por max_nodes no garantiza
                # "grafo >= BFS", asi que en ese caso se prefiere el resolver lexico.
                if graph.is_ready() and not graph.truncated:
                    seed_paths = [item.path for item in gathered_files if item.path.endswith(".py")]
                    graph_targets = [
                        p for p in graph.get_dependencies(seed_paths, depth=max(1, int(depth))) if p not in exclude
                    ]
                    if graph_targets:
                        capped = tuple(graph_targets[:limit])
                        self.activity_logger.info(
                            f"PIPELINE execute: dependencias resueltas via code graph ({len(capped)})."
                        )
                        return capped
            except Exception:  # noqa: BLE001 - el grafo es acelerador, jamas rompe el turno
                self.activity_logger.warning("Graph layer fallo en expansion de dependencias; fallback a BFS lexico.")
        return self.path_resolver.dependency_targets(gathered_files, limit=limit, exclude=exclude)

    def _read_targets(self, raw_targets: tuple[str, ...], *, max_file_chars: int) -> tuple[GatheredFile, ...]:
        gathered: list[GatheredFile] = []
        seen: set[str] = set()
        for raw_target in raw_targets:
            cache_key = self._read_cache_key(raw_target, max_file_chars)
            cached = self._read_cache.get(cache_key)
            if cached is not None:
                if cached.path in seen:
                    continue
                seen.add(cached.path)
                self.activity_logger.info(f"PIPELINE cache: reutilizando {cached.path}")
                gathered.append(cached)
                continue
            try:
                path, content = self.project_context.read_text_file(raw_target, max_chars=max_file_chars)
            except (OSError, ValueError) as exc:
                self.activity_logger.warning(f"PIPELINE gather: no pude leer {raw_target}: {exc}")
                self._record_tool_evidence(
                    tool_name="read_file",
                    input_payload={"path": raw_target, "max_chars": max_file_chars},
                    status="failed",
                    ok=False,
                    error=str(exc),
                    artifacts={"path": str(raw_target)},
                )
                continue
            relative = path.relative_to(self.project_context.profile.root_path).as_posix()
            if relative in seen:
                continue
            seen.add(relative)
            self.activity_logger.info(f"PIPELINE gather: lectura dirigida de {relative}")
            entry = GatheredFile(path=relative, content=content)
            self._remember_read(cache_key, entry)
            self._record_tool_evidence(
                tool_name="read_file",
                input_payload={"path": raw_target, "max_chars": max_file_chars},
                status="ok",
                ok=True,
                output=content,
                artifacts={"path": relative, "chars": len(content)},
            )
            if self.context_drift:
                self._apply_context_drift((relative,))
            gathered.append(entry)
        return tuple(gathered)

    def _record_tool_evidence(
        self,
        *,
        tool_name: str,
        input_payload: dict[str, object],
        status: str,
        ok: bool,
        output: object = "",
        error: object = "",
        artifacts: dict[str, object] | None = None,
    ) -> None:
        ledger = getattr(self, "tool_evidence_ledger", None)
        if ledger is None:
            return
        ledger.record_tool_result(
            tool_name=tool_name,
            action_type=tool_name,
            input_payload=input_payload,
            status=status,
            ok=ok,
            output=output,
            error=error,
            artifacts=artifacts or {},
            workspace=self.project_context.profile.root_path,
            source="response_cycle",
            job_id=str(getattr(self, "current_job_id", "") or ""),
            mission_id=str(getattr(self, "current_mission_id", "") or ""),
        )

    def _refresh_drifted_gathered_files(
        self,
        gathered_files: tuple[GatheredFile, ...],
        *,
        max_file_chars: int,
    ) -> tuple[GatheredFile, ...]:
        if not self.context_drift or not gathered_files:
            return gathered_files
        drifted_paths = self.context_drift.get_drifted_paths()
        if not drifted_paths:
            return gathered_files
        gathered_paths = tuple(item.path for item in gathered_files)
        affected = tuple(
            path for path in gathered_paths if any(self._paths_match(path, drifted) for drifted in drifted_paths)
        )
        if not affected:
            return gathered_files

        self.invalidate_cache(affected)
        refreshed = {item.path: item for item in self._read_targets(affected, max_file_chars=max_file_chars)}
        refreshed_files: list[GatheredFile] = []
        for item in gathered_files:
            replacement = next(
                (candidate for path, candidate in refreshed.items() if self._paths_match(item.path, path)),
                None,
            )
            if replacement is not None:
                refreshed_files.append(replacement)
                continue
            if item.path in affected:
                self.activity_logger.warning(f"PIPELINE drift: {item.path} cambio pero ya no pudo releerse.")
                continue
            refreshed_files.append(item)
        self.activity_logger.info("PIPELINE drift: cache actualizado para " + ", ".join(affected))
        return tuple(refreshed_files)

    def _load_related_tests(
        self,
        interpretation: PipelineInterpretation,
        gathered_files: tuple[GatheredFile, ...],
        *,
        exclude: set[str],
    ) -> tuple[str, ...]:
        return self.path_resolver.related_test_targets(interpretation, gathered_files, exclude=exclude)

    def _apply_context_drift(self, paths: Iterable[str]) -> None:
        if self.context_drift:
            self.context_drift.register(tuple(paths))

    def _run_deep_analysis_safely(self, *, max_file_chars: int) -> str:
        try:
            return self._auto_deep_analysis_context(max_file_chars=max_file_chars)
        except Exception as exc:
            self.activity_logger.warning(f"Analisis estructural automatico omitido por error: {exc}")
            return ""

    def _read_cache_key(self, raw_target: str, max_file_chars: int) -> tuple[str, int, int]:
        normalized = raw_target.replace("\\", "/")
        mtime = next((entry.mtime for entry in self.inventory.snapshot.files if entry.path == normalized), 0)
        return normalized, mtime, max_file_chars

    def _remember_read(self, cache_key: tuple[str, int, int], entry: GatheredFile) -> None:
        if cache_key not in self._read_cache and len(self._read_cache) >= 128:
            oldest = next(iter(self._read_cache))
            del self._read_cache[oldest]
        self._read_cache[cache_key] = entry

    def invalidate_cache(self, paths: Iterable[str] | None = None) -> tuple[str, ...]:
        if paths is None:
            invalidated = tuple(item.path for item in self._read_cache.values())
            self._read_cache.clear()
            return tuple(dict.fromkeys(invalidated))

        normalized_paths = tuple(dict.fromkeys(path.replace("\\", "/").strip() for path in paths if path))
        if not normalized_paths:
            return ()
        removed: list[str] = []
        for cache_key, entry in list(self._read_cache.items()):
            key_path = cache_key[0]
            if any(
                self._paths_match(key_path, candidate) or self._paths_match(entry.path, candidate)
                for candidate in normalized_paths
            ):
                removed.append(entry.path)
                del self._read_cache[cache_key]
        return tuple(dict.fromkeys(removed))

    def runtime_snapshot(self) -> dict[str, object]:
        now = time.time()
        deep_cached = False
        deep_age_seconds = 0.0
        if self._deep_analysis_cache:
            deep_age_seconds = max(0.0, now - self._deep_analysis_cache[0])
            deep_cached = deep_age_seconds <= DEEP_ANALYSIS_CACHE_SECONDS
        return {
            "read_cache_entries": len(self._read_cache),
            "deep_analysis_cached": deep_cached,
            "deep_analysis_cache_age_seconds": round(deep_age_seconds, 1) if self._deep_analysis_cache else None,
            "plan_approval_counts": self.plan_engine.approval_counts,
        }

    @staticmethod
    def _merge_gathered_files(
        primary: tuple[GatheredFile, ...],
        extra: tuple[GatheredFile, ...],
    ) -> tuple[GatheredFile, ...]:
        merged: list[GatheredFile] = []
        seen: set[str] = set()
        for item in [*primary, *extra]:
            if item.path in seen:
                continue
            seen.add(item.path)
            merged.append(item)
        return tuple(merged)

    def _build_gathered_context(
        self,
        gathered_files: tuple[GatheredFile, ...],
        execution_notes: tuple[str, ...],
        *,
        interpretation: PipelineInterpretation | None = None,
        learning_profile: LearningProfile | None = None,
        deep_analysis_context: str = "",
        evidence_ledger: EvidenceLedger | None = None,
    ) -> str:
        if not gathered_files and not execution_notes and not deep_analysis_context and evidence_ledger is None:
            return ""
        sections: list[str] = []
        if execution_notes:
            sections.append("Decisiones autonomas del pipeline:\n" + "\n".join(f"- {note}" for note in execution_notes))
        if deep_analysis_context:
            sections.append("Analisis estructural automatico:\n" + deep_analysis_context[:DEEP_ANALYSIS_CONTEXT_CHARS])
        if evidence_ledger is not None:
            sections.append("Ledger de evidencia:\n" + evidence_ledger.render_context(max_items=6))
        risk_surface = ""
        if interpretation and learning_profile:
            risk_targets = tuple(
                dict.fromkeys(
                    [
                        *interpretation.target_paths,
                        *interpretation.output_paths,
                        *(item.path for item in gathered_files),
                    ]
                )
            )
            risk_surface = self._build_risk_surface(risk_targets, learning_profile)
        if risk_surface:
            sections.append(risk_surface)
        if not gathered_files:
            return "\n\n".join(sections)
        sections.append("Lecturas dirigidas por pipeline:")
        for item in gathered_files:
            sections.append(f"[{item.path}]\n{item.content}")
        return "\n\n".join(sections)

    def _build_risk_surface(
        self,
        target_paths: tuple[str, ...],
        profile: LearningProfile,
        *,
        threshold: float = pipeline_planning.RISK_SURFACE_THRESHOLD,
    ) -> str:
        return pipeline_planning.build_risk_surface(
            target_paths,
            profile.module_risk_scores,
            threshold=threshold,
        )

    def _contract_check_targets(
        self,
        interpretation: PipelineInterpretation,
        *,
        exclude: set[str],
        limit: int,
    ) -> tuple[str, ...]:
        return pipeline_planning.contract_check_targets(
            self.inventory,
            interpretation,
            exclude=exclude,
            limit=limit,
        )

    def _should_expand_conditional_depth(
        self,
        *,
        context: PipelineExecutionContext,
        all_files: tuple[GatheredFile, ...],
        execution_notes: tuple[str, ...],
    ) -> tuple[bool, str]:
        return pipeline_planning.should_expand_conditional_depth(
            context=context,
            all_files=all_files,
            execution_notes=execution_notes,
        )

    @staticmethod
    def _has_minimum_investigation_coverage(ledger: EvidenceLedger) -> bool:
        return pipeline_planning.has_minimum_investigation_coverage(ledger)

    @staticmethod
    def _estimate_investigation_confidence(
        *,
        all_files: tuple[GatheredFile, ...],
        execution_notes: tuple[str, ...],
        ledger: EvidenceLedger,
    ) -> float:
        return pipeline_planning.estimate_investigation_confidence(
            all_files=all_files,
            execution_notes=execution_notes,
            ledger=ledger,
        )

    @staticmethod
    def _progress(stage: str, message: str, *, iteration: int = 0) -> ProgressUpdate:
        return ProgressUpdate(stage=stage, message=message, iteration=iteration)

    def _record_progress(
        self,
        updates: list[ProgressUpdate],
        stage: str,
        message: str,
        *,
        iteration: int = 0,
    ) -> None:
        update = self._progress(stage, message, iteration=iteration)
        updates.append(update)
        self.activity_logger.progress(message)

    @staticmethod
    def _should_auto_deep_analysis(interpretation: PipelineInterpretation) -> bool:
        return pipeline_planning.should_auto_deep_analysis(interpretation)

    def _auto_deep_analysis_context(self, *, max_file_chars: int) -> str:
        import nexo.pipeline as pipeline_module

        now = time.time()
        if self._deep_analysis_cache and now - self._deep_analysis_cache[0] <= DEEP_ANALYSIS_CACHE_SECONDS:
            return self._deep_analysis_cache[1]
        if self.deep_analysis_timeout_seconds <= 0:
            content = self._generate_deep_analysis_context(max_file_chars=max_file_chars)
            self._deep_analysis_cache = (time.time(), content)
            return content
        executor = pipeline_module.ThreadPoolExecutor(max_workers=1)
        future = executor.submit(copy_context().run, self._generate_deep_analysis_context, max_file_chars)
        try:
            content = future.result(timeout=self.deep_analysis_timeout_seconds)
        except FutureTimeoutError:
            self.activity_logger.warning(
                f"Analisis estructural automatico omitido por timeout ({self.deep_analysis_timeout_seconds}s)."
            )
            executor.shutdown(wait=False, cancel_futures=True)
            return ""
        except Exception:
            executor.shutdown(wait=False, cancel_futures=True)
            raise
        executor.shutdown(wait=False, cancel_futures=False)
        self._deep_analysis_cache = (time.time(), content)
        return content

    def _generate_deep_analysis_context(self, max_file_chars: int) -> str:
        analyzer = DeepRepoAnalyzer(project_context=self.project_context, inventory=self.inventory)
        return analyzer.render_current_snapshot()[: max(max_file_chars, DEEP_ANALYSIS_CONTEXT_CHARS)]

    @staticmethod
    def _risk_score_for_path(path: str, scores: dict[str, float]) -> float:
        return pipeline_planning.risk_score_for_path(path, scores)

    @staticmethod
    def _paths_match(left: str, right: str) -> bool:
        return pipeline_planning.paths_match(left, right)

    def _prioritize_targets_by_risk(
        self,
        targets: tuple[str, ...],
        *,
        learning_profile: LearningProfile | None,
        limit: int,
    ) -> tuple[str, ...]:
        return pipeline_planning.prioritize_targets_by_risk(
            targets,
            module_risk_scores=learning_profile.module_risk_scores if learning_profile else {},
            limit=limit,
        )

    @staticmethod
    def _dependency_limit_for_task(task_kind: str) -> int:
        return pipeline_planning.dependency_limit_for_task(task_kind)
