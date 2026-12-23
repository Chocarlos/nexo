from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from uuid import uuid4

from nexo.redaction import redact_sensitive_text


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


@dataclass(frozen=True)
class AskOption:
    id: str
    label: str

    def to_dict(self) -> dict[str, str]:
        return {"id": self.id, "label": self.label}

    @classmethod
    def from_dict(cls, payload: dict[str, object]) -> AskOption:
        return cls(id=str(payload.get("id", "")), label=str(payload.get("label", "")))


@dataclass(frozen=True)
class AskUserRequest:
    """A structured question the agent must not guess the answer to.

    When raised, the mission transitions to ``awaiting_user_decision`` and the
    request is persisted in job artifacts so no context is lost across ticks.
    """

    question: str
    options: tuple[AskOption, ...] = ()
    default: str = ""
    blocking: bool = True
    risk_context: str = ""
    recommended_option: str = ""
    reason: str = ""
    request_id: str = field(default_factory=lambda: f"ask_{uuid4().hex[:10]}")
    created_at: str = field(default_factory=_now)

    def __post_init__(self) -> None:
        if not self.question.strip():
            raise ValueError("ask_user requiere una pregunta no vacia.")
        option_ids = {opt.id for opt in self.options}
        if self.default and self.options and self.default not in option_ids:
            raise ValueError(f"ask_user: default '{self.default}' no esta entre las opciones.")
        if self.recommended_option and self.options and self.recommended_option not in option_ids:
            raise ValueError(f"ask_user: recommended_option '{self.recommended_option}' no esta entre las opciones.")

    @classmethod
    def from_payload(cls, payload: dict[str, object]) -> AskUserRequest:
        raw_options = payload.get("options", []) or []
        options = tuple(AskOption.from_dict(item) for item in raw_options if isinstance(item, dict))
        return cls(
            question=str(payload.get("question", "")),
            options=options,
            default=str(payload.get("default", "")),
            blocking=bool(payload.get("blocking", True)),
            risk_context=str(payload.get("risk_context", "")),
            recommended_option=str(payload.get("recommended_option", "")),
            reason=str(payload.get("reason", "")),
            request_id=str(payload.get("request_id", "")) or f"ask_{uuid4().hex[:10]}",
            created_at=str(payload.get("created_at", "")) or _now(),
        )

    def to_dict(self) -> dict[str, object]:
        return {
            "request_id": self.request_id,
            "question": redact_sensitive_text(self.question, 1200),
            "options": [opt.to_dict() for opt in self.options],
            "default": self.default,
            "blocking": self.blocking,
            "risk_context": redact_sensitive_text(self.risk_context, 600),
            "recommended_option": self.recommended_option,
            "reason": redact_sensitive_text(self.reason, 600),
            "created_at": self.created_at,
            "status": "pending",
        }

    def resolve(self, choice: str) -> AskUserDecision:
        chosen = str(choice or "").strip()
        if not chosen and self.default:
            chosen = self.default
        valid_ids = {opt.id for opt in self.options}
        if self.options and chosen not in valid_ids:
            raise ValueError(f"Respuesta '{choice}' no es una opcion valida para {self.request_id}.")
        return AskUserDecision(
            request_id=self.request_id,
            question=self.question,
            chosen=chosen,
            was_default=bool(chosen == self.default and chosen),
            decided_at=_now(),
        )


@dataclass(frozen=True)
class AskUserDecision:
    request_id: str
    question: str
    chosen: str
    was_default: bool
    decided_at: str

    def to_dict(self) -> dict[str, object]:
        return {
            "request_id": self.request_id,
            "question": redact_sensitive_text(self.question, 1200),
            "chosen": self.chosen,
            "was_default": self.was_default,
            "decided_at": self.decided_at,
            "status": "answered",
        }


ARTIFACT_PENDING_KEY = "ask_user_pending"
ARTIFACT_HISTORY_KEY = "ask_user_history"


def store_pending(artifacts: dict[str, object], request: AskUserRequest) -> dict[str, object]:
    """Return artifacts updated with the pending question (immutable input)."""
    updated = dict(artifacts)
    updated[ARTIFACT_PENDING_KEY] = request.to_dict()
    return updated


def store_decision(
    artifacts: dict[str, object],
    decision: AskUserDecision,
) -> dict[str, object]:
    """Clear the pending question and append the decision to history."""
    updated = dict(artifacts)
    updated.pop(ARTIFACT_PENDING_KEY, None)
    history = list(updated.get(ARTIFACT_HISTORY_KEY, []) or [])
    history.append(decision.to_dict())
    updated[ARTIFACT_HISTORY_KEY] = history
    return updated


def pending_request(artifacts: dict[str, object]) -> AskUserRequest | None:
    raw = artifacts.get(ARTIFACT_PENDING_KEY) if isinstance(artifacts, dict) else None
    if not isinstance(raw, dict):
        return None
    try:
        return AskUserRequest.from_payload(raw)
    except ValueError:
        return None
