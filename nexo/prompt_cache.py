from __future__ import annotations

import hashlib
import json
from collections.abc import Sequence
from typing import TYPE_CHECKING

from nexo.execution_capabilities import current_capabilities
from nexo.native_tool_state import capture_skill_snapshots

if TYPE_CHECKING:
    from nexo.llm_providers.base import ToolDefinition
    from nexo.models import ModelProfile

# Mensajes `system` DINAMICOS: cambian de un turno a otro (contexto recuperado, resumen rodante,
# guia del turno). Marcan la frontera del prefijo estable: el bloque 0 (prompt estatico) es lo
# unico que precede a estos mensajes, y su hash no debe cambiar entre turnos de una sesion.
CONTEXT_MARKER = "Contexto tecnico activo:"
SUMMARY_MARKER = "Resumen acumulado de la sesion y del proyecto:"
GUIDANCE_MARKER = "Guia del turno:"
DYNAMIC_MARKERS = (CONTEXT_MARKER, SUMMARY_MARKER, GUIDANCE_MARKER)


class PromptPrefixTracker:
    """Calcula un hash del prefijo estable sin exponer contenido del proyecto.

    Hashea los mensajes `system` consecutivos del inicio y se detiene en el primer mensaje que no
    sea `system` o que empiece por un marcador dinamico (`DYNAMIC_MARKERS`), para no mezclar
    contenido que cambia por turno con el bloque 0.
    """

    def stable_prefix_hash(
        self, messages: list[dict[str, str]], *, request_identity: dict[str, object] | None = None
    ) -> tuple[str, bool]:
        stable_messages: list[str] = []
        for message in messages:
            if message.get("role") != "system":
                break
            content = message.get("content", "")
            if content.startswith(DYNAMIC_MARKERS):
                break
            stable_messages.append(content)
        if not stable_messages:
            return "", False
        if request_identity is not None:
            payload = json.dumps(
                {"request": request_identity, "prefix": stable_messages},
                sort_keys=True,
                default=str,
                ensure_ascii=False,
                separators=(",", ":"),
            )
            return hashlib.sha256(payload.encode("utf-8")).hexdigest(), True
        return hashlib.sha1("\n\n".join(stable_messages).encode("utf-8")).hexdigest(), True


def request_prefix_identity(
    profile: ModelProfile,
    *,
    advanced: dict[str, object],
    tools: Sequence[ToolDefinition],
    scope: object,
    reasoning_effort: str,
    json_mode: bool,
    timeout: int,
    backend_template: str,
) -> dict[str, object]:
    capabilities = current_capabilities()
    return {
        "provider": profile.provider,
        "model": profile.model,
        "endpoint": profile.base_url,
        "template_digest": backend_template,
        "advanced": advanced,
        "effort": reasoning_effort,
        "json_mode": json_mode,
        "timeout": timeout,
        "output_budget": profile.output_budget_tokens(),
        "capabilities": (capabilities.mode, capabilities.read_only),
        "scope": {
            field: getattr(scope, field, None)
            for field in ("conversation_id", "policy_generation", "permission_mode", "network_access")
        },
        "skills": capture_skill_snapshots(),
        "tools": [(tool.name, tool.description, tool.parameters) for tool in tools],
    }
