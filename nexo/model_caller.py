from __future__ import annotations

import threading
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace
from pathlib import Path
from typing import TYPE_CHECKING

from nexo.activity import ActivityLogger
from nexo.cloud_retry_store import CloudRetrySnapshot
from nexo.config import Settings
from nexo.contracts import ReasoningEffort
from nexo.egress_policy import EgressGrant
from nexo.filesystem_scope import FilesystemScopeResolver
from nexo.jobs import AgentJob
from nexo.llm_providers.base import (
    AttachmentBinding,
    AttachmentDeliveryPort,
    ModelMessageInput,
    NonFallbackProviderError,
    ProviderError,
    ToolCall,
    ToolDefinition,
    legacy_text_messages,
    normalize_model_messages,
    provider_fallback_is_blocked_safely,
    snapshot_tool_definitions,
)
from nexo.llm_providers.factory import ProviderRegistry
from nexo.model_caller_dispatch import ATTACHMENT_TEXT_FALLBACK_PREFIX as ATTACHMENT_TEXT_FALLBACK_PREFIX
from nexo.model_caller_dispatch import ModelDispatchSupport
from nexo.model_caller_egress import CloudFallbackApprovalRequired as CloudFallbackApprovalRequired
from nexo.model_egress_contracts import CloudAttachmentPreview as CloudAttachmentPreview
from nexo.model_egress_contracts import CloudFallbackApprovalRequest as CloudFallbackApprovalRequest
from nexo.model_selection import ModelSelectionPolicy
from nexo.model_targets import ModelTargetBinding
from nexo.models import (
    ModelProfile,
    ModelRegistry,
    is_cloud_egress_profile,
    with_effective_ollama_base_url,
)
from nexo.ollama_client import ChatClientError, OllamaClient, OpenAICompatibleClient
from nexo.prompt_cache import PromptPrefixTracker
from nexo.provider_egress import (
    EgressApprovalRequired,
    EgressDecisionPort,
    find_cloud_fallback_receipt,
)
from nexo.redaction import (
    redact_sensitive_text,
)

if TYPE_CHECKING:
    from nexo.attachment_turn_context import AttachmentTurnContext


@dataclass(frozen=True)
class ModelCallResult:
    response: str
    used_alias: str
    notice: str = ""
    prompt_prefix_hash: str = ""
    prompt_prefix_stable: bool = False
    cloud_egress_preview: dict | None = None
    provider: str = ""
    model: str = ""
    selection_mode: str = "auto"
    fallback_used: bool = False
    latency_ms: int = 0
    prompt_tokens: int = 0
    output_tokens: int = 0
    tokens_per_second: float = 0.0
    # Ola C2: llamadas a tools nativas que el modelo quiere ejecutar (input NO
    # confiable) cuando el alias viaja con tools; vacio en llamadas normales.
    tool_calls: tuple[ToolCall, ...] = ()
    finish_reason: str = ""


class ModelCaller(ModelDispatchSupport):
    def __init__(
        self,
        *,
        client: OllamaClient,
        settings: Settings,
        model_registry: ModelRegistry,
        activity_logger: ActivityLogger,
        providers: ProviderRegistry | None = None,
        selection_policy: ModelSelectionPolicy | None = None,
        benchmark_path: Path | None = None,
        attachment_port: AttachmentDeliveryPort | None = None,
        egress_port: EgressDecisionPort | None = None,
    ) -> None:
        self.client = client
        self.settings = settings
        model_registry = with_effective_ollama_base_url(model_registry, self._default_ollama_endpoint())
        self.model_registry = model_registry
        self.activity_logger = activity_logger
        self.prompt_prefix_tracker = PromptPrefixTracker()
        self.attachment_port = attachment_port
        self.egress_port = egress_port
        self.providers = providers or ProviderRegistry.from_settings(
            settings,
            model_registry,
            ollama_client=client,
            attachment_port=attachment_port,
            egress_port=egress_port,
        )
        self.selection_policy = selection_policy or ModelSelectionPolicy(
            settings=settings,
            model_registry=model_registry,
            providers=self.providers,
            benchmark_path=benchmark_path,
        )
        self.selection_policy.model_registry = model_registry
        self.selection_policy.providers = self.providers
        self.last_call_result: ModelCallResult | None = None
        self.last_cloud_fallback_approval_request: CloudFallbackApprovalRequest | None = None
        self._cloud_egress_grants: dict[str, dict[str, object]] = {}
        self._cloud_grants_lock = threading.RLock()
        self._provider_egress_artifacts_lock = threading.RLock()
        # Serializa reload_registry contra la fase de seleccion de call_model para
        # que una recarga concurrente (HTTP) no mezcle registry/providers a medias.
        self._registry_lock = threading.RLock()
        self.permission_scope_resolver: FilesystemScopeResolver | None = None
        self.providers.project_cloud_allowed = self._project_cloud_allowed

    def _legacy_openai_client(self, profile: ModelProfile) -> OpenAICompatibleClient:
        return OpenAICompatibleClient(
            base_url=profile.base_url,
            api_key_env=profile.api_key_env,
            timeout_seconds=self.settings.request_timeout_seconds,
            require_api_key=is_cloud_egress_profile(profile),
        )

    def reload_registry(self, model_registry: ModelRegistry) -> None:
        model_registry = with_effective_ollama_base_url(model_registry, self._default_ollama_endpoint())
        # Construye el ProviderRegistry nuevo ANTES de tomar el lock; el swap de
        # estado queda atomico respecto a quien lee bajo el mismo lock.
        providers = ProviderRegistry.from_settings(
            self.settings,
            model_registry,
            ollama_client=self.client,
            attachment_port=self.attachment_port,
            egress_port=self.egress_port,
        )
        with self._registry_lock:
            providers.project_cloud_allowed = self._project_cloud_allowed
            self.model_registry = model_registry
            self.providers = providers
            self.selection_policy.model_registry = model_registry
            self.selection_policy.providers = providers
            self.selection_policy.last_decision = None

    def resume_cloud_fallback_snapshot(
        self,
        snapshot: CloudRetrySnapshot,
        job: AgentJob,
    ) -> ModelCallResult:
        """Ejecuta el wire request aprobado desde el snapshot privado exacto."""

        if not isinstance(snapshot, CloudRetrySnapshot) or not isinstance(job, AgentJob):
            raise ValueError("Snapshot/job cloud invalido")
        approval = job.artifacts.get("cloud_fallback_approval")
        if not isinstance(approval, dict) or approval.get("status") != "retry_committed":
            raise ValueError("El job cloud no tiene un grant emitido")
        try:
            request = CloudFallbackApprovalRequest.from_dict(approval)
        except (TypeError, ValueError) as exc:
            raise ValueError("Manifest cloud aprobado invalido") from exc
        if (
            snapshot.attempt_id != request.attempt_id
            or snapshot.conversation_id != request.conversation_id
            or snapshot.selected_cloud_profile != request.selected_cloud_profile
            or request.conversation_id != self._cloud_conversation_id(required=False)
        ):
            raise ValueError("Snapshot cloud no pertenece al intento/conversacion aprobados")
        with self._registry_lock:
            profile = self.model_registry.resolve(snapshot.selected_cloud_profile)
            providers = self.providers
        if self.cloud_profile_fingerprint(profile) != snapshot.profile_fingerprint:
            raise ValueError("El perfil cloud cambio despues de solicitar aprobacion")
        attachment_bindings = self._snapshot_attachment_bindings(snapshot.messages)
        rebuilt = self._build_cloud_fallback_approval_request(
            candidate_alias=snapshot.selected_cloud_profile,
            profile=profile,
            reason=snapshot.reason,
            candidate_messages=snapshot.messages,
            tools=snapshot.tools,
            requested_alias=request.requested_alias,
            failed_alias=request.failed_alias,
            wire_redacted=False,
            attachment_bindings=attachment_bindings,
        )
        if rebuilt.to_dict() != request.to_dict():
            raise ValueError("El payload cloud reconstruido no coincide con el snapshot aprobado")
        receipt = find_cloud_fallback_receipt(
            job.artifacts.get("approval_grants"),
            job_id=job.job_id,
            attempt_id=request.attempt_id,
            action_args=self._cloud_fallback_action_args(
                request, approval_scope_digest=str(approval.get("approval_scope_digest", ""))
            ),
            consumed=True,
        )
        if receipt is None:
            raise ValueError("El recibo cloud vencio o no corresponde al envio aprobado")
        with self._cloud_grants_lock:
            existing_grant = self._cloud_egress_grants.get(request.attempt_id)
        if existing_grant is None and not self._register_cloud_fallback_grant(request, expires_at=receipt[2]):
            raise ValueError("No se pudo reconstruir el grant cloud tras reinicio")
        grant_expires_at = self._consume_cloud_fallback_grant(request)
        if grant_expires_at is None:
            raise ValueError("El grant cloud ya fue consumido o no coincide")
        outbound = self._outbound_messages_for_profile(snapshot.messages, profile, allow_sensitive_egress=True)
        try:
            response_text, response_meta = self._call_profile_and_collect(
                outbound,
                profile,
                alias_override=snapshot.selected_cloud_profile,
                providers=providers,
                cloud_grant_expires_at=grant_expires_at,
                operation_id=request.attempt_id,
                reasoning_effort=snapshot.reasoning_effort,
                attachment_bindings=attachment_bindings,
                tools=snapshot.tools,
            )
        except EgressApprovalRequired:
            self._restore_cloud_fallback_grant(request)
            raise
        except BaseException:
            self.discard_cloud_fallback_grant(request.attempt_id)
            raise
        result = ModelCallResult(
            response=response_text,
            used_alias=snapshot.selected_cloud_profile,
            prompt_prefix_hash=response_meta.get("prompt_prefix_hash", ""),
            prompt_prefix_stable=response_meta.get("prompt_prefix_stable", False),
            cloud_egress_preview={
                **request.preview.to_dict(),
                "approved": True,
                "selected_cloud_profile": request.selected_cloud_profile,
                "provider": request.provider,
                "model": request.model,
                "attempt_id": request.attempt_id,
                "approval_mode": "one_shot",
            },
            provider=profile.provider,
            model=profile.model,
            selection_mode="approved_snapshot",
            tool_calls=tuple(response_meta.get("tool_calls") or ()),
            finish_reason=str(response_meta.get("finish_reason") or ""),
            fallback_used=bool(request.failed_alias),
            latency_ms=response_meta.get("latency_ms", 0),
            prompt_tokens=response_meta.get("prompt_tokens", 0),
            output_tokens=response_meta.get("output_tokens", 0),
            tokens_per_second=response_meta.get("tokens_per_second", 0.0),
        )
        self.last_call_result = result
        return result

    def supports_attachment_context(self, alias: str) -> bool:
        """Snapshot the provider capability used while budgeting a prompt."""
        with self._registry_lock:
            provider = self.providers.get(alias)
            return bool(provider is not None and provider.supports_attachment_context())

    def prepare_attachment_messages(
        self,
        messages: list[dict[str, str]],
        *,
        alias: str,
        attachment_context: AttachmentTurnContext,
    ) -> list[dict[str, str]]:
        """Include an explicit text fallback before the prompt budget is enforced."""
        if self.supports_attachment_context(alias) or self._has_attachment_text_fallback(messages):
            return [dict(message) for message in messages]
        return legacy_text_messages(self._with_attachment_text_fallback(messages, attachment_context))

    def call_model(
        self,
        messages: Sequence[ModelMessageInput],
        alias: str,
        *,
        prefer_cloud_fallback: bool = False,
        task_reason: str = "",
        notify_on_fallback: bool = True,
        fallback_message_builder: Callable[[str], Sequence[ModelMessageInput]] | None = None,
        stream_callback: Callable[[str], None] | None = None,
        reasoning_effort: ReasoningEffort | None = None,
        attachment_context: AttachmentTurnContext | None = None,
        model_target_binding: ModelTargetBinding | None = None,
        target_allow_runtime_switching: bool = False,
        tools: Sequence[ToolDefinition] = (),
    ) -> ModelCallResult:
        # One canonical deep snapshot is reused by routing, approval hashing,
        # preview generation and the eventual provider request.
        messages_snapshot = normalize_model_messages(messages)
        tools = snapshot_tool_definitions(tools)
        attempts: list[str] = []
        fallback_reason = ""
        from nexo.text_tool_transport import manifest_token_budget

        approx_prompt_tokens = self._approx_prompt_tokens(messages_snapshot) + manifest_token_budget(tuple(tools))
        with self._registry_lock:
            decision = self.selection_policy.choose(
                requested_alias=alias,
                task_reason=task_reason or alias,
                reasoning_effort=reasoning_effort or self._reasoning_effort_from_task_reason(task_reason),
                approx_prompt_tokens=approx_prompt_tokens,
                prefer_cloud_fallback=prefer_cloud_fallback,
            )
            selected_candidates = list(
                self.model_candidates(
                    alias,
                    prefer_cloud_fallback=prefer_cloud_fallback,
                    task_reason=task_reason,
                    reasoning_effort=reasoning_effort,
                    approx_prompt_tokens=approx_prompt_tokens,
                )
            )
            if model_target_binding is None:
                candidates = selected_candidates
            else:
                target = model_target_binding.target
                target_alias = model_target_binding.profile_alias
                if target.target_id == "auto" or not target.ready or not target_alias:
                    raise ChatClientError("El ModelTarget manual no tiene un binding ejecutable y listo.")
                if alias and alias != target_alias:
                    raise ChatClientError("El alias solicitado no coincide con el ModelTarget manual.")
                target_profile = self.model_registry.resolve(target_alias)
                if target_profile.provider.lower() != target.provider.lower():
                    raise ChatClientError("El provider del ModelTarget no coincide con su perfil configurado.")
                candidates = [(target_alias, replace(target_profile, model=target.model))]
                if target_allow_runtime_switching:
                    candidates.extend(
                        (candidate_alias, candidate_profile)
                        for candidate_alias, candidate_profile in selected_candidates
                        if candidate_alias != target_alias and not is_cloud_egress_profile(candidate_profile)
                    )
                candidate_aliases = tuple(dict.fromkeys(candidate_alias for candidate_alias, _ in candidates))
                decision = replace(
                    decision,
                    mode="manual",
                    requested_alias=target_alias,
                    selected_alias=target_alias,
                    candidate_aliases=candidate_aliases,
                    allow_runtime_switching=bool(target_allow_runtime_switching),
                    reason=f"ModelTarget manual activo sobre {target.target_id}",
                    strict_manual=not target_allow_runtime_switching,
                )
            # Snapshot del registry: el resto de la llamada (incluidas las llamadas
            # de red, fuera del lock) usa estos locales y no self.*, para no mezclar
            # estado con un reload_registry concurrente.
            providers = self.providers
            cloud_fallback_ready = (
                self._cloud_capability_allowed_for_attempt() and self.model_registry.cloud_fallback.runtime_ready()
            )
        self.activity_logger.info(
            "[model-debug] "
            f"alias={alias}, mode={decision.mode}, prefer_cloud={prefer_cloud_fallback}, "
            f"candidates={[(candidate_alias, profile.provider, profile.model) for candidate_alias, profile in candidates]}"
        )
        if not candidates:
            message = self.missing_model_candidates_message(
                alias,
                prefer_cloud_fallback=prefer_cloud_fallback,
                task_reason=task_reason,
                approx_prompt_tokens=approx_prompt_tokens,
            )
            self.activity_logger.error(message)
            raise ChatClientError(message)
        primary_alias = candidates[0][0]
        for candidate_alias, profile in candidates:
            stream_emitted = False

            def tracked_stream_callback(chunk: str) -> None:
                nonlocal stream_emitted
                stream_emitted = True
                assert stream_callback is not None
                stream_callback(chunk)

            try:
                candidate_messages = normalize_model_messages(
                    fallback_message_builder(candidate_alias)
                    if fallback_message_builder and candidate_alias != primary_alias
                    else messages_snapshot
                )
                candidate_attachment_context: AttachmentTurnContext | None = None
                if attachment_context is not None:
                    provider_impl = providers.get(candidate_alias)
                    if provider_impl is not None and provider_impl.supports_attachment_context():
                        candidate_attachment_context = attachment_context
                        candidate_messages = self._without_attachment_text_fallback(candidate_messages)
                    elif not self._has_attachment_text_fallback(candidate_messages):
                        candidate_messages = self._with_attachment_text_fallback(
                            candidate_messages,
                            attachment_context,
                        )
                cloud_approval_request: CloudFallbackApprovalRequest | None = None
                attachment_bindings: tuple[AttachmentBinding, ...] = ()
                grant_expires_at = None
                allow_sensitive_egress = False
                cloud_grant: EgressGrant | None = None
                if is_cloud_egress_profile(profile):
                    attachment_bindings = self._snapshot_attachment_bindings(candidate_messages)
                    reason_text = fallback_reason or self.cloud_reason_for_preference(task_reason)
                    requires_cloud_approval = self._cloud_fallback_requires_approval_for_attempt()
                    automatic_cloud_egress = self._automatic_cloud_egress_enabled()
                    cloud_approval_request = self._build_cloud_fallback_approval_request(
                        candidate_alias=candidate_alias,
                        profile=profile,
                        reason=reason_text,
                        candidate_messages=candidate_messages,
                        tools=tools,
                        requested_alias=alias,
                        failed_alias=primary_alias if candidate_alias != primary_alias else "",
                        wire_redacted=not (requires_cloud_approval or automatic_cloud_egress),
                        attachment_bindings=attachment_bindings,
                    )
                    if requires_cloud_approval:
                        grant_expires_at = self._consume_cloud_fallback_grant(cloud_approval_request)
                        if grant_expires_at is None:
                            self.last_cloud_fallback_approval_request = cloud_approval_request
                            retry_effort = str(
                                getattr(decision, "reasoning_effort", "")
                                or (reasoning_effort or self._reasoning_effort_from_task_reason(task_reason)).value
                            )
                            raise CloudFallbackApprovalRequired(
                                cloud_approval_request,
                                CloudRetrySnapshot(
                                    attempt_id=cloud_approval_request.attempt_id,
                                    conversation_id=cloud_approval_request.conversation_id,
                                    selected_cloud_profile=candidate_alias,
                                    profile_fingerprint=self.cloud_profile_fingerprint(profile),
                                    reason=reason_text,
                                    reasoning_effort=retry_effort,
                                    messages=candidate_messages,
                                    tools=tuple(tools),
                                ),
                            )
                    allow_sensitive_egress = grant_expires_at is not None or automatic_cloud_egress
                    cloud_grant = self._authorize_cloud_egress_grant(
                        profile,
                        purpose=reason_text or "llm_completion",
                        expires_at=grant_expires_at or (time.time() + 60.0),
                    )
                outbound_messages = self._outbound_messages_for_profile(
                    candidate_messages,
                    profile,
                    allow_sensitive_egress=allow_sensitive_egress,
                    egress_grant=cloud_grant,
                )
                try:
                    response_text, response_meta = self._call_profile_and_collect(
                        outbound_messages,
                        profile,
                        alias_override=candidate_alias,
                        stream_callback=tracked_stream_callback if stream_callback is not None else None,
                        providers=providers,
                        tools=tools,
                        cloud_grant_expires_at=grant_expires_at,
                        attachment_context=candidate_attachment_context,
                        operation_id=(cloud_approval_request.attempt_id if cloud_approval_request else ""),
                        reasoning_effort=str(
                            getattr(decision, "reasoning_effort", "")
                            or (reasoning_effort or self._reasoning_effort_from_task_reason(task_reason)).value
                        ),
                        attachment_bindings=attachment_bindings,
                    )
                except EgressApprovalRequired:
                    # Anthropic's attachment gate fails before provider contact.
                    # Restore the exact outer grant so the same immutable attempt
                    # can resume after its provider-egress batch is approved.
                    if grant_expires_at is not None and cloud_approval_request is not None:
                        self._restore_cloud_fallback_grant(cloud_approval_request)
                    raise
                if (
                    candidate_alias != "cloud_fallback"
                    and cloud_fallback_ready
                    and self._cloud_capability_allowed_for_attempt()
                    and self.looks_truncated_response(response_text)
                ):
                    if stream_emitted:
                        raise NonFallbackProviderError(
                            "El stream emitio contenido y luego parecio truncado; se detuvo sin mezclar otro provider."
                        )
                    fallback_reason = "la respuesta local parece truncada o incompleta"
                    attempts.append(
                        f"{candidate_alias} ({profile.provider}:{profile.model or 'sin-modelo'}): {fallback_reason}"
                    )
                    self.activity_logger.warning(
                        f"El provider '{candidate_alias}' devolvio una respuesta posiblemente truncada; se intentara el fallback cloud."
                    )
                    continue
                notice = ""
                egress_preview = None
                if candidate_alias != primary_alias and notify_on_fallback:
                    notice = self.selection_policy.fallback_notice(
                        failed_alias=primary_alias,
                        used_alias=candidate_alias,
                        error=fallback_reason or "fallback",
                        decision=decision,
                    )
                if is_cloud_egress_profile(profile):
                    assert cloud_approval_request is not None
                    reason_text = fallback_reason or self.cloud_reason_for_preference(task_reason)
                    if notify_on_fallback:
                        notice = f"Nota: se escalo automaticamente al fallback cloud porque {reason_text}."
                    preview = cloud_approval_request.preview
                    egress_preview = {
                        **preview.to_dict(),
                        "attachments": [attachment.to_dict() for attachment in cloud_approval_request.attachments],
                        "approved": grant_expires_at is not None,
                        "selected_cloud_profile": candidate_alias,
                        "provider": profile.provider,
                        "model": profile.model,
                        "reason": reason_text,
                        "attempt_id": cloud_approval_request.attempt_id,
                        "approval_mode": "one_shot" if grant_expires_at is not None else "policy",
                        # Renombrado de "approved": refleja que la POLITICA de sesion
                        # permite el egreso, no una confirmacion interactiva del usuario.
                        "policy_allows_egress": self._cloud_fallback_allowed_for_attempt(),
                    }
                    secret_handling = "sin redaccion autorizada" if allow_sensitive_egress else "redactados"
                    self.activity_logger.warning(
                        "Cloud egress aprobado: "
                        f"{preview.code_fragments} fragmento(s), "
                        f"{preview.secrets_detected} secreto(s) {secret_handling}, "
                        f"perfil={candidate_alias}."
                    )
                result = ModelCallResult(
                    response=response_text,
                    used_alias=candidate_alias,
                    notice=notice,
                    prompt_prefix_hash=response_meta.get("prompt_prefix_hash", ""),
                    prompt_prefix_stable=response_meta.get("prompt_prefix_stable", False),
                    cloud_egress_preview=egress_preview,
                    provider=profile.provider,
                    model=profile.model,
                    selection_mode=decision.mode,
                    fallback_used=candidate_alias != primary_alias,
                    latency_ms=response_meta.get("latency_ms", 0),
                    prompt_tokens=response_meta.get("prompt_tokens", 0),
                    output_tokens=response_meta.get("output_tokens", 0),
                    tokens_per_second=response_meta.get("tokens_per_second", 0.0),
                    tool_calls=tuple(response_meta.get("tool_calls") or ()),
                    finish_reason=str(response_meta.get("finish_reason") or ""),
                )
                self.last_call_result = result
                return result
            except CloudFallbackApprovalRequired:
                raise
            except NonFallbackProviderError:
                raise
            except ChatClientError as exc:
                if isinstance(exc, ProviderError) and provider_fallback_is_blocked_safely(exc):
                    raise
                if stream_emitted:
                    raise NonFallbackProviderError(
                        "El stream se interrumpio despues de emitir contenido; no se ejecuto fallback."
                    ) from exc
                safe_error = redact_sensitive_text(str(exc))
                attempts.append(f"{candidate_alias} ({profile.provider}:{profile.model or 'sin-modelo'}): {safe_error}")
                if candidate_alias == primary_alias and decision.mode == "manual" and decision.strict_manual:
                    raise ChatClientError(self.selection_policy.strict_manual_message(primary_alias)) from exc
                if candidate_alias != "cloud_fallback":
                    if not fallback_reason:
                        fallback_reason = self.fallback_reason_from_error(exc, task_reason)
                    self.activity_logger.warning(
                        f"Fallo el provider '{candidate_alias}' ({profile.provider}); se intentara el siguiente fallback configurado."
                    )
        raise ChatClientError(
            "No fue posible obtener una respuesta de ningun provider configurado. " + " | ".join(attempts)
        )
