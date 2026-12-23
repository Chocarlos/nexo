from importlib import import_module
from typing import TYPE_CHECKING

from .base import (
    AttachmentContent,
    AttachmentDelivery,
    AttachmentDeliveryMetadata,
    AttachmentDeliveryPort,
    AttachmentDeliveryStream,
    ModelContentKind,
    ModelMessage,
    ModelProvider,
    ModelRequest,
    ModelResponse,
    NonFallbackProviderError,
    ProviderError,
    ProviderModelInfo,
    TextContent,
)
from .health import ProviderHealth

if TYPE_CHECKING:
    from .anthropic_provider import AnthropicProvider
    from .factory import ProviderRegistry, provider_display_name
    from .llamacpp_provider import LlamaCppProvider
    from .ollama_provider import OllamaProvider
    from .openai_compatible_provider import OpenAICompatibleProvider


_LAZY_EXPORTS = {
    "AnthropicProvider": (".anthropic_provider", "AnthropicProvider"),
    "LlamaCppProvider": (".llamacpp_provider", "LlamaCppProvider"),
    "OllamaProvider": (".ollama_provider", "OllamaProvider"),
    "OpenAICompatibleProvider": (".openai_compatible_provider", "OpenAICompatibleProvider"),
    "ProviderRegistry": (".factory", "ProviderRegistry"),
    "provider_display_name": (".factory", "provider_display_name"),
}


def __getattr__(name: str) -> object:
    """Load provider implementations lazily to keep contracts cycle-free."""

    try:
        module_name, attribute = _LAZY_EXPORTS[name]
    except KeyError as exc:
        raise AttributeError(name) from exc
    value = getattr(import_module(module_name, __name__), attribute)
    globals()[name] = value
    return value


__all__ = [
    "LlamaCppProvider",
    "AnthropicProvider",
    "AttachmentContent",
    "AttachmentDeliveryPort",
    "AttachmentDelivery",
    "AttachmentDeliveryMetadata",
    "AttachmentDeliveryStream",
    "ModelContentKind",
    "ModelMessage",
    "ModelProvider",
    "ModelRequest",
    "ModelResponse",
    "OllamaProvider",
    "OpenAICompatibleProvider",
    "NonFallbackProviderError",
    "ProviderError",
    "ProviderHealth",
    "ProviderRegistry",
    "ProviderModelInfo",
    "TextContent",
    "provider_display_name",
]
