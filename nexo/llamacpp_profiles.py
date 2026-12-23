from __future__ import annotations

from dataclasses import dataclass, field

AUTO_LOW = "auto_low"
AUTO_MAX = "auto_max"


@dataclass(frozen=True)
class LlamaCppPerformanceProfile:
    name: str
    max_context_tokens: int
    reserved_reasoning_tokens: int
    max_output_tokens: int
    advanced: dict[str, object] = field(default_factory=dict)

    def to_dict(self) -> dict[str, object]:
        return {
            "name": self.name,
            "max_context_tokens": self.max_context_tokens,
            "reserved_reasoning_tokens": self.reserved_reasoning_tokens,
            "max_output_tokens": self.max_output_tokens,
            "advanced": dict(self.advanced),
        }


LLAMACPP_PROFILE_DEFINITIONS: dict[str, LlamaCppPerformanceProfile] = {
    "low_resource": LlamaCppPerformanceProfile(
        name="low_resource",
        max_context_tokens=4096,
        reserved_reasoning_tokens=1200,
        max_output_tokens=1200,
        advanced={
            "batch_size": 128,
            "gpu_layers": AUTO_LOW,
            "threads": "auto",
        },
    ),
    "balanced": LlamaCppPerformanceProfile(
        name="balanced",
        max_context_tokens=8192,
        reserved_reasoning_tokens=3000,
        max_output_tokens=3000,
        advanced={
            "batch_size": 256,
            "gpu_layers": "auto",
            "threads": "auto",
        },
    ),
    "performance": LlamaCppPerformanceProfile(
        name="performance",
        max_context_tokens=16384,
        reserved_reasoning_tokens=5000,
        max_output_tokens=4000,
        advanced={
            "batch_size": 512,
            "gpu_layers": AUTO_MAX,
            "threads": "auto",
        },
    ),
    "custom": LlamaCppPerformanceProfile(
        name="custom",
        max_context_tokens=8192,
        reserved_reasoning_tokens=3000,
        max_output_tokens=3000,
        advanced={},
    ),
}


FRIENDLY_LLAMACPP_PROFILES: dict[str, str] = {
    "bajo consumo": "low_resource",
    "low_resource": "low_resource",
    "balanceado": "balanced",
    "balanced": "balanced",
    "maximo rendimiento": "performance",
    "máximo rendimiento": "performance",
    "performance": "performance",
    "personalizado": "custom",
    "custom": "custom",
}


def normalize_llamacpp_profile_name(value: object) -> str:
    raw = str(value or "balanced").strip().lower()
    return FRIENDLY_LLAMACPP_PROFILES.get(raw, raw if raw in LLAMACPP_PROFILE_DEFINITIONS else "balanced")


def profile_for_llamacpp(value: object) -> LlamaCppPerformanceProfile:
    return LLAMACPP_PROFILE_DEFINITIONS[normalize_llamacpp_profile_name(value)]


def apply_llamacpp_profile(
    *,
    performance_profile: object,
    max_context_tokens: int,
    reserved_reasoning_tokens: int,
    max_output_tokens: int,
    advanced: dict[str, object] | None,
) -> tuple[int, int, int, dict[str, object]]:
    profile = profile_for_llamacpp(performance_profile)
    merged_advanced = dict(profile.advanced)
    if advanced:
        merged_advanced.update(advanced)
    return (
        max_context_tokens or profile.max_context_tokens,
        reserved_reasoning_tokens or profile.reserved_reasoning_tokens,
        max_output_tokens or profile.max_output_tokens,
        merged_advanced,
    )
