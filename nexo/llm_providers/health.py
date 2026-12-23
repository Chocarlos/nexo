from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class ProviderHealth:
    provider: str
    alias: str
    available: bool
    endpoint: str | None = None
    model: str | None = None
    latency_ms: int | None = None
    error: str | None = None
    capabilities: tuple[str, ...] = ()
    enabled: bool = True
    performance_profile: str | None = None
    max_context_tokens: int | None = None

    def to_dict(self) -> dict[str, object]:
        return {
            "provider": self.provider,
            "alias": self.alias,
            "available": self.available,
            "endpoint": self.endpoint,
            "model": self.model,
            "latency_ms": self.latency_ms,
            "error": self.error,
            "capabilities": list(self.capabilities),
            "enabled": self.enabled,
            "performance_profile": self.performance_profile,
            "max_context_tokens": self.max_context_tokens,
        }
