"""Project consent uses the same private policy store as the model egress gate."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

import nexo.bridge.events as events
import nexo.bridge.protocol as protocol
from nexo.bridge.handlers import RequestContext, RequestHandler
from nexo.bridge.handlers.settings_confirmation import FIELDS, confirm_settings, settings_lock
from nexo.project_cloud_policy import CURRENT_CLOUD_CONSENT_VERSION, ProjectCloudPolicyStore


def handle(context: RequestContext, request: Mapping[str, Any]) -> None:
    def run() -> None:
        try:
            changing = context.request_type == "cloud.policy.set"
            allowed = {"type", "id", "conversation_id", "project_id"}
            if changing:
                allowed |= {"enabled", "consent_version"} | FIELDS
                if type(request.get("enabled")) is not bool:
                    raise ValueError("cloud.policy.set.enabled debe ser booleano")
                if not isinstance(request.get("consent_version"), str):
                    raise ValueError("cloud.policy.set.consent_version es obligatorio")
            if set(request) - allowed:
                raise ValueError("Campos de politica cloud no admitidos")
            result: dict[str, object] = {}

            def update(engine: Any) -> None:
                scope = context.scope()
                store = engine.conversation_scope_store
                observed = store.load(context.conversation_id)
                if (scope.project_id, scope.primary_working_directory) != (
                    observed.project_id,
                    observed.primary_working_directory,
                ):
                    raise ValueError("El proyecto cambio; vuelve a consultar la politica cloud")
                if "project_id" in request and request["project_id"] != observed.project_id:
                    raise ValueError("La politica cloud no pertenece al proyecto solicitado")
                policies = ProjectCloudPolicyStore(store.data_root)
                with settings_lock(policies.data_root):
                    policy = policies.load(observed)
                    if changing:
                        enable = request["enabled"]
                        version = request["consent_version"]
                        if not policy.available or version != CURRENT_CLOUD_CONSENT_VERSION:
                            raise ValueError("La politica cloud requiere un proyecto y consentimiento vigentes")
                        review = confirm_settings(
                            context.session(),
                            context.request_type,
                            request,
                            binding=[
                                observed.project_id,
                                str(observed.primary_working_directory),
                                policy.to_dict(),
                                enable,
                                version,
                            ],
                            token="permitir nube" if enable else "revocar nube",
                        )
                        if review is not None:
                            result.update(policy.to_dict(), confirmation=review)
                            return
                        policy = policies.set(observed, enabled=enable, consent_version=version)
                    result.update(policy.to_dict())

            if not context.session().sync_bindings_if_idle(update):
                context.emit(events.busy(context.request_id, context.conversation_id))
                return
            context.emit(
                {
                    "type": "cloud.policy.changed",
                    "id": context.request_id,
                    "conversation_id": context.conversation_id,
                    "policy": result,
                }
            )
        except Exception as exc:  # noqa: BLE001 - redacted, correlated transport boundary
            context.emit(
                events.error(
                    f"{context.request_type}: {type(exc).__name__}: {exc}",
                    conversation_id=context.conversation_id,
                    request_id=context.request_id,
                )
            )

    context.defer(run)


def handlers() -> dict[str, RequestHandler]:
    return dict.fromkeys(protocol.CLOUD_POLICY_REQUEST_TYPES, handle)


def features(registry: Mapping[str, RequestHandler]) -> dict[str, int]:
    return {"project_cloud_policy": 1} if all(registry.get(name) is handle for name in handlers()) else {}
