from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class ModelRoutingPolicy:
    privacy_mode: str = "local_first"
    allow_cloud_fallback: bool = False
    ask_before_cloud: bool = True
    local_fast_for: tuple[str, ...] = ("preguntas simples", "resumen corto", "consulta_general_corta")
    local_default_for: tuple[str, ...] = ("coding", "debugging", "patches", "large/refactor")
    cloud_fallback_for: tuple[str, ...] = ("contexto largo", "refactor complejo", "fallo repetido local")

    def to_dict(self) -> dict[str, object]:
        return {
            "privacy_mode": self.privacy_mode,
            "allow_cloud_fallback": self.allow_cloud_fallback,
            "ask_before_cloud": self.ask_before_cloud,
            "local_fast_for": list(self.local_fast_for),
            "local_default_for": list(self.local_default_for),
            "cloud_fallback_for": list(self.cloud_fallback_for),
        }
