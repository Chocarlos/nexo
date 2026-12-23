"""Dynamic, host-governed facade for tools discovered from MCP servers."""

from __future__ import annotations

import hashlib
import json
import math
import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from time import perf_counter

from nexo.approval_grants import reject_reserved_approval_fields
from nexo.execution_capabilities import DENIAL_MESSAGE, effect_denial
from nexo.mcp_approval_broker import McpApprovalBroker, McpApprovalBrokerError
from nexo.mcp_client import McpClient, McpClientError, McpClientManager, McpToolDescriptor, _redact_json_value
from nexo.redaction import redact_sensitive_text
from nexo.risk_policy import RiskClass
from nexo.tool_execution_fences import TRUSTED_TOOL_SOURCES
from nexo.tools import ToolResult, ToolSpec

_MODEL_NAME_RE = re.compile(r"[^A-Za-z0-9_]+")
_SCHEMA_KEYS = frozenset(
    {
        "type",
        "description",
        "properties",
        "required",
        "items",
        "enum",
        "additionalProperties",
        "minimum",
        "maximum",
        "minLength",
        "maxLength",
        "minItems",
        "maxItems",
    }
)
_RESERVED_ARGUMENT_KEYS = frozenset(
    {
        "_source",
        "_job_id",
        "_mission_id",
        "_mcp_approval_id",
        "approved",
        "approval_id",
        "confirmation_token",
        "requires_approval",
        "risk_class",
    }
)


class McpExternalRegistryError(RuntimeError):
    pass


def _call_evidence(arguments: Mapping[str, object]) -> tuple[str, str]:
    source = arguments.get("_source")
    if not isinstance(source, str) or source not in {*TRUSTED_TOOL_SOURCES, "turn_tool_loop"}:
        return "", ""
    return str(arguments.get("_job_id", "") or ""), str(arguments.get("_mission_id", "") or "")


@dataclass(frozen=True)
class _RemoteBinding:
    public_name: str
    server_name: str
    remote_name: str
    client: McpClient
    schema: dict[str, object]
    spec: ToolSpec
    descriptor_sha256: str = ""
    transport: str = "stdio"


class McpExternalToolRegistry:
    """Composes dynamic upstream tools with an existing AgentToolRegistry.

    Calls through ``execute`` only create a host approval request. The separate
    ``execute_approved`` entry point consumes that one-use grant and performs the
    remote call, so model arguments can never set their own approval state.
    """

    def __init__(self, base_registry, *, broker: McpApprovalBroker | None = None) -> None:
        self._base = base_registry
        self.broker = broker or McpApprovalBroker()
        self._bindings: dict[str, _RemoteBinding] = {}

    @property
    def specs(self) -> tuple[ToolSpec, ...]:
        return (*tuple(self._base.specs), *(binding.spec for binding in self._bindings.values()))

    def public_specs(self) -> tuple[ToolSpec, ...]:
        public_base = (
            self._base.public_specs() if callable(getattr(self._base, "public_specs", None)) else self._base.specs
        )
        return tuple(spec for spec in public_base if getattr(spec, "http_exposed", True))

    def get(self, name: str) -> ToolSpec:
        binding = self._bindings.get(name)
        if binding is not None:
            return binding.spec
        return self._base.get(name)

    def contracts(self) -> tuple[dict[str, object], ...]:
        return tuple(spec.contract() for spec in self.specs)

    def remove_server(self, server_name: str) -> None:
        for name, binding in tuple(self._bindings.items()):
            if binding.server_name == server_name:
                self._bindings.pop(name, None)

    def connect_and_register(
        self,
        manager: McpClientManager,
        *,
        verify: Callable[[McpClient, tuple[McpToolDescriptor, ...]], None] | None = None,
    ) -> tuple[ToolSpec, ...]:
        discovered = manager.connect_enabled()
        added: list[ToolSpec] = []
        for server_name, descriptors in discovered.items():
            client = manager.clients.get(server_name)
            if client is None:
                continue
            server_added: list[ToolSpec] = []
            try:
                if verify is not None:
                    verify(client, descriptors)
                for descriptor in descriptors:
                    server_added.append(self._register_descriptor(server_name, client, descriptor))
            except Exception as exc:
                for spec in server_added:
                    self._bindings.pop(spec.name, None)
                manager.errors[server_name] = redact_sensitive_text(str(exc), 500)
                client.close()
                manager.clients.pop(server_name, None)
                raise
            added.extend(server_added)
        return tuple(added)

    def execute(self, name: str, **arguments: object) -> ToolResult:
        binding = self._bindings.get(name)
        if binding is None:
            return self._base.execute(name, **arguments)
        started_at = perf_counter()
        job_id, mission_id = _call_evidence(arguments)
        # Transport metadata supplied by internal callers grants no authority to
        # upstream tools. All upstream effects still require the host broker.
        source = str(arguments.get("_source", "") or "")
        for key in ("_source", "_job_id", "_mission_id", "_workspace_lock_result", "_workspace_lock_required"):
            arguments.pop(key, None)
        from nexo.hooks import run_pre_tool_hooks

        if (pre_hook := run_pre_tool_hooks(self, name, arguments, source=source or "mcp_client")) is not None:
            self._record(binding, arguments, pre_hook, started_at, job_id=job_id, mission_id=mission_id)
            return pre_hook
        denied = effect_denial(name, side_effects=True)
        if denied:
            result = ToolResult(name, "blocked", DENIAL_MESSAGE, blocked_reason=denied)
            self._record(binding, arguments, result, started_at, job_id=job_id, mission_id=mission_id)
            return result
        if any(key in arguments for key in _RESERVED_ARGUMENT_KEYS):
            result = ToolResult(name, "blocked", blocked_reason="reserved_mcp_argument")
            self._record(binding, arguments, result, started_at, job_id=job_id, mission_id=mission_id)
            return result
        try:
            safe_arguments = _validate_arguments(binding.schema, arguments)
            request = self.broker.create(
                name,
                safe_arguments,
                RiskClass.SHELL_UNSAFE.value,
                "confirm",
            )
        except (McpApprovalBrokerError, McpExternalRegistryError, TypeError, ValueError) as exc:
            result = ToolResult(name, "blocked", blocked_reason=redact_sensitive_text(str(exc), 400))
            self._record(binding, arguments, result, started_at, job_id=job_id, mission_id=mission_id)
            return result
        result = ToolResult(
            name,
            "blocked",
            output="",
            artifacts={
                "approval_id": request.approval_id,
                "remote_server": binding.server_name,
                "remote_tool": binding.remote_name,
                "payload_digest": request.payload_digest,
                "risk_class": request.risk_class,
                "confirmation_policy": request.confirmation_policy,
            },
            requires_approval=True,
            blocked_reason="approval_required_external_mcp_tool",
        )
        self._record(binding, safe_arguments, result, started_at, job_id=job_id, mission_id=mission_id)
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
        binding = self._bindings.get(name)
        if binding is None:
            return ToolResult(name, "blocked", blocked_reason="unknown_external_mcp_tool")
        if expected_client is not None and binding.client is not expected_client:
            return ToolResult(name, "blocked", blocked_reason="mcp_connection_changed")
        started_at = perf_counter()
        job_id, mission_id = evidence_context
        denied = effect_denial(name, side_effects=True)
        if denied:
            result = ToolResult(name, "blocked", DENIAL_MESSAGE, blocked_reason=denied)
            self._record(binding, arguments, result, started_at, job_id=job_id, mission_id=mission_id)
            return result
        if not isinstance(approval_id, str) or not approval_id:
            result = ToolResult(name, "blocked", blocked_reason="host_approval_required")
            self._record(binding, arguments, result, started_at, job_id=job_id, mission_id=mission_id)
            return result
        if any(key in arguments for key in _RESERVED_ARGUMENT_KEYS):
            result = ToolResult(name, "blocked", blocked_reason="reserved_mcp_argument")
            self._record(binding, arguments, result, started_at, job_id=job_id, mission_id=mission_id)
            return result
        try:
            safe_arguments = _validate_arguments(binding.schema, arguments)
        except (McpExternalRegistryError, TypeError, ValueError) as exc:
            result = ToolResult(name, "blocked", blocked_reason=redact_sensitive_text(str(exc), 400))
            self._record(binding, arguments, result, started_at, job_id=job_id, mission_id=mission_id)
            return result
        if not self.broker.consume(approval_id, name, safe_arguments):
            result = ToolResult(name, "blocked", blocked_reason="approval_invalid_expired_or_payload_changed")
            self._record(binding, safe_arguments, result, started_at, job_id=job_id, mission_id=mission_id)
            return result
        from nexo.hooks import run_post_tool_hooks, run_pre_tool_hooks

        pre_hook = run_pre_tool_hooks(self, name, safe_arguments, source="mcp_client")
        if pre_hook is not None:
            self._record(binding, safe_arguments, pre_hook, started_at, job_id=job_id, mission_id=mission_id)
            return pre_hook
        try:
            response = binding.client.call_tool(binding.remote_name, safe_arguments)
        except McpClientError as exc:
            result = ToolResult(name, "failed", blocked_reason=redact_sensitive_text(str(exc), 500))
        else:
            output = response.text
            if response.structured_content is not None:
                structured = json.dumps(response.structured_content, ensure_ascii=False, separators=(",", ":"))
                output = f"{output}\n{structured}".strip()
            result = ToolResult(
                name,
                "failed" if response.is_error else "ok",
                output=redact_sensitive_text(output, 4000),
                artifacts={
                    "remote_server": binding.server_name,
                    "remote_tool": binding.remote_name,
                    "structured_content": response.structured_content or {},
                },
                blocked_reason="remote_tool_error" if response.is_error else "",
            )
        result = run_post_tool_hooks(self, name, safe_arguments, result, source="mcp_client")
        self._record(binding, safe_arguments, result, started_at, job_id=job_id, mission_id=mission_id)
        return result

    def _register_descriptor(
        self,
        server_name: str,
        client: McpClient,
        descriptor: McpToolDescriptor,
    ) -> ToolSpec:
        public_name = _public_tool_name(server_name, descriptor.name)
        if public_name in self._bindings:
            raise McpExternalRegistryError(f"nombre MCP duplicado: {public_name}")
        try:
            self._base.get(public_name)
        except KeyError:
            pass
        else:
            raise McpExternalRegistryError(f"colision de tool MCP con tool local: {public_name}")
        schema = normalize_input_schema(descriptor.input_schema)
        description = redact_sensitive_text(descriptor.description, 600)
        spec = ToolSpec(
            name=public_name,
            description=f"MCP externo {server_name}: {description}".strip(),
            risk_class=RiskClass.SHELL_UNSAFE.value,
            input_schema=schema,
            output_schema={"type": "object", "properties": {"text": {"type": "string"}}},
            handler=lambda **kwargs: self.execute(public_name, **kwargs),
            requires_approval=True,
            auto_allowed=False,
            audit_label=f"mcp_external:{server_name}",
            side_effects=True,
            timeout_seconds=300,
            redaction_policy="strict",
            allowed_in_modes=("ANY",),
            http_exposed=False,
        )
        self._bindings[public_name] = _RemoteBinding(
            public_name,
            server_name,
            descriptor.name,
            client,
            schema,
            spec,
            descriptor_sha256=getattr(descriptor, "fingerprint", "") or getattr(descriptor, "descriptor_sha256", ""),
            transport=getattr(descriptor, "transport", "stdio"),
        )
        return spec

    def _record(
        self,
        binding: _RemoteBinding,
        arguments: Mapping[str, object],
        result: ToolResult,
        started_at: float,
        *,
        job_id: str = "",
        mission_id: str = "",
    ) -> None:
        record = getattr(self._base, "_record_evidence", None)
        if callable(record):
            safe_input = _redact_json_value(dict(arguments))
            record(
                binding.public_name,
                safe_input if isinstance(safe_input, dict) else {},
                result,
                source="mcp",
                job_id=job_id,
                mission_id=mission_id,
                started_at=started_at,
            )

    def __getattr__(self, name: str):
        return getattr(self._base, name)


def normalize_input_schema(raw_schema: Mapping[str, object]) -> dict[str, object]:
    if not isinstance(raw_schema, Mapping):
        raise McpExternalRegistryError("inputSchema debe ser un objeto")
    normalized = _normalize_schema(dict(raw_schema), depth=0)
    if normalized.get("type") != "object":
        raise McpExternalRegistryError("inputSchema MCP debe tener tipo object")
    return normalized


def _normalize_schema(schema: dict[str, object], *, depth: int) -> dict[str, object]:
    if depth > 8 or len(schema) > 32 or set(schema) - _SCHEMA_KEYS:
        raise McpExternalRegistryError("inputSchema MCP contiene campos o profundidad no admitidos")
    schema_type = schema.get("type")
    if schema_type not in {"object", "array", "string", "number", "integer", "boolean"}:
        raise McpExternalRegistryError("inputSchema MCP contiene tipo no admitido")
    output: dict[str, object] = {"type": schema_type}
    description = schema.get("description")
    if description is not None:
        if not isinstance(description, str):
            raise McpExternalRegistryError("description invalida en inputSchema MCP")
        output["description"] = redact_sensitive_text(description, 300)
    if "enum" in schema:
        enum = schema["enum"]
        if not isinstance(enum, list) or len(enum) > 64 or any(not _is_json_scalar(item) for item in enum):
            raise McpExternalRegistryError("enum invalido en inputSchema MCP")
        output["enum"] = enum
    for key in ("minimum", "maximum"):
        value = schema.get(key)
        if value is not None:
            if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(float(value)):
                raise McpExternalRegistryError(f"{key} invalido en inputSchema MCP")
            output[key] = value
    for key in ("minLength", "maxLength", "minItems", "maxItems"):
        value = schema.get(key)
        if value is not None:
            if isinstance(value, bool) or not isinstance(value, int) or value < 0 or value > 10000:
                raise McpExternalRegistryError(f"{key} invalido en inputSchema MCP")
            output[key] = value
    if schema_type == "object":
        properties = schema.get("properties", {})
        if not isinstance(properties, dict) or len(properties) > 64:
            raise McpExternalRegistryError("properties invalido en inputSchema MCP")
        normalized_properties: dict[str, object] = {}
        for name, item in properties.items():
            if (
                not isinstance(name, str)
                or not name
                or len(name) > 128
                or "\x00" in name
                or name in _RESERVED_ARGUMENT_KEYS
                or not isinstance(item, dict)
            ):
                raise McpExternalRegistryError("propiedad invalida en inputSchema MCP")
            normalized_properties[name] = _normalize_schema(item, depth=depth + 1)
        required = schema.get("required", [])
        if (
            not isinstance(required, list)
            or len(required) > len(normalized_properties)
            or any(not isinstance(name, str) or name not in normalized_properties for name in required)
            or len(set(required)) != len(required)
        ):
            raise McpExternalRegistryError("required invalido en inputSchema MCP")
        additional = schema.get("additionalProperties", False)
        if not isinstance(additional, bool):
            raise McpExternalRegistryError("additionalProperties invalido en inputSchema MCP")
        output.update({"properties": normalized_properties, "required": required, "additionalProperties": additional})
    elif schema_type == "array":
        items = schema.get("items")
        if not isinstance(items, dict):
            raise McpExternalRegistryError("items requerido en inputSchema MCP")
        output["items"] = _normalize_schema(items, depth=depth + 1)
    return output


def _validate_arguments(schema: dict[str, object], arguments: Mapping[str, object]) -> dict[str, object]:
    if not isinstance(arguments, Mapping):
        raise McpExternalRegistryError("argumentos MCP deben ser un objeto")
    safe = dict(arguments)
    reject_reserved_approval_fields(safe, context="argumentos de tool MCP externa")
    try:
        encoded = json.dumps(safe, ensure_ascii=False, allow_nan=False)
    except (TypeError, ValueError) as exc:
        raise McpExternalRegistryError("argumentos MCP no son JSON valido") from exc
    if len(encoded.encode("utf-8")) > 256 * 1024:
        raise McpExternalRegistryError("argumentos MCP superan el limite de bytes")
    # Detach nested objects from the caller before hashing or retaining a grant.
    detached = json.loads(encoded)
    _validate_value(schema, detached, path="args", depth=0)
    return detached


def _validate_value(schema: dict[str, object], value: object, *, path: str, depth: int) -> None:
    if depth > 8:
        raise McpExternalRegistryError(f"argumentos MCP demasiado profundos: {path}")
    raw_schema_type = schema.get("type")
    if not isinstance(raw_schema_type, str):
        raise McpExternalRegistryError(f"schema type invalido en {path}")
    schema_type = raw_schema_type
    enum = schema.get("enum")
    if isinstance(enum, list) and value not in enum:
        raise McpExternalRegistryError(f"valor fuera de enum en {path}")
    if schema_type == "object":
        if not isinstance(value, dict):
            raise McpExternalRegistryError(f"tipo invalido en {path}")
        properties = schema.get("properties", {})
        required = schema.get("required", [])
        if not isinstance(properties, dict) or not isinstance(required, list) or len(value) > 128:
            raise McpExternalRegistryError(f"objeto invalido en {path}")
        if any(key not in value for key in required):
            raise McpExternalRegistryError(f"falta campo requerido en {path}")
        if schema.get("additionalProperties") is False and any(key not in properties for key in value):
            raise McpExternalRegistryError(f"campo desconocido en {path}")
        for key, item in value.items():
            if not isinstance(key, str) or len(key) > 128 or key in _RESERVED_ARGUMENT_KEYS:
                raise McpExternalRegistryError(f"campo reservado o invalido en {path}")
            item_schema = properties.get(key)
            if isinstance(item_schema, dict):
                _validate_value(item_schema, item, path=f"{path}.{key}", depth=depth + 1)
            elif not _is_json_tree(item, depth=depth + 1):
                raise McpExternalRegistryError(f"valor no valido en {path}.{key}")
    elif schema_type == "array":
        if not isinstance(value, list):
            raise McpExternalRegistryError(f"tipo invalido en {path}")
        if len(value) > _integer_schema_limit(schema, "maxItems", 10000):
            raise McpExternalRegistryError(f"longitud de array invalida en {path}")
        if len(value) < _integer_schema_limit(schema, "minItems", 0):
            raise McpExternalRegistryError(f"longitud de array invalida en {path}")
        items = schema.get("items")
        if not isinstance(items, dict):
            raise McpExternalRegistryError(f"schema items invalido en {path}")
        for index, item in enumerate(value):
            _validate_value(items, item, path=f"{path}[{index}]", depth=depth + 1)
    elif schema_type == "string":
        if not isinstance(value, str):
            raise McpExternalRegistryError(f"tipo invalido en {path}")
        if len(value) > _integer_schema_limit(schema, "maxLength", 10000):
            raise McpExternalRegistryError(f"longitud de texto invalida en {path}")
        if len(value) < _integer_schema_limit(schema, "minLength", 0):
            raise McpExternalRegistryError(f"longitud de texto invalida en {path}")
    elif schema_type == "integer":
        if not isinstance(value, int) or isinstance(value, bool):
            raise McpExternalRegistryError(f"tipo invalido en {path}")
        _validate_numeric_bounds(schema, value, path=path)
    elif schema_type == "number":
        if not isinstance(value, (int, float)) or isinstance(value, bool):
            raise McpExternalRegistryError(f"tipo invalido en {path}")
        _validate_numeric_bounds(schema, value, path=path)
    elif schema_type == "boolean" and not isinstance(value, bool):
        raise McpExternalRegistryError(f"tipo invalido en {path}")


def _integer_schema_limit(schema: dict[str, object], key: str, default: int) -> int:
    value = schema.get(key, default)
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise McpExternalRegistryError(f"limite invalido en inputSchema MCP: {key}")
    return value


def _validate_numeric_bounds(schema: dict[str, object], value: int | float, *, path: str) -> None:
    if not math.isfinite(float(value)):
        raise McpExternalRegistryError(f"numero no finito en {path}")
    minimum = schema.get("minimum")
    if isinstance(minimum, (int, float)) and not isinstance(minimum, bool) and value < minimum:
        raise McpExternalRegistryError(f"numero menor al minimo en {path}")
    maximum = schema.get("maximum")
    if isinstance(maximum, (int, float)) and not isinstance(maximum, bool) and value > maximum:
        raise McpExternalRegistryError(f"numero mayor al maximo en {path}")


def _public_tool_name(server_name: str, remote_name: str) -> str:
    server = _MODEL_NAME_RE.sub("_", server_name).strip("_") or "server"
    remote = _MODEL_NAME_RE.sub("_", remote_name).strip("_") or "tool"
    name = f"mcp_{server}_{remote}"
    if len(name) > 64:
        suffix = hashlib.sha256(f"{server_name}:{remote_name}".encode()).hexdigest()[:8]
        name = f"{name[:55]}_{suffix}"
    return name


def _is_json_scalar(value: object) -> bool:
    return (
        value is None
        or isinstance(value, (str, bool, int, float))
        and (not isinstance(value, float) or math.isfinite(value))
    )


def _is_json_tree(value: object, *, depth: int) -> bool:
    if depth > 8:
        return False
    if _is_json_scalar(value):
        return True
    if isinstance(value, list):
        return len(value) <= 10000 and all(_is_json_tree(item, depth=depth + 1) for item in value)
    if isinstance(value, dict):
        return len(value) <= 128 and all(
            isinstance(key, str) and key not in _RESERVED_ARGUMENT_KEYS and _is_json_tree(item, depth=depth + 1)
            for key, item in value.items()
        )
    return False
