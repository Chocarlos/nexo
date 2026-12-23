from __future__ import annotations

import json
import logging
from dataclasses import dataclass, field
from pathlib import Path
from typing import cast

from nexo.config import Settings
from nexo.contracts import ReasoningEffort
from nexo.llm_providers.factory import ProviderRegistry, provider_display_name
from nexo.model_routing_trace import record_selection
from nexo.models import (
    ALIAS_CLOUD_FALLBACK,
    ALIAS_LOCAL_CPP,
    ALIAS_LOCAL_FAST,
    ModelProfile,
    ModelRegistry,
    cloud_capability_allowed,
    is_cloud_egress_profile,
)

LOGGER = logging.getLogger(__name__)


@dataclass(frozen=True)
class ModelCapabilityProfile:
    """Perfil normalizado de capacidades, contexto, costo y permiso por alias."""

    alias: str
    provider: str
    model: str
    enabled: bool
    runtime_ready: bool
    available: bool
    cloud_egress: bool
    cost_tier: str
    supports_tools: bool
    supports_streaming: bool
    supports_json_mode: bool
    max_context_tokens: int
    capabilities: tuple[str, ...] = ()
    blocker: str = ""
    runtime_build: str = "unknown"
    template_digest: str = ""
    schema_constrained_verified: bool = False
    separate_tool_and_json_phases: bool = True

    def to_dict(self) -> dict[str, object]:
        return {
            "alias": self.alias,
            "provider": self.provider,
            "model": self.model,
            "enabled": self.enabled,
            "runtime_ready": self.runtime_ready,
            "available": self.available,
            "cloud_egress": self.cloud_egress,
            "cost_tier": self.cost_tier,
            "supports_tools": self.supports_tools,
            "supports_streaming": self.supports_streaming,
            "supports_json_mode": self.supports_json_mode,
            "max_context_tokens": self.max_context_tokens,
            "capabilities": list(self.capabilities),
            "blocker": self.blocker,
            "runtime_build": self.runtime_build,
            "template_digest": self.template_digest,
            "schema_constrained_verified": self.schema_constrained_verified,
            "separate_tool_and_json_phases": self.separate_tool_and_json_phases,
        }


@dataclass(frozen=True)
class ModelSelectionDecision:
    mode: str
    requested_alias: str
    selected_alias: str
    fallback_order: tuple[str, ...]
    candidate_aliases: tuple[str, ...]
    allow_runtime_switching: bool
    reasoning_effort: str
    reason: str
    strict_manual: bool = False
    justification: dict[str, object] = field(default_factory=dict)

    def to_dict(self) -> dict[str, object]:
        return {
            "mode": self.mode,
            "requested_alias": self.requested_alias,
            "selected_alias": self.selected_alias,
            "fallback_order": list(self.fallback_order),
            "candidate_aliases": list(self.candidate_aliases),
            "allow_runtime_switching": self.allow_runtime_switching,
            "reasoning_effort": self.reasoning_effort,
            "reason": self.reason,
            "strict_manual": self.strict_manual,
            "justification": dict(self.justification),
        }


@dataclass
class ModelSelectionPolicy:
    settings: Settings
    model_registry: ModelRegistry
    providers: ProviderRegistry
    benchmark_path: Path | None = None
    last_decision: ModelSelectionDecision | None = None

    def capability_profile(self, alias: str) -> ModelCapabilityProfile:
        profile = self._profile(alias)
        if profile is None:
            return ModelCapabilityProfile(
                alias=alias,
                provider="",
                model="",
                enabled=False,
                runtime_ready=False,
                available=False,
                cloud_egress=False,
                cost_tier="free_local",
                supports_tools=False,
                supports_streaming=False,
                supports_json_mode=False,
                max_context_tokens=0,
                blocker="perfil no configurado",
            )
        cloud = bool(is_cloud_egress_profile(profile))
        cost_tier = "paid_cloud" if cloud else "free_local"
        provider = self.providers.get(alias)
        supports_tools = bool(
            provider is not None and callable(getattr(provider, "supports_tools", None)) and provider.supports_tools()
        )
        supports_streaming = bool(
            provider is not None
            and callable(getattr(provider, "supports_streaming", None))
            and provider.supports_streaming()
        )
        supports_json_mode = bool(
            provider is not None
            and callable(getattr(provider, "supports_json_mode", None))
            and provider.supports_json_mode()
        )
        caps: tuple[str, ...] = ()
        if provider is not None and callable(getattr(provider, "capabilities", None)):
            try:
                caps = tuple(str(item) for item in provider.capabilities())
            except Exception:  # noqa: BLE001
                caps = ()
        enabled = bool(getattr(profile, "enabled", True))
        runtime_ready = bool(callable(getattr(profile, "runtime_ready", None)) and profile.runtime_ready())
        available = self._alias_currently_available(alias) if (not cloud or self._cloud_allowed()) else False
        blocker = ""
        if not enabled:
            blocker = "desactivado por configuracion"
        elif cloud and not self._cloud_allowed():
            blocker = "bloqueado por politica local-first"
        elif not runtime_ready:
            blocker_fn = getattr(profile, "runtime_blocker", None)
            blocker = str(blocker_fn() or "runtime no listo") if callable(blocker_fn) else "runtime no listo"
        bench_entry = self._benchmark_alias_entry(alias)
        schema_rate = bench_entry.get("schema_valid_rate") if isinstance(bench_entry, dict) else None
        schema_verified = bool(
            supports_json_mode
            and isinstance(schema_rate, (int, float))
            and not isinstance(schema_rate, bool)
            and float(schema_rate) >= 1.0
        )
        runtime_build = str(
            getattr(profile, "runtime_build", "") or getattr(provider, "runtime_build", "") or "unknown"
        )
        template_digest = str(getattr(profile, "template_digest", "") or "")
        return ModelCapabilityProfile(
            alias=alias,
            provider=str(getattr(profile, "provider", "") or ""),
            model=str(getattr(profile, "model", "") or ""),
            enabled=enabled,
            runtime_ready=runtime_ready,
            available=available,
            cloud_egress=cloud,
            cost_tier=cost_tier,
            supports_tools=supports_tools,
            supports_streaming=supports_streaming,
            supports_json_mode=supports_json_mode,
            max_context_tokens=int(getattr(profile, "max_context_tokens", 0) or 0),
            capabilities=caps,
            blocker=blocker,
            runtime_build=runtime_build,
            template_digest=template_digest,
            schema_constrained_verified=schema_verified,
            separate_tool_and_json_phases=not (supports_tools and supports_json_mode and schema_verified),
        )

    def _constraint_gap(
        self,
        cap: ModelCapabilityProfile,
        *,
        approx_prompt_tokens: int,
        requires_tools: bool,
        requires_json_mode: bool,
        requires_streaming: bool,
        requires_constrained_output: bool,
        max_cost_tier: str | None,
    ) -> str:
        if not cap.enabled:
            return "disabled"
        if cap.cloud_egress and not self._cloud_allowed():
            return "cloud_permission_blocked"
        if max_cost_tier == "free_local" and cap.cloud_egress:
            return "budget_tier_exceeded"
        if requires_tools and not cap.supports_tools:
            return "missing_capability:tools"
        if requires_json_mode and not cap.supports_json_mode:
            return "missing_capability:json_mode"
        if requires_streaming and not cap.supports_streaming:
            return "missing_capability:streaming"
        if requires_constrained_output and not cap.schema_constrained_verified:
            return "constrained_output_unverified"
        if approx_prompt_tokens and cap.max_context_tokens and approx_prompt_tokens > cap.max_context_tokens:
            return f"context_overflow:{approx_prompt_tokens}>{cap.max_context_tokens}"
        return ""

    def choose(
        self,
        *,
        requested_alias: str,
        task_reason: str,
        reasoning_effort: ReasoningEffort | None = None,
        approx_prompt_tokens: int = 0,
        prefer_cloud_fallback: bool = False,
        requires_tools: bool = False,
        requires_json_mode: bool = False,
        requires_streaming: bool = False,
        requires_constrained_output: bool = False,
        max_cost_tier: str | None = None,
    ) -> ModelSelectionDecision:
        selection = self._selection()
        mode = self._string_attr(selection, "mode", "auto")
        default_backend = self._string_attr(selection, "default_backend", "local_default")
        allow_switching = self._bool_attr(selection, "allow_runtime_switching", True)
        fallback_order = self._fallback_order(selection)
        effort = reasoning_effort or ReasoningEffort.MEDIUM
        if prefer_cloud_fallback and requested_alias == "local_fast":
            requested_alias = "local_default"
        if requested_alias == "cloud_fallback":
            fallback_order = ("cloud_fallback",)
        if mode == "manual":
            primary_alias = default_backend or requested_alias
            candidates = [primary_alias]
            if allow_switching:
                for alias in fallback_order:
                    if alias != primary_alias:
                        candidates.append(alias)
            primary_cap = self.capability_profile(primary_alias)
            gap = self._constraint_gap(
                primary_cap,
                approx_prompt_tokens=approx_prompt_tokens,
                requires_tools=requires_tools,
                requires_json_mode=requires_json_mode,
                requires_streaming=requires_streaming,
                requires_constrained_output=requires_constrained_output,
                max_cost_tier=max_cost_tier,
            )
            decision = ModelSelectionDecision(
                mode="manual",
                requested_alias=requested_alias,
                selected_alias=primary_alias,
                fallback_order=fallback_order,
                candidate_aliases=tuple(self._dedupe(candidates)),
                allow_runtime_switching=allow_switching,
                reasoning_effort=effort.value,
                reason=f"modo manual activo sobre {primary_alias}",
                strict_manual=not allow_switching,
                justification={
                    "selected_alias": primary_alias,
                    "mode": "manual",
                    "user_selection_respected": True,
                    "permission_ok": not (primary_cap.cloud_egress and not self._cloud_allowed()),
                    "budget_within_limit": not (max_cost_tier == "free_local" and primary_cap.cloud_egress),
                    "capability_gap": gap,
                    "capability_profile": primary_cap.to_dict(),
                },
            )
            self.last_decision = decision
            record_selection(decision.reason)
            return decision

        primary_alias = self._auto_alias(
            requested_alias=requested_alias,
            task_reason=task_reason,
            effort=effort,
            approx_prompt_tokens=approx_prompt_tokens,
            prefer_cloud_fallback=prefer_cloud_fallback,
        )
        excluded_reasons: dict[str, str] = {}
        raw_candidates = [primary_alias]
        if allow_switching and requested_alias != "cloud_fallback":
            for candidate_alias in fallback_order:
                if candidate_alias == "cloud_fallback":
                    if not self._cloud_allowed() or not self.model_registry.cloud_fallback.runtime_ready():
                        excluded_reasons[candidate_alias] = "cloud_permission_blocked"
                        continue
                raw_candidates.append(candidate_alias)
            if requested_alias not in raw_candidates:
                raw_candidates.append(requested_alias)

        deduped = self._dedupe(raw_candidates)
        compatible: list[str] = []
        constraints_active = any(
            (requires_tools, requires_json_mode, requires_streaming, requires_constrained_output, bool(max_cost_tier))
        )
        for candidate_alias in deduped:
            cap = self.capability_profile(candidate_alias)
            gap = self._constraint_gap(
                cap,
                approx_prompt_tokens=approx_prompt_tokens,
                requires_tools=requires_tools,
                requires_json_mode=requires_json_mode,
                requires_streaming=requires_streaming,
                requires_constrained_output=requires_constrained_output,
                max_cost_tier=max_cost_tier,
            )
            if gap:
                excluded_reasons[candidate_alias] = gap
                continue
            compatible.append(candidate_alias)

        final_candidates = compatible if compatible else deduped
        selected_alias = final_candidates[0] if final_candidates else primary_alias
        selected_cap = self.capability_profile(selected_alias)
        selected_gap = excluded_reasons.get(selected_alias, "")
        reason = self._auto_reason(selected_alias, task_reason, effort)
        if constraints_active and selected_alias != primary_alias and compatible:
            reason = f"{reason} (ajustado por capacidades/limites; excluido {primary_alias})"
        elif constraints_active and not compatible and selected_gap:
            reason = f"{reason} (sin candidato 100% compatible: {selected_gap})"
        decision = ModelSelectionDecision(
            mode="auto",
            requested_alias=requested_alias,
            selected_alias=selected_alias,
            fallback_order=fallback_order,
            candidate_aliases=tuple(final_candidates),
            allow_runtime_switching=allow_switching,
            reasoning_effort=effort.value,
            reason=reason,
            justification={
                "selected_alias": selected_alias,
                "mode": "auto",
                "task_reason": task_reason,
                "permission_ok": not (selected_cap.cloud_egress and not self._cloud_allowed()),
                "budget_within_limit": not (max_cost_tier == "free_local" and selected_cap.cloud_egress),
                "capability_gap": selected_gap,
                "all_candidates_rejected": bool(constraints_active and not compatible),
                "excluded_reasons": excluded_reasons,
                "capability_profile": selected_cap.to_dict(),
            },
        )
        self.last_decision = decision
        record_selection(decision.reason)
        return decision

    def selection_snapshot(self, *, requested_alias: str = "local_default", force: bool = False) -> dict[str, object]:
        active_decision = self.choose(
            requested_alias=requested_alias,
            task_reason="status",
            reasoning_effort=ReasoningEffort.LOW,
        )
        active_alias = active_decision.selected_alias
        active = self._profile(active_alias)
        selection = self._selection()
        providers = []
        try:
            providers = [health.to_dict() for health in self.providers.all_health(force=force)]
        except Exception:
            providers = []
        return {
            "selection": self._selection_dict(selection),
            "active": {
                "alias": active_alias,
                "provider": active.provider if active else "",
                "model": active.model if active else "",
                "performance_profile": active.performance_profile if active else "",
                "capability_profile": self.capability_profile(active_alias).to_dict(),
            },
            "providers": providers,
            "benchmark_path": str(self.benchmark_path) if self.benchmark_path else "",
            "benchmarks_loaded": bool(self.benchmark_path and self.benchmark_path.exists()),
            "last_justification": dict(active_decision.justification),
        }

    def fallback_notice(
        self,
        *,
        failed_alias: str,
        used_alias: str,
        error: str,
        decision: ModelSelectionDecision,
    ) -> str:
        failed_profile = self._profile(failed_alias)
        failed_name = provider_display_name(failed_profile.provider if failed_profile else failed_alias)
        if decision.mode == "manual" and decision.strict_manual:
            return (
                f"{failed_name} no respondió y el modo manual está activo. "
                "No cambié de backend automáticamente. Ejecuta /model set backend local_default si quieres volver a Ollama."
            )
        if decision.mode == "manual":
            return f"{failed_name} no respondió. Usé {used_alias} porque allow_runtime_switching=true."
        used_profile = self._profile(used_alias)
        used_name = provider_display_name(used_profile.provider if used_profile else used_alias)
        return f"{failed_name} no respondió. Usando {used_alias} vía {used_name}."

    def strict_manual_message(self, alias: str) -> str:
        profile = self._profile(alias)
        provider_name = provider_display_name(profile.provider if profile else alias)
        return f"{provider_name} no respondió y el modo manual está activo. No cambié de backend automáticamente."

    def _auto_alias(
        self,
        *,
        requested_alias: str,
        task_reason: str,
        effort: ReasoningEffort,
        approx_prompt_tokens: int,
        prefer_cloud_fallback: bool,
    ) -> str:
        if requested_alias == "cloud_fallback":
            return "cloud_fallback"
        local_cpp = self._profile("local_cpp")
        local_cpp_ready = False
        if local_cpp is not None and getattr(local_cpp, "enabled", True):
            try:
                local_cpp_ready = bool(self.providers.health_for_alias("local_cpp").available)
            except Exception:
                local_cpp_ready = False
        if prefer_cloud_fallback and self._cloud_allowed() and self.model_registry.cloud_fallback.runtime_ready():
            return "cloud_fallback"
        if task_reason in {"consulta_general_corta", "respuesta_por_regla", "busqueda_codigo"}:
            if self._profile("local_fast"):
                return "local_fast"
        if task_reason in {"consulta_larga", "analisis_estructural"} or effort == ReasoningEffort.XHIGH:
            if local_cpp_ready:
                return "local_cpp"
        if approx_prompt_tokens and local_cpp_ready:
            context = local_cpp.max_context_tokens if local_cpp else 0
            if context and approx_prompt_tokens >= int(context * 0.65):
                return "local_cpp"
        benchmark_recommendation = self._benchmark_recommendation(task_reason)
        if benchmark_recommendation:
            return benchmark_recommendation
        default_backend = self._string_attr(self._selection(), "default_backend", "")
        return requested_alias or default_backend or "local_default"

    def _benchmark_alias_entry(self, alias: str) -> dict[str, object] | None:
        if not self.benchmark_path or not self.benchmark_path.exists():
            return None
        try:
            payload = json.loads(self.benchmark_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        aliases = payload.get("aliases", {}) if isinstance(payload, dict) else {}
        if not isinstance(aliases, dict):
            return None
        entry = aliases.get(alias)
        return entry if isinstance(entry, dict) else None

    def _benchmark_recommendation(self, task_reason: str) -> str:
        if not self.benchmark_path or not self.benchmark_path.exists():
            return ""
        try:
            payload = json.loads(self.benchmark_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return ""
        aliases = payload.get("aliases", {}) if isinstance(payload, dict) else {}
        if not isinstance(aliases, dict):
            return ""
        ranked: list[tuple[float, str]] = []
        for alias, raw in aliases.items():
            if not isinstance(raw, dict):
                continue
            recommended_for = tuple(str(item) for item in raw.get("recommended_for", []) if str(item).strip())
            if task_reason not in recommended_for or not bool(raw.get("available", False)):
                continue
            if not self._alias_currently_available(str(alias)):
                continue
            score = (
                float(raw.get("json_valid_rate", 0.0) or 0.0)
                + float(raw.get("schema_valid_rate", 0.0) or 0.0) * 0.5
                + float(raw.get("tokens_per_second", 0.0) or 0.0) / 100.0
            )
            ranked.append((score, str(alias)))
        if not ranked:
            return ""
        ranked.sort(reverse=True)
        return ranked[0][1]

    def _alias_currently_available(self, alias: str) -> bool:
        profile = self._profile(alias)
        if profile is None or not getattr(profile, "enabled", True):
            return False
        runtime_ready = getattr(profile, "runtime_ready", None)
        if not callable(runtime_ready) or not bool(runtime_ready()):
            return False
        try:
            return bool(self.providers.health_for_alias(alias).available)
        except Exception:
            return False

    @staticmethod
    def _auto_reason(alias: str, task_reason: str, effort: ReasoningEffort) -> str:
        if alias == ALIAS_LOCAL_CPP:
            return f"auto seleccionó local_cpp para {task_reason or 'tarea larga'} con effort={effort.value}"
        if alias == ALIAS_LOCAL_FAST:
            return f"auto seleccionó local_fast para {task_reason or 'consulta rápida'}"
        if alias == ALIAS_CLOUD_FALLBACK:
            return "auto seleccionó cloud_fallback por política y disponibilidad"
        return f"auto seleccionó {alias} por política local-first"

    def _cloud_allowed(self) -> bool:
        # Selection decide capacidad; ModelCaller aplica el gate real de egress.
        return cloud_capability_allowed(
            privacy_mode=str(getattr(self.settings, "model_privacy_mode", "")),
            allow_cloud_fallback=bool(getattr(self.settings, "allow_cloud_fallback", False)),
        )

    def _selection(self) -> object:
        return getattr(self.model_registry, "selection", None)

    def _profile(self, alias: str) -> ModelProfile | None:
        get_method = getattr(self.model_registry, "get", None)
        if callable(get_method):
            try:
                profile = get_method(alias)
                if profile is not None and not str(type(profile)).endswith("MagicMock'>"):
                    return cast("ModelProfile", profile)
            except Exception:
                # No es fatal: caemos a resolve(). Lo registramos para no ocultar
                # registries corruptos o errores de IO tras un get() fallido.
                LOGGER.debug("model_registry.get(%s) fallo; usando resolve()", alias, exc_info=True)
        try:
            return self.model_registry.resolve(alias)
        except Exception:
            LOGGER.debug("model_registry.resolve(%s) fallo; sin perfil", alias, exc_info=True)
            return None

    @staticmethod
    def _fallback_order(selection: object) -> tuple[str, ...]:
        raw = getattr(selection, "fallback_order", None)
        if isinstance(raw, tuple):
            return tuple(str(alias) for alias in raw if str(alias).strip())
        if isinstance(raw, list):
            return tuple(str(alias) for alias in raw if str(alias).strip())
        return ("local_fast", "local_default", "cloud_fallback")

    @staticmethod
    def _selection_dict(selection: object) -> dict[str, object]:
        to_dict = getattr(selection, "to_dict", None)
        if callable(to_dict):
            try:
                data = to_dict()
                if isinstance(data, dict):
                    return data
            except Exception:
                LOGGER.debug("No se pudo convertir el modelo a dict", exc_info=True)
                pass
        return {
            "mode": ModelSelectionPolicy._string_attr(selection, "mode", "auto"),
            "default_backend": ModelSelectionPolicy._string_attr(selection, "default_backend", "local_default"),
            "allow_runtime_switching": ModelSelectionPolicy._bool_attr(selection, "allow_runtime_switching", True),
            "fallback_order": list(ModelSelectionPolicy._fallback_order(selection)),
        }

    @staticmethod
    def _string_attr(source: object, name: str, default: str) -> str:
        value = getattr(source, name, default)
        if isinstance(value, str):
            return value.strip() or default
        return default

    @staticmethod
    def _bool_attr(source: object, name: str, default: bool) -> bool:
        value = getattr(source, name, default)
        if isinstance(value, bool):
            return value
        return default

    @staticmethod
    def _dedupe(aliases: list[str]) -> list[str]:
        seen: set[str] = set()
        ordered: list[str] = []
        for alias in aliases:
            normalized = str(alias).strip()
            if not normalized or normalized in seen:
                continue
            seen.add(normalized)
            ordered.append(normalized)
        return ordered
