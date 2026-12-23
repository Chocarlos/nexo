from __future__ import annotations

from pathlib import Path
from typing import Any

from nexo.data_paths import env_value, workspace_plugins_dir
from nexo.plugin_loader import _plugin_allowlist_from_env, _read_validated_plugin_source
from nexo.plugin_packages import PluginPackages

JsonDict = dict[str, Any]


def discover_plugin_catalog(
    workspace_path: Path,
    *,
    explicit_specs: tuple[str, ...] | None = None,
    workspace_plugins_enabled: bool | None = None,
) -> JsonDict:
    """Static plugin discovery for product/UI surfaces.

    This intentionally does not import plugin modules. It only parses literal
    MANIFEST data through the same validation path used by PluginLoader before
    it executes trusted plugin code.
    """
    workspace = Path(workspace_path).resolve()
    specs = explicit_specs if explicit_specs is not None else _split_env("COMMAND_PLUGINS")
    workspace_enabled = (
        bool(workspace_plugins_enabled)
        if workspace_plugins_enabled is not None
        else env_value("ENABLE_WORKSPACE_PLUGINS", "0") == "1"
    )
    allowlist = _plugin_allowlist_from_env()
    entries: list[JsonDict] = []

    plugin_dir = workspace_plugins_dir(workspace)
    if plugin_dir.exists() and plugin_dir.is_dir():
        for plugin_file in sorted(plugin_dir.glob("*.py")):
            if plugin_file.name == "__init__.py":
                continue
            entries.append(
                _inspect_entry(
                    plugin_file,
                    label=str(plugin_file),
                    allowed_root=plugin_dir,
                    workspace=workspace,
                    source="workspace",
                    load_enabled=workspace_enabled,
                    allowlist=allowlist,
                )
            )

    for spec in specs or ():
        path, class_name, error = _resolve_spec(workspace, spec)
        if error:
            entries.append(_invalid_entry(label=spec, source="configured", reason=error, load_enabled=True))
            continue
        entries.append(
            _inspect_entry(
                path,
                label=spec,
                allowed_root=workspace,
                workspace=workspace,
                source="configured",
                load_enabled=True,
                allowlist=allowlist,
                class_name=class_name,
            )
        )

    managed = PluginPackages(workspace)
    for item_id, record in managed.entries().items():
        entry = _inspect_entry(
            managed.target(item_id),
            label=item_id,
            allowed_root=managed.root,
            workspace=workspace,
            source="managed",
            load_enabled=record["enabled"],
            allowlist=allowlist,
        )
        entry["id"] = item_id
        if entry.get("digest_sha256") != record["sha256"]:
            entry.update(status="quarantined", reason="El codigo cambio; requiere nueva aprobacion", load_enabled=False)
        elif entry.get("status") in {"load_enabled", "discovered_disabled"}:
            entry.update(
                status="enabled" if record["enabled"] else "disabled",
                reason="Los cambios de activacion se aplican al reiniciar; Python con permisos del usuario",
            )
        entries.append(entry)

    return {
        "schema": "nexo.plugin_catalog",
        "version": "1.0",
        "workspace": str(workspace),
        "plugin_dir": str(plugin_dir),
        "workspace_plugins_enabled": workspace_enabled,
        "explicit_specs": list(specs or ()),
        "allowlist_active": bool(allowlist),
        "entries": entries,
        "summary": _summary(entries),
        "trust_boundary": {
            "execution_model": "python_in_process",
            "autoload": "workspace_plugins_opt_in",
            "discovery_executes_code": False,
            "allowlist_env": "NEXO_PLUGIN_ALLOWLIST",
        },
    }


def _inspect_entry(
    path: Path,
    *,
    label: str,
    allowed_root: Path,
    workspace: Path,
    source: str,
    load_enabled: bool,
    allowlist: frozenset[str],
    class_name: str | None = None,
) -> JsonDict:
    try:
        validated = _read_validated_plugin_source(
            path,
            label=label,
            allowed_root=allowed_root,
            class_name=class_name,
        )
    except Exception as exc:
        return _invalid_entry(label=label, source=source, reason=str(exc), load_enabled=load_enabled)

    manifest = validated.manifest
    status = "load_enabled" if load_enabled else "discovered_disabled"
    reason = ""
    if allowlist and validated.source_hash not in allowlist:
        status = "quarantined_by_allowlist"
        reason = "digest sha256 no esta en NEXO_PLUGIN_ALLOWLIST"
    return {
        "id": manifest.name,
        "name": manifest.name,
        "version": manifest.version,
        "description": manifest.description,
        "author": manifest.author,
        "commands": list(manifest.commands),
        "requires": list(manifest.requires),
        "api_version": manifest.api_version,
        "entry_point": validated.class_name or manifest.entry_point,
        "class_names": list(validated.class_names),
        "source": source,
        "path": _relative_or_absolute(validated.path, workspace),
        "digest_sha256": validated.source_hash,
        "status": status,
        "reason": reason,
        "load_enabled": load_enabled and status == "load_enabled",
    }


def _invalid_entry(*, label: str, source: str, reason: str, load_enabled: bool) -> JsonDict:
    return {
        "id": label,
        "name": "",
        "version": "",
        "description": "",
        "author": "",
        "commands": [],
        "requires": [],
        "api_version": "",
        "entry_point": "",
        "class_names": [],
        "source": source,
        "path": label,
        "digest_sha256": "",
        "status": "invalid",
        "reason": reason,
        "load_enabled": False,
    }


def _summary(entries: list[JsonDict]) -> JsonDict:
    by_status: dict[str, int] = {}
    for entry in entries:
        status = str(entry.get("status", "unknown") or "unknown")
        by_status[status] = by_status.get(status, 0) + 1
    return {
        "total": len(entries),
        "load_enabled": sum(1 for entry in entries if bool(entry.get("load_enabled", False))),
        "invalid": by_status.get("invalid", 0),
        "quarantined": by_status.get("quarantined_by_allowlist", 0) + by_status.get("quarantined", 0),
        "by_status": by_status,
    }


def _resolve_spec(workspace: Path, spec: str) -> tuple[Path, str | None, str]:
    raw_spec = str(spec or "").strip()
    module_ref, _, class_name = raw_spec.partition(":")
    raw = module_ref.strip()
    if not raw:
        return workspace, class_name or None, "spec vacio"
    candidate = Path(raw)
    if raw.endswith(".py") or candidate.suffix == ".py":
        path = candidate if candidate.is_absolute() else workspace / candidate
    else:
        parts = raw.split(".")
        if not all(part.isidentifier() for part in parts):
            return workspace, class_name or None, "spec de modulo invalido"
        path = workspace.joinpath(*parts).with_suffix(".py")
    return path, class_name or None, ""


def _split_env(suffix: str) -> tuple[str, ...]:
    raw = env_value(suffix, "") or ""
    return tuple(part.strip() for part in raw.split(",") if part.strip())


def _relative_or_absolute(path: Path, root: Path) -> str:
    try:
        return path.relative_to(root).as_posix()
    except ValueError:
        return str(path)
