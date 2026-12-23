from __future__ import annotations

from nexo.skills import discover_skill_catalog


def skill_catalog_payload(handler) -> dict[str, object]:
    return discover_skill_catalog(handler._project_root())
