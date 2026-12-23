from __future__ import annotations

from dataclasses import dataclass

from nexo.contracts import ReasoningEffort
from nexo.deep_investigation import EvidenceLedger
from nexo.learning import LearningProfile
from nexo.pipeline import PipelineRun
from nexo.retrieval import RetrievalPackage

WINDOW_RATIOS = (
    ("target_window", 0.30),
    ("dependency_window", 0.20),
    ("test_window", 0.15),
    ("summary_window", 0.15),
    ("history_window", 0.10),
    ("risk_window", 0.05),
    ("contract_window", 0.05),
)

XHIGH_WINDOW_RATIOS = (
    ("objective_window", 0.22),
    ("hypothesis_window", 0.22),
    ("evidence_window", 0.26),
    ("solution_window", 0.18),
    ("review_window", 0.12),
)


@dataclass(frozen=True)
class ContextWindow:
    name: str
    budget_ratio: float
    items: tuple[str, ...]
    rendered_text: str


@dataclass(frozen=True)
class VirtualizedContext:
    windows: tuple[ContextWindow, ...]
    assembled_context: str
    selected_paths: tuple[str, ...]
    approx_tokens: int


class ContextVirtualizer:
    def build(
        self,
        *,
        retrieval: RetrievalPackage | None,
        pipeline_run: PipelineRun | None,
        learning_profile: LearningProfile,
        response_contract: str,
        max_chars: int,
        reasoning_effort: ReasoningEffort = ReasoningEffort.MEDIUM,
        evidence_ledger: EvidenceLedger | None = None,
        allow_multi_window_context: bool = False,
    ) -> VirtualizedContext:
        if allow_multi_window_context and reasoning_effort == ReasoningEffort.XHIGH and evidence_ledger is not None:
            source_items = self._xhigh_source_items(
                retrieval=retrieval,
                pipeline_run=pipeline_run,
                evidence_ledger=evidence_ledger,
                response_contract=response_contract,
            )
            effective_ratios = self._redistributed_ratios(source_items, layout=XHIGH_WINDOW_RATIOS)
        else:
            source_items = self._source_items(
                retrieval=retrieval,
                pipeline_run=pipeline_run,
                learning_profile=learning_profile,
                response_contract=response_contract,
            )
            effective_ratios = self._redistributed_ratios(source_items)
        windows: list[ContextWindow] = []
        selected_paths: list[str] = []
        rendered_sections: list[str] = []
        for name, ratio in effective_ratios:
            items = source_items.get(name, ())
            budget = max(120, int(max_chars * ratio))
            rendered = self._render_window(name, items, budget)
            windows.append(ContextWindow(name=name, budget_ratio=ratio, items=items, rendered_text=rendered))
            if rendered:
                rendered_sections.append(rendered)
            for path in self._extract_paths(items):
                if path not in selected_paths:
                    selected_paths.append(path)
        assembled = "\n\n".join(section for section in rendered_sections if section).strip()
        return VirtualizedContext(
            windows=tuple(windows),
            assembled_context=assembled,
            selected_paths=tuple(selected_paths),
            approx_tokens=max(1, len(assembled) // 4) if assembled else 0,
        )

    def _source_items(
        self,
        *,
        retrieval: RetrievalPackage | None,
        pipeline_run: PipelineRun | None,
        learning_profile: LearningProfile,
        response_contract: str,
    ) -> dict[str, tuple[str, ...]]:
        selected = tuple(retrieval.selected_paths) if retrieval else ()
        tests = tuple(path for path in selected if "/test" in f"/{path}" or path.startswith("tests/"))
        targets = tuple(path for path in (pipeline_run.plan.read_targets if pipeline_run else ()) if path)
        dependencies = tuple(
            path
            for level in (pipeline_run.files_per_depth if pipeline_run else ())
            for path in level
            if path not in targets
        )
        summaries = []
        if retrieval:
            if retrieval.project_summary:
                summaries.append("Resumen del proyecto:\n" + retrieval.project_summary)
            if retrieval.file_overview:
                summaries.append("Archivos priorizados:\n" + retrieval.file_overview)
            if retrieval.folder_summaries:
                summaries.extend(f"Resumen de carpeta:\n{item}" for item in retrieval.folder_summaries[:3])
        history: list[str] = []
        if pipeline_run:
            history.extend(f"Nota de ejecucion: {item}" for item in pipeline_run.execution_notes[:4])
            history.append("Reasoning phase:\n" + pipeline_run.reasoning_phase_summary())
        risk_items = [
            f"{path} ({score:.2f})"
            for path, score in sorted(
                learning_profile.module_risk_scores.items(), key=lambda item: (-item[1], item[0])
            )[:3]
        ]
        return {
            "target_window": tuple(f"Objetivo: {item}" for item in targets or selected[:3]),
            "dependency_window": tuple(f"Dependencia: {item}" for item in dependencies[:8]),
            "test_window": tuple(f"Test relacionado: {item}" for item in tests[:6]),
            "summary_window": tuple(summaries),
            "history_window": tuple(history[:5]),
            "risk_window": tuple(f"Riesgo historico: {item}" for item in risk_items),
            "contract_window": (f"Contrato de salida:\n{response_contract}",) if response_contract else (),
        }

    def _xhigh_source_items(
        self,
        *,
        retrieval: RetrievalPackage | None,
        pipeline_run: PipelineRun | None,
        evidence_ledger: EvidenceLedger,
        response_contract: str,
    ) -> dict[str, tuple[str, ...]]:
        interpretation = pipeline_run.interpretation if pipeline_run else None
        selected = tuple(retrieval.selected_paths) if retrieval else ()
        objective_items = []
        if interpretation is not None:
            objective_items.append(f"Objetivo: {interpretation.effective_query}")
            if interpretation.target_paths:
                objective_items.append("Targets: " + ", ".join(interpretation.target_paths[:4]))
            if selected:
                objective_items.append("Candidatos iniciales: " + ", ".join(selected[:4]))
        hypothesis_items = tuple(
            [f"Hipotesis: {item}" for item in evidence_ledger.hypotheses[:5]]
            + [f"Hipotesis descartada: {item}" for item in evidence_ledger.rejected_hypotheses[:3]]
            + [f"Pregunta abierta: {item}" for item in evidence_ledger.unresolved_questions[:3]]
        )
        evidence_items = tuple(
            [f"Archivo inspeccionado: {item}" for item in evidence_ledger.inspected_files[:8]]
            + [f"Hallazgo: {item}" for item in evidence_ledger.confirmed_findings[:5]]
            + [f"Test mapeado: {item}" for item in evidence_ledger.test_mapping[:4]]
            + [f"Restriccion: {item}" for item in evidence_ledger.architecture_constraints[:4]]
        )
        solution_items = tuple(
            [f"Validacion prevista: {item}" for item in evidence_ledger.validation_steps[:5]]
            + ([f"Contrato de salida:\n{response_contract}"] if response_contract else [])
        )
        review_items = tuple(
            [f"Riesgo: {item}" for item in evidence_ledger.risks[:5]]
            + [f"Checklist: {item}" for item in evidence_ledger.final_checklist[:5]]
        )
        return {
            "objective_window": tuple(objective_items),
            "hypothesis_window": hypothesis_items,
            "evidence_window": evidence_items,
            "solution_window": solution_items,
            "review_window": review_items,
        }

    @staticmethod
    def _redistributed_ratios(
        source_items: dict[str, tuple[str, ...]],
        *,
        layout: tuple[tuple[str, float], ...] = WINDOW_RATIOS,
    ) -> tuple[tuple[str, float], ...]:
        missing = [name for name, ratio in layout if not source_items.get(name)]
        bonus = sum(ratio for name, ratio in layout if name in missing)
        carry_target = bonus * 0.6
        carry_dependency = bonus * 0.4
        effective: list[tuple[str, float]] = []
        for name, ratio in layout:
            if name in missing:
                effective.append((name, 0.0))
                continue
            if name == "target_window":
                ratio += carry_target
            elif name == "dependency_window":
                ratio += carry_dependency
            elif name == "objective_window":
                ratio += carry_target
            elif name == "evidence_window":
                ratio += carry_dependency
            effective.append((name, ratio))
        return tuple(effective)

    @staticmethod
    def _render_window(name: str, items: tuple[str, ...], budget: int) -> str:
        if not items or budget <= 0:
            return ""
        header = name.replace("_", " ").title()
        body = "\n".join(f"- {item}" for item in items if item.strip())
        rendered = f"{header}:\n{body}".strip()
        if len(rendered) <= budget:
            return rendered
        return rendered[: max(80, budget - 24)].rstrip() + "\n[window truncada]"

    @staticmethod
    def _extract_paths(items: tuple[str, ...]) -> tuple[str, ...]:
        paths: list[str] = []
        for item in items:
            for token in item.split():
                cleaned = token.strip("`:,()")
                if "/" in cleaned or cleaned.endswith(".py"):
                    if cleaned not in paths:
                        paths.append(cleaned)
        return tuple(paths)
