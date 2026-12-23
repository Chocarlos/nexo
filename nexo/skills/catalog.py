from __future__ import annotations

from pathlib import Path
from typing import Any

from nexo.skills.loader import discover_skills


def discover_skill_catalog(workspace_path: Path) -> dict[str, Any]:
    workspace = Path(workspace_path).resolve()
    result = discover_skills(workspace)
    entries = [record.to_dict(workspace=workspace) for record in result.records]
    entries.extend(
        {
            "id": error,
            "name": "",
            "version": "",
            "description": "",
            "source": "unknown",
            "path": "",
            "digest_sha256": "",
            "status": "invalid",
            "reason": error,
            "instructions_loaded": False,
        }
        for error in result.errors
    )
    by_status: dict[str, int] = {}
    for entry in entries:
        status = str(entry.get("status", "unknown"))
        by_status[status] = by_status.get(status, 0) + 1
    return {
        "schema": "nexo.skill_catalog",
        "version": "1.0",
        "workspace": str(workspace),
        "entries": entries,
        "summary": {
            "total": len(entries),
            "available": sum(1 for entry in entries if entry.get("status") == "available"),
            "invalid": by_status.get("invalid", 0),
            "by_status": by_status,
        },
        "trust_boundary": {
            "discovery_executes_code": False,
            "default_execution": "declarative_tools_only",
            "external_code": "adapter_allowlist_and_approval_required",
        },
    }
