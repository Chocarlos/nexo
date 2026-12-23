"""Explicit manual skill activation; this command is a host control surface."""

from __future__ import annotations

from nexo.commands.base import CommandContext, CommandResult
from nexo.execution_capabilities import current_capabilities
from nexo.redaction import redact_sensitive_text
from nexo.skills.execution import activate_skill, enforcement_mode


def handle_skill_command(user_input: str, context: CommandContext) -> CommandResult:
    registry = context.tool_registry
    if registry is None or not hasattr(registry, "active_skill_id"):
        return CommandResult(handled=True, user_message="El runtime de Skills no esta disponible.")
    parts = user_input.split()
    if len(parts) == 1:
        return CommandResult(
            handled=True,
            user_message=f"Skill manual: {registry.active_skill_id or 'ninguna'}. Gobierno: {enforcement_mode()}. Uso: /skill <id|off>",
        )
    if len(parts) != 2:
        return CommandResult(handled=True, user_message="Uso: /skill <id|off>")
    try:
        message = activate_skill(registry, parts[1], mode=current_capabilities().mode or "ANY")
    except (KeyError, OSError, ValueError) as exc:
        return CommandResult(
            handled=True, user_message="No pude activar la Skill: " + redact_sensitive_text(str(exc), 400)
        )
    return CommandResult(handled=True, user_message=message, memory_note=message)
