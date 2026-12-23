from __future__ import annotations

import re
from dataclasses import dataclass
from enum import Enum
from typing import Protocol

from nexo.contracts import ReasoningEffort
from nexo.models import ALLOWED_PROVIDERS

MAX_MODEL_TARGET_ID_LENGTH = 512
MAX_MODEL_NAME_LENGTH = 384
SUPPORTED_MODEL_TARGET_PROVIDERS = frozenset(ALLOWED_PROVIDERS - {"none"})
_MODEL_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:/+-]*$")
_SENSITIVE_MODEL_SEGMENT_RE = re.compile(
    r"(?:^|/)(?:home|users|tmp|var|etc|private|opt|root)(?:/|$)",
    re.IGNORECASE,
)
_SECRET_MODEL_TERM_RE = re.compile(
    r"(?:^|[/_.:+-])(?:bearer|token|api[_-]?key|authorization|password|secret|credential)(?:[/_.:+-]|$)",
    re.IGNORECASE,
)


class ModelTargetOrigin(str, Enum):
    CONFIGURED = "configured"
    DISCOVERED = "discovered"


class ModelTargetScope(str, Enum):
    LOCAL = "local"
    CLOUD = "cloud"


@dataclass(frozen=True)
class ModelTarget:
    target_id: str
    provider: str
    model: str
    display_name: str
    origin: ModelTargetOrigin
    scope: ModelTargetScope
    ready: bool
    blocker: str = ""
    capabilities: tuple[str, ...] = ()
    discovery_verified: bool = False

    def __post_init__(self) -> None:
        if self.target_id == "auto":
            if self.provider != "auto" or self.model != "auto":
                raise ValueError("El target auto usa provider/model auto.")
            return
        expected = model_target_id(self.provider, self.model)
        if self.target_id != expected:
            raise ValueError(f"target_id invalido: se esperaba {expected!r}.")
        if not self.display_name.strip():
            raise ValueError("ModelTarget requiere display_name.")

    def to_dict(self) -> dict[str, object]:
        return {
            "target_id": self.target_id,
            "provider": self.provider,
            "model": self.model,
            "display_name": self.display_name,
            "origin": self.origin.value,
            "scope": self.scope.value,
            "ready": self.ready,
            "blocker": self.blocker or None,
            "capabilities": list(self.capabilities),
            "discovery_verified": self.discovery_verified,
        }


AUTO_MODEL_TARGET = ModelTarget(
    target_id="auto",
    provider="auto",
    model="auto",
    display_name="Auto",
    origin=ModelTargetOrigin.CONFIGURED,
    scope=ModelTargetScope.LOCAL,
    ready=True,
    capabilities=("automatic_selection",),
)


@dataclass(frozen=True)
class ModelTargetBinding:
    target: ModelTarget
    profile_alias: str = ""


@dataclass(frozen=True)
class ConversationModelSettings:
    model_target_id: str = "auto"
    reasoning_effort: ReasoningEffort = ReasoningEffort.MEDIUM

    def to_dict(self) -> dict[str, str]:
        return {
            "model_target_id": self.model_target_id,
            "reasoning_effort": self.reasoning_effort.value,
        }


@dataclass(frozen=True)
class ConversationModelSettingsChange:
    settings: ConversationModelSettings
    applies_next_turn: bool
    reason: str


@dataclass(frozen=True)
class TurnModelSettingsSnapshot:
    conversation_id: str
    settings: ConversationModelSettings


@dataclass(frozen=True)
class ModelTargetPlan:
    primary: ModelTarget
    local_fallbacks: tuple[ModelTarget, ...]
    allow_runtime_switching: bool
    notice_required: bool = True
    # Root integration uses this alias plus ``primary.model`` as the explicit
    # model override. Keeping it in the plan avoids rediscovering endpoint state.
    primary_profile_alias: str = ""


class ModelTargetLookup(Protocol):
    def resolve_target(self, target_id: str) -> ModelTargetBinding: ...

    def local_fallbacks(self, *, exclude_target_id: str = "") -> tuple[ModelTarget, ...]: ...


class ConversationModelSettingsService:
    """Validation/domain seam for ConversationScope v2; it owns no store."""

    def __init__(self, targets: ModelTargetLookup) -> None:
        self._targets = targets

    def resolve(self, scope: object) -> ConversationModelSettings:
        self._require_scope_v2(scope)
        payload = getattr(scope, "model_settings", None)
        if isinstance(payload, ConversationModelSettings):
            settings = payload
        elif isinstance(payload, dict):
            settings = ConversationModelSettings(
                model_target_id=str(payload.get("model_target_id", "auto")),
                reasoning_effort=self.validate_effort(payload.get("reasoning_effort", "medium")),
            )
        else:
            settings = ConversationModelSettings(
                model_target_id=str(getattr(scope, "model_target_id", "auto") or "auto"),
                reasoning_effort=self.validate_effort(getattr(scope, "reasoning_effort", "medium")),
            )
        self.validate_target(settings.model_target_id)
        return settings

    def change(
        self,
        scope: object,
        *,
        model_target_id: str | None = None,
        reasoning_effort: ReasoningEffort | str | None = None,
        turn_in_progress: bool = False,
    ) -> ConversationModelSettingsChange:
        current = self.resolve(scope)
        target_id = current.model_target_id if model_target_id is None else self.validate_target(model_target_id)
        effort = current.reasoning_effort if reasoning_effort is None else self.validate_effort(reasoning_effort)
        applies_next = bool(turn_in_progress)
        return ConversationModelSettingsChange(
            settings=ConversationModelSettings(model_target_id=target_id, reasoning_effort=effort),
            applies_next_turn=applies_next,
            reason=(
                "Hay un turno en curso; el cambio aplica al siguiente turno."
                if applies_next
                else "El cambio queda disponible para el proximo turno."
            ),
        )

    def begin_turn(self, scope: object) -> TurnModelSettingsSnapshot:
        settings = self.resolve(scope)
        conversation_id = str(getattr(scope, "conversation_id", "")).strip()
        if not conversation_id:
            raise ValueError("ConversationScope v2 requiere conversation_id.")
        return TurnModelSettingsSnapshot(conversation_id=conversation_id, settings=settings)

    def plan(self, settings: ConversationModelSettings, *, allow_runtime_switching: bool) -> ModelTargetPlan:
        binding = self._targets.resolve_target(settings.model_target_id)
        primary = binding.target
        self._require_ready(primary)
        fallbacks = (
            self._targets.local_fallbacks(exclude_target_id=primary.target_id)
            if allow_runtime_switching and primary.target_id != "auto"
            else ()
        )
        return ModelTargetPlan(
            primary=primary,
            local_fallbacks=fallbacks,
            allow_runtime_switching=bool(allow_runtime_switching),
            primary_profile_alias=binding.profile_alias,
        )

    def validate_target(self, value: object) -> str:
        target_id = validate_model_target_id(value)
        target = self._targets.resolve_target(target_id).target
        self._require_ready(target)
        return target_id

    @staticmethod
    def _require_ready(target: ModelTarget) -> None:
        if target.ready:
            return
        blocker = target.blocker or "target no disponible"
        raise ValueError(f"ModelTarget {target.target_id!r} no esta listo: {blocker}.")

    @staticmethod
    def validate_effort(value: object) -> ReasoningEffort:
        if isinstance(value, ReasoningEffort):
            return value
        effort = ReasoningEffort.from_value(str(value or ""))
        if effort is None:
            allowed = ", ".join(item.value for item in ReasoningEffort)
            raise ValueError(f"ReasoningEffort invalido; usa uno de: {allowed}.")
        return effort

    @staticmethod
    def _require_scope_v2(scope: object) -> None:
        version = int(getattr(scope, "schema_version", 0) or 0)
        if version < 2:
            raise ValueError("ConversationModelSettingsService requiere ConversationScope schema v2.")


def model_target_id(provider: str, model: str) -> str:
    normalized_provider = str(provider or "").strip().lower()
    normalized_model = str(model or "").strip()
    if normalized_provider not in SUPPORTED_MODEL_TARGET_PROVIDERS:
        raise ValueError(f"provider de ModelTarget no soportado: {normalized_provider!r}.")
    if len(normalized_provider) > 64 or not normalized_provider[0].isalpha():
        raise ValueError("provider de ModelTarget invalido.")
    if any(char not in "abcdefghijklmnopqrstuvwxyz0123456789_.-" for char in normalized_provider):
        raise ValueError("provider de ModelTarget contiene caracteres invalidos.")
    if not normalized_model or len(normalized_model) > MAX_MODEL_NAME_LENGTH:
        raise ValueError("model de ModelTarget vacio o demasiado largo.")
    if (
        _MODEL_NAME_RE.fullmatch(normalized_model) is None
        or ":/" in normalized_model
        or ".." in normalized_model
        or "\\" in normalized_model
        or _SENSITIVE_MODEL_SEGMENT_RE.search(normalized_model) is not None
        or _SECRET_MODEL_TERM_RE.search(normalized_model) is not None
        or re.search(r"(?:^|/)[A-Za-z]:", normalized_model) is not None
    ):
        raise ValueError("model de ModelTarget contiene URI, ruta o metadatos inseguros.")
    target_id = f"{normalized_provider}:{normalized_model}"
    if len(target_id) > MAX_MODEL_TARGET_ID_LENGTH:
        raise ValueError("ModelTarget ID demasiado largo.")
    return target_id


def validate_model_target_id(value: object) -> str:
    """Canonical validator shared with ConversationScope persistence (Front 1)."""

    raw = str(value or "auto")
    if raw != raw.strip():
        raise ValueError("model_target_id contiene whitespace.")
    if raw == "auto":
        return raw
    if not raw or len(raw) > MAX_MODEL_TARGET_ID_LENGTH or ":" not in raw:
        raise ValueError("model_target_id invalido.")
    provider, model = raw.split(":", 1)
    canonical = model_target_id(provider, model)
    if any(char.isspace() or ord(char) < 32 or ord(char) == 127 for char in raw):
        raise ValueError("model_target_id contiene whitespace o controles.")
    return canonical
