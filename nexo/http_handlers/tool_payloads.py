from __future__ import annotations

import inspect
import json
import logging

from nexo.approval_grants import reject_reserved_approval_fields
from nexo.conversation_scope import PermissionMode
from nexo.http_contracts import MAX_FIELD_CHARS, _safe_tool_artifacts, _string_tuple
from nexo.http_handlers.engine_owner import engine_owner_for
from nexo.http_handlers.http_action_grants import http_action_digest
from nexo.input_validation import optional_bool
from nexo.network_policy import default_network_policy
from nexo.redaction import redact_sensitive_text
from nexo.tools import CENTRAL_PERMISSION_TOOLS

LOGGER = logging.getLogger(__name__)


def _tool_action_grant_digest(tool_name: str, args: dict) -> tuple[str, str]:
    """Kind + digest que ligan el grant a la tool y sus args EXACTOS."""
    kind = f"tool_run:{tool_name}"
    canonical = json.dumps(args, sort_keys=True, separators=(",", ":"), ensure_ascii=False, default=str)
    return kind, http_action_digest(action_kind=kind, argv=[tool_name, canonical])


def _resolve_tool_grant(
    handler,
    *,
    tool_name: str,
    args: dict,
    body: dict,
    spec,
    confirmation_policy: str,
) -> dict | None:
    """Grant per-accion para tools gobernadas por permisos sobre HTTP.

    Devuelve un dict 428-style (emision del grant, SIN ejecutar) cuando falta un
    grant valido; devuelve None cuando el grant se redimio y la ejecucion puede
    continuar. Reemplaza el token constante compartido por un grant no-adivinable,
    single-use, con TTL y ligado a (tool + args exactos).
    """
    grants = getattr(handler, "http_action_grants", None)
    kind, digest = _tool_action_grant_digest(tool_name, args)
    if grants is None:
        # Fail-closed: sin store no se ejecuta una accion aprobable.
        return {
            "executed": False,
            "blocked": True,
            "requires_approval": True,
            "risk_class": spec.risk_class,
            "reason": "approval store no disponible",
        }
    grant_id = str(body.get("approval_grant_id", "") or "")
    redeemed, reason = (
        grants.redeem(grant_id=grant_id, action_kind=kind, action_digest=digest)
        if grant_id
        else (False, "http_grant_missing")
    )
    if redeemed:
        return None
    issued = grants.issue(action_kind=kind, action_digest=digest)
    friendly = {
        "http_grant_missing": "reenvia con approval_grant_id para ejecutar (grant per-accion, single-use)",
        "http_grant_action_mismatch": "el grant no coincide con esta tool/args exactos; usa el recien emitido",
    }.get(reason, "grant invalido/expirado; usa el approval_grant_id recien emitido")
    return {
        "executed": False,
        "blocked": True,
        "requires_approval": True,
        "risk_class": spec.risk_class,
        "confirmation_policy": confirmation_policy,
        "approval_method": "per_action_grant",
        "approval_grant_id": issued["grant_id"],
        "grant_expires_at": issued["expires_at"],
        "grant_ttl_seconds": issued["ttl_seconds"],
        "reason": friendly,
    }


def _resolve_tool_strict_grant(
    handler,
    *,
    tool_name: str,
    args: dict,
    body: dict,
    spec,
) -> dict | None:
    """Compatibilidad del contrato anterior, delegada al resolver central."""

    return _resolve_tool_grant(
        handler,
        tool_name=tool_name,
        args=args,
        body=body,
        spec=spec,
        confirmation_policy="confirm_strict",
    )


def security_policy_payload(handler) -> dict:
    from nexo.risk_policy import DEFAULT_POLICY, KNOWN_RISK_PROFILES

    risk_policy = handler._active_risk_policy()
    policies = getattr(risk_policy, "class_policies", DEFAULT_POLICY)
    return {
        "active_risk_profile": getattr(risk_policy, "risk_profile", "") or "default",
        "known_risk_profiles": list(KNOWN_RISK_PROFILES),
        "class_policies": dict(policies),
        "network_policy": default_network_policy().to_dict(),
        "redaction_enabled": True,
        "sensitive_path_rules": "rutas con .env/secret/token/key requieren confirm_strict",
    }


def check_security_policy(handler, body: dict) -> dict:
    from nexo.risk_policy import ProjectRiskPolicy, RiskClass

    tool = str(body.get("tool", ""))[:MAX_FIELD_CHARS]
    paths = _string_tuple(body.get("paths"))
    raw_class = str(body.get("risk_class", "FILE_WRITE")).strip().upper()
    try:
        risk_class = RiskClass(raw_class)
    except ValueError:
        return {"error": f"risk_class invalido: {raw_class}"}
    risk_policy = handler._active_risk_policy()
    if risk_policy is None:
        risk_policy = ProjectRiskPolicy.load(handler._project_root())
    sensitive = next((p for p in paths if ProjectRiskPolicy.is_sensitive_path(p)), "")
    decision = risk_policy.effective_decision(
        risk_class,
        token_hint=paths[0] if paths else tool,
        sensitive_path=sensitive,
    )
    policy_to_decision = {
        "auto_approve": "allow",
        "confirm": "ask",
        "confirm_strict": "ask_strict",
        "deny": "deny",
    }
    return {
        "tool": tool,
        "decision": policy_to_decision.get(decision.confirmation_policy, decision.confirmation_policy),
        "confirmation_policy": decision.confirmation_policy,
        "reason": decision.reason,
        "required_approval": "strict"
        if decision.confirmation_policy == "confirm_strict"
        else ("standard" if decision.requires_confirmation else "none"),
        "redactions": [],
    }


def web_runner(handler):
    from nexo.web_tools import WebToolRunner

    privacy = False
    engine = handler.engine
    if engine is not None:
        privacy = (
            str(getattr(getattr(engine, "settings", None), "model_privacy_mode", "")).strip().lower()
            == "privacy_strict"
        )
    return WebToolRunner(
        data_dir=handler.runtime.job_store.jobs_dir.parent,
        privacy_strict=privacy,
    )


def web_tools_status(handler) -> dict:
    try:
        return handler._web_runner().available()
    except Exception as exc:
        # Falla cerrado (sin tools, privacy estricta) pero deja rastro: solo el tipo, nunca el texto.
        LOGGER.warning("Estado de web tools no disponible (%s)", type(exc).__name__)
        return {"tools": [], "enabled": False, "privacy_strict": True, "error": "web_tools_unavailable"}


def web_audit_payload(handler) -> dict:
    try:
        entries = handler._web_runner().audit_log(limit=50)
    except Exception as exc:
        LOGGER.warning("Auditoria de web tools no disponible (%s)", type(exc).__name__)
        return {"entries": [], "count": 0, "error": "web_audit_unavailable"}
    return {"entries": list(entries), "count": len(entries)}


def run_tool(handler, tool_name: str, body: dict) -> dict:
    try:
        return _run_tool_unsynced(handler, tool_name, body)
    finally:
        if tool_name == "open_as_project":
            # A09: la tool adopta el proyecto in-place y cambia el runtime del engine.
            # Toda ruta HTTP que la ejecuta (/conversation/project y
            # /tools/open_as_project/run) realinea runtime, registries, raiz y tick.
            engine_owner_for(handler).resync()


def _run_tool_unsynced(handler, tool_name: str, body: dict) -> dict:
    from nexo.risk_policy import ProjectRiskPolicy, RiskClass

    tools = handler._tool_registry()
    if tools is None:
        raise ValueError("tool registry no disponible en este runtime")
    try:
        spec = tools.get(tool_name)
    except KeyError:
        raise ValueError(f"tool desconocida: {tool_name}") from None
    if not getattr(spec, "http_exposed", True):
        return {
            "executed": False,
            "blocked": True,
            "reason": f"tool interna no expuesta via HTTP: {tool_name}",
        }
    raw_args = body.get("args")
    args = raw_args if isinstance(raw_args, dict) else {}
    reject_reserved_approval_fields(args, context="args HTTP de tool")
    approved = optional_bool(body, "approved", default=False)
    scope = getattr(getattr(tools, "filesystem_scope_resolver", None), "conversation_scope", None)
    scope_mode = getattr(scope, "permission_mode", None)
    if isinstance(scope_mode, (PermissionMode, str)) and tool_name in CENTRAL_PERMISSION_TOOLS:
        return _run_central_permission_tool(handler, tools, spec, tool_name, args, body)

    risk_policy = handler._active_risk_policy() or ProjectRiskPolicy.load(handler._project_root())
    try:
        risk_class = RiskClass(spec.risk_class)
    except ValueError:
        risk_class = RiskClass.FILE_WRITE
    decision = risk_policy.effective_decision(risk_class)
    if decision.confirmation_policy == "deny":
        return {
            "executed": False,
            "blocked": True,
            "reason": decision.reason or "accion denegada por politica",
        }
    confirmation_token = ""
    if decision.confirmation_policy == "confirm_strict":
        grant_block = _resolve_tool_grant(
            handler,
            tool_name=tool_name,
            args=args,
            body=body,
            spec=spec,
            confirmation_policy="confirm_strict",
        )
        if grant_block is not None:
            return grant_block
        # Grant per-accion redimido: el server satisface el gate interno de la tool
        # (confirmation_token constante) EN NOMBRE del caller, ya probada la
        # presencia humana por el grant no-adivinable/single-use. El cliente ya no
        # puede saltarse el gate enviando la constante.
        confirmation_token = decision.confirmation_token
        approved = True
    should_pass_approval_args = bool(spec.requires_approval or decision.requires_confirmation)
    if should_pass_approval_args:
        if not approved:
            return {
                "executed": False,
                "requires_approval": True,
                "risk_class": spec.risk_class,
                "reason": decision.reason or "la tool requiere aprobacion explicita",
            }
    call_args: dict[str, object] = {str(key): value for key, value in args.items()}
    if should_pass_approval_args and approved and "approved" not in call_args:
        call_args["approved"] = True
    if should_pass_approval_args and confirmation_token and "confirmation_token" not in call_args:
        call_args["confirmation_token"] = confirmation_token
    call_args["_source"] = "http"
    try:
        result = tools.execute(tool_name, **call_args)
    except TypeError as exc:
        return {
            "executed": False,
            "blocked": True,
            "tool": tool_name,
            "reason": redact_sensitive_text(f"argumentos invalidos para la tool: {exc}", 600),
        }
    output = getattr(result, "output", "")
    policy = getattr(spec, "redaction_policy", "default")
    limit = 600 if policy == "strict" else 2000
    if bool(getattr(result, "requires_approval", False)) or str(getattr(result, "status", "")) == "blocked":
        return {
            "executed": False,
            "blocked": str(getattr(result, "status", "")) == "blocked",
            "requires_approval": bool(getattr(result, "requires_approval", False)),
            "tool": tool_name,
            "status": getattr(result, "status", "unknown"),
            "reason": redact_sensitive_text(getattr(result, "blocked_reason", "") or output, limit),
            "artifacts": _safe_tool_artifacts(getattr(result, "artifacts", {})),
            "audit_event_type": spec.contract().get("audit_event_type"),
        }
    return {
        "executed": getattr(result, "ok", False),
        "tool": tool_name,
        "status": getattr(result, "status", "unknown"),
        "output": _surface_output(tools, tool_name, output, limit),
        "artifacts": _safe_tool_artifacts(getattr(result, "artifacts", {})),
        "audit_event_type": spec.contract().get("audit_event_type"),
    }


def _handler_accepts_confirmation_token(spec) -> bool:
    if "confirmation_token" in getattr(spec, "input_schema", {}):
        return True
    handler = getattr(spec, "handler", None)
    if not callable(handler):
        return False
    try:
        return "confirmation_token" in inspect.signature(handler).parameters
    except (TypeError, ValueError):
        return False


def _run_central_permission_tool(handler, tools, spec, tool_name: str, args: dict, body: dict) -> dict:
    call_args: dict[str, object] = {str(key): value for key, value in args.items()}
    call_args["_source"] = "http"
    result = tools.execute(tool_name, **call_args)
    if bool(getattr(result, "requires_approval", False)):
        artifacts = dict(getattr(result, "artifacts", {}) or {})
        confirmation_policy = (
            "confirm_strict"
            if bool(artifacts.get("strict", False) or artifacts.get("confirmation_policy") == "confirm_strict")
            else "confirm"
        )
        grant_block = _resolve_tool_grant(
            handler,
            tool_name=tool_name,
            args=args,
            body=body,
            spec=spec,
            confirmation_policy=confirmation_policy,
        )
        if grant_block is not None:
            grant_block["artifacts"] = _safe_tool_artifacts(artifacts)
            grant_block["reason"] = str(grant_block.get("reason", "") or getattr(result, "blocked_reason", ""))
            return grant_block
        approved_args = dict(call_args)
        approved_args["approved"] = True
        token = str(artifacts.get("confirmation_token", "") or "")
        if token and _handler_accepts_confirmation_token(spec):
            approved_args["confirmation_token"] = token
        result = tools.execute(tool_name, **approved_args)
    output = str(getattr(result, "output", "") or "")
    redaction = getattr(spec, "redaction_policy", "default")
    limit = 600 if redaction == "strict" else 2000
    if bool(getattr(result, "requires_approval", False)) or str(getattr(result, "status", "")) == "blocked":
        return {
            "executed": False,
            "blocked": str(getattr(result, "status", "")) == "blocked",
            "requires_approval": bool(getattr(result, "requires_approval", False)),
            "tool": tool_name,
            "status": getattr(result, "status", "unknown"),
            "reason": redact_sensitive_text(getattr(result, "blocked_reason", "") or output, limit),
            "artifacts": _safe_tool_artifacts(getattr(result, "artifacts", {})),
            "audit_event_type": spec.contract().get("audit_event_type"),
        }
    return {
        "executed": bool(getattr(result, "ok", False)),
        "tool": tool_name,
        "status": getattr(result, "status", "unknown"),
        "output": _surface_output(tools, tool_name, output, limit),
        "artifacts": _safe_tool_artifacts(getattr(result, "artifacts", {})),
        "audit_event_type": spec.contract().get("audit_event_type"),
    }


def _surface_output(tools, tool_name: str, output: object, limit: int) -> str:
    scope = getattr(getattr(tools, "filesystem_scope_resolver", None), "conversation_scope", None)
    automatic = PermissionMode.parse(getattr(scope, "permission_mode", None)) is PermissionMode.AUTOMATIC
    if scope is not None and tool_name in {"read_file", "read_many_files"}:
        return str(output or "")
    if automatic and tool_name == "run_command":
        return str(output or "")
    return redact_sensitive_text(output, limit)
