from pathlib import Path

from nexo.commands.base import CommandContext, CommandPlugin, CommandResult
from nexo.commands.builtin import BuiltinCommandPlugin, LocalCommandHandler

__all__ = [
    "BuiltinCommandPlugin",
    "CommandContext",
    "CommandPlugin",
    "CommandResult",
    "LocalCommandHandler",
    "discover_command_plugins",
]


def discover_command_plugins(
    workspace_path: Path,
    *,
    explicit_specs: tuple[str, ...] = (),
    load_workspace_plugins: bool = False,
) -> tuple[list[CommandPlugin], tuple[str, ...]]:
    from nexo.commands.loader import discover_command_plugins as _discover_command_plugins

    return _discover_command_plugins(
        workspace_path,
        explicit_specs=explicit_specs,
        load_workspace_plugins=load_workspace_plugins,
    )
