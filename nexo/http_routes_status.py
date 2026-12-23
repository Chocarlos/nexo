from __future__ import annotations

import html
from urllib.parse import parse_qs

from nexo.dashboard import render_dashboard_html
from nexo.metrics import MetricsCollector

# Secciones de DashboardViewModel.to_dict() que pertenecen al feature advanced_reports.
_ADVANCED_DASHBOARD_KEYS = ("run_tree", "code_graph", "files_risk", "tests", "reports")


def dispatch_status_get(handler, parsed) -> bool:
    path = parsed.path
    if path == "/health":
        handler._json(200, handler._health_payload())
    elif path == "/capabilities":
        handler._json(200, handler._capabilities_payload())
    elif path == "/workspace":
        handler._json(200, handler._workspace_payload())
    elif path == "/diagnostics":
        handler._json(200, handler._diagnostics_payload())
    elif path == "/models":
        handler._json(200, handler._models_payload())
    elif path == "/models/status":
        handler._json(200, handler._models_status_payload())
    elif path == "/models/providers":
        handler._json(200, handler._models_providers_payload())
    elif path == "/models/selection":
        handler._json(200, handler._models_selection_payload())
    elif path == "/security/policy":
        handler._json(200, handler._security_policy_payload())
    elif path == "/license/status":
        handler._json(200, handler._license_status_payload())
    elif path == "/license/activation":
        handler._json(200, handler._license_activation_payload())
    elif path == "/plugins":
        handler._json(200, handler._plugin_catalog_payload())
    elif path == "/skills":
        handler._json(200, handler._skill_catalog_payload())
    elif path == "/extras":
        handler._json(200, handler._extra_catalog_payload())
    elif path == "/worktrees":
        handler._json(200, handler._worktrees_payload())
    elif path == "/repos/active":
        from nexo.active_repos import default_active_repo_registry

        handler._json(200, {"active_repos": default_active_repo_registry().active_repos()})
    elif path in {"/dream/status", "/dream-status"}:
        handler._json(200, handler._dream_status_payload())
    elif path in {"/web/audit", "/web-audit"}:
        handler._json(200, handler._web_audit_payload())
    elif path == "/status":
        handler._json(200, handler.runtime.get_status().to_dict())
    elif path == "/metrics":
        collector = MetricsCollector(data_dir=handler.runtime.job_store.jobs_dir.parent)
        metrics = collector.collect()
        handler._json(200, metrics.to_dict())
    elif path == "/dashboard/observability":
        from nexo.licensing import LicenseGate

        allowed, reason = LicenseGate().check_feature("advanced_reports")
        if not allowed:
            handler._json(403, {"error": "advanced_reports feature required", "reason": reason})
        else:
            handler._json(200, handler._observability_payload())
    elif path == "/dashboard/run-tree":
        from nexo.licensing import LicenseGate

        allowed, reason = LicenseGate().check_feature("advanced_reports")
        if not allowed:
            handler._json(403, {"error": "advanced_reports feature required", "reason": reason})
        else:
            handler._json(200, handler._run_tree_payload())
    elif path == "/dashboard/data":
        from nexo.licensing import LicenseGate

        # La Console Free consume este endpoint: siempre responde 200 con la vista basica.
        # Solo las secciones de reportes avanzados se retiran sin licencia (NEXO-2a4.22).
        allowed, reason = LicenseGate().check_feature("advanced_reports")
        data = handler._dashboard_view().to_dict()
        if not allowed:
            for key in _ADVANCED_DASHBOARD_KEYS:
                data.pop(key, None)
        data["advanced_reports"] = {"available": bool(allowed), "reason": "" if allowed else reason}
        handler._json(200, data)
    elif path == "/dashboard":
        from nexo.licensing import LicenseGate

        allowed, reason = LicenseGate().check_feature("advanced_reports")
        if not allowed:
            # En HTML retornamos 403 con mensaje simple para no romper el journey
            handler._html(403, f"<h1>Feature requerido: advanced_reports</h1><p>{html.escape(reason)}</p>")
        else:
            view = handler._dashboard_view()
            handler._html(200, render_dashboard_html(view))
    elif path == "/graph-status":
        handler._json(200, handler._graph_status_payload())
    elif path == "/graph/impact":
        paths = _query_list(parsed.query, "paths")
        if not paths:
            handler._json(400, {"error": "paths requerido"})
        else:
            handler._json(200, handler._graph_impact_payload(paths))
    elif path == "/graph/subgraph":
        root = _query_one(parsed.query, "root")
        if not root:
            handler._json(400, {"error": "root requerido"})
        else:
            handler._json(200, handler._graph_subgraph_payload(root, max_nodes=_query_int(parsed.query, "max_nodes")))
    else:
        return False
    return True


def _query_list(query: str, key: str) -> list[str]:
    params = parse_qs(query, keep_blank_values=False)
    raw = params.get(key, [])
    values: list[str] = []
    for item in raw:
        values.extend(part.strip() for part in str(item).split(",") if part.strip())
    return values


def _query_one(query: str, key: str) -> str:
    values = _query_list(query, key)
    return values[0] if values else ""


def _query_int(query: str, key: str) -> int | None:
    value = _query_one(query, key)
    if not value:
        return None
    try:
        return int(value)
    except ValueError:
        return None
