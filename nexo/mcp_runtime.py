"""Production lifecycle and host-only controls for outgoing MCP tools."""

from __future__ import annotations

import hashlib
import json
import os
import weakref
from collections.abc import Mapping
from dataclasses import asdict, dataclass
from pathlib import Path
from threading import RLock

from nexo.action_contracts import normalize_action_kind
from nexo.approval_grants import reject_reserved_approval_fields
from nexo.execution_capabilities import capability_scope, current_capabilities
from nexo.execution_isolation import ExecutionIsolation
from nexo.mcp_approval_broker import McpApprovalBroker
from nexo.mcp_client import (
    McpClient,
    McpClientError,
    McpClientManager,
    McpToolDescriptor,
    descriptor_set_digest,
    load_mcp_server_configs,
)
from nexo.mcp_descriptor_pins import McpDescriptorPins, McpDescriptorReviewRequired
from nexo.mcp_external_registry import McpExternalRegistryError, McpExternalToolRegistry, _call_evidence
from nexo.redaction import redact_sensitive_text
from nexo.risk_policy import ProjectRiskPolicy
from nexo.skills.execution import canonical_tool, execute_skill_tool, skill_filtered_specs
from nexo.skills.execution_context import SkillExecutionScope, current_skill_scopes, skill_scopes
from nexo.tools import ToolResult, ToolSpec

_TRANSPORT_KEYS = frozenset({"_source", "_job_id", "_mission_id", "_workspace_lock_result", "_workspace_lock_required"})


@dataclass(frozen=True)
class _PendingCall:
    name: str
    arguments_json: str
    origin_mode: str
    read_only: bool
    skills: tuple[SkillExecutionScope, ...]
    evidence: tuple[str, str]
    client: McpClient


@dataclass(frozen=True)
class _PendingDescriptors:
    identity: str
    previous: str
    candidate: str
    descriptors: tuple[McpToolDescriptor, ...]


class McpRuntimeRegistry(McpExternalToolRegistry):
    """Registry facade; constructing it never reads config or starts a process."""

    def __init__(
        self,
        base_registry,
        *,
        root: Path,
        data_dir: Path,
        risk_policy: ProjectRiskPolicy | None = None,
        isolation: ExecutionIsolation | None = None,
    ) -> None:
        super().__init__(base_registry, broker=McpApprovalBroker(approvals_dir=data_dir / "mcp_client_approvals"))
        override = os.environ.get("NEXO_MCP_CONFIG", "").strip()
        self.config_path = Path(override).expanduser().resolve() if override else Path(root) / ".mcp.json"
        self.mcp_runtime = self
        self._risk_policy = risk_policy
        self._isolation = isolation
        self._project_root = Path(root)
        self._descriptor_pins = McpDescriptorPins(data_dir)
        self._pending_descriptors: dict[str, _PendingDescriptors] = {}
        self._managers: dict[str, McpClientManager] = {}
        self._finalizers: dict[str, weakref.finalize] = {}
        self._pending_calls: dict[str, _PendingCall] = {}
        self._lock = RLock()
        self._pending_lock = RLock()
        self.active_skill_id = ""

    @property
    def specs(self) -> tuple[ToolSpec, ...]:
        with self._lock:
            approved = {
                name for name, manager in self._managers.items() if manager.clients[name].descriptor_approval_current()
            }
            specs = (
                *self._base.specs,
                *(binding.spec for binding in self._bindings.values() if binding.server_name in approved),
            )
        return skill_filtered_specs(self, specs)

    def get(self, name: str) -> ToolSpec:
        with self._lock:
            binding = self._bindings.get(name)
            if binding is not None and binding.client.descriptor_approval_current():
                return binding.spec
            return self._base.get(name)

    def configured_servers(self) -> dict[str, bool]:
        return {name: config.disabled for name, config in load_mcp_server_configs(self.config_path).items()}

    @staticmethod
    def _config_digest(config) -> str:
        payload = json.dumps(asdict(config), sort_keys=True, ensure_ascii=False, default=str)
        return hashlib.sha256(payload.encode("utf-8")).hexdigest()

    def connection_snapshot(self) -> dict[str, object]:
        """Configuracion y conexiones existentes; leer nunca inicia un proceso."""
        with self._lock:
            error = None
            try:
                configs = load_mcp_server_configs(self.config_path)
            except (McpClientError, OSError) as exc:
                configs, error = {}, redact_sensitive_text(str(exc), 300)
            servers = []
            for name in sorted(configs.keys() | self._managers.keys()):
                config = configs.get(name)
                manager = self._managers.get(name)
                connected = manager is not None and manager.clients[name].descriptor_approval_current()
                tools = (
                    sorted(binding.spec.name for binding in self._bindings.values() if binding.server_name == name)
                    if connected
                    else []
                )
                servers.append(
                    {
                        "name": name,
                        "disabled": config.disabled if config is not None else True,
                        "connected": connected,
                        "command": redact_sensitive_text(
                            json.dumps([config.command, *config.args], ensure_ascii=False), 600
                        )
                        if config is not None
                        else "",
                        "config_digest": self._config_digest(config) if config is not None else None,
                        "tools": tools[:60],
                        "tool_count": len(tools),
                    }
                )
            return {
                "config_path": redact_sensitive_text(str(self.config_path), 600),
                "servers": servers,
                "error": error,
            }

    def connect(
        self,
        server_name: str,
        *,
        expected_config_digest: str | None = None,
        approved_descriptor_digest: str | None = None,
    ) -> tuple[ToolSpec, ...]:
        with self._lock:
            configs = load_mcp_server_configs(self.config_path)
            config = configs.get(server_name)
            if expected_config_digest is not None and (
                config is None or self._config_digest(config) != expected_config_digest
            ):
                raise McpClientError("La configuracion MCP cambio; actualiza la Biblioteca y vuelve a revisarla")
            if server_name in self._managers:
                if approved_descriptor_digest is not None:
                    raise McpClientError("El servidor ya esta conectado; no hay revision de descriptores pendiente")
                client = self._managers[server_name].clients[server_name]
                if not client.descriptor_approval_current():
                    self.disconnect(server_name)
                    raise McpClientError("Descriptores MCP cambiaron; revisa la configuracion y vuelve a conectar")
                client.list_tools()
                return tuple(binding.spec for binding in self._bindings.values() if binding.server_name == server_name)
            if config is None:
                raise McpClientError("servidor MCP no configurado")
            if config.disabled:
                raise McpClientError("servidor MCP deshabilitado en configuracion")
            if len(self._managers) >= 64:
                raise McpClientError("limite de 64 conexiones MCP alcanzado; desconecta un servidor")
            identity = self._descriptor_identity(server_name, self._config_digest(config))
            pending = self._pending_descriptors.get(server_name)
            if approved_descriptor_digest is not None and (
                pending is None or pending.identity != identity or pending.candidate != approved_descriptor_digest
            ):
                raise McpClientError("La huella MCP no coincide con la revision pendiente del servidor")
            manager = McpClientManager(
                {server_name: config},
                risk_policy=self._risk_policy,
                isolation=self._isolation,
                project_root=self._project_root,
            )
            try:
                specs = self.connect_and_register(
                    manager,
                    verify=lambda c, descriptors: self._verify_descriptor_approval(
                        server_name, identity, c, descriptors, approved_descriptor_digest
                    ),
                )
                if server_name not in manager.clients:
                    raise McpClientError(manager.errors.get(server_name, "no se pudo conectar el servidor MCP"))
            except Exception:
                manager.close()
                raise
            self._managers[server_name] = manager
            # The callback owns only the manager, never the facade or engine.
            self._finalizers[server_name] = weakref.finalize(self, manager.close)
            return specs

    def _descriptor_identity(self, name: str, config_digest: str) -> str:
        identity = json.dumps([str(self._project_root.resolve()), name, "stdio", config_digest], ensure_ascii=True)
        return hashlib.sha256(identity.encode("ascii")).hexdigest()

    def _verify_descriptor_approval(
        self,
        name: str,
        identity: str,
        client: McpClient,
        descriptors: tuple[McpToolDescriptor, ...],
        approved_digest: str | None,
    ) -> None:
        discovered = descriptor_set_digest(descriptors)
        previous = self._descriptor_pins.get(identity)
        staged = self._pending_descriptors.get(name)
        if (
            previous is not None
            and previous != discovered
            and (approved_digest != discovered or staged is None or staged.previous != previous)
        ):
            self._pending_descriptors[name] = _PendingDescriptors(identity, previous, discovered, descriptors)
            names = ", ".join(item.name for item in descriptors[:12]) or "ninguna"
            raise McpDescriptorReviewRequired(
                name, discovered, f"Descriptores MCP cambiaron ({len(descriptors)} herramientas: {names})."
            )
        if previous != discovered and not self._descriptor_pins.compare_and_set(identity, previous, discovered):
            raise McpClientError("La aprobacion de descriptores MCP cambio; conecta y revisa de nuevo")
        self._pending_descriptors.pop(name, None)
        pins = self._descriptor_pins
        config_path = self.config_path
        config_digest = self._config_digest
        expected_config = config_digest(client.config)

        def verify(digest: str) -> bool:
            if digest != discovered or pins.get(identity) != discovered:
                return False
            config = load_mcp_server_configs(config_path).get(name)
            return config is not None and not config.disabled and config_digest(config) == expected_config

        client.bind_descriptor_approval(discovered, verify)

    def descriptor_review(self, server_name: str, page: int) -> str:
        """Display a page of the pending descriptor set without reconnecting."""
        with self._lock:
            staged = self._pending_descriptors.get(server_name)
            config = load_mcp_server_configs(self.config_path).get(server_name)
            if (
                staged is None
                or config is None
                or config.disabled
                or staged.identity != self._descriptor_identity(server_name, self._config_digest(config))
                or self._descriptor_pins.get(staged.identity) != staged.previous
            ):
                raise McpClientError("No hay una revision vigente; conecta el servidor para actualizarla")
            raw_descriptors = [item.raw_descriptor for item in staged.descriptors]
        rendered = redact_sensitive_text(json.dumps(raw_descriptors, ensure_ascii=True, sort_keys=True, indent=2))
        page_size = 3000
        total_pages = max(1, (len(rendered) + page_size - 1) // page_size)
        if not 1 <= page <= total_pages:
            raise McpClientError(f"Pagina de descriptores fuera de rango (1-{total_pages})")
        start = (page - 1) * page_size
        header = f"Descriptores MCP {server_name}, pagina {page}/{total_pages}. Huella: {staged.candidate}"
        return header + "\n" + rendered[start : start + page_size]

    def revoke_descriptors(self, server_name: str, *, origin: str = "human") -> None:
        if origin != "human":
            raise McpClientError("La revocacion de descriptores MCP exige confirmacion humana")
        with self._lock:
            manager = self._managers.get(server_name)
            active = manager.clients[server_name].config if manager is not None else None
            if active is not None:
                self._descriptor_pins.revoke(self._descriptor_identity(server_name, self._config_digest(active)))
                self.disconnect(server_name)
            try:
                config = load_mcp_server_configs(self.config_path).get(server_name)
            except (McpClientError, OSError):
                if active is None:
                    raise
                return  # la aprobacion activa ya quedo revocada y el proceso cerrado
            if config is None and active is None:
                raise McpClientError("servidor MCP no configurado")
            if config is not None and config != active:
                identity = self._descriptor_identity(server_name, self._config_digest(config))
                self._descriptor_pins.revoke(identity)
            self._pending_descriptors.pop(server_name, None)

    def disconnect(self, server_name: str) -> None:
        with self._lock:
            failed = False
            self._pending_descriptors.pop(server_name, None)
            tool_names = {name for name, binding in self._bindings.items() if binding.server_name == server_name}
            self.remove_server(server_name)
            with self._pending_lock:
                for approval_id, pending in tuple(self._pending_calls.items()):
                    if pending.name in tool_names:
                        self._pending_calls.pop(approval_id, None)
                        try:
                            self.broker.deny(approval_id)
                        except (OSError, ValueError):
                            failed = True
            manager = self._managers.get(server_name)
            if manager is not None:
                manager.close()
                self._managers.pop(server_name, None)
            finalizer = self._finalizers.pop(server_name, None)
            if finalizer is not None:
                finalizer.detach()
            if failed:
                raise McpClientError("Proceso MCP cerrado; no se pudo retirar todo el estado persistido")

    def close(self) -> None:
        failed = False
        for name in tuple(self._managers):
            try:
                self.disconnect(name)
            except Exception:  # noqa: BLE001 - intentar cerrar tambien los demas procesos
                failed = True
        self._pending_descriptors.clear()
        if failed:
            raise McpClientError("No se pudieron limpiar todas las conexiones MCP")

    def execute(self, name: str, **arguments: object) -> ToolResult:
        return execute_skill_tool(self, name, arguments, lambda payload: self._execute_unscoped(name, **payload))

    def execute_action_kind(self, action_kind, **arguments: object) -> ToolResult:
        name = canonical_tool(normalize_action_kind(str(getattr(action_kind, "value", action_kind))))
        return execute_skill_tool(
            self, name, arguments, lambda payload: self._base.execute_action_kind(action_kind, **payload)
        )

    def _execute_unscoped(self, name: str, **arguments: object) -> ToolResult:
        with self._lock:
            binding = self._bindings.get(name)
            if binding is not None:
                return self._execute_external(binding.client, name, **arguments)
        return self._base.execute(name, **arguments)

    def _execute_external(self, client: McpClient, name: str, **arguments: object) -> ToolResult:
        if not client.descriptor_approval_current():
            return ToolResult(name, "blocked", blocked_reason="mcp_descriptor_approval_stale")
        result = super().execute(name, **arguments)
        approval_id = result.artifacts.get("approval_id")
        if name in self._bindings and result.requires_approval and isinstance(approval_id, str):
            payload = {key: value for key, value in arguments.items() if key not in _TRANSPORT_KEYS}
            cap = current_capabilities()
            with self._pending_lock:
                live_ids = {item["approval_id"] for item in self.broker.pending()}
                self._pending_calls = {key: item for key, item in self._pending_calls.items() if key in live_ids}
                self._pending_calls[approval_id] = _PendingCall(
                    name,
                    json.dumps(payload, ensure_ascii=False, allow_nan=False),
                    cap.mode,
                    cap.read_only,
                    current_skill_scopes(),
                    _call_evidence(arguments),
                    client,
                )
        return result

    def execute_approved(
        self,
        name: str,
        arguments: Mapping[str, object],
        *,
        approval_id: str,
        evidence_context: tuple[str, str] = ("", ""),
        expected_client: McpClient | None = None,
    ) -> ToolResult:
        with self._lock:
            binding = self._bindings.get(name)
            if binding is not None and not binding.client.descriptor_approval_current():
                return ToolResult(name, "blocked", blocked_reason="mcp_descriptor_approval_stale")
        parent_execute = super().execute_approved
        return execute_skill_tool(
            self,
            name,
            dict(arguments),
            lambda payload: parent_execute(
                name,
                payload,
                approval_id=approval_id,
                evidence_context=evidence_context,
                expected_client=expected_client,
            ),
        )

    def call_from_host(self, name: str, arguments: Mapping[str, object]) -> ToolResult:
        reject_reserved_approval_fields(arguments, context="argumentos MCP del host")
        if any(key in arguments for key in _TRANSPORT_KEYS):
            raise McpExternalRegistryError("campos de transporte reservados")
        if name not in self._bindings:
            return ToolResult(name, "blocked", blocked_reason="unknown_external_mcp_tool")
        return self.execute(name, **dict(arguments))

    def has_pending(self, approval_id: str) -> bool:
        with self._pending_lock:
            return approval_id in self._pending_calls

    def pending_items(self) -> list[dict[str, object]]:
        with self._pending_lock:
            items = self.broker.pending()
            for item in items:
                pending = self._pending_calls.get(str(item.get("approval_id", "")))
                item["arguments_preview"] = (
                    redact_sensitive_text(pending.arguments_json, 1000)
                    if pending is not None
                    else "sesion anterior: repite la llamada para solicitar otra aprobacion"
                )
            return items

    def approve_from_host(self, approval_id: str, *, confirmation_token: str = "") -> ToolResult:
        with self._pending_lock:
            pending = self._pending_calls.get(approval_id)
            if pending is None or not self.broker.approve(approval_id, confirmation_token=confirmation_token):
                return ToolResult("mcp", "blocked", blocked_reason="approval_invalid_expired_or_payload_changed")
            self._pending_calls.pop(approval_id)
        try:
            with capability_scope(pending.origin_mode, artifacts={"execution_read_only": pending.read_only}):
                with skill_scopes(pending.skills):
                    return self.execute_approved(
                        pending.name,
                        json.loads(pending.arguments_json),
                        approval_id=approval_id,
                        evidence_context=pending.evidence,
                        expected_client=pending.client,
                    )
        finally:
            # Tambien un transporte que lanza invalida la decision de un uso.
            self.broker.deny(approval_id)

    def deny_from_host(self, approval_id: str) -> bool:
        with self._pending_lock:
            self._pending_calls.pop(approval_id, None)
            return self.broker.deny(approval_id)


def install_mcp_runtime(
    engine,
    *,
    risk_policy: ProjectRiskPolicy | None = None,
    isolation: ExecutionIsolation | None = None,
) -> None:
    """Compose the outgoing registry at the factory seam, after core creation."""
    original = getattr(engine, "tool_registry", None)
    if original is None or isinstance(original, McpRuntimeRegistry):
        return
    profile = engine.project_context.profile
    registry = McpRuntimeRegistry(
        original,
        root=profile.root_path,
        data_dir=profile.data_dir,
        risk_policy=risk_policy,
        isolation=isolation,
    )
    engine.tool_registry = registry
    executor = getattr(getattr(engine.agent_runtime, "executor", None), "action_executor", None)
    if executor is not None:
        executor.tool_registry = registry
    controller = getattr(engine, "mission_controller", None)
    if controller is not None:
        controller.tools = registry
    response_cycle = getattr(engine, "response_cycle", None)
    if response_cycle is not None and getattr(response_cycle, "tool_registry", None) is original:
        response_cycle.tool_registry = registry
