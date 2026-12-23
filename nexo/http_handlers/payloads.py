from __future__ import annotations

import logging
import time
from pathlib import Path

import nexo.http_handlers.dashboard_payloads as dashboard_payloads
import nexo.http_handlers.extra_payloads as extra_payloads
import nexo.http_handlers.git_payloads as git_payloads
import nexo.http_handlers.graph_payloads as graph_payloads
import nexo.http_handlers.license_payloads as license_payloads
import nexo.http_handlers.model_payloads as model_payloads
import nexo.http_handlers.plugin_payloads as plugin_payloads
import nexo.http_handlers.report_payloads as report_payloads
import nexo.http_handlers.skill_payloads as skill_payloads
import nexo.http_handlers.tool_payloads as tool_payloads
import nexo.http_handlers.workspace_payloads as workspace_payloads
from nexo.agent_profiles import default_agent_profile_registry
from nexo.conflict_resolution import CONFLICT_STATES, CONFLICT_STRATEGIES
from nexo.http_contracts import (
    HTTP_CONTRACT_NAME,
    HTTP_CONTRACT_VERSION,
    HTTP_STABLE_ENDPOINTS,
)
from nexo.http_handlers.engine_view import require_engine_attr
from nexo.http_handlers.types import HttpHandlerState
from nexo.models import cloud_capability_allowed
from nexo.network_policy import default_network_policy

LOGGER = logging.getLogger(__name__)
GRAPH_CONTRACT_NAME = graph_payloads.GRAPH_CONTRACT_NAME
GRAPH_CONTRACT_VERSION = graph_payloads.GRAPH_CONTRACT_VERSION


class HttpPayloadMixin(HttpHandlerState):
    def _project_root(self) -> Path:
        if self.workspace_root is not None:
            return Path(self.workspace_root)
        runtime_root = getattr(self.runtime, "project_root", None)
        if runtime_root is not None:
            return Path(runtime_root)
        return Path.cwd()

    def _model_registry(self):
        # NX-15: fail-closed si el engine no declara model_registry (contrato
        # EngineView roto); fallback al del handler solo cuando engine es None o
        # su registry es None (estado legitimo, no attr ausente).
        registry = require_engine_attr(self.engine, "model_registry")
        return registry if registry is not None else self.model_registry

    def _tool_registry(self):
        registry = require_engine_attr(self.engine, "tool_registry")
        return registry if registry is not None else self.tool_registry

    def _model_caller(self):
        return require_engine_attr(self.engine, "model_caller")

    def _model_config_manager(self):
        return require_engine_attr(self.engine, "model_config_manager")

    def _active_risk_policy(self):
        patcher = require_engine_attr(self.engine, "patcher")
        policy = getattr(patcher, "risk_policy", None)
        if policy is not None:
            return policy
        patcher = getattr(getattr(self.runtime, "action_executor", None), "patcher", None)
        return getattr(patcher, "risk_policy", None)

    def _code_graph(self):
        graph = require_engine_attr(self.engine, "code_graph")
        if graph is not None:
            return graph
        patcher = getattr(getattr(self.runtime, "action_executor", None), "patcher", None)
        return getattr(patcher, "code_graph", None)

    def _health_payload(self) -> dict:
        return {
            "status": "ok",
            "runtime_ready": self.runtime is not None,
            "workspace_open": self.workspace_root is not None or self.runtime is not None,
            "version": HTTP_CONTRACT_VERSION,
            "contract": {"name": HTTP_CONTRACT_NAME, "version": HTTP_CONTRACT_VERSION},
            "timestamp": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        }

    def _capabilities_payload(self) -> dict:
        from nexo.integrations_contract import editor_mcp_contract, mcp_contract
        from nexo.lsp import LspManager
        from nexo.risk_policy import KNOWN_RISK_PROFILES
        from nexo.validation_levels import ValidationLevel

        registry = self._model_registry()
        tools = self._tool_registry()
        risk_policy = self._active_risk_policy()
        lsp = LspManager(self._project_root()).get_lsp_capabilities()
        try:
            from nexo.test_runner import TestFrameworkDetector

            framework = TestFrameworkDetector().detect(self._project_root()).framework.value
        except Exception:
            framework = "unknown"
        return {
            "contract": {
                "name": HTTP_CONTRACT_NAME,
                "version": HTTP_CONTRACT_VERSION,
                "stable_endpoints": [dict(item) for item in HTTP_STABLE_ENDPOINTS],
            },
            "tools": [spec.contract() for spec in tools.public_specs()] if tools else [],
            "agent_profiles": [profile.to_dict() for profile in default_agent_profile_registry().list_profiles()],
            "risk_profiles": list(KNOWN_RISK_PROFILES),
            "active_risk_profile": getattr(risk_policy, "risk_profile", "") or "default",
            "validation_levels": [level.label for level in ValidationLevel],
            "test_framework": framework,
            "lsp": lsp.to_dict(),
            "models": self._models_static_public_payload(registry) if registry else {"available": False},
            "mcp": mcp_contract(),
            "editor_mcp": editor_mcp_contract(),
            "model_providers": sorted(
                {
                    "ollama",
                    "llamacpp",
                    "openai_compatible",
                    "openai_compatible_local",
                    "lmstudio",
                    "jan",
                    "openai_compatible_cloud",
                }
            ),
            "cloud_fallback_allowed": bool(
                registry
                and cloud_capability_allowed(
                    privacy_mode=self.model_routing_policy.privacy_mode,
                    allow_cloud_fallback=self.model_routing_policy.allow_cloud_fallback,
                )
                and registry.cloud_fallback.runtime_ready()
            )
            if registry
            else False,
            "model_routing_policy": self.model_routing_policy.to_dict(),
            "network_policy": default_network_policy().to_dict(),
            "license": self._license_status_payload(),
            "web_tools": self._web_tools_status(),
            "security_policy": self._security_policy_payload(),
            "conflict_resolution": {
                "available": True,
                "default_strategy": "plan_without_write",
                "strategies": sorted(CONFLICT_STRATEGIES),
                "states": sorted(CONFLICT_STATES),
            },
            "endpoints": [
                "/health",
                "/capabilities",
                "/workspace",
                "/workspace/open",
                "/diagnostics",
                "/models",
                "/models/status",
                "/models/providers",
                "/models/selection",
                "/models/switch",
                "/models/benchmark",
                "/models/provider/<alias>/test",
                "/security/policy",
                "/security/policy/check",
                "/license/status",
                "/license/activation",
                "/license/import",
                "/license/clear",
                "/console",
                "/dashboard",
                "/dashboard/data",
                "/dashboard/observability",
                "/dashboard/run-tree",
                "/plugins",
                "/worktrees",
                "/dream/status",
                "/tools/<tool>/run",
                "/web/audit",
                "/missions",
                "/missions/<id>/timeline",
                "/missions/<id>/report",
                "/missions/<id>/conflicts",
                "/conflicts",
                "/conflicts/<id>",
                "/conflicts/<id>/resolve",
            ],
        }

    def _workspace_payload(self) -> dict:
        return workspace_payloads.workspace_payload(self)

    def _diagnostics_payload(self) -> dict:
        from nexo.diagnostics import DiagnosticsService

        try:
            from nexo.patch_record import PatchRecordStore

            store = PatchRecordStore.for_data_dir(self.runtime.job_store.jobs_dir.parent)
        except Exception:
            store = None
        service = DiagnosticsService(
            project_root=self._project_root(),
            patch_record_store=store,
            runtime=self.runtime,
        )
        return service.build().to_dict()

    def _models_payload(self) -> dict:
        return model_payloads.models_payload(self)

    def _models_static_public_payload(self, registry) -> dict:
        policy = getattr(self, "model_routing_policy", None)
        return model_payloads.models_static_public_payload(
            registry,
            privacy_mode=getattr(policy, "privacy_mode", "local_first"),
            allow_cloud_fallback=bool(getattr(policy, "allow_cloud_fallback", False)),
        )

    def _models_status_payload(self) -> dict:
        return model_payloads.models_status_payload(self)

    def _models_providers_payload(self) -> dict:
        return model_payloads.models_providers_payload(self)

    def _models_selection_payload(self, *, registry=None) -> dict:
        return model_payloads.models_selection_payload(self, registry=registry)

    def _security_policy_payload(self) -> dict:
        return tool_payloads.security_policy_payload(self)

    def _license_status_payload(self) -> dict[str, object]:
        return license_payloads.license_status_payload()

    def _license_activation_payload(self) -> dict[str, object]:
        return license_payloads.license_activation_payload()

    def _import_license_payload(self, body: dict[str, object]) -> dict[str, object]:
        return license_payloads.import_license_payload(body)

    def _clear_license_payload(self, body: dict[str, object]) -> dict[str, object]:
        return license_payloads.clear_license_payload(body)

    def _plugin_catalog_payload(self) -> dict[str, object]:
        return plugin_payloads.plugin_catalog_payload(self)

    def _skill_catalog_payload(self) -> dict[str, object]:
        return skill_payloads.skill_catalog_payload(self)

    def _extra_catalog_payload(self) -> dict[str, object]:
        return extra_payloads.extra_catalog_payload(self)

    def _worktrees_payload(self) -> dict[str, object]:
        return git_payloads.worktrees_payload(self)

    def _check_security_policy(self, body: dict) -> dict:
        return tool_payloads.check_security_policy(self, body)

    def _web_runner(self):
        return tool_payloads.web_runner(self)

    def _web_tools_status(self) -> dict:
        return tool_payloads.web_tools_status(self)

    def _web_audit_payload(self) -> dict:
        return tool_payloads.web_audit_payload(self)

    def _dream_status_payload(self) -> dict:
        return report_payloads.dream_status_payload(self)

    def _mission_timeline(self, job) -> dict:
        return report_payloads.mission_timeline(self, job)

    def _serve_mission_report(self, job, query: str) -> None:
        report_payloads.serve_mission_report(self, job, query)

    def _active_runtime_work(self) -> dict[str, object]:
        return workspace_payloads.active_runtime_work(self, LOGGER)

    def _open_workspace(self, body: dict) -> dict:
        return workspace_payloads.open_workspace(self, body, LOGGER)

    def _reload_engine_for(self, candidate: Path) -> bool:
        return workspace_payloads.reload_engine_for(self, candidate)

    def _switch_model(self, body: dict) -> dict:
        return model_payloads.switch_model(self, body)

    def _update_models_selection(self, body: dict) -> dict:
        return model_payloads.update_models_selection(self, body)

    def _benchmark_models(self) -> dict:
        return model_payloads.benchmark_models(self)

    def _test_model_provider(self, alias: str) -> dict:
        return model_payloads.test_model_provider(self, alias)

    def _run_tool(self, tool_name: str, body: dict) -> dict:
        return tool_payloads.run_tool(self, tool_name, body)

    def _dashboard_view(self):
        return dashboard_payloads.dashboard_view(self)

    def _observability_payload(self) -> dict:
        return dashboard_payloads.observability_payload(self)

    def _run_tree_payload(self) -> dict:
        return dashboard_payloads.run_tree_payload(self)

    def _graph_status_payload(self) -> dict:
        return graph_payloads.graph_status_payload(self._code_graph())

    def _graph_impact_payload(self, paths: list[str]) -> dict:
        return graph_payloads.graph_impact_payload(self._code_graph(), paths)

    def _graph_subgraph_payload(self, root: str, *, max_nodes: int | None = None) -> dict:
        return graph_payloads.graph_subgraph_payload(self._code_graph(), root, max_nodes=max_nodes)


def _safe_provider_health_payload(item: dict[str, object]) -> dict[str, object]:
    return model_payloads.safe_provider_health_payload(item)
