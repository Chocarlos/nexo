"""State supplied by the concrete HTTP handler to its transport and payload mixins."""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from pathlib import Path

    from nexo.agent_runtime import AgentRuntime
    from nexo.core import ChatbotEngine
    from nexo.model_router import ModelRoutingPolicy
    from nexo.models import ModelRegistry
    from nexo.tools import AgentToolRegistry


class HttpHandlerState:
    if TYPE_CHECKING:  # pragma: no cover
        # Atributos aportados por la clase host concreta (_JobAPIHandler).
        runtime: AgentRuntime
        engine: ChatbotEngine | None
        tool_registry: AgentToolRegistry | None
        model_registry: ModelRegistry | None
        workspace_root: Path | None
        model_routing_policy: ModelRoutingPolicy
