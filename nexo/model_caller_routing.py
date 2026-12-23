"""Model selection, fallback eligibility and routing status."""

from __future__ import annotations

from typing import TYPE_CHECKING

from nexo.activity import ActivityLogger
from nexo.cloud_license_gate import cloud_profiles_block_reason
from nexo.config import Settings
from nexo.contracts import ReasoningEffort
from nexo.filesystem_scope import FilesystemScopeResolver
from nexo.llm_providers.base import NonFallbackProviderError
from nexo.llm_providers.factory import ProviderRegistry
from nexo.model_selection import ModelSelectionPolicy
from nexo.models import (
    ModelProfile,
    ModelRegistry,
    cloud_capability_allowed,
    cloud_egress_allowed,
    is_cloud_egress_profile,
    is_cloud_egress_provider,
)
from nexo.ollama_client import ChatClientError, OllamaClient
from nexo.permission_policy import PermissionAction, PermissionModePolicy
from nexo.project_cloud_gate import project_cloud_allowed
from nexo.provider_egress import _validated_conversation_id
from nexo.redaction import redact_sensitive_text

if TYPE_CHECKING:
    from nexo.model_caller import ModelCallResult


class ModelRoutingSupport:
    """Model selection, fallback eligibility and routing status."""

    if TYPE_CHECKING:
        activity_logger: ActivityLogger
        client: OllamaClient
        last_call_result: ModelCallResult | None
        model_registry: ModelRegistry
        permission_scope_resolver: FilesystemScopeResolver | None
        providers: ProviderRegistry
        selection_policy: ModelSelectionPolicy
        settings: Settings

    def model_candidates(
        self,
        alias: str,
        *,
        prefer_cloud_fallback: bool = False,
        task_reason: str = "",
        reasoning_effort: ReasoningEffort | None = None,
        approx_prompt_tokens: int = 0,
    ) -> list[tuple[str, ModelProfile]]:
        decision = self.selection_policy.choose(
            requested_alias=alias,
            task_reason=task_reason or alias,
            reasoning_effort=reasoning_effort or self._reasoning_effort_from_task_reason(task_reason),
            approx_prompt_tokens=approx_prompt_tokens,
            prefer_cloud_fallback=prefer_cloud_fallback,
        )
        available_local_models = self._available_local_models()
        candidates: list[tuple[str, ModelProfile]] = []
        for candidate_alias in decision.candidate_aliases:
            try:
                profile = self.model_registry.resolve(candidate_alias)
            except KeyError:
                continue
            if not profile.is_configured():
                continue
            if is_cloud_egress_profile(profile) and not self._cloud_capability_allowed_for_attempt():
                self.activity_logger.warning(
                    f"Alias cloud '{candidate_alias}' omitido: politica local-first requiere aprobacion explicita."
                )
                continue
            if profile.provider == "ollama":
                if self._uses_default_ollama_endpoint(profile) and not self._ollama_model_available(
                    profile.model, available_local_models
                ):
                    self.activity_logger.warning(
                        f"Alias '{candidate_alias}' omitido: el modelo local '{profile.model}' no esta disponible en Ollama."
                    )
                    continue
                candidates.append((candidate_alias, profile))
                continue
            if not profile.runtime_ready():
                self.activity_logger.warning(
                    f"Alias '{candidate_alias}' omitido: {profile.runtime_blocker() or 'runtime no listo'}."
                )
                continue
            candidates.append((candidate_alias, profile))
        if not candidates and alias in {"local_default", "local_fast"}:
            fallback_alias = "local_fast" if alias == "local_default" else "local_default"
            if fallback_alias in self.model_registry.aliases():
                profile = self.model_registry.resolve(fallback_alias)
                if (
                    profile.is_configured()
                    and profile.provider == "ollama"
                    and (not is_cloud_egress_profile(profile) or self._cloud_capability_allowed_for_attempt())
                    and (
                        not self._uses_default_ollama_endpoint(profile)
                        or self._ollama_model_available(profile.model, available_local_models)
                    )
                ):
                    candidates.append((fallback_alias, profile))
        return candidates

    def missing_model_candidates_message(
        self,
        alias: str,
        *,
        prefer_cloud_fallback: bool,
        task_reason: str = "",
        approx_prompt_tokens: int = 0,
    ) -> str:
        decision = self.selection_policy.choose(
            requested_alias=alias,
            task_reason=task_reason or alias,
            reasoning_effort=self._reasoning_effort_from_task_reason(task_reason),
            approx_prompt_tokens=approx_prompt_tokens,
            prefer_cloud_fallback=prefer_cloud_fallback,
        )
        primary_alias = decision.selected_alias
        primary = self.model_registry.resolve(primary_alias)
        details: list[str] = []
        if not primary.is_configured():
            details.append(
                f"el perfil '{primary_alias}' no esta configurado correctamente "
                f"(provider={primary.provider or 'vacio'}, model={primary.model or 'vacio'})"
            )
        elif (
            primary.provider == "ollama"
            and not is_cloud_egress_profile(primary)
            and self._uses_default_ollama_endpoint(primary)
        ):
            try:
                if not self.client.has_model(primary.model):
                    details.append(f"el modelo local '{primary.model}' no esta instalado en Ollama")
            except ChatClientError as exc:
                details.append(f"no se pudo consultar Ollama: {redact_sensitive_text(str(exc))}")
        elif is_cloud_egress_profile(primary) and not self._cloud_capability_allowed_for_attempt():
            details.append(f"el perfil '{primary_alias}' esta bloqueado por politica local-first")
        elif not primary.runtime_ready():
            details.append(f"el perfil '{primary_alias}' no esta listo para ejecutarse ({primary.runtime_blocker()})")
        fallback = self.model_registry.cloud_fallback
        if alias == "cloud_fallback" and not fallback.is_configured():
            details.append("cloud_fallback esta desactivado (`provider: none` o sin modelo)")
        elif not fallback.is_configured():
            details.append("no hay cloud_fallback activo para usar como respaldo")
        elif is_cloud_egress_profile(fallback) and not self._cloud_capability_allowed_for_attempt():
            details.append(
                "cloud_fallback esta bloqueado por politica local-first; habilita NEXO_ALLOW_CLOUD_FALLBACK=1 tras aprobacion"
            )
        elif not fallback.runtime_ready():
            details.append(f"cloud_fallback no esta listo ({fallback.runtime_blocker()})")
        elif is_cloud_egress_profile(fallback) and self._cloud_fallback_requires_approval_for_attempt():
            details.append("cloud_fallback requiere aprobacion explicita antes de egress")
        if decision.mode == "manual" and decision.strict_manual:
            details.append("modo manual estricto activo: no se permite cambio automatico de backend")
        recovery = (
            "Ollama no está disponible en localhost:11434 o no hay un modelo utilizable. "
            "Si usas Ollama, ejecuta `ollama serve`, verifica `ollama list` y vuelve a intentar. "
            "Si usas llama.cpp u otro provider, revisa /doctor y /model doctor. "
            "Si usas cloud, revisa la variable de entorno requerida y ejecuta /doctor."
        )
        return "No hay candidatos de modelo utilizables: " + "; ".join(details) + f" {recovery}"

    def model_status_line(self) -> str:
        available_local_models = self._available_local_models(silent=True)
        parts = [
            self._profile_status(alias, self.model_registry.resolve(alias), available_local_models)
            for alias in self.model_registry.aliases()
        ]
        return ", ".join(parts)

    def provider_health_snapshot(self) -> tuple[dict[str, object], ...]:
        return tuple(health.to_dict() for health in self.providers.all_health())

    def selection_snapshot(self, *, requested_alias: str = "local_default", force: bool = False) -> dict[str, object]:
        return self.selection_policy.selection_snapshot(requested_alias=requested_alias, force=force)

    def runtime_snapshot(self, *, requested_alias: str = "local_default", force: bool = False) -> dict[str, object]:
        snapshot = self.selection_snapshot(requested_alias=requested_alias, force=force)
        last_result = self.last_call_result
        snapshot["last_call"] = (
            {
                "used_alias": last_result.used_alias,
                "provider": last_result.provider,
                "model": last_result.model,
                "selection_mode": last_result.selection_mode,
                "fallback_used": last_result.fallback_used,
                "latency_ms": last_result.latency_ms,
                "tokens_per_second": last_result.tokens_per_second,
            }
            if last_result is not None
            else {}
        )
        return snapshot

    @staticmethod
    def fallback_reason_from_error(error: ChatClientError, task_reason: str) -> str:
        lowered = str(error).lower()
        if "timeout" in lowered or "tiempo" in lowered:
            return "el modelo local agoto el tiempo de espera"
        if "no se pudo conectar" in lowered or "offline" in lowered or "activo" in lowered or "no respondió" in lowered:
            return "ollama no estuvo disponible"
        if "no esta instalado" in lowered:
            return "el modelo local configurado no estaba instalado"
        if task_reason in {"consulta_larga", "analisis_estructural"}:
            return "la tarea requiere un modelo mas capaz"
        return "el modelo local no pudo completar la solicitud"

    @staticmethod
    def cloud_reason_for_preference(task_reason: str) -> str:
        if task_reason in {"consulta_larga", "analisis_estructural"}:
            return "la tarea fue clasificada como analisis amplio"
        if task_reason.startswith("revision:"):
            return "la respuesta necesitaba una revision mas profunda"
        return "la tarea excede el perfil recomendado del modelo local"

    @staticmethod
    def looks_truncated_response(response: str) -> bool:
        stripped = response.strip()
        if not stripped:
            return False
        if stripped.count("```") % 2 != 0:
            return True
        lowered = stripped.lower()
        if lowered.endswith("[contenido truncado]"):
            return True
        if len(stripped) < 500:
            return False
        return lowered.endswith(("...", ",", " y", " con", " para", " porque", " debido a"))

    def _default_ollama_endpoint(self) -> str:
        endpoint = getattr(self.client, "base_url", None)
        return (
            endpoint
            if isinstance(endpoint, str)
            else str(getattr(self.settings, "ollama_base_url", "http://localhost:11434") or "http://localhost:11434")
        )

    def _uses_default_ollama_endpoint(self, profile: ModelProfile) -> bool:
        return not profile.base_url or profile.base_url.rstrip("/") == self._default_ollama_endpoint().rstrip("/")

    def _available_local_models(self, *, silent: bool = False) -> tuple[str, ...] | None:
        if is_cloud_egress_provider("ollama", base_url=self._default_ollama_endpoint()):
            return None
        try:
            return self.client.list_models()
        except ChatClientError as exc:
            if not silent:
                self.activity_logger.warning(f"No se pudo listar modelos de Ollama: {redact_sensitive_text(str(exc))}")
            return None

    @staticmethod
    def _ollama_model_available(model_name: str, available_local_models: tuple[str, ...] | None) -> bool:
        if not model_name:
            return False
        if available_local_models is None:
            return True
        if model_name in available_local_models:
            return True
        if ":" not in model_name and f"{model_name}:latest" in available_local_models:
            return True
        return False

    def _profile_status(
        self,
        alias: str,
        profile: ModelProfile,
        available_local_models: tuple[str, ...] | None,
    ) -> str:
        rendered = f"{alias}={profile.provider}:{profile.model or 'sin-modelo'}"
        if not profile.is_configured():
            return f"{rendered} [off]"
        if is_cloud_egress_profile(profile) and not self._cloud_capability_allowed_for_attempt():
            return f"{rendered} [bloqueado por politica local-first]"
        if profile.provider == "ollama":
            if not self._uses_default_ollama_endpoint(profile) or is_cloud_egress_profile(profile):
                return f"{rendered} [sin verificar]"
            if self._ollama_model_available(profile.model, available_local_models):
                return f"{rendered} [ok]"
            return f"{rendered} [missing]"
        if profile.runtime_ready():
            return f"{rendered} [ok]"
        return f"{rendered} [blocked: {profile.runtime_blocker()}]"

    def _cloud_fallback_allowed_for_attempt(self) -> bool:
        if not self._cloud_capability_allowed_for_attempt():
            return False
        permission = self._cloud_permission_decision()
        if permission is not None:
            return self._cloud_capability_allowed_for_attempt() and not permission.requires_approval
        # Gate real de call-time: delega en la regla canónica (ver nexo.models).
        return cloud_egress_allowed(
            privacy_mode=str(getattr(self.settings, "model_privacy_mode", "")),
            allow_cloud_fallback=bool(getattr(self.settings, "allow_cloud_fallback", False)),
            ask_before_cloud=bool(getattr(self.settings, "ask_before_cloud", True)),
        )

    def _cloud_capability_allowed_for_attempt(self) -> bool:
        return (
            self._project_cloud_allowed()
            and cloud_capability_allowed(
                privacy_mode=str(getattr(self.settings, "model_privacy_mode", "")),
                allow_cloud_fallback=bool(getattr(self.settings, "allow_cloud_fallback", False)),
            )
            # NEXO-2a4.21: el gate de licencia cloud_profiles tambien rige en call-time,
            # no solo al seleccionar el perfil (un perfil cloud ya persistido no lo salta).
            and not cloud_profiles_block_reason()
        )

    def _project_cloud_allowed(self) -> bool:
        return project_cloud_allowed(self.settings, self.permission_scope_resolver)

    def _cloud_fallback_requires_approval_for_attempt(self) -> bool:
        permission = self._cloud_permission_decision()
        if permission is not None:
            return self._cloud_capability_allowed_for_attempt() and permission.requires_approval
        return self._cloud_capability_allowed_for_attempt() and bool(getattr(self.settings, "ask_before_cloud", True))

    def _automatic_cloud_egress_enabled(self) -> bool:
        permission = self._cloud_permission_decision()
        return bool(
            permission is not None
            and permission.bypass_internal_sandbox
            and self._cloud_capability_allowed_for_attempt()
        )

    def _cloud_permission_decision(self):
        scope = getattr(getattr(self, "permission_scope_resolver", None), "conversation_scope", None)
        if scope is None:
            return None
        return PermissionModePolicy(scope.permission_mode).decide(
            PermissionAction.cloud_egress("cloud_fallback", sensitive=True)
        )

    def _permission_mode_value(self) -> str:
        scope = getattr(getattr(self, "permission_scope_resolver", None), "conversation_scope", None)
        mode = getattr(scope, "permission_mode", "ask")
        return str(getattr(mode, "value", mode) or "ask")

    def _cloud_conversation_id(self, *, required: bool = True) -> str:
        scope = getattr(getattr(self, "permission_scope_resolver", None), "conversation_scope", None)
        raw_conversation_id = str(getattr(scope, "conversation_id", "") or "")
        try:
            return _validated_conversation_id(raw_conversation_id)
        except ValueError:
            if not required:
                return ""
            raise NonFallbackProviderError(
                "Cloud egress requiere ConversationScope con conversation_id valido."
            ) from None

    @staticmethod
    def _reasoning_effort_from_task_reason(task_reason: str) -> ReasoningEffort:
        if task_reason in {"consulta_larga", "analisis_estructural"}:
            return ReasoningEffort.XHIGH
        if task_reason in {"fix_request", "stack_trace_o_error", "revision_tecnica"}:
            return ReasoningEffort.HIGH
        if task_reason in {"consulta_general_corta", "respuesta_por_regla"}:
            return ReasoningEffort.LOW
        return ReasoningEffort.MEDIUM

    @staticmethod
    def _profile_alias(profile: ModelProfile) -> str:
        raw_alias = getattr(profile, "alias", "")
        return raw_alias if isinstance(raw_alias, str) else ""
