from __future__ import annotations

from pathlib import Path

from nexo.commands.base import CommandPlugin
from nexo.plugin_loader import PluginLoader


def discover_command_plugins(
    workspace_path: Path,
    *,
    explicit_specs: tuple[str, ...] = (),
    load_workspace_plugins: bool = False,
) -> tuple[list[CommandPlugin], tuple[str, ...]]:
    result = PluginLoader(
        workspace_path,
        explicit_specs=explicit_specs,
        load_workspace_plugins=load_workspace_plugins,
    ).load()
    return result.plugins, result.errors
