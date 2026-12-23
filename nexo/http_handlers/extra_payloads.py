from __future__ import annotations

from nexo.extras import ExtraManager


def extra_catalog_payload(handler) -> dict[str, object]:
    workspace = handler._project_root()
    records = [record.to_dict(workspace=workspace) for record in ExtraManager(workspace).list_installed()]
    return {
        "schema": "nexo.extra_catalog",
        "version": "1.0",
        "workspace": str(workspace),
        "entries": records,
        "summary": {
            "total": len(records),
            "healthy": sum(1 for item in records if item.get("status") == "installed"),
        },
        "trust_boundary": {
            "discovery_executes_code": False,
            "installation_executes_code": False,
            "adapter_execution": "existing_allowlist_and_approval_required",
        },
    }
