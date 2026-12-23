"""Product-level turn outcomes shared by the runtime and Desktop bridge."""

from __future__ import annotations

from dataclasses import dataclass

OUTCOMES = {"ok", "partial", "needs_input", "provider_unavailable", "validation_blocked", "unsafe"}
RECOVERY_ACTIONS = {
    "retry",
    "use_more_capable_model",
    "configure_provider",
    "provide_input",
    "view_diagnostic",
}


@dataclass(frozen=True)
class TurnOutcomeState:
    outcome: str = "ok"
    recovery_actions: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if self.outcome not in OUTCOMES:
            raise ValueError(f"Outcome de turno invalido: {self.outcome}")
        normalized = tuple(dict.fromkeys(self.recovery_actions))
        if any(action not in RECOVERY_ACTIONS for action in normalized):
            raise ValueError("Accion de recuperacion invalida")
        object.__setattr__(self, "recovery_actions", normalized)

    @classmethod
    def ok(cls) -> TurnOutcomeState:
        return cls()

    @classmethod
    def needs_input(cls) -> TurnOutcomeState:
        return cls("needs_input", ("provide_input",))

    @classmethod
    def provider_unavailable(cls) -> TurnOutcomeState:
        return cls("provider_unavailable", ("retry", "configure_provider"))

    @classmethod
    def unsafe(cls) -> TurnOutcomeState:
        return cls("unsafe", ("view_diagnostic",))


def outcome_from_validation(
    *,
    status: str,
    classification: str,
    task_status: str,
    awaiting_input: bool,
    auto_model: bool,
) -> TurnOutcomeState:
    if awaiting_input:
        return TurnOutcomeState.needs_input()
    if classification == "unsafe":
        return TurnOutcomeState.unsafe()
    if classification in {"unverified_claim", "profile_missing"} or status.upper() in {"FAIL", "FAILED"}:
        actions = ("retry", "view_diagnostic")
        if auto_model:
            actions = (*actions, "use_more_capable_model")
        return TurnOutcomeState("validation_blocked", actions)
    if status.upper() != "PASS" or task_status in {"review_warning", "partially_completed", "blocked", "failed"}:
        actions = ("retry",)
        if auto_model:
            actions = (*actions, "use_more_capable_model")
        return TurnOutcomeState("partial", actions)
    return TurnOutcomeState.ok()
