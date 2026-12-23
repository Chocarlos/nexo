from __future__ import annotations

from typing import Any

from nexo.contracts import ProgressUpdate
from nexo.pipeline_types import BFSResult, PipelineExecutionContext


def expand_dependencies(pipeline: Any, context: PipelineExecutionContext) -> BFSResult:
    all_files = context.gathered_files
    frontier = context.gathered_files
    executed_read_targets: list[str] = []
    execution_notes: list[str] = []
    strategy_parts: list[str] = []
    progress_updates: list[ProgressUpdate] = []
    files_per_depth: list[tuple[str, ...]] = (
        [tuple(item.path for item in context.gathered_files)] if context.gathered_files else []
    )
    dependency_depth_reached = 0
    effective_depth_limit = max(0, int(context.max_depth))
    conditional_depth_declined = False
    if context.strategy and context.strategy.risk_paths:
        strategy_parts.append("priorizar modulos con riesgo historico alto: " + ", ".join(context.strategy.risk_paths))
    if context.strategy and context.strategy.expand_dependencies_immediately:
        strategy_parts.append("expandir dependencias desde la primera iteracion")

    deep_analysis_context = ""
    if context.plan.needs_deep_analysis:
        deep_analysis_context = pipeline._run_deep_analysis_safely(max_file_chars=context.max_file_chars)
        if deep_analysis_context:
            note = "Analisis estructural automatico activado."
            execution_notes.append(note)
            pipeline.activity_logger.info(note)
            pipeline._record_progress(progress_updates, "execute", note)
            if context.evidence_ledger is not None:
                context.evidence_ledger.confirm_finding(note, limit=context.max_evidence_items)

    iterations = 0
    while iterations < context.max_iterations and dependency_depth_reached < effective_depth_limit:
        iterations += 1
        pipeline._record_progress(
            progress_updates,
            "execute",
            f"Iteracion autonoma {iterations}: evaluando si hace falta ampliar el contexto.",
            iteration=iterations,
        )
        new_targets, notes, strategy_summary = pipeline._execute_iteration(
            context.interpretation,
            context.plan,
            frontier,
            all_files,
            iteration=iterations,
            dependency_depth=max(1, effective_depth_limit),
            strategy=context.strategy,
            evidence_ledger=context.evidence_ledger,
        )
        for note in notes:
            if note not in execution_notes:
                execution_notes.append(note)
            if context.evidence_ledger is not None:
                context.evidence_ledger.confirm_finding(note, limit=context.max_evidence_items)
        if strategy_summary and strategy_summary not in strategy_parts:
            strategy_parts.append(strategy_summary)
        if not new_targets:
            pipeline._record_progress(
                progress_updates,
                "execute",
                f"Iteracion {iterations}: no se detecto mas contexto util que cargar.",
                iteration=iterations,
            )
            break

        remaining_budget = context.max_files - len({item.path for item in all_files})
        if remaining_budget <= 0:
            note = f"Iteracion {iterations}: el BFS se detuvo por limite de archivos ({context.max_files})."
            if note not in execution_notes:
                execution_notes.append(note)
            pipeline.activity_logger.info(note)
            pipeline._record_progress(progress_updates, "execute", note, iteration=iterations)
            break
        if len(new_targets) > remaining_budget:
            prioritized_targets = pipeline._prioritize_targets_by_risk(
                new_targets,
                learning_profile=context.learning_profile,
                limit=remaining_budget,
            )
            if prioritized_targets != new_targets:
                note = (
                    f"Iteracion {iterations}: el BFS recorto candidatos por limite de archivos ({context.max_files}) "
                    "usando riesgo historico."
                )
                if note not in execution_notes:
                    execution_notes.append(note)
                pipeline.activity_logger.info(note)
                pipeline._record_progress(progress_updates, "execute", note, iteration=iterations)
            new_targets = prioritized_targets

        extra_files = pipeline._read_targets(new_targets, max_file_chars=context.max_file_chars)
        readable_targets = tuple(item.path for item in extra_files)
        for path in readable_targets:
            if path not in executed_read_targets:
                executed_read_targets.append(path)
        if not extra_files:
            note = (
                f"Iteracion {iterations}: el pipeline detecto nuevas rutas, "
                "pero ninguna pudo leerse dentro del proyecto."
            )
            if note not in execution_notes:
                execution_notes.append(note)
            pipeline._record_progress(progress_updates, "execute", note, iteration=iterations)
            break

        all_files = pipeline._merge_gathered_files(all_files, extra_files)
        frontier = extra_files
        dependency_depth_reached += 1
        files_per_depth.append(tuple(item.path for item in extra_files))
        if context.evidence_ledger is not None:
            for item in extra_files:
                context.evidence_ledger.add_inspected_file(item.path, limit=context.max_evidence_items)
                if item.path.startswith("tests/") or "/test" in f"/{item.path}":
                    context.evidence_ledger.add_test_mapping(item.path, limit=max(4, context.max_evidence_items // 2))
        pipeline._record_progress(
            progress_updates,
            "execute",
            "Iteracion "
            f"{iterations}: se agregaron {len(extra_files)} archivo(s) al contexto dinamico: "
            + ", ".join(item.path for item in extra_files[:3])
            + (", ..." if len(extra_files) > 3 else "."),
            iteration=iterations,
        )
        if context.conditional_max_depth > effective_depth_limit and dependency_depth_reached >= context.max_depth:
            allow_conditional, reason = pipeline._should_expand_conditional_depth(
                context=context,
                all_files=all_files,
                execution_notes=tuple(execution_notes),
            )
            if allow_conditional:
                effective_depth_limit = max(effective_depth_limit, context.conditional_max_depth)
                note = (
                    f"XHIGH: se habilito BFS condicional hasta profundidad {effective_depth_limit} "
                    f"por evidencia suficiente ({reason})."
                )
                if note not in execution_notes:
                    execution_notes.append(note)
                if context.evidence_ledger is not None:
                    context.evidence_ledger.confirm_finding(note, limit=context.max_evidence_items)
                pipeline._record_progress(progress_updates, "execute", note, iteration=iterations)
            elif not conditional_depth_declined:
                conditional_depth_declined = True
                note = "XHIGH: la profundidad condicional 4 se descarto por falta de evidencia suficiente."
                if note not in execution_notes:
                    execution_notes.append(note)
                pipeline._record_progress(progress_updates, "execute", note, iteration=iterations)
        if context.evidence_ledger is not None:
            context.evidence_ledger.set_confidence(
                pipeline._estimate_investigation_confidence(
                    all_files=all_files,
                    execution_notes=tuple(execution_notes),
                    ledger=context.evidence_ledger,
                )
            )
        if (
            context.evidence_ledger is not None
            and context.evidence_ledger.confidence is not None
            and context.evidence_ledger.confidence >= context.early_stop_confidence
            and pipeline._has_minimum_investigation_coverage(context.evidence_ledger)
        ):
            note = (
                "XHIGH: el pipeline corto la expansion antes de agotar iteraciones "
                f"porque la confianza alcanzo {context.evidence_ledger.confidence:.2f}."
            )
            if note not in execution_notes:
                execution_notes.append(note)
            pipeline._record_progress(progress_updates, "execute", note, iteration=iterations)
            break

    return BFSResult(
        gathered=all_files,
        executed_read_targets=tuple(executed_read_targets),
        execution_notes=tuple(execution_notes),
        iterations=iterations,
        strategy_summary="; ".join(dict.fromkeys(strategy_parts)),
        progress_updates=tuple(progress_updates),
        deep_analysis_context=deep_analysis_context,
        dependency_depth_reached=dependency_depth_reached,
        files_per_depth=tuple(files_per_depth),
    )
