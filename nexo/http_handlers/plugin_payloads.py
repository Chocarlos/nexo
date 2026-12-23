from __future__ import annotations

from nexo.plugin_catalog import discover_plugin_catalog


def plugin_catalog_payload(handler) -> dict[str, object]:
    settings = getattr(getattr(handler, "engine", None), "settings", None)
    explicit_specs = tuple(getattr(settings, "command_plugin_specs", ()) or ())
    workspace_enabled = getattr(settings, "command_workspace_plugins_enabled", None)
    return discover_plugin_catalog(
        handler._project_root(),
        explicit_specs=explicit_specs or None,
        workspace_plugins_enabled=workspace_enabled if isinstance(workspace_enabled, bool) else None,
    )
