from __future__ import annotations

import re
from dataclasses import dataclass
from typing import TYPE_CHECKING

from nexo.contracts import ReasoningEffort
from nexo.deep_investigation import has_deep_investigation_signal
from nexo.models import ModelProfile, ModelRegistry, cloud_capability_allowed

if TYPE_CHECKING:
    from nexo.learning import LearningProfile


@dataclass(frozen=True)
class RouteDecision:
    mode_override: str | None
    model_alias: str
    requires_retrieval: bool
    deep_analysis: bool
    deterministic_response: str | None
    reason: str
    reasoning_effort: ReasoningEffort = ReasoningEffort.MEDIUM
    prefer_cloud_fallback: bool = False


class TaskRouter:
    def __init__(
        self,
        model_registry: ModelRegistry | None = None,
        *,
        allow_cloud_fallback: bool | None = None,
        model_privacy_mode: str = "local_first",
    ) -> None:
        self.model_registry = model_registry
        self.allow_cloud_fallback = allow_cloud_fallback
        self.model_privacy_mode = model_privacy_mode

    def route(
        self,
        query: str,
        *,
        current_mode: str,
        deep_analysis_enabled: bool,
        profile: LearningProfile | None = None,
        manual_reasoning_effort: ReasoningEffort | None = None,
    ) -> RouteDecision:
        lowered = query.lower()

        if self._looks_like_fix_request(lowered):
            return self._decision(
                query=query,
                lowered=lowered,
                mode_override="depuracion",
                model_alias="local_default",
                requires_retrieval=True,
                deep_analysis=True,
                deterministic_response=None,
                reason="fix_request",
                profile=profile,
                reasoning_effort=manual_reasoning_effort or self._effort_for_change_query(query, profile),
            )

        if self._looks_like_error(lowered):
            return self._decision(
                query=query,
                lowered=lowered,
                mode_override="depuracion",
                model_alias="local_default",
                requires_retrieval=True,
                deep_analysis=True,
                deterministic_response=None,
                reason="stack_trace_o_error",
                profile=profile,
                reasoning_effort=manual_reasoning_effort or self._effort_for_change_query(query, profile),
            )

        deterministic = self._deterministic_answer(lowered)
        if deterministic:
            return RouteDecision(
                mode_override=current_mode,
                model_alias="local_fast",
                requires_retrieval=False,
                deep_analysis=False,
                deterministic_response=deterministic,
                reason="respuesta_por_regla",
                reasoning_effort=manual_reasoning_effort or ReasoningEffort.NONE,
                prefer_cloud_fallback=False,
            )

        if self._looks_like_short_general(lowered, query):
            return self._decision(
                query=query,
                lowered=lowered,
                mode_override=None,
                model_alias="local_fast",
                requires_retrieval=False,
                deep_analysis=False,
                deterministic_response=None,
                reason="consulta_general_corta",
                profile=profile,
                reasoning_effort=manual_reasoning_effort or ReasoningEffort.LOW,
            )

        if self._looks_like_review_request(lowered):
            return self._decision(
                query=query,
                lowered=lowered,
                mode_override="revision",
                model_alias="local_fast",
                requires_retrieval=True,
                deep_analysis=False,
                deterministic_response=None,
                reason="revision_tecnica",
                profile=profile,
                reasoning_effort=manual_reasoning_effort or self._effort_for_review_query(query),
            )

        if any(token in lowered for token in ["arquitectura", "refactor", "explica este repo"]):
            route = self._decision(
                query=query,
                lowered=lowered,
                mode_override=None,
                model_alias="local_default",
                requires_retrieval=True,
                deep_analysis=deep_analysis_enabled,
                deterministic_response=None,
                reason="analisis_estructural",
                profile=profile,
                reasoning_effort=manual_reasoning_effort or self._effort_for_structural_query(query, profile),
            )
            return RouteDecision(
                mode_override=route.mode_override,
                model_alias=route.model_alias,
                requires_retrieval=route.requires_retrieval,
                deep_analysis=route.deep_analysis or route.prefer_cloud_fallback,
                deterministic_response=route.deterministic_response,
                reason=route.reason,
                reasoning_effort=route.reasoning_effort,
                prefer_cloud_fallback=route.prefer_cloud_fallback,
            )

        if any(token in lowered for token in ["funcion", "clase", "donde", "archivo", "modulo", "dependencia"]):
            return self._decision(
                query=query,
                lowered=lowered,
                mode_override=None,
                model_alias="local_fast",
                requires_retrieval=True,
                deep_analysis=False,
                deterministic_response=None,
                reason="busqueda_codigo",
                profile=profile,
                reasoning_effort=manual_reasoning_effort or self._effort_for_general_query(query, profile),
            )

        if len(query) > 500 or len(re.findall(r"\n", query)) > 10:
            return self._decision(
                query=query,
                lowered=lowered,
                mode_override=None,
                model_alias="local_default",
                requires_retrieval=True,
                deep_analysis=True,
                deterministic_response=None,
                reason="consulta_larga",
                profile=profile,
                reasoning_effort=manual_reasoning_effort or ReasoningEffort.XHIGH,
            )

        route = self._decision(
            query=query,
            lowered=lowered,
            mode_override=None,
            model_alias="local_fast",
            requires_retrieval=True,
            deep_analysis=False,
            deterministic_response=None,
            reason="consulta_general",
            profile=profile,
            reasoning_effort=manual_reasoning_effort or self._effort_for_general_query(query, profile),
        )
        return RouteDecision(
            mode_override=route.mode_override,
            model_alias=route.model_alias,
            requires_retrieval=route.requires_retrieval,
            deep_analysis=route.deep_analysis or (route.prefer_cloud_fallback and deep_analysis_enabled),
            deterministic_response=route.deterministic_response,
            reason=route.reason,
            reasoning_effort=route.reasoning_effort,
            prefer_cloud_fallback=route.prefer_cloud_fallback,
        )

    @staticmethod
    def _looks_like_error(lowered: str) -> bool:
        return any(
            token in lowered
            for token in [
                "traceback",
                "stack trace",
                "error",
                "exception",
                "fix",
                "debug",
                "excepción",
                "failed",
            ]
        )

    @staticmethod
    def _looks_like_fix_request(lowered: str) -> bool:
        return any(
            token in lowered
            for token in [
                "arregla",
                "corrige",
                "soluciona",
                "soluciona",
                "fix ",
                "fixea",
                "repara",
            ]
        )

    @staticmethod
    def _deterministic_answer(lowered: str) -> str | None:
        if "entry point" in lowered or "entrypoint" in lowered:
            return "Consulta estructural detectada: usa el inventario del proyecto para listar entry points antes de llamar al modelo."
        if "configuración" in lowered or "configs" in lowered or "configs" in lowered:
            return "Consulta estructural detectada: usa el inventario del proyecto para listar configuraciones antes de llamar al modelo."
        return None

    def _decision(
        self,
        *,
        query: str,
        lowered: str,
        mode_override: str | None,
        model_alias: str,
        requires_retrieval: bool,
        deep_analysis: bool,
        deterministic_response: str | None,
        reason: str,
        profile: LearningProfile | None = None,
        reasoning_effort: ReasoningEffort | None = None,
    ) -> RouteDecision:
        model_profile = self.model_registry.resolve(model_alias) if self.model_registry else None
        prefer_cloud_fallback = self._should_prefer_cloud(
            learning_profile=profile,
            model_profile=model_profile,
            query=query,
            lowered=lowered,
            reason=reason,
        )
        resolved_effort = reasoning_effort or self._effort_for_reason(reason, query, profile)
        return RouteDecision(
            mode_override=mode_override,
            model_alias=model_alias,
            requires_retrieval=requires_retrieval,
            deep_analysis=deep_analysis,
            deterministic_response=deterministic_response,
            reason=reason,
            reasoning_effort=resolved_effort,
            prefer_cloud_fallback=prefer_cloud_fallback,
        )

    def _should_prefer_cloud(
        self,
        learning_profile: LearningProfile | None,
        model_profile: ModelProfile | None,
        query: str,
        lowered: str,
        *,
        reason: str,
    ) -> bool:
        if (
            learning_profile
            and learning_profile.prefer_cloud_for_tasks
            and self._cloud_preference_allowed(require_explicit_policy=True)
        ):
            return True
        if self._requires_large_model(query, lowered, learning_profile=learning_profile):
            return self._cloud_preference_allowed()
        if model_profile is None:
            return False
        approx_tokens = max(1, (len(query) + 3) // 4)
        if reason in set(model_profile.prefer_cloud_for_tasks):
            return self._cloud_preference_allowed()
        if model_profile.max_context_tokens and approx_tokens >= int(model_profile.max_context_tokens * 0.8):
            return self._cloud_preference_allowed()
        return False

    def _cloud_preference_allowed(
        self,
        *,
        require_explicit_policy: bool = False,
    ) -> bool:
        # Preferencia de ROUTING (capacidad), no el egress real: el egress se re-gatea
        # luego en model_caller con ask_before_cloud. allow_cloud_fallback=None significa
        # "sin política explícita" → permisivo en routing salvo que se exija explícita.
        if str(self.model_privacy_mode).strip().lower() == "privacy_strict":
            return False
        if self.allow_cloud_fallback is None:
            if require_explicit_policy and self.model_registry is not None:
                return False
            return True
        return cloud_capability_allowed(
            privacy_mode=self.model_privacy_mode,
            allow_cloud_fallback=self.allow_cloud_fallback,
        )

    @staticmethod
    def _requires_large_model(
        query: str,
        lowered: str,
        *,
        learning_profile: LearningProfile | None = None,
    ) -> bool:
        signals = [
            "repo completo",
            "todo el repo",
            "repositorio completo",
            "arquitectura completa",
            "analiza todo",
            "multi-step",
            "pipeline completo",
            "pasada por todo",
            "comparar enfoques",
            "razona paso a paso",
            "causa raiz",
            "stack trace",
            "sin romper nada",
            "multiarchivo",
            "validator",
            "agent_runtime",
            "response_cycle",
            "patcher",
            "seguridad",
        ]
        threshold = (
            learning_profile.cloud_threshold_override
            if learning_profile and learning_profile.cloud_threshold_override
            else 1200
        )
        return (
            len(query) >= threshold
            or len(re.findall(r"\n", query)) >= 20
            or any(signal in lowered for signal in signals)
        )

    @staticmethod
    def _looks_like_review_request(lowered: str) -> bool:
        return any(
            token in lowered
            for token in [
                "revisión",
                "revision",
                "review",
                "revisa",
                "audita",
                "code review",
                "haz una revision",
                "haz una revisión",
            ]
        )

    @staticmethod
    def _effort_for_review_query(query: str) -> ReasoningEffort:
        lowered = query.lower()
        if (
            has_deep_investigation_signal(lowered)
            or len(query) > 600
            or re.search(r"\b(todo|repo|completo|toda la|todo el)\b", lowered)
        ):
            return ReasoningEffort.XHIGH
        if len(query) > 320:
            return ReasoningEffort.HIGH
        return ReasoningEffort.MEDIUM

    @staticmethod
    def _looks_like_short_general(lowered: str, query: str) -> bool:
        if len(query.strip()) > 140 or "\n" in query:
            return False
        if any(
            token in lowered
            for token in [
                "archivo",
                "modulo",
                "módulo",
                "dependencia",
                "traceback",
                "error",
                "fix",
                "arregla",
                "corrige",
            ]
        ):
            return False
        return any(
            token in lowered
            for token in ["explica", "resume", "que hace", "qué hace", "como funciona", "cómo funciona"]
        )

    def _effort_for_reason(
        self,
        reason: str,
        query: str,
        profile: LearningProfile | None,
    ) -> ReasoningEffort:
        if reason == "respuesta_por_regla":
            return ReasoningEffort.NONE
        if reason == "consulta_general_corta":
            return ReasoningEffort.LOW
        if reason in {"fix_request", "stack_trace_o_error", "analisis_estructural", "revision_tecnica"}:
            return ReasoningEffort.HIGH
        if reason == "consulta_larga" or self._targets_high_risk_zone(query, profile):
            return ReasoningEffort.XHIGH
        return ReasoningEffort.default()

    def _effort_for_general_query(
        self,
        query: str,
        profile: LearningProfile | None,
    ) -> ReasoningEffort:
        if has_deep_investigation_signal(query):
            return ReasoningEffort.XHIGH
        if self._targets_high_risk_zone(query, profile):
            return ReasoningEffort.XHIGH
        return ReasoningEffort.default()

    def _effort_for_change_query(
        self,
        query: str,
        profile: LearningProfile | None,
    ) -> ReasoningEffort:
        if has_deep_investigation_signal(query) or self._targets_high_risk_zone(query, profile):
            return ReasoningEffort.XHIGH
        return ReasoningEffort.HIGH

    def _effort_for_structural_query(
        self,
        query: str,
        profile: LearningProfile | None,
    ) -> ReasoningEffort:
        if has_deep_investigation_signal(query) or self._targets_high_risk_zone(query, profile):
            return ReasoningEffort.XHIGH
        return ReasoningEffort.HIGH

    @staticmethod
    def _targets_high_risk_zone(query: str, profile: LearningProfile | None) -> bool:
        if not profile or not profile.module_risk_scores:
            return False
        lowered = query.lower()
        for path, score in profile.module_risk_scores.items():
            if score < 0.8:
                continue
            path_lower = path.lower()
            name = path_lower.rsplit("/", 1)[-1]
            stem = name.rsplit(".", 1)[0]
            if path_lower in lowered or name in lowered or stem in lowered:
                return True
        return False
