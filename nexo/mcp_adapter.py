"""Minimal, safe MCP adapter.

This is a real adapter (not a stub): MCP-style tool discovery and tool
calls are routed through the existing AgentToolRegistry and risk policy.
It is DISABLED by default and never opens a network listener — it exposes
an in-process surface a real MCP transport could wrap later.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from nexo.approval_grants import scrub_reserved_approval_fields
from nexo.conversation_scope import PermissionMode
from nexo.http_contracts import _safe_tool_artifacts
from nexo.input_validation import require_bool
from nexo.mcp_approval_broker import McpApprovalBroker, McpApprovalBrokerError, policy_state_for_context
from nexo.redaction import redact_sensitive_text
from nexo.tools import CENTRAL_PERMISSION_TOOLS


@dataclass(frozen=True)
class McpToolDescriptor:
    name: str
    description: str
    input_schema: dict
    risk_class: str
    requires_approval: bool

    def to_dict(self) -> dict[str, object]:
        return {
            "name": self.name,
            "description": self.description,
            "input_schema": self.input_schema,
            "risk_class": self.risk_class,
            "requires_approval": self.requires_approval,
        }


@dataclass(frozen=True)
class McpCallResult:
    tool: str
    status: str  # ok | blocked | approval_required | disabled | unknown | error
    reason: str
    output: str = ""
    approval_id: str = ""
    risk_class: str = ""
    confirmation_policy: str = ""
    artifacts: dict[str, object] = field(default_factory=dict)
    allow_sensitive_output: bool = False

    def to_dict(self) -> dict[str, object]:
        return {
            "tool": self.tool,
            "status": self.status,
            "reason": self.reason,
            "output": self.output,
            "approval_id": self.approval_id,
            "risk_class": self.risk_class,
            "confirmation_policy": self.confirmation_policy,
            "artifacts": self.artifacts,
        }


class McpAdapter:
    def __init__(
        self, *, tool_registry, risk_policy=None, enabled: bool = False, broker: McpApprovalBroker | None = None
    ) -> None:
        self._tools = tool_registry
        self._risk_policy = risk_policy
        self.enabled = bool(enabled)
        # Broker host-mediated (GAP-NEXO-008): el host aprueba writes out-of-band;
        # el modelo nunca puede auto-aprobar.
        self.broker = broker or McpApprovalBroker()
        if (
            self.broker._policy_state_provider is None
            and getattr(self._tools, "filesystem_scope_resolver", None) is not None
        ):
            self.broker._policy_state_provider = self._policy_state

    def _policy_state(self) -> tuple[str, str]:
        resolver = getattr(self._tools, "filesystem_scope_resolver", None)
        scope = getattr(resolver, "conversation_scope", None)
        degraded = bool(getattr(resolver, "is_degraded", False))
        profile = getattr(getattr(self._tools, "project_context", None), "profile", None)
        project_root = getattr(profile, "root_path", None)
        return policy_state_for_context(
            scope,
            risk_policy=self._risk_policy,
            project_root=project_root,
            degraded=degraded,
        )

    def _resolve_approval(
        self,
        *,
        name: str,
        args: dict,
        risk_class: str,
        confirmation_policy: str,
        require_strict: bool,
        operation_token: str,
        approval_id: str,
        blocked_message: str,
        project_key: str,
        policy_generation: str,
    ) -> McpCallResult | None:
        if approval_id:
            consumed, reject_reason = self.broker.consume_checked(
                approval_id,
                name,
                args,
                require_strict=require_strict,
                operation_token=operation_token,
                expected_project_key=project_key,
                expected_policy_generation=policy_generation,
            )
            if consumed:
                return None
            if reject_reason in {"stale_policy_generation", "project_mismatch"}:
                return McpCallResult(
                    name,
                    "blocked",
                    "La politica de permisos o el proyecto cambio desde la solicitud; solicita una nueva aprobacion.",
                    risk_class=risk_class,
                    confirmation_policy=confirmation_policy,
                    artifacts={"reason": reject_reason, "approval_invalidated": True},
                )
        try:
            request = self.broker.create(
                name,
                args,
                risk_class,
                confirmation_policy,
                operation_token=operation_token,
                project_key=project_key,
                policy_generation=policy_generation,
            )
        except McpApprovalBrokerError as exc:
            return McpCallResult(name, "blocked", str(exc))
        return McpCallResult(
            name,
            "approval_required",
            blocked_message,
            approval_id=request.approval_id,
            risk_class=risk_class,
            confirmation_policy=confirmation_policy,
        )

    def status(self) -> dict[str, object]:
        return {
            "enabled": self.enabled,
            "transport": "in-process",
            "network": False,
            "routes_through": "AgentToolRegistry + risk_policy",
        }

    def list_tools(self) -> tuple[McpToolDescriptor, ...]:
        if not self.enabled or self._tools is None:
            return ()
        descriptors: list[McpToolDescriptor] = []
        for spec in self._tools.specs:
            if not getattr(spec, "http_exposed", True):
                continue  # tools internas no se anuncian en discovery (GAP-NEXO-007)
            c = spec.contract()
            descriptors.append(
                McpToolDescriptor(
                    name=spec.name,
                    description=spec.description,
                    input_schema=c.get("input_schema", {}),
                    risk_class=spec.risk_class,
                    requires_approval=bool(c.get("requires_approval")),
                )
            )
        return tuple(descriptors)

    def call_tool(
        self,
        name: str,
        *,
        args: dict | None = None,
        approved: bool = False,
        confirmation_token: str = "",
        approval_id: str = "",
    ) -> McpCallResult:
        approved = require_bool(approved, field="approved")
        if not self.enabled:
            return McpCallResult(name, "disabled", "MCP adapter deshabilitado por defecto")
        if self._tools is None:
            return McpCallResult(name, "error", "tool registry no disponible")
        try:
            spec = self._tools.get(name)
        except KeyError:
            return McpCallResult(name, "unknown", f"tool desconocida: {name}")
        if not getattr(spec, "http_exposed", True):
            return McpCallResult(name, "blocked", f"tool interna no expuesta via MCP: {name}")
        resolver = getattr(self._tools, "filesystem_scope_resolver", None)
        scope = getattr(resolver, "conversation_scope", None)
        project_key, policy_generation = self._policy_state()
        automatic_output = (
            scope is not None
            and PermissionMode.parse(getattr(scope, "permission_mode", None)) is PermissionMode.AUTOMATIC
        )
        local_sensitive_output = scope is not None and (name in {"read_file", "read_many_files"} or automatic_output)
        if scope is not None and name in CENTRAL_PERMISSION_TOOLS:
            sanitized = scrub_reserved_approval_fields(args or {})
            args = dict(sanitized) if isinstance(sanitized, dict) else {}
            call_args = dict(args)
            call_args["_source"] = "mcp"
            result = self._tools.execute(name, **call_args)
            if getattr(result, "requires_approval", False):
                artifacts = dict(getattr(result, "artifacts", {}) or {})
                strict = (
                    bool(artifacts.get("strict", False)) or artifacts.get("confirmation_policy") == "confirm_strict"
                )
                confirmation_policy = "confirm_strict" if strict else "confirm"
                operation_token = str(artifacts.get("confirmation_token", "") or "") if strict else ""
                pending_reply = self._resolve_approval(
                    name=name,
                    args=args,
                    risk_class=str(spec.risk_class),
                    confirmation_policy=confirmation_policy,
                    require_strict=strict,
                    operation_token=operation_token,
                    approval_id=approval_id,
                    blocked_message=getattr(result, "blocked_reason", "")
                    or "requiere aprobacion del host (out-of-band)",
                    project_key=project_key,
                    policy_generation=policy_generation,
                )
                if pending_reply is not None:
                    return pending_reply
                approved_args = dict(call_args)
                approved_args["approved"] = True
                if operation_token:
                    # El broker ya verifico que el host tecleo este mismo token.
                    approved_args["confirmation_token"] = operation_token
                result = self._tools.execute(name, **approved_args)
                return self._render_registry_result(
                    name,
                    spec,
                    result,
                    allow_sensitive_output=local_sensitive_output,
                )
            return self._render_registry_result(
                name,
                spec,
                result,
                allow_sensitive_output=local_sensitive_output,
            )
        from nexo.risk_policy import RiskClass

        risk_policy = self._risk_policy
        try:
            risk_class = RiskClass(spec.risk_class)
        except ValueError:
            risk_class = RiskClass.FILE_WRITE
        should_pass_approval_args = bool(spec.requires_approval)
        if risk_policy is not None:
            decision = risk_policy.effective_decision(risk_class)
            should_pass_approval_args = should_pass_approval_args or bool(decision.requires_confirmation)
            if decision.confirmation_policy == "deny":
                return McpCallResult(name, "blocked", decision.reason or "denegado por policy")
            strict = decision.confirmation_policy == "confirm_strict"
            operation_token = decision.confirmation_token if strict else ""
            if strict or ((spec.requires_approval or decision.requires_confirmation) and not approved):
                pending_reply = self._resolve_approval(
                    name=name,
                    args=args or {},
                    risk_class=risk_class.value,
                    confirmation_policy=decision.confirmation_policy,
                    require_strict=strict,
                    operation_token=operation_token,
                    approval_id=approval_id,
                    blocked_message=decision.reason or "requiere aprobacion del host (out-of-band)",
                    project_key=project_key,
                    policy_generation=policy_generation,
                )
                if pending_reply is not None:
                    return pending_reply
                approved = True  # el host aprobo esta solicitud exacta (digest bound)
                confirmation_token = operation_token
        elif spec.requires_approval and not approved:
            pending_reply = self._resolve_approval(
                name=name,
                args=args or {},
                risk_class=risk_class.value,
                confirmation_policy="confirm",
                require_strict=False,
                operation_token="",
                approval_id=approval_id,
                blocked_message="requiere aprobacion del host (out-of-band)",
                project_key=project_key,
                policy_generation=policy_generation,
            )
            if pending_reply is not None:
                return pending_reply
            approved = True
        call_args = dict(args or {})
        if should_pass_approval_args and confirmation_token and "confirmation_token" not in call_args:
            call_args["confirmation_token"] = confirmation_token
        if should_pass_approval_args and approved and "approved" not in call_args:
            call_args["approved"] = True
        # GAP-NEXO-007: marca la fuente del lado servidor (sobreescribe cualquier
        # valor del cliente) para el backstop central de execute() y la evidencia.
        call_args["_source"] = "mcp"
        try:
            result = self._tools.execute(name, **call_args)
        except TypeError as exc:
            return McpCallResult(name, "error", redact_sensitive_text(f"argumentos invalidos para la tool: {exc}", 600))
        return self._render_registry_result(
            name,
            spec,
            result,
            allow_sensitive_output=local_sensitive_output,
        )

    @staticmethod
    def _render_registry_result(name, spec, result, *, allow_sensitive_output: bool = False) -> McpCallResult:
        redaction = getattr(spec, "redaction_policy", "default")
        limit = 600 if redaction == "strict" else 2000
        result_status = str(getattr(result, "status", "unknown"))
        status = "ok" if getattr(result, "ok", False) else ("blocked" if result_status == "blocked" else "error")
        return McpCallResult(
            name,
            status,
            redact_sensitive_text(
                getattr(result, "blocked_reason", "") or "ejecutado via MCP adapter (policy aplicada)",
                limit,
            ),
            (
                str(getattr(result, "output", "") or "")
                if allow_sensitive_output and name in {"read_file", "read_many_files", "run_command"}
                else redact_sensitive_text(getattr(result, "output", ""), limit)
            ),
            artifacts=_safe_tool_artifacts(getattr(result, "artifacts", {})),
            allow_sensitive_output=allow_sensitive_output and name in {"read_file", "read_many_files", "run_command"},
        )
