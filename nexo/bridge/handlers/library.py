"""Biblioteca: skills, extras, plugins y MCP del proyecto (feature ``library_view``).

``library.get`` responde ``library.snapshot`` reutilizando los catalogos reales que ya sirve la
API local (``discover_skill_catalog``, ``ExtraManager``/``EXTRA_CATALOG``,
``discover_plugin_catalog``) y el estado MCP sin arrancar ningun servidor: las herramientas que
``McpAdapter`` publicaria con ``--enable`` y las aprobaciones MCP pendientes del proyecto (solo
lectura, sin purgar). ``library.skill.set`` es la unica mutacion: la misma activacion por
proyecto que ``/skills enable|disable`` (``SkillStateStore``), que el selector respeta en el
siguiente turno. Nada de esto ejecuta codigo de plugins ni de extras.
"""

from __future__ import annotations

import re
import sys
from collections.abc import Mapping
from pathlib import Path
from typing import Any

import nexo.bridge.events as events
import nexo.bridge.protocol as protocol
from nexo.bridge.handlers import RequestContext, RequestHandler
from nexo.redaction import redact_sensitive_text

MAX_ROWS = 60
_SKILL_ID = re.compile(r"[a-z0-9._-]{1,80}")
_SHA256 = re.compile(r"[0-9a-fA-F]{64}")


def _text(value: object, limit: int = 300) -> str:
    return redact_sensitive_text(str(value or ""), limit)


def _digest(value: object) -> str | None:
    """Un SHA-256 no es un secreto: se entrega tal cual para poder verificarlo.

    `redact_sensitive_text` lo toma por un token de 64 caracteres y mostraba `[REDACTED_TOKEN]` en la Biblioteca.
    Cualquier valor que no sea exactamente un SHA-256 hexadecimal se descarta.
    """
    text = str(value or "")
    return text.lower() if _SHA256.fullmatch(text) else None


def _texts(values: object, limit: int = 20, size: int = 120) -> list[str]:
    return [_text(item, size) for item in values][:limit] if isinstance(values, (list, tuple)) else []


def _skills(root: Path) -> dict[str, Any]:
    from nexo.skills import SkillStateStore, discover_skill_catalog

    catalog = discover_skill_catalog(root)
    state = SkillStateStore(root)
    entries = []
    for entry in catalog.get("entries", [])[:MAX_ROWS]:
        skill_id = str(entry.get("id", ""))
        source = str(entry.get("source", "") or "builtin")
        entries.append(
            {
                "id": _text(skill_id, 80),
                "name": _text(entry.get("name"), 160),
                "version": _text(entry.get("version"), 40),
                "description": _text(entry.get("description"), 400),
                "source": _text(source, 40),
                "status": _text(entry.get("status"), 40),
                "reason": _text(entry.get("reason"), 300) or None,
                "enabled": bool(_SKILL_ID.fullmatch(skill_id)) and state.enabled(skill_id, source=source),
                "digest_sha256": _digest(entry.get("digest_sha256")),
                "tools": _texts(entry.get("tools")),
                "trust_level": _text(entry.get("trust_level"), 40),
                "allowed_modes": _texts(entry.get("allowed_modes"), 10, 20),
            }
        )
    return {"entries": entries, "invalid": int((catalog.get("summary") or {}).get("invalid", 0) or 0)}


def _extras(root: Path) -> dict[str, Any]:
    from nexo.extras import ExtraManager
    from nexo.extras.catalog import EXTRA_CATALOG, catalog_entry

    installed = [record.to_dict(workspace=root) for record in ExtraManager(root).list_installed()][:MAX_ROWS]
    installed_ids = {str(item.get("id", "")) for item in installed}
    return {
        "installed": [
            {
                "id": _text(item.get("id"), 80),
                "name": _text(getattr(catalog_entry(str(item.get("id", ""))), "name", "") or item.get("id"), 160),
                "version": _text(item.get("version"), 40),
                "status": _text(item.get("status"), 40),
                "path": _text(item.get("path"), 600),
                "tree_sha256": _text(item.get("tree_sha256"), 64) or None,
            }
            for item in installed
        ],
        "catalog": [
            {
                "id": entry.extra_id,
                "name": _text(entry.name, 160),
                "description": _text(entry.description, 400),
                "size": _text(entry.approximate_size, 40),
                "platforms": list(entry.platforms),
                "integrity": _text(entry.integrity, 200),
                "installation": _text(entry.installation, 200),
                "installed": entry.extra_id in installed_ids,
            }
            for entry in EXTRA_CATALOG
        ],
    }


def _plugins(root: Path, engine: Any) -> dict[str, Any]:
    from nexo.plugin_catalog import discover_plugin_catalog

    settings = getattr(engine, "settings", None)
    specs = tuple(getattr(settings, "command_plugin_specs", ()) or ())
    workspace_enabled = getattr(settings, "command_workspace_plugins_enabled", None)
    catalog = discover_plugin_catalog(
        root,
        explicit_specs=specs or None,
        workspace_plugins_enabled=workspace_enabled if isinstance(workspace_enabled, bool) else None,
    )
    return {
        "entries": [
            {
                "id": _text(entry.get("id"), 120),
                "name": _text(entry.get("name"), 160),
                "version": _text(entry.get("version"), 40),
                "description": _text(entry.get("description"), 400),
                "status": _text(entry.get("status"), 60),
                "reason": _text(entry.get("reason"), 300) or None,
                "digest_sha256": _digest(entry.get("digest_sha256")),
                "commands": _texts(entry.get("commands")),
                "source": _text(entry.get("source"), 40),
                "path": _text(entry.get("path"), 600),
            }
            for entry in catalog.get("entries", [])[:MAX_ROWS]
        ],
        "allowlist_active": bool(catalog.get("allowlist_active")),
        "workspace_plugins_enabled": bool(catalog.get("workspace_plugins_enabled")),
    }


def _mcp(root: Path, engine: Any) -> dict[str, Any]:
    from nexo.mcp_adapter import McpAdapter
    from nexo.mcp_approval_broker import McpApprovalBroker
    from nexo.mcp_runtime import McpRuntimeRegistry
    from nexo.mcp_server import MCP_PROTOCOL_VERSION, mcp_approvals_dir_for_engine

    risk_policy = getattr(getattr(engine, "safety_monitor", None), "risk_policy", None)
    adapter = McpAdapter(tool_registry=engine.tool_registry, risk_policy=risk_policy, enabled=True)
    tools = [
        {
            "name": _text(tool.name, 80),
            "description": _text(tool.description, 300),
            "risk_class": _text(tool.risk_class, 60),
            "requires_approval": bool(tool.requires_approval),
        }
        for tool in adapter.list_tools()[:MAX_ROWS]
    ]
    approvals_dir = mcp_approvals_dir_for_engine(engine)
    try:
        pending = McpApprovalBroker(approvals_dir=approvals_dir).pending_snapshot() if approvals_dir else ()
        pending_error = None
    except ValueError as exc:  # aprobacion ilegible: se informa, no se oculta
        pending, pending_error = (), _text(exc, 200)
    client = getattr(engine.tool_registry, "mcp_runtime", None)
    return {
        **({"outgoing": client.connection_snapshot()} if isinstance(client, McpRuntimeRegistry) else {}),
        "protocol_version": MCP_PROTOCOL_VERSION,
        "tools": tools,
        "pending_approvals": [
            {
                "approval_id": _text(item.get("approval_id"), 80),
                "tool": _text(item.get("tool"), 80),
                "risk_class": _text(item.get("risk_class"), 60),
            }
            for item in tuple(pending)[:MAX_ROWS]
        ],
        "pending_error": pending_error,
        "command": f'"{sys.executable}" -m nexo.mcp_server --workspace "{root}" --enable',
    }


def build_library_snapshot(context: RequestContext) -> dict[str, Any]:
    engine = context.session().engine
    root = Path(engine.project_context.profile.root_path).resolve()
    return {
        "project_root": _text(root, 600),
        "skills": _skills(root),
        "extras": _extras(root),
        "plugins": _plugins(root, engine),
        "mcp": _mcp(root, engine),
        "hooks": _hooks(engine),
    }


def _hooks(engine: Any) -> dict[str, Any]:
    from nexo.hooks import HookGovernanceError, HookRegistry

    registry = HookRegistry(engine.project_context)
    try:
        rows = registry.governance_rows() if registry.has_registry() else []
    except (HookGovernanceError, OSError) as exc:
        return {"entries": [], "truncated": False, "error": _text(exc, 300)}
    entries = []
    for row in rows[:MAX_ROWS]:
        authorization = row["authorization"]
        last = row["last_result"]
        assert isinstance(authorization, dict) and isinstance(last, dict)
        entries.append(
            {
                "id": _text(row["id"], 64),
                "origin": _text(row["origin"], 60),
                "phase": _text(row["phase"], 40),
                "status": _text(row["status"], 40),
                "digest_sha256": _digest(row["digest_sha256"]),
                "authorization": _text(authorization["policy"], 40),
                "approved": authorization["approved"] is True,
                "on_failure": _text(row["on_failure"], 12),
                "last_status": _text(last["status"], 40),
                "last_reason": _text(last["reason"], 160),
                "last_output": _text(last["output"], 300),
                "last_run_at": _text(last["updated_at"], 40),
            }
        )
    return {"entries": entries, "truncated": len(rows) > MAX_ROWS, "error": None}


def handle(context: RequestContext, request: Mapping[str, Any]) -> None:
    def run() -> None:
        try:
            allowed = {"type", "id", "conversation_id"}
            if context.request_type == "library.skill.set":
                allowed |= {"skill_id", "enabled"}
                skill_id = request.get("skill_id")
                if not isinstance(skill_id, str) or not _SKILL_ID.fullmatch(skill_id):
                    raise ValueError("skill_id invalido")
                if type(request.get("enabled")) is not bool:
                    raise ValueError("enabled debe ser booleano")
            if set(request) - allowed:
                raise ValueError("Campos de biblioteca no admitidos")
            if context.request_type == "library.skill.set":
                from nexo.data_paths import workspace_data_dir
                from nexo.skills import SkillStateStore, discover_skill_catalog
                from nexo.workspace_locks import WorkspaceLockManager

                root = Path(context.session().engine.project_context.profile.root_path).resolve()
                with WorkspaceLockManager.for_data_dir(workspace_data_dir(root)).mutation_guard():
                    known = {str(entry.get("id", "")) for entry in discover_skill_catalog(root).get("entries", [])}
                    if request["skill_id"] not in known:
                        raise ValueError("La Skill no existe en este proyecto")
                    SkillStateStore(root).set_enabled(request["skill_id"], request["enabled"])
            context.emit(
                {
                    "type": "library.snapshot",
                    "id": context.request_id,
                    "conversation_id": context.conversation_id,
                    "library": build_library_snapshot(context),
                }
            )
        except Exception as exc:  # noqa: BLE001 - frontera de transporte, correlada y redactada
            context.emit(
                events.error(
                    f"{context.request_type}: {type(exc).__name__}: {exc}",
                    conversation_id=context.conversation_id,
                    request_id=context.request_id,
                )
            )

    context.defer(run)


def handlers() -> dict[str, RequestHandler]:
    return dict.fromkeys(protocol.LIBRARY_VIEW_REQUEST_TYPES, handle)


def features(registry: Mapping[str, RequestHandler]) -> dict[str, int]:
    return {"library_view": 1} if all(registry.get(name) is handle for name in handlers()) else {}
