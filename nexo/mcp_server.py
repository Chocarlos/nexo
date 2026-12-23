from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Callable, Iterable
from contextlib import redirect_stdout
from dataclasses import dataclass
from pathlib import Path
from typing import TextIO

from nexo.approval_grants import RESERVED_APPROVAL_FIELDS, reject_reserved_approval_fields
from nexo.http_contracts import HTTP_CONTRACT_VERSION
from nexo.mcp_adapter import McpAdapter, McpCallResult, McpToolDescriptor
from nexo.mcp_approval_broker import McpApprovalBroker
from nexo.redaction import redact_sensitive_text
from nexo.stdio_encoding import force_utf8, private_protocol_stdin


def mcp_approvals_dir_for_engine(engine: object) -> Path | None:
    """data_dir/mcp_approvals del proyecto, o None si el perfil no esta disponible."""
    profile = getattr(getattr(engine, "project_context", None), "profile", None)
    data_dir = getattr(profile, "data_dir", None)
    if not data_dir:
        return None
    return Path(data_dir) / "mcp_approvals"


MCP_PROTOCOL_VERSION = "2025-06-18"
SUPPORTED_MCP_PROTOCOL_VERSIONS = frozenset({MCP_PROTOCOL_VERSION})
MCP_SERVER_NAME = "nexo"
JSON_BOM_PREFIXES = ("\ufeff", "\xef\xbb\xbf")


@dataclass(frozen=True)
class McpResourceDescriptor:
    uri: str
    name: str
    description: str
    mime_type: str = "application/json"

    def to_dict(self) -> dict[str, object]:
        return {
            "uri": self.uri,
            "name": self.name,
            "description": self.description,
            "mimeType": self.mime_type,
        }


class McpProtocolServer:
    """Small JSON-RPC MCP data-layer server over an injected Nexo adapter."""

    def __init__(
        self,
        adapter: McpAdapter,
        *,
        workspace: Path | None = None,
        status_provider: Callable[[], dict[str, object]] | None = None,
    ) -> None:
        self.adapter = adapter
        self.workspace = workspace.resolve() if workspace is not None else None
        self.status_provider = status_provider

    def handle_message(self, message: dict[str, object]) -> dict[str, object] | None:
        has_id = "id" in message
        request_id = message.get("id")
        method = str(message.get("method", "") or "")
        params = message.get("params") if isinstance(message.get("params"), dict) else {}
        if not has_id:
            return None
        try:
            if method == "initialize":
                result = self._initialize(params)
            elif method == "ping":
                result = {}
            elif method == "tools/list":
                result = self._tools_list()
            elif method == "tools/call":
                result = self._tools_call(params)
            elif method == "resources/list":
                result = self._resources_list()
            elif method == "resources/read":
                result = self._resources_read(params)
            elif method == "prompts/list":
                result = self._prompts_list()
            elif method == "prompts/get":
                result = self._prompts_get(params)
            else:
                return self._error(request_id, -32601, f"Metodo MCP no soportado: {method}")
        except ValueError as exc:
            return self._error(request_id, -32602, str(exc))
        except Exception as exc:
            return self._error(request_id, -32603, f"Error interno MCP: {exc.__class__.__name__}")
        return {"jsonrpc": "2.0", "id": request_id, "result": result}

    def _initialize(self, params: dict[str, object]) -> dict[str, object]:
        client_version = str(params.get("protocolVersion", "") or MCP_PROTOCOL_VERSION)
        protocol_version = client_version if client_version in SUPPORTED_MCP_PROTOCOL_VERSIONS else MCP_PROTOCOL_VERSION
        return {
            "protocolVersion": protocol_version,
            "capabilities": {
                "tools": {"listChanged": False},
                "resources": {"listChanged": False},
                "prompts": {"listChanged": False},
            },
            "serverInfo": {"name": MCP_SERVER_NAME, "title": "Nexo MCP Server", "version": HTTP_CONTRACT_VERSION},
            "instructions": "Usa Nexo como runtime local-first. Las escrituras requieren approval y risk_policy.",
        }

    def _tools_list(self) -> dict[str, object]:
        return {"tools": [_mcp_tool(tool) for tool in self.adapter.list_tools()]}

    def _tools_call(self, params: dict[str, object]) -> dict[str, object]:
        name = str(params.get("name", "") or "").strip()
        if not name:
            raise ValueError("tools/call requiere params.name")
        raw_args = params.get("arguments", {})
        if raw_args is None:
            args: dict[str, object] = {}
        elif isinstance(raw_args, dict):
            args = dict(raw_args)
        else:
            raise ValueError("tools/call requiere params.arguments como objeto")
        reject_reserved_approval_fields(params, context="params MCP tools/call")
        reject_reserved_approval_fields(args, context="arguments MCP tools/call")
        # Resume host-mediated (GAP-NEXO-008): `approval_id` ES un campo RESERVADO
        # (approval_grants.RESERVED_APPROVAL_FIELDS), por lo que el MODELO no puede
        # reintentar con el desde aqui. Tras un `approval_required`, el HOST aprueba
        # via `broker.approve(approval_id)` y RE-EJECUTA la accion llamando al
        # adapter directamente (fuera del flujo del modelo). El server nunca acepta
        # un approval_id provisto por el modelo -> imposible auto-aprobar un write.
        result = self.adapter.call_tool(name, args=args)
        return _mcp_tool_result(result)

    def _resources_list(self) -> dict[str, object]:
        return {"resources": [resource.to_dict() for resource in self._resources()]}

    def _resources_read(self, params: dict[str, object]) -> dict[str, object]:
        uri = str(params.get("uri", "") or "").strip()
        if not uri:
            raise ValueError("resources/read requiere params.uri")
        payload = self._resource_payload(uri)
        return {
            "contents": [
                {
                    "uri": uri,
                    "mimeType": "application/json",
                    "text": json.dumps(payload, ensure_ascii=False, indent=2),
                }
            ]
        }

    def _prompts_list(self) -> dict[str, object]:
        return {
            "prompts": [
                {
                    "name": "nexo_status",
                    "description": "Resume el estado operativo de Nexo antes de actuar.",
                    "arguments": [],
                },
                {
                    "name": "nexo_safe_tool_use",
                    "description": "Usa herramientas Nexo con approval explicito para efectos laterales.",
                    "arguments": [{"name": "objective", "required": False}],
                },
            ]
        }

    def _prompts_get(self, params: dict[str, object]) -> dict[str, object]:
        name = str(params.get("name", "") or "").strip()
        raw_args = params.get("arguments", {})
        args = raw_args if isinstance(raw_args, dict) else {}
        objective = str(args.get("objective", "") or "").strip()
        if name == "nexo_status":
            text = "Revisa nexo://status y nexo://tools antes de ejecutar acciones."
        elif name == "nexo_safe_tool_use":
            suffix = f" Objetivo: {objective}" if objective else ""
            text = (
                "Usa las tools MCP de Nexo dentro de las carpetas activas o sobre rutas externas "
                "aprobadas por la politica de la conversacion. Las escrituras y acciones de riesgo "
                "requieren el approval que indique PermissionModePolicy; no intentes saltarlo." + suffix
            )
        else:
            raise ValueError(f"prompt MCP desconocido: {name}")
        return {
            "description": name,
            "messages": [{"role": "user", "content": {"type": "text", "text": text}}],
        }

    def _resources(self) -> tuple[McpResourceDescriptor, ...]:
        return (
            McpResourceDescriptor(
                "nexo://status",
                "Nexo status",
                "Estado del adapter MCP, la conversacion y su carpeta tecnica activa.",
            ),
            McpResourceDescriptor("nexo://tools", "Nexo tools", "Tools disponibles y sus schemas MCP."),
            McpResourceDescriptor(
                "nexo://conversation",
                "Nexo conversation",
                "ConversationScope, permisos, carpetas, busquedas y job interrumpido.",
            ),
            McpResourceDescriptor("nexo://contract", "Nexo MCP contract", "Contrato MCP expuesto por Nexo."),
        )

    def _resource_payload(self, uri: str) -> dict[str, object]:
        if uri == "nexo://status":
            payload = dict(self.adapter.status())
            payload["workspace"] = str(self.workspace) if self.workspace else ""
            if self.status_provider is not None:
                payload["runtime"] = self.status_provider()
            return payload
        if uri == "nexo://tools":
            return {"tools": [_mcp_tool(tool) for tool in self.adapter.list_tools()]}
        if uri == "nexo://conversation":
            status = self.status_provider() if self.status_provider is not None else {}
            scope = status.get("conversation_scope", {}) if isinstance(status, dict) else {}
            return scope if isinstance(scope, dict) else {}
        if uri == "nexo://contract":
            return {
                "protocolVersion": MCP_PROTOCOL_VERSION,
                "serverInfo": {"name": MCP_SERVER_NAME, "version": HTTP_CONTRACT_VERSION},
                "capabilities": ["tools", "resources", "prompts"],
                "transport": "stdio",
                "network": False,
            }
        raise ValueError(f"resource MCP desconocido: {uri}")

    @staticmethod
    def _error(request_id: object, code: int, message: str) -> dict[str, object]:
        return {
            "jsonrpc": "2.0",
            "id": request_id,
            "error": {"code": code, "message": redact_sensitive_text(message, 600)},
        }


class McpStdioServer:
    def __init__(
        self, protocol: McpProtocolServer, *, stdin: TextIO | None = None, stdout: TextIO | None = None
    ) -> None:
        self.protocol = protocol
        self.stdin = stdin or sys.stdin
        self.stdout = stdout or sys.stdout

    def serve_forever(self) -> int:
        for line in self.stdin:
            raw = _strip_json_bom(line.strip())
            if not raw:
                continue
            try:
                message = json.loads(raw)
            except json.JSONDecodeError as exc:
                response = McpProtocolServer._error(None, -32700, f"JSON invalido: {exc.msg}")
            else:
                if not isinstance(message, dict):
                    response = McpProtocolServer._error(None, -32600, "La solicitud MCP debe ser un objeto JSON")
                else:
                    with redirect_stdout(sys.stderr):
                        response = self.protocol.handle_message(message)
            if response is not None:
                self.stdout.write(json.dumps(response, ensure_ascii=False) + "\n")
                self.stdout.flush()
        return 0


def build_project_adapter(
    project_path: Path | None,
    *,
    enabled: bool = False,
    working_directory: Path | None = None,
    data_root: Path | None = None,
    conversation_id: str = "mcp-default",
) -> tuple[McpAdapter, Callable[[], dict[str, object]]]:
    from nexo.core import ChatbotEngine

    if project_path is not None and working_directory is not None:
        raise ValueError("project_path y working_directory son mutuamente excluyentes")
    workspace = project_path or working_directory
    workspace = workspace.expanduser().resolve() if workspace is not None else None
    engine = ChatbotEngine.create_for_conversation(
        conversation_id=conversation_id,
        data_root=data_root,
        primary_working_directory=workspace,
        open_as_project=project_path is not None,
    )
    risk_policy = getattr(getattr(engine, "safety_monitor", None), "risk_policy", None)
    # NX-04: broker respaldado en el data_dir del proyecto para que el host
    # pueda aprobar desde el REPL (/mcp approve) aunque el server MCP corra en
    # otro proceso.
    broker = McpApprovalBroker(approvals_dir=mcp_approvals_dir_for_engine(engine))
    adapter = McpAdapter(tool_registry=engine.tool_registry, risk_policy=risk_policy, enabled=enabled, broker=broker)

    def _status() -> dict[str, object]:
        status = engine.agent_runtime.get_status()
        resolver = getattr(engine.tool_registry, "filesystem_scope_resolver", None)
        live_scope = getattr(resolver, "conversation_scope", None) if resolver is not None else None
        if live_scope is not None:
            engine.conversation_scope = live_scope
        effective_scope = live_scope if live_scope is not None else engine.conversation_scope
        return {
            "active_job_id": status.active_job_id,
            "running_count": status.running_count,
            "queued_count": status.queued_count,
            "blocked_count": status.blocked_count,
            "pending_approvals_count": status.pending_approvals_count,
            "conversation_scope": (effective_scope.to_dict() if effective_scope is not None else {}),
        }

    return adapter, _status


def run_stdio_server(argv: Iterable[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m nexo.mcp_server", description="Nexo MCP stdio server")
    parser.add_argument("--workspace", default=None, help="carpeta explicita que se abre como proyecto")
    parser.add_argument("--working-directory", default=None, help="carpeta activa sin abrir como proyecto")
    parser.add_argument("--data-root", default=None, help="directorio nativo de datos de Nexo")
    parser.add_argument("--conversation-id", default="mcp-default", help="conversacion persistente MCP")
    parser.add_argument("--enable", action="store_true", help="publica tools MCP (opt-in explicito)")
    parser.add_argument("--disabled", action="store_true", help=argparse.SUPPRESS)
    args = parser.parse_args(list(argv) if argv is not None else None)
    if args.workspace and args.working_directory:
        parser.error("--workspace y --working-directory son mutuamente excluyentes")
    workspace = Path(args.workspace) if args.workspace else None
    working_directory = Path(args.working_directory) if args.working_directory else None
    data_root = Path(args.data_root).expanduser().resolve() if args.data_root else None
    protocol_stdout = sys.stdout
    # UTF-8 explicito en el canal JSON-RPC en ambos sentidos (MCP exige UTF-8):
    # en Windows los pipes usan la pagina ANSI salvo que el cliente exporte
    # PYTHONIOENCODING. Mismo criterio que el bridge del Desktop.
    force_utf8(protocol_stdout)
    # El pipe JSON-RPC queda privado: los subprocesos que lancen las tools heredan
    # os.devnull y no se cuelgan en Windows (NEXO-jbn, ver el helper).
    protocol_stdin = private_protocol_stdin(sys.stdin)
    force_utf8(protocol_stdin)
    with redirect_stdout(sys.stderr):
        adapter, status_provider = build_project_adapter(
            workspace,
            enabled=bool(args.enable) and not args.disabled,
            working_directory=working_directory,
            data_root=data_root,
            conversation_id=args.conversation_id,
        )
        protocol = McpProtocolServer(
            adapter,
            workspace=workspace or working_directory,
            status_provider=status_provider,
        )
        return McpStdioServer(protocol, stdin=protocol_stdin, stdout=protocol_stdout).serve_forever()


def _mcp_tool(tool: McpToolDescriptor) -> dict[str, object]:
    return {
        "name": tool.name,
        "title": tool.name.replace("_", " ").title(),
        "description": tool.description,
        "inputSchema": _json_schema(_mcp_visible_schema(tool.input_schema)),
    }


def _mcp_visible_schema(schema: dict) -> dict[str, object]:
    """Remove host-only approval fields from model-visible MCP schemas."""

    if schema.get("type") == "object" and isinstance(schema.get("properties"), dict):
        payload = dict(schema)
        properties = {
            str(key): value
            for key, value in dict(schema.get("properties", {})).items()
            if str(key).strip().lower() not in RESERVED_APPROVAL_FIELDS
        }
        payload["properties"] = properties
        required = schema.get("required")
        if isinstance(required, list):
            payload["required"] = [
                item for item in required if str(item).strip().lower() not in RESERVED_APPROVAL_FIELDS
            ]
        return payload
    return {
        str(key): value for key, value in schema.items() if str(key).strip().lower() not in RESERVED_APPROVAL_FIELDS
    }


def _strip_json_bom(raw: str) -> str:
    for prefix in JSON_BOM_PREFIXES:
        if raw.startswith(prefix):
            return raw[len(prefix) :]
    return raw


def _json_schema(schema: dict) -> dict[str, object]:
    if schema.get("type") == "object" and isinstance(schema.get("properties"), dict):
        return dict(schema)
    properties: dict[str, object] = {}
    required: list[str] = []
    for raw_name, raw_type in schema.items():
        name = str(raw_name)
        type_text = str(raw_type or "string")
        optional = type_text.endswith("?")
        normalized = type_text[:-1] if optional else type_text
        properties[name] = _json_schema_type(normalized)
        if not optional:
            required.append(name)
    payload: dict[str, object] = {"type": "object", "properties": properties}
    if required:
        payload["required"] = required
    return payload


def _json_schema_type(type_text: str) -> dict[str, object]:
    normalized = type_text.strip().lower()
    if normalized in {"str", "string"}:
        return {"type": "string"}
    if normalized in {"int", "integer"}:
        return {"type": "integer"}
    if normalized in {"float", "number"}:
        return {"type": "number"}
    if normalized in {"bool", "boolean"}:
        return {"type": "boolean"}
    if normalized in {"object", "dict"}:
        return {"type": "object"}
    if normalized.startswith("list[") and normalized.endswith("]"):
        return {"type": "array", "items": _json_schema_type(normalized[5:-1])}
    if normalized in {"list", "array"}:
        return {"type": "array"}
    return {"type": "string"}


def _mcp_tool_result(result: McpCallResult) -> dict[str, object]:
    ok = result.status == "ok"
    text = result.output or result.reason or result.status
    # Redacta TODO el structuredContent (reason/output/... pueden traer secretos),
    # no solo el bloque de texto (GAP-NEXO-008/006).
    structured = {}
    for key, value in result.to_dict().items():
        if key == "output" and result.allow_sensitive_output:
            structured[key] = value
        else:
            structured[key] = redact_sensitive_text(value, 4000) if isinstance(value, str) else value
    return {
        "content": [
            {
                "type": "text",
                "text": text if result.allow_sensitive_output else redact_sensitive_text(text, 4000),
            }
        ],
        "isError": not ok,
        "structuredContent": structured,
    }


if __name__ == "__main__":
    raise SystemExit(run_stdio_server())
